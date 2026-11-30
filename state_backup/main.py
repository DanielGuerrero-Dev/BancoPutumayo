from common.branding import api_branding, DEMO_CLIENT_PASSWORD
from common.auth import install, SERVICE_HEADERS, Credentials, Registration, Phone, PUBLISHED, DEMO_PHONES
import secrets
import hmac
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event, RLock, Thread
from uuid import uuid4
import logging

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from common.models import Transaction

root = Path(os.getenv("DATA_DIR", "data"))
db = root / "state.sqlite"
lock = RLock()
stop = Event()
clearing = "_external"


def initialize():
    root.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as c, c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY, opening INTEGER, balance INTEGER);
        CREATE TABLE IF NOT EXISTS decisions(key TEXT PRIMARY KEY, payload TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS ledger(key TEXT, account TEXT, delta INTEGER, PRIMARY KEY(key,account));
        CREATE TRIGGER IF NOT EXISTS immutable_update BEFORE UPDATE ON ledger
        BEGIN SELECT RAISE(ABORT,'immutable ledger'); END;
        CREATE TRIGGER IF NOT EXISTS immutable_delete BEFORE DELETE ON ledger
        BEGIN SELECT RAISE(ABORT,'immutable ledger'); END;
        """)
        if "created" not in [r[1] for r in c.execute("PRAGMA table_info(decisions)")]:
            c.execute("ALTER TABLE decisions ADD COLUMN created TEXT")
        c.executemany("INSERT OR IGNORE INTO accounts VALUES(?,?,?)",
                      [(f"A{i}", 100000, 100000) for i in range(1, 6)] + [(clearing, 0, 0)])


        c.execute("CREATE TABLE IF NOT EXISTS profiles(phone TEXT PRIMARY KEY, account TEXT UNIQUE NOT NULL, name TEXT NOT NULL, salt TEXT NOT NULL, digest TEXT NOT NULL)")
        seed_password = os.getenv("MAREA_CLIENT_PASSWORD") or DEMO_CLIENT_PASSWORD
        for i, name in enumerate(("Ana", "Luis", "Sara", "Mateo", "Valentina"), 1):
            account = f"A{i}"
            phone = f"300000000{i}"
            profile = c.execute(
                "SELECT phone,salt,digest FROM profiles WHERE account=?", (account,)
            ).fetchone()
            if not profile:
                add_profile(c, phone, account, name, seed_password)
            elif profile[0] == phone and hmac.compare_digest(
                profile[2], password_digest("Marea.Demo9", profile[1])
            ):
                # Migra el valor predeterminado histórico de las cuentas de prueba.
                salt = secrets.token_hex(16)
                c.execute("UPDATE profiles SET salt=?,digest=? WHERE account=?",
                          (salt, password_digest(seed_password, salt), account))


def password_digest(password,salt):
    return hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()


def add_profile(c,phone,account,name,password):
    salt = secrets.token_hex(16)
    c.execute("INSERT INTO profiles VALUES(?,?,?,?,?)",(phone,account,name,salt,password_digest(password,salt)))


def snapshots():
    return sorted(root.glob("backup-*.sqlite"), key=lambda p: p.stat().st_mtime_ns, reverse=True)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def backup():
    with lock:
        path = root / f"backup-{uuid4()}.sqlite"
        with closing(sqlite3.connect(db)) as src, closing(sqlite3.connect(path)) as dst:
            src.backup(dst)
        checksum = digest(path)
        path.with_suffix(".sha256").write_text(checksum)
        for old in snapshots()[max(1, int(os.getenv("BACKUP_RETENTION", "5"))):]:
            old.unlink()
            old.with_suffix(".sha256").unlink(missing_ok=True)
        return {"backup_id": path.stem, "sha256": checksum}


def periodic():
    while not stop.wait(int(os.getenv("BACKUP_INTERVAL_S", "30"))):
        try:
            backup()
        except (OSError, sqlite3.Error):
            logging.exception("Respaldo automático fallido")


@asynccontextmanager
async def lifespan(app):
    global writer
    initialize()
    writer = sqlite3.connect(db, check_same_thread=False, cached_statements=128)
    stop.clear()
    thread = Thread(target=periodic, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
        writer.close()


app = FastAPI(lifespan=lifespan, **api_branding("Estado y respaldos"))
app.state.unavailable = False


@app.middleware("http")
async def simulate_unavailability(request: Request, call_next):
    if app.state.unavailable and request.url.path not in ("/admin/fail", "/admin/recover"):
        return JSONResponse({"detail": "Servicio de estado temporalmente indisponible"}, status_code=503)
    return await call_next(request)


install(app, "state")


@app.post("/admin/fail")
async def simulate_failure():
    app.state.unavailable = True
    return {"unavailable": True}


@app.post("/admin/recover")
async def recover_service():
    app.state.unavailable = False
    return {"unavailable": False}


app.post("/backup")(backup)


@app.get("/health")
def health():
    with lock, closing(sqlite3.connect(db)) as c:
        c.execute("SELECT id FROM accounts LIMIT 1").fetchone()
    return {"status": "ok"}


@app.get("/accounts/{account}")
def account_info(account: str):
    with lock, closing(sqlite3.connect(db)) as c:
        row = c.execute("SELECT balance FROM accounts WHERE id=?", (account,)).fetchone()
        if row is None or account == clearing:
            raise HTTPException(404, "Cuenta desconocida")
        return {"account": account, "balance_cents": row[0]}


@app.post("/transactions/commit")
def commit(tx: Transaction):
    key = str(tx.idempotency_key)
    payload = tx.model_dump_json()
    c = writer
    with lock, c:
        c.execute("BEGIN IMMEDIATE")
        previous = c.execute("SELECT payload,status FROM decisions WHERE key=?", (key,)).fetchone()
        if previous:
            if previous[0] != payload:
                raise HTTPException(409, "Clave reutilizada con datos diferentes")
            return {"idempotency_key": key, "status": previous[1]}
        status = tx.rejection()
        source = clearing if tx.operation == "deposit" else tx.account
        target = tx.destination if tx.operation == "transfer" else tx.account if tx.operation == "deposit" else clearing
        balances = dict(c.execute("SELECT id,balance FROM accounts WHERE id IN (?,?)", (source, target)))
        if not status:
            if clearing in (tx.account, tx.destination) or len(balances) != 2:
                status = "UNKNOWN_ACCOUNT"
            elif source != clearing and balances[source] < tx.amount_cents:
                status = "INSUFFICIENT_FUNDS"
            else:
                for account, delta in [(source, -tx.amount_cents), (target, tx.amount_cents)]:
                    c.execute("UPDATE accounts SET balance=balance+? WHERE id=?", (delta, account))
                    c.execute("INSERT INTO ledger VALUES(?,?,?)", (key, account, delta))
                status = "CONFIRMED"
        c.execute("INSERT INTO decisions(key,payload,status,created) VALUES(?,?,?,strftime('%Y-%m-%dT%H:%M:%SZ','now'))", (key, payload, status))
        return {"idempotency_key": key, "status": status}


@app.get("/backups")
def backups():
    with lock:
        return {"backups": [p.stem for p in snapshots()]}


def valid_backup(p):
    checksum = p.with_suffix(".sha256")
    return checksum.is_file() and digest(p) == checksum.read_text()


@app.post("/restore/{backup_id}")
def restore(backup_id: str):
    if PUBLISHED:
        raise HTTPException(403,"La instancia publicada verifica restauraciones en una copia aislada")
    with lock:
        path = next((p for p in snapshots() if p.stem == backup_id), None)
        if path is None:
            raise HTTPException(404, "Respaldo desconocido")
        if not valid_backup(path):
            raise HTTPException(409, "Checksum incorrecto")
        with closing(sqlite3.connect(path)) as src, closing(sqlite3.connect(db)) as dst:
            src.backup(dst)
        initialize()
        return {"restored": backup_id}


def check_ledger(c):
    mismatch = c.execute("""
        SELECT a.id FROM accounts a LEFT JOIN ledger l ON l.account=a.id
        GROUP BY a.id HAVING a.balance != a.opening + COALESCE(SUM(l.delta),0)
    """).fetchone()
    invalid = c.execute("""
        SELECT d.key FROM decisions d LEFT JOIN ledger l ON d.key=l.key
        GROUP BY d.key HAVING COUNT(l.key) != CASE WHEN d.status='CONFIRMED' THEN 2 ELSE 0 END
        OR SUM(l.delta) != 0
    """).fetchone()
    return (c.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and
            mismatch is None and invalid is None)


@app.get("/integrity")
def integrity():
    with lock, closing(sqlite3.connect(db)) as c:
        return {"ok": check_ledger(c) and all(valid_backup(p) for p in snapshots())}


@app.get("/backups/{backup_id}/check")
def check_snapshot(backup_id: str):
    with lock, closing(sqlite3.connect(":memory:")) as restored:
        path = next((p for p in snapshots() if p.stem == backup_id), None)
        if path is None:
            raise HTTPException(404, "Respaldo desconocido")
        if not valid_backup(path):
            raise HTTPException(409, "Checksum incorrecto")
        with closing(sqlite3.connect(path)) as source:
            source.backup(restored)
        amounts = dict(restored.execute("SELECT id,balance FROM accounts WHERE id IN ('A1','A2','A3','A4','A5')"))
        return {"ok": check_ledger(restored), "balances": [amounts.get(f"A{i}") for i in range(1, 6)]}


@app.get("/metrics")
def metrics():
    with lock, closing(sqlite3.connect(db)) as c:
        return {"transactions": c.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
                "ledger_entries": c.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]}


@app.post("/audit")
def audit(keys: list[str]):
    """Count durable decisions and postings for the requested test cohort."""
    if len(keys) > 600:
        raise HTTPException(422, "Máximo 600 claves")
    with lock, closing(sqlite3.connect(db)) as c:
        marks = ",".join("?" for _ in keys)
        rows = c.execute(f"""SELECT d.key,d.status,COUNT(l.key) FROM decisions d
            LEFT JOIN ledger l ON l.key=d.key WHERE d.key IN ({marks}) GROUP BY d.key""", keys)
        return {key: {"status": status, "entries": count} for key,status,count in rows}


@app.get("/history/{account}")
def history(account: str):
    with lock, closing(sqlite3.connect(db)) as c:
        rows = c.execute("""SELECT key,payload,status,created,src.name,dst.name FROM decisions LEFT JOIN profiles src ON src.account=json_extract(payload,'$.account') LEFT JOIN profiles dst ON dst.account=json_extract(payload,'$.destination') WHERE json_extract(payload,'$.account')=?
            OR (status='CONFIRMED' AND json_extract(payload,'$.destination')=?) ORDER BY decisions.rowid DESC""",(account,account))
        result = []
        for key,payload,status,created,source_name,target_name in rows:
            tx=json.loads(payload)
            result.append(dict(nombre_origen=source_name or "Cuenta",nombre_destino=target_name or "Cuenta",fecha=created,operacion=tx["operation"],origen=tx["account"],destino=tx.get("destination"),
                               centavos=tx["amount_cents"],estado=status,referencia=key))
        return result

@app.post("/identity/register",status_code=201)
def register(data: Registration):
    if PUBLISHED and data.phone in DEMO_PHONES:
        raise HTTPException(409,"Número reservado")
    account = "C"+uuid4().hex
    try:
        with lock, closing(sqlite3.connect(db)) as c, c:
            c.execute("INSERT INTO accounts VALUES(?,0,0)",(account,))
            add_profile(c,data.phone,account,data.name,data.password)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409,"El celular ya tiene una cuenta") from exc
    return {"account":account,"name":data.name,"phone":data.phone}


@app.post("/identity/login")
def login(data: Credentials):
    try:
        phone=Phone(phone=data.user).phone
    except ValueError:
        raise HTTPException(401,"Celular o contraseña incorrectos")
    with lock, closing(sqlite3.connect(db)) as c:
        row=c.execute("SELECT account,name,salt,digest FROM profiles WHERE phone=?",(phone,)).fetchone()
    digest=password_digest(data.password,row[2] if row else "00"*16)
    if not row or (PUBLISHED and phone in DEMO_PHONES) or not hmac.compare_digest(digest,row[3]):
        raise HTTPException(401,"Celular o contraseña incorrectos")
    return {"account":row[0],"name":row[1],"phone":phone}


@app.post("/identity/recipient")
def recipient(data: Phone):
    with lock, closing(sqlite3.connect(db)) as c:
        row=c.execute("SELECT account,name FROM profiles WHERE phone=?",(data.phone,)).fetchone()
    if not row:
        raise HTTPException(404,"Ese celular todavía no tiene billetera")
    return {"account":row[0],"name":row[1]}
