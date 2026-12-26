"""Background tasks with a small worker pool.

AI calls take from seconds to minutes, so every AI step runs as a task.
Pages show the task's status and refresh when it finishes. If the Claude
plan's usage limit is hit, the task waits and retries later instead of
failing.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Callable

from . import db
from .ai import engine as ai_engine

log = logging.getLogger("jobdesk.tasks")

ACTIVE = ("queued", "running", "waiting")
RETRY_AFTER = timedelta(minutes=30)
MAX_WORKERS = 2

Handler = Callable[[dict[str, Any]], None]
FailureHook = Callable[[dict[str, Any], str], None]

HANDLERS: dict[str, Handler] = {}
ON_FAILURE: dict[str, FailureHook] = {}


def register(kind: str, on_failure: FailureHook | None = None) -> Callable[[Handler], Handler]:
    def wrap(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        if on_failure:
            ON_FAILURE[kind] = on_failure
        return fn

    return wrap


def enqueue(kind: str, label: str, ref_type: str = "", ref_id: int | None = None, *, options: dict | None = None) -> int:
    existing = db.one(
        "SELECT id FROM tasks WHERE kind = ? AND ref_type = ? AND ref_id IS ? "
        "AND status IN ('queued', 'running', 'waiting') ORDER BY id DESC LIMIT 1",
        (kind, ref_type, ref_id),
    )
    if existing:
        return existing["id"]
    with db.tx() as conn:
        task_id = add(conn, kind, label, ref_type, ref_id, options)
    wake()
    return task_id


def add(conn: sqlite3.Connection, kind: str, label: str, ref_type: str = "", ref_id: int | None = None,
        options: dict | None = None) -> int:
    """Queue a task in the same transaction as the row it is for, so there is never one without the other. Then call wake()."""
    stamp = db.now()
    return conn.execute(
        "INSERT INTO tasks (kind, label, ref_type, ref_id, status, created_at, updated_at, options) "
        "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
        (kind, label, ref_type, ref_id, stamp, stamp, db.dumps(options or {})),
    ).lastrowid


def wake() -> None:
    """Look for queued tasks now, instead of a few seconds later."""
    _wake.set()


def get(task_id: int) -> dict[str, Any] | None:
    return db.one("SELECT * FROM tasks WHERE id = ?", (task_id,))


def latest_for(ref_type: str, ref_id: int, kind: str | None = None) -> dict[str, Any] | None:
    sql = "SELECT * FROM tasks WHERE ref_type = ? AND ref_id = ?"
    params: list[Any] = [ref_type, ref_id]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return db.one(sql + " ORDER BY id DESC LIMIT 1", params)


def active_for(ref_type: str, ref_id: int) -> list[dict[str, Any]]:
    return db.query(
        "SELECT * FROM tasks WHERE ref_type = ? AND ref_id = ? AND status IN ('queued', 'running', 'waiting') "
        "ORDER BY id",
        (ref_type, ref_id),
    )


def active_all() -> list[dict[str, Any]]:
    return db.query("SELECT * FROM tasks WHERE status IN ('queued', 'running', 'waiting') ORDER BY id")


def set_progress(task_id: int, text: str) -> None:
    db.execute("UPDATE tasks SET progress = ?, updated_at = ? WHERE id = ?", (text, db.now(), task_id))


def ai_call(task: dict[str, Any], prompt: str, schema: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Run one AI call for a task and add its time and estimated cost to the task."""
    result = ai_engine.get_engine().run(prompt, schema, task=kwargs.pop("call_kind", task["kind"]), **kwargs)
    db.execute(
        "UPDATE tasks SET cost_usd = cost_usd + ?, duration_s = duration_s + ?, updated_at = ? WHERE id = ?",
        (result.cost_usd, result.duration_s, db.now(), task["id"]),
    )
    return result.data


def _claim(task_id: int) -> dict[str, Any] | None:
    with db.tx() as conn:
        cur = conn.execute(
            "UPDATE tasks SET status = 'running', attempts = attempts + 1, error = '', updated_at = ? "
            "WHERE id = ? AND status IN ('queued', 'waiting')",
            (db.now(), task_id),
        )
        if cur.rowcount != 1:
            return None
    return get(task_id)


def run_task(task: dict[str, Any]) -> None:
    handler = HANDLERS.get(task["kind"])
    try:
        if handler is None:
            raise RuntimeError(f"No handler for task kind {task['kind']!r}")
        handler(task)
    except ai_engine.UsageLimitError as exc:
        retry = (datetime.now() + RETRY_AFTER).isoformat(timespec="seconds")
        db.execute(
            "UPDATE tasks SET status = 'waiting', error = ?, retry_at = ?, updated_at = ? WHERE id = ?",
            (f"{exc} Will retry at {retry[11:16]}.", retry, db.now(), task["id"]),
        )
        return
    except Exception as exc:  # noqa: BLE001 - any failure is shown on the page
        message = str(exc) or exc.__class__.__name__
        log.error("Task %s (%s) failed: %s\n%s", task["id"], task["kind"], message, traceback.format_exc())
        db.execute(
            "UPDATE tasks SET status = 'error', error = ?, updated_at = ? WHERE id = ?",
            (message, db.now(), task["id"]),
        )
        hook = ON_FAILURE.get(task["kind"])
        if hook:
            try:
                hook(task, message)
            except Exception:  # noqa: BLE001
                log.exception("Failure hook for task %s failed", task["id"])
        return
    # The last progress text is kept: some tasks (the PDF and AI tests) use it to report their result.
    db.execute("UPDATE tasks SET status = 'done', updated_at = ? WHERE id = ?", (db.now(), task["id"]))


def _due_ids() -> list[int]:
    rows = db.query(
        "SELECT id FROM tasks WHERE status = 'queued' OR (status = 'waiting' AND retry_at <= ?) ORDER BY id",
        (datetime.now().isoformat(timespec="seconds"),),
    )
    return [r["id"] for r in rows]


def run_pending_sync(max_rounds: int = 50) -> None:
    """Run every queued task in this thread (used by tests and scripts)."""
    for _ in range(max_rounds):
        ids = _due_ids()
        if not ids:
            return
        for task_id in ids:
            task = _claim(task_id)
            if task:
                run_task(task)


def retry_now(task_id: int) -> None:
    db.execute(
        "UPDATE tasks SET status = 'queued', retry_at = NULL, updated_at = ? WHERE id = ? AND status IN ('waiting', 'error')",
        (db.now(), task_id),
    )
    _wake.set()


_wake = threading.Event()
_started = False
_lock = threading.Lock()


def start_workers() -> None:
    """Start the dispatcher thread once per process."""
    global _started
    with _lock:
        if _started:
            return
        _started = True
    # Tasks left 'running' by a previous server process never finished.
    db.execute("UPDATE tasks SET status = 'queued', updated_at = ? WHERE status = 'running'", (db.now(),))
    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS, thread_name_prefix="jobdesk-task")
    in_flight: set[int] = set()
    flight_lock = threading.Lock()

    def finish(task_id: int) -> None:
        with flight_lock:
            in_flight.discard(task_id)
        _wake.set()

    def loop() -> None:
        while True:
            try:
                for task_id in _due_ids():
                    with flight_lock:
                        if task_id in in_flight or len(in_flight) >= MAX_WORKERS:
                            continue
                    task = _claim(task_id)
                    if not task:
                        continue
                    with flight_lock:
                        in_flight.add(task_id)
                    future = pool.submit(run_task, task)
                    future.add_done_callback(lambda _f, tid=task_id: finish(tid))
            except Exception:  # noqa: BLE001
                log.exception("Task dispatcher error")
            _wake.wait(timeout=5)
            _wake.clear()
            time.sleep(0.05)

    threading.Thread(target=loop, name="jobdesk-dispatcher", daemon=True).start()
