"""Persistent jobs; conditional writes fence concurrent workers and retries."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from threading import RLock, local
import uuid

from schemas import Job, JobError, MAX_ATTEMPTS

DATABASE_URL = os.environ.get("DATABASE_URL")
CREATE_TABLE = "CREATE TABLE IF NOT EXISTS jobs (job_id TEXT PRIMARY KEY, data TEXT NOT NULL)"
KST = timezone(timedelta(hours=9))
state = local()
CREATE_ACQUISITIONS = """CREATE TABLE IF NOT EXISTS acquisitions (
    device_id TEXT NOT NULL, job_id TEXT NOT NULL, card_id TEXT NOT NULL, acquired_at TEXT NOT NULL,
    PRIMARY KEY (device_id, job_id, card_id))"""
# 로그인: 계정(user_id = "google:<구글 sub>")과 세션. 세션 토큰은 해시만 저장한다.
CREATE_USERS = """CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY, nickname TEXT, nickname_key TEXT UNIQUE,
    terms_agreed_at TEXT, privacy_agreed_at TEXT, created_at TEXT NOT NULL)"""
CREATE_SESSIONS = """CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at TEXT NOT NULL)"""
TABLES = [CREATE_TABLE, CREATE_ACQUISITIONS, CREATE_USERS, CREATE_SESSIONS]

CREATE_TASKS = "CREATE TABLE IF NOT EXISTS ai_tasks (job_id TEXT PRIMARY KEY, attempt INTEGER NOT NULL, kind TEXT NOT NULL, candidate TEXT, token TEXT, started_at TEXT)"
CREATE_DELIVERIES = "CREATE TABLE IF NOT EXISTS ai_deliveries (job_id TEXT PRIMARY KEY, attempt INTEGER NOT NULL, kind TEXT NOT NULL, request_id TEXT NOT NULL)"
CREATE_WARMUP = "CREATE TABLE IF NOT EXISTS ai_warmup_state (name TEXT PRIMARY KEY, lease TEXT, next_allowed_at TEXT NOT NULL, request_id TEXT)"

if DATABASE_URL:
    from psycopg_pool import ConnectionPool
    from psycopg.errors import UniqueViolation as Conflict

    pool = ConnectionPool(
        DATABASE_URL, min_size=1, max_size=4,
        kwargs={"autocommit": True, "prepare_threshold": None},
        check=ConnectionPool.check_connection,
    )

    @contextmanager
    def connection():
        if getattr(state, 'db', None) is not None:
            yield state.db
        else:
            with pool.connection() as db:
                yield db

    PARAM = "%s"
else:
    conn = sqlite3.connect("micut.db", check_same_thread=False, timeout=30)
    lock = RLock()
    Conflict = sqlite3.IntegrityError

    @contextmanager
    def connection():
        if getattr(state, 'db', None) is not None:
            yield state.db
        else:
            with lock, conn:
                yield conn

    PARAM = "?"

with connection() as db:
    for sql in [*TABLES, CREATE_TASKS, CREATE_DELIVERIES, CREATE_WARMUP]:
        db.execute(sql)
    if DATABASE_URL:
        # Supabase exposes public tables through its data API. Only the server's
        # table owner / BYPASSRLS role should be able to access queue tokens.
        db.execute("ALTER TABLE ai_tasks ENABLE ROW LEVEL SECURITY")
        db.execute("ALTER TABLE ai_deliveries ENABLE ROW LEVEL SECURITY")
        db.execute("ALTER TABLE ai_warmup_state ENABLE ROW LEVEL SECURITY")
    db.execute("CREATE INDEX IF NOT EXISTS ai_tasks_ready_idx ON ai_tasks (token, job_id)")


def save_job(job: Job) -> None:
    with connection() as db:
        db.execute(
            f"INSERT INTO jobs VALUES ({PARAM}, {PARAM}) "
            "ON CONFLICT (job_id) DO UPDATE SET data = EXCLUDED.data",
            (job.job_id, job.model_dump_json()),
        )


def get_job(job_id: str) -> Job | None:
    with connection() as db:
        row = db.execute(f"SELECT data FROM jobs WHERE job_id = {PARAM}", (job_id,)).fetchone()
    return Job.model_validate_json(row[0]) if row else None


def replace_job(expected: Job, updated: Job) -> bool:
    """Compare the original stored text, tolerating historical JSON formatting."""
    with connection() as db:
        row = db.execute(f"SELECT data FROM jobs WHERE job_id = {PARAM}", (expected.job_id,)).fetchone()
        if not row or Job.model_validate_json(row[0]) != expected:
            return False
        changed = db.execute(
            f"UPDATE jobs SET data = {PARAM} WHERE job_id = {PARAM} AND data = {PARAM}",
            (updated.model_dump_json(), expected.job_id, row[0]),
        )
        return changed.rowcount == 1


@contextmanager
def atomic():
    if getattr(state, "db", None) is not None:
        yield state.db
        return
    with connection() as db:
        try:
            state.db = db
            if DATABASE_URL:
                with db.transaction():
                    yield db
            else:
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            state.db = None


def run(sql: str, params: tuple = ()) -> list[tuple]:
    with connection() as db:
        cur = db.execute(sql.replace("?", PARAM), params)
        return cur.fetchall() if cur.description else []


def add_acquisition(device_id, job_id, card_id, at):
    with atomic():
        had = run("SELECT 1 FROM acquisitions WHERE device_id = ? AND card_id = ?", (device_id, card_id))
        run("INSERT INTO acquisitions VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (device_id, job_id, card_id, at.isoformat()))
        return not had


def list_acquisitions(device_id):
    return run("SELECT card_id, job_id, acquired_at FROM acquisitions WHERE device_id = ?", (device_id,))


def save_with_task(job, kind, candidate=None, expected=None):
    """Job transition and queue insertion commit together (no lost dispatch)."""
    if kind not in ("run", "compose", "reroll"):
        raise ValueError("Unknown task kind")
    with atomic():
        if expected is not None:
            if not replace_job(expected, job):
                return False
        else:
            run("INSERT INTO jobs VALUES (?, ?)", (job.job_id, job.model_dump_json()))
        run("INSERT INTO ai_tasks VALUES (?, ?, ?, ?, NULL, NULL) "
            "ON CONFLICT (job_id) DO UPDATE SET attempt=EXCLUDED.attempt, kind=EXCLUDED.kind, "
            "candidate=EXCLUDED.candidate, token=NULL, started_at=NULL",
            (job.job_id, job.attempt, kind, candidate))
        run("DELETE FROM ai_deliveries WHERE job_id = ?", (job.job_id,))
    return True


def claim_task(job_id=None, attempt=None, kind=None):
    with atomic():
        sql = "SELECT job_id, attempt, kind, candidate FROM ai_tasks WHERE token IS NULL"
        params = ()
        if job_id is not None:
            sql += " AND job_id = ?"
            params = (job_id,)
        if attempt is not None:
            sql += " AND attempt = ? AND kind = ?"
            params += (attempt, kind)
        sql += " ORDER BY job_id LIMIT 1"
        if DATABASE_URL:
            # A named Serverless request must wait for the dispatch transaction
            # to commit. Skipping that lock would lose a fast warm delivery.
            sql += " FOR UPDATE" if job_id is not None else " FOR UPDATE SKIP LOCKED"
        rows = run(sql, params)
        if not rows:
            return None
        job_id, attempt, kind, candidate = rows[0]
        token = uuid.uuid4().hex
        run("UPDATE ai_tasks SET token = ?, started_at = ? WHERE job_id = ?",
            (token, datetime.now(KST).isoformat(), job_id))
        return dict(job_id=job_id, attempt=attempt, kind=kind, candidate=candidate, token=token)


def owns_task(job_id, token):
    sql = "SELECT token FROM ai_tasks WHERE job_id = ?"
    if DATABASE_URL:
        sql += " FOR UPDATE"
    rows = run(sql, (job_id,))
    return bool(rows and rows[0][0] == token)


def complete_task(task):
    run("DELETE FROM ai_tasks WHERE job_id = ? AND token = ?", (task["job_id"], task["token"]))


def fail_task(job_id, attempt, kind, code="AI_TIMEOUT", unclaimed_only=False):
    """Fence a rejected/expired provider request, preserving an earlier reroll result."""
    with atomic():
        suffix = " FOR UPDATE" if DATABASE_URL else ""
        rows = run("SELECT attempt, kind, token FROM ai_tasks WHERE job_id = ?" + suffix, (job_id,))
        if not rows or rows[0][:2] != (attempt, kind) or (unclaimed_only and rows[0][2]):
            return False
        job = get_job(job_id)
        if job and job.attempt == attempt and job.status in ("pending", "processing"):
            job.status = "done" if job.result else "failed"
            job.error = JobError(code=code, message="데모가 종료되었어요." if code == "DEMO_CLOSED"
                                 else "GPU 작업을 완료하지 못했어요. 다시 시도해 주세요.",
                                 retryable=code != "DEMO_CLOSED" and attempt < MAX_ATTEMPTS)
            job.updated_at = datetime.now(KST)
            save_job(job)
        run("DELETE FROM ai_tasks WHERE job_id = ?", (job_id,))
        return True


def recover_expired(timeout_seconds):
    cutoff = datetime.now(KST) - timedelta(seconds=timeout_seconds + 300)
    rows = run("SELECT job_id, token, started_at FROM ai_tasks WHERE token IS NOT NULL")
    recovered = 0
    for job_id, token, started_at in rows:
        if datetime.fromisoformat(started_at) >= cutoff:
            continue
        with atomic():
            if not owns_task(job_id, token):
                continue
            job = get_job(job_id)
            if job and job.status in ("pending", "processing"):
                job.status = "done" if job.result else "failed"
                job.error = JobError(code="AI_TIMEOUT", message="처리가 오래 걸렸어요",
                                     retryable=job.attempt < MAX_ATTEMPTS)
                job.updated_at = datetime.now(KST)
                save_job(job)
            complete_task(dict(job_id=job_id, token=token))
            recovered += 1
    return recovered
