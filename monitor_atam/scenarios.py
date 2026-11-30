from common.auth import PUBLISHED
import asyncio
import statistics
import time
from collections import Counter
from contextlib import asynccontextmanager
from uuid import uuid4
import httpx

SCENARIOS = {
    "load": ("500 depósitos, concurrencia 50", "500 decisiones explícitas, p95 < 500 ms y reparto 40–60 %"),
    "failover": ("Caída simulada de A bajo tráfico de 25 solicitudes/s", "Éxito ≥ 99 %, RTO ≤ 3 s, cero duplicados y pérdidas"),
    "degradation": ("Worker A demora 3 s, por encima del límite del gateway",
                    "El gateway reintenta en B y confirma cada referencia una sola vez"),
    "workers-down": ("Los dos workers quedan fuera de rotación",
                     "HTTP 503 durante la caída y confirmación única al recuperar los workers"),
    "state-unavailable": ("El servicio de estado deja de responder con ambos workers activos",
                          "HTTP 503 durante la caída y confirmación única al recuperar el estado"),
    "recovery": ("Diez depósitos, respaldo y restauración", "Saldos exactos, checksum e integridad válidos"),
}


async def run_scenario(name, client, services):
    gateway, state, worker = (services[k] for k in ("gateway","state-backup-service","worker-node-a"))
    async def api(method, url, **kwargs):
        return (await client.request(method,url,**kwargs)).raise_for_status().json()

    async def send(key=None):
        key = key or str(uuid4())
        start = time.monotonic()
        try:
            result = await api("POST",gateway+"/transactions", json=dict(operation="deposit",
                account="A5", amount_cents=1, idempotency_key=key))
        except httpx.HTTPStatusError as exc:
            result = {"error": str(exc), "http_status": exc.response.status_code}
        except httpx.RequestError as exc:
            result = {"error": str(exc)}
        return {**result, "key": key, "start": start, "end": time.monotonic()}

    async def balances():
        rows = await asyncio.gather(*(api("GET",state+f"/accounts/A{i}") for i in range(1,6)))
        return [r["balance_cents"] for r in rows]

    async def verify_decisions(rows):
        audit = await api("POST", state+"/audit", json=[r["key"] for r in rows])
        return all(audit.get(r["key"]) == {"entries": 2, "status": "CONFIRMED"} for r in rows)

    async def wait_workers(expected):
        async with asyncio.timeout(5):
            while True:
                snapshot = await api("GET", gateway+"/nodes/status")
                if all(value is expected for value in snapshot["healthy"].values()):
                    return
                await asyncio.sleep(.15)

    @asynccontextmanager
    async def fault(targets, action):
        try:
            for url in targets:
                await api("POST", url+"/admin/"+action)
            yield
        finally:
            recovery = await asyncio.gather(
                *(api("POST", url+"/admin/recover") for url in targets),
                return_exceptions=True,
            )
            for outcome in recovery:
                if isinstance(outcome, Exception):
                    raise outcome

    if name == "degradation":
        await wait_workers(True)
        async with fault([worker], "degrade?delay_ms=3000"):
            rows = await asyncio.gather(*(send() for _ in range(4)))
            snapshot = await api("GET", gateway+"/nodes/status")
            keys = {row["key"] for row in rows}
            rerouted = [
                trace for trace in snapshot["recent"]
                if trace["key"] in keys and trace["status"] == "CONFIRMED"
                and trace["attempts"] == ["worker-node-a", "worker-node-b"]
            ]
            # La solicitud original puede alcanzar el escritor después del reintento.
            await asyncio.sleep(max(0, min(row["start"] for row in rows) + 3.2 - time.monotonic()))
        exactly_once = await verify_decisions(rows)
        confirmed = sum(row.get("status") == "CONFIRMED" for row in rows)
        data = dict(submitted=len(rows), confirmed=confirmed, rerouted=len(rerouted),
                    retry_latency_ms=[trace["ms"] for trace in rerouted], exactly_once=exactly_once)
        return data, confirmed == len(rows) and bool(rerouted) and exactly_once

    if name in ("workers-down", "state-unavailable"):
        await wait_workers(True)
        both_workers = name == "workers-down"
        targets = [worker, services["worker-node-b"]] if both_workers else [state]
        async with fault(targets, "fail"):
            if both_workers:
                await wait_workers(False)
            else:
                await asyncio.sleep(1.1)
            failed = await send()
            health_during = (await api("GET", gateway+"/nodes/status"))["healthy"]
            state_http_status = (await client.get(state+"/health")).status_code
            await asyncio.sleep(1.2)

        recovered_at = time.monotonic()
        await wait_workers(True)
        audit_before_retry = await api("POST", state+"/audit", json=[failed["key"]])
        retried = await send(failed["key"])
        recovery_ms = round((retried["end"]-recovered_at)*1000, 1)
        exactly_once = await verify_decisions([retried])
        integrity = (await api("GET", state+"/integrity"))["ok"]
        data = dict(outage_http_status=failed.get("http_status"), state_http_status=state_http_status,
                    healthy_workers_during_outage=health_during,
                    committed_during_outage=bool(audit_before_retry), retry_status=retried.get("status"),
                    recovery_ms=recovery_ms, exactly_once=exactly_once, integrity=integrity)
        workers_available = not both_workers
        expected_state_http = 200 if both_workers else 503
        passed = (failed.get("http_status") == 503 and state_http_status == expected_state_http
                  and not audit_before_retry
                  and retried.get("status") == "CONFIRMED" and exactly_once and integrity
                  and all(health is workers_available for health in health_during.values()))
        return data, passed

    if name == "load":
        gate = asyncio.Semaphore(50)
        async def limited():
            async with gate:
                return await send()
        start = time.monotonic()
        rows = await asyncio.gather(*(limited() for _ in range(500)))
        duration = time.monotonic()-start
        times = sorted((r["end"]-r["start"])*1000 for r in rows)
        counts = Counter(r.get("node") for r in rows if r.get("status")=="CONFIRMED")
        data = dict(confirmed=sum(counts.values()), distribution=dict(counts), p50_ms=statistics.median(times),
                    p95_ms=times[474], average_ms=statistics.mean(times), throughput=500/duration)
        passed = sum(counts.values())==500 and times[474]<500 and all(200<=counts[n]<=300 for n in ("worker-node-a","worker-node-b"))
    elif name == "failover":
        async def inject(start):
            await asyncio.sleep(max(0,start+3-time.monotonic()))
            fault = time.monotonic()
            await api("POST",worker+"/admin/fail")
            return fault
        start = time.monotonic()
        tasks = []
        injection = asyncio.create_task(inject(start))
        try:
            for i in range(150):
                await asyncio.sleep(max(0,start+i/25-time.monotonic()))
                tasks.append(asyncio.create_task(send()))
            rows = await asyncio.gather(*tasks)
            fault = await injection
        finally:
            await asyncio.gather(injection,*tasks,return_exceptions=True)
            await api("POST",worker+"/admin/recover")
        confirmed = [r for r in rows if r.get("status")=="CONFIRMED"]
        audit = await api("POST",state+"/audit",json=[r["key"] for r in rows])
        lost = sum(audit.get(r["key"],{}).get("status")!="CONFIRMED" for r in confirmed)
        duplicates = sum(max(0,v["entries"]//2-1) for v in audit.values())
        surviving = [r["end"]-fault for r in confirmed if r["start"]>=fault and r.get("node")=="worker-node-b"]
        rto = min(surviving, default=None)
        rate = len(rows)/(max(r["start"] for r in rows)-start)
        integrity = (await api("GET",state+"/integrity"))["ok"]
        data = dict(success_rate=len(confirmed)/len(rows),requests_per_second=rate,rto_s=rto,
                    lost=lost,duplicates=duplicates,integrity=integrity,submitted=len(rows))
        passed = rate>=20 and len(confirmed)/len(rows)>=.99 and rto is not None and rto<=3 and not lost and not duplicates and integrity
    else:
        before = await balances()
        rows = [await send() for _ in range(10)]
        expected = before.copy()
        expected[-1] += 10
        snapshot = await api("POST",state+"/backup")
        if PUBLISHED:
            restored = await api("GET",state+"/backups/"+snapshot["backup_id"]+"/check")
            actual, integrity = restored["balances"],restored["ok"]
        else:
            await api("POST",state+"/restore/"+snapshot["backup_id"])
            actual = await balances()
            integrity = (await api("GET",state+"/integrity"))["ok"]
        data = dict(backup=snapshot,expected_cents=expected,actual_cents=actual,integrity=integrity)
        passed = all(r.get("status")=="CONFIRMED" for r in rows) and actual==expected and integrity
    return data, passed
