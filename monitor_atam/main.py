from common.branding import api_branding, report_branding
from common.auth import install, SERVICE_HEADERS
import asyncio
import json
import os
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from .scenarios import SCENARIOS, run_scenario

services = {name: os.environ[var] for name,var in [
    ("gateway","GATEWAY_URL"),("worker-node-a","WORKER_A_URL"),("worker-node-b","WORKER_B_URL"),
    ("state-backup-service","STATE_URL")]}
services["monitor-atam-service"] = "http://127.0.0.1:8004"
folder = Path(os.getenv("RESULTS_DIR","results"))
latest = {}
events = deque(maxlen=200)
active = asyncio.Lock()
started = time.monotonic()


async def poll(name,url):
    async def read(path):
        try:
            r = await app.state.client.get(url+path,timeout=.8)
            return r.json() if r.is_success else None
        except httpx.RequestError:
            return None
    health, metrics = await asyncio.gather(read("/health"),read("/metrics"))
    ok = health is not None
    if name in latest and latest[name]["ok"] != ok:
        events.append(dict(time=time.time(),event="recuperación" if ok else "caída",node=name))
    latest[name] = {"ok":ok,"metrics":metrics or {}}


async def watch():
    while True:
        start = time.monotonic()
        await asyncio.gather(*(poll(n,u) for n,u in services.items()))
        await asyncio.sleep(max(0,1-(time.monotonic()-start)))


@asynccontextmanager
async def lifespan(app):
    folder.mkdir(parents=True,exist_ok=True)
    async with httpx.AsyncClient(headers=SERVICE_HEADERS, timeout=6) as client:
        app.state.client = client
        task = asyncio.create_task(watch())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(lifespan=lifespan, **api_branding("Operaciones y ATAM"))
install(app, "monitor")


@app.get("/")
def panel():
    return FileResponse(Path(__file__).parent/"static"/"index.html")


@app.get("/health")
async def health():
    return {"status":"ok"}


@app.get("/metrics")
async def metrics():
    return {"uptime_s":time.monotonic()-started,"running":active.locked()}


@app.get("/status")
async def status():
    gateway = latest.get("gateway",{}).get("metrics",{})
    history = list(events)+[e for e in gateway.get("events",[]) if e["event"]=="failover"]
    return {"services":latest,"events":sorted(history,key=lambda e:e["time"])[-100:]}


@app.post("/control/{node}/{action}")
async def control(node:str,action:str,delay_ms:int=Query(2500,ge=0,le=60000)):
    if active.locked():
        raise HTTPException(409,"Escenario en ejecución")
    if node=="state-backup-service" and action=="backup":
        url = services[node]+"/backup"
    elif node=="state-backup-service" and action=="recover":
        url = services[node]+"/admin/recover"
    elif node in ("worker-node-a","worker-node-b") and action in ("fail","recover","degrade"):
        url = services[node]+"/admin/"+action
    else:
        raise HTTPException(404,"Control desconocido")
    try:
        return (await app.state.client.post(url,params={"delay_ms":delay_ms})).raise_for_status().json()
    except httpx.HTTPError as exc:
        raise HTTPException(503,str(exc)) from exc


@app.get("/atam/results")
def results():
    return [{**json.loads(p.read_text()), **report_branding()}
            for p in sorted(folder.glob("*.json"), reverse=True)]


@app.post("/atam/run/{scenario}")
async def run(scenario:str):
    if scenario not in SCENARIOS:
        raise HTTPException(404,"Escenario desconocido")
    if active.locked():
        raise HTTPException(409,"Escenario en ejecución")
    async with active:
        stimulus,expected = SCENARIOS[scenario]
        try:
            data,passed = await run_scenario(scenario,app.state.client,services)
        except (httpx.HTTPError,OSError) as exc:
            data,passed = {"error":str(exc)},False
        result = dict(**report_branding(), scenario=scenario,time=time.time(),environment="Docker Compose local",
                      stimulus=stimulus,expected=expected,metrics=data,verdict="PASS" if passed else "FAIL")
        target = folder/f"{time.time_ns()}-{uuid4()}.json"
        pending = target.with_suffix(".tmp")
        pending.write_text(json.dumps(result))
        pending.replace(target)
        return result
