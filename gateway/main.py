from common.branding import api_branding, BANK_CODE
from common.auth import install, SERVICE_HEADERS
import asyncio
import logging
import os
import time
from pathlib import Path
from fastapi.responses import FileResponse
from collections import Counter, deque
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from common.models import Transaction

nodes = dict(pair.split("=", 1) for pair in os.environ["WORKER_NODES"].split(","))
state = os.environ["STATE_URL"]
monitor = os.environ["MONITOR_URL"]
healthy = dict.fromkeys(nodes, True)
streak = Counter()
traffic = Counter()
events = deque(maxlen=200)
recent = deque(maxlen=30)
cursor = 0
log = logging.getLogger("uvicorn.error")


async def probe(name, url):
    try:
        good = (await app.state.client.get(url + "/health", timeout=0.8)).is_success
    except httpx.RequestError:
        good = False
    streak[name] = max(0, streak[name]) + 1 if good else min(0, streak[name]) - 1
    threshold = int(os.getenv("RECOVER_THRESHOLD" if good else "FAIL_THRESHOLD", "2"))
    if good != healthy[name] and abs(streak[name]) >= threshold:
        healthy[name] = good
        record("recuperación" if good else "caída", name)


def record(kind, node):
    events.append(dict(time=time.time(), event=kind, node=node))
    log.info("[gateway] %s %s", kind, node)


async def watch():
    while True:
        start = time.monotonic()
        await asyncio.gather(*(probe(n,u) for n,u in nodes.items()))
        await asyncio.sleep(max(0, float(os.getenv("HEALTH_INTERVAL_S","1")) - (time.monotonic()-start)))


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(headers=SERVICE_HEADERS, timeout=float(os.getenv("REQUEST_TIMEOUT_S","2"))) as client:
        app.state.client = client
        task = asyncio.create_task(watch())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(lifespan=lifespan, **api_branding("Billetera"))
install(app, "gateway")


@app.get("/")
async def wallet():
    return FileResponse(Path(__file__).parent / "static" / "wallet.html", headers={"Cache-Control":"no-store"})


@app.get("/health")
async def health():
    return {"service": "gateway", "status": "ok", "docs": "/docs"}


@app.get("/nodes/status")
@app.get("/metrics")
async def status():
    return {"healthy": healthy, "traffic": {n: traffic[n] for n in nodes}, "events": list(events), "recent": list(recent)}


@app.post("/transactions")
async def route(tx: Transaction, request: Request):
    if request.state.account and request.state.account != tx.account:
        raise HTTPException(403, 'Cuenta ajena')
    global cursor
    candidates = [n for n in nodes if healthy[n]]
    attempts = []
    failures = []
    start = time.monotonic()

    def record_route(decision, worker=None):
        recent.append(dict(time=time.time(), key=str(tx.idempotency_key), node=worker,
                           attempts=attempts.copy(), available=candidates, operation=tx.operation,
                           account=tx.account, destination=tx.destination, cents=tx.amount_cents,
                           status=decision, ms=round((time.monotonic()-start)*1000,1)))

    if not candidates:
        record_route("UNAVAILABLE")
        return unavailable("NO_WORKERS", "El servicio de operaciones está temporalmente fuera de línea.")
    offset = cursor % len(candidates)
    cursor += 1
    order = candidates[offset:] + candidates[:offset]
    for i, node in enumerate(order):
        attempts.append(node)
        if i:
            record("failover", node)
        try:
            response = await app.state.client.post(nodes[node]+"/process", json=tx.model_dump(mode="json"))
            if response.status_code < 500:
                traffic[node] += 1
                result = response.json()
                record_route(result.get("status", "ERROR"), node)
                log.info("[gateway] -> %s %s %s", node, tx.idempotency_key, response.status_code)
                return JSONResponse(result, status_code=response.status_code)
            if response.headers.get("X-BPUT-Failure") == "STATE_UNAVAILABLE":
                failures.append("STATE_UNAVAILABLE")
        except httpx.RequestError as exc:
            if isinstance(exc, httpx.TimeoutException):
                failures.append("PROCESSING_TIMEOUT")
            log.warning("[gateway] %s %s", node, type(exc).__name__)
    record_route("UNAVAILABLE")
    if "PROCESSING_TIMEOUT" in failures:
        return unavailable("PROCESSING_TIMEOUT", "El servicio de operaciones tardó más de lo esperado en responder.")
    if "STATE_UNAVAILABLE" in failures:
        return unavailable("STATE_UNAVAILABLE", "El servicio que registra los movimientos no responde en este momento.")
    return unavailable("OPERATIONS_UNAVAILABLE", "El servicio de operaciones no está disponible en este momento.")


def unavailable(code: str, detail: str):
    return JSONResponse({"detail": detail, "code": code}, status_code=503)


async def forward(method, url):
    try:
        response = await app.state.client.request(method, url, timeout=120)
        return JSONResponse(response.json(), status_code=response.status_code)
    except httpx.RequestError as exc:
        raise HTTPException(503, "Servicio indisponible") from exc


@app.get("/accounts/{account}")
async def account(account: str):
    return await forward("GET", state + "/accounts/" + account)


@app.post("/atam/run/{scenario}")
async def run(scenario: str):
    return await forward("POST", monitor + "/atam/run/" + scenario)


@app.get("/atam/results")
async def results():
    return await forward("GET", monitor + "/atam/results")


@app.get("/history")
@app.get("/history.csv")
async def history(request: Request):
    import csv
    import io
    import json
    account = request.state.account
    result = await forward("GET", state+"/history/"+account)
    if result.status_code != 200 or not request.url.path.endswith(".csv"):
        return result
    rows = json.loads(result.body)
    output = io.StringIO()
    writer = csv.DictWriter(output, extrasaction="ignore", fieldnames=["fecha","operacion","origen","destino","centavos","estado","referencia"])
    writer.writeheader()
    writer.writerows(rows)
    return Response(output.getvalue(),media_type="text/csv",headers={"Content-Disposition":f"attachment; filename={BANK_CODE}-movimientos.csv"})
