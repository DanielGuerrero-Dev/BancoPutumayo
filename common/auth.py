import hmac
import os
import secrets
import time
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
import re
import httpx

from common.branding import DEMO_ENGINEER_PASSWORD

secret_file = Path("/run/marea/service.key")
if os.getenv("SERVICE_NAME") == "state-backup-service" and not secret_file.exists():
    secret_file.write_text(secrets.token_urlsafe(32))
SERVICE_HEADERS = {"X-Marea-Service": secret_file.read_text().strip()}
PUBLISHED = os.getenv("MAREA_PUBLISHED") == "1"
DEMO_PHONES = {f"300000000{i}" for i in range(1, 6)}


class Credentials(BaseModel):
    user: str = Field(max_length=40)
    password: str = Field(max_length=128)


class Phone(BaseModel):
    phone: str

    @field_validator("phone")
    @classmethod
    def normalize(cls, value):
        value = re.sub(r"[ ()-]", "", value)
        value = value.removeprefix("+57")
        if not re.fullmatch(r"3[0-9]{9}",value):
            raise ValueError("Celular colombiano de 10 dígitos")
        return value


class Registration(Phone):
    name: str = Field(min_length=1,max_length=64)
    password: str = Field(min_length=8,max_length=128)

    @field_validator("name")
    @classmethod
    def trim_name(cls,value):
        if not value.strip():
            raise ValueError("Nombre requerido")
        return value.strip()


def install(app, service):
    cookie = "marea_" + service.replace("-", "_")
    sessions = {}
    public_login = service in ("gateway","monitor")
    is_monitor = service == "monitor"
    local_admin = is_monitor and not PUBLISHED
    if local_admin:
        engineer_user, engineer_password = "1", DEMO_ENGINEER_PASSWORD
    elif is_monitor:
        configured_phone = os.getenv("MAREA_ENGINEER_PHONE")
        engineer_password = os.getenv("MAREA_ENGINEER_PASSWORD") or ""
        if not configured_phone or len(engineer_password) < 16:
            raise RuntimeError("Configura el celular y una contraseña privada de 16 caracteres para el panel.")
        engineer_user = Phone(phone=configured_phone).phone
    attempts = {}
    in_flight = 0

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        path = request.url.path
        response = await access(request, call_next, path)
        if public_login and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "private, no-store"
        return response

    async def access(request, call_next, path):
        nonlocal in_flight
        token = request.headers.get("X-Marea-Service","")
        if hmac.compare_digest(token.encode(), SERVICE_HEADERS["X-Marea-Service"].encode()) or path == "/health":
            request.state.account = None
            return await call_next(request)
        if public_login and path.startswith("/media/cards/") and request.method == "GET":
            return await call_next(request)
        if public_login and request.method == "POST":
            if path == "/auth/logout":
                return await call_next(request)
            if path == "/auth/login" or (not is_monitor and path == "/auth/register"):
                if in_flight >= 8:
                    return JSONResponse({"detail":"Estamos recibiendo muchas solicitudes. Inténtalo en unos segundos."},429)
                in_flight += 1
                try:
                    return await call_next(request)
                finally:
                    in_flight -= 1
        identity = sessions.get(request.cookies.get(cookie))
        if not identity or identity[1] < time.monotonic():
            if path in ("/","/login") and public_login:
                page = Path(__file__).with_name("login.html").read_text(encoding="utf-8-sig")
                login_kind = "user" if local_admin else "phone"
                return HTMLResponse(page.replace("__MAREA_ROLE__", service)
                                        .replace("__MAREA_LOGIN_KIND__", login_kind))
            return JSONResponse({"detail":"Inicia sesión"},401)
        request.state.profile = identity[0]
        account = identity[0]["account"]
        request.state.account = account
        if not is_monitor and path not in ("/","/auth/me","/transactions","/history","/history.csv","/recipient","/accounts/"+str(account)):
            return JSONResponse({"detail":"Acceso restringido"},403)
        return await call_next(request)

    if not public_login:
        return

    @app.get("/media/cards/{face}", include_in_schema=False)
    async def card_art(face: Literal["front", "back"]):
        asset = Path(__file__).with_name("card_art") / f"{face}.png"
        return FileResponse(asset, media_type="image/png", headers={"Cache-Control":"public, max-age=86400"})

    async def identity_call(path, payload):
        try:
            response = await app.state.client.post(os.environ["STATE_URL"]+path,json=payload)
        except httpx.RequestError as exc:
            raise HTTPException(503,"El servicio de cuentas no está disponible en este momento.") from exc
        if response.status_code >= 500:
            raise HTTPException(503,"El servicio de cuentas no está disponible en este momento.")
        if not response.is_success:
            raise HTTPException(response.status_code,response.json().get("detail","Revisa los datos de la solicitud."))
        return response.json()

    if not is_monitor:
        @app.post("/auth/register",status_code=201)
        async def register(data: Registration):
            await identity_call("/identity/register",data.model_dump())
            return {"ok": True}

        @app.post("/recipient")
        async def recipient(data: Phone):
            return await identity_call("/identity/recipient",data.model_dump())

    @app.post("/auth/login")
    async def login(data: Credentials):
        user = data.user
        if not local_admin:
            try:
                user = Phone(phone=user).phone
            except ValueError:
                raise HTTPException(401,"Celular o contraseña incorrectos")
        now = time.monotonic()
        if len(attempts) >= 2048:
            for key in [key for key, (_, expiry) in attempts.items() if expiry <= now]:
                attempts.pop(key)
        if user not in attempts and len(attempts) >= 2048:
            raise HTTPException(429,"Estamos recibiendo muchas solicitudes. Inténtalo en unos minutos.")
        hits, expiry = attempts.get(user, (0, now + 60))
        if expiry <= now:
            hits, expiry = 0, now + 60
        if hits >= 8:
            raise HTTPException(429,"Demasiados intentos. Espera un minuto.")
        attempts[user] = (hits + 1, expiry)
        if not is_monitor:
            identity = await identity_call("/identity/login",{"user":user,"password":data.password})
            attempts.pop(user, None)
            return session(identity)
        if user != engineer_user or not hmac.compare_digest(data.password.encode(), engineer_password.encode()):
            message = "Usuario o contraseña incorrectos" if local_admin else "Celular o contraseña incorrectos"
            raise HTTPException(401, message)
        attempts.pop(user, None)
        return session({"account":"engineer","name":"Ingeniero"})

    def session(identity):
        now = time.monotonic()
        for key in [k for k,v in sessions.items() if v[1]<=now]:
            sessions.pop(key,None)
        key = secrets.token_urlsafe(32)
        sessions[key] = (identity,now+3600)
        result = JSONResponse({"ok":True})
        result.set_cookie(cookie,key,httponly=True,samesite="strict",secure=PUBLISHED,max_age=3600)
        return result

    @app.get("/auth/me")
    async def me(request: Request):
        return request.state.profile

    @app.post("/auth/logout")
    async def logout(request: Request):
        sessions.pop(request.cookies.get(cookie),None)
        result = JSONResponse({"ok":True})
        result.delete_cookie(cookie,httponly=True,samesite="strict",secure=PUBLISHED)
        return result
