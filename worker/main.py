from common.branding import api_branding
from common.auth import install, SERVICE_HEADERS
import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Query
from common.models import Transaction

node = os.getenv("NODE_ID", "worker-node-a")
log = logging.getLogger("uvicorn.error")
started = time.monotonic()
failed = False
delay = requests = errors = 0
elapsed = 0.0


@asynccontextmanager
async def lifespan(app):
    async with httpx.AsyncClient(headers=SERVICE_HEADERS, base_url=os.getenv("STATE_URL", "http://localhost:8003"), timeout=1.8) as client:
        app.state.client = client
        yield


app = FastAPI(lifespan=lifespan, **api_branding("Procesamiento"))
install(app, "worker")


@app.get("/health")
def health():
    if failed:
        raise HTTPException(503, "Caída simulada")
    return {"node": node, "status": "ok"}


@app.get("/metrics")
async def metrics():
    return {"node": node, "requests": requests, "errors": errors,
            "avg_latency_ms": elapsed * 1000 / max(1, requests),
            "uptime_s": time.monotonic() - started}


@app.post("/admin/fail")
async def fail():
    global failed
    failed = True
    return {"node": node, "failed": failed}


@app.post("/admin/degrade")
async def degrade(delay_ms: int = Query(ge=0, le=60000)):
    global delay
    delay = delay_ms
    return {"node": node, "delay_ms": delay}


@app.post("/admin/recover")
async def recover():
    global failed, delay
    failed, delay = False, 0
    return health()


@app.post("/process")
async def process(tx: Transaction):
    global requests, errors, elapsed
    start = time.monotonic()
    try:
        health()
        if delay:
            await asyncio.sleep(delay / 1000)
            health()
        reason = tx.rejection()
        log.info("[%s] validación %s %s", node, tx.idempotency_key, reason or "OK")
        response = await app.state.client.post("/transactions/commit", json=tx.model_dump(mode="json"))
        if response.status_code >= 500:
            raise HTTPException(503, "Servicio de estado indisponible",
                                headers={"X-BPUT-Failure": "STATE_UNAVAILABLE"})
        if response.status_code >= 400:
            raise HTTPException(response.status_code, response.text)
        result = response.json()
        log.info("[%s] %s %s", node, tx.idempotency_key, result["status"])
        return {**result, "node": node}
    except httpx.RequestError as exc:
        errors += 1
        raise HTTPException(503, "Servicio de estado sin respuesta",
                            headers={"X-BPUT-Failure": "STATE_UNAVAILABLE"}) from exc
    except HTTPException:
        errors += 1
        raise
    finally:
        requests += 1
        elapsed += time.monotonic() - start
