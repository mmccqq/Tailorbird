"""scripts/update.sh, tested on a throwaway git copy in tmp_path with a stand-in app.

Nothing here touches the real copy, its data, port 8765 or the applications folder. The copy's
parent folder holds nothing else, because the real app looks for files next to its copy.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shlex
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import closing
from pathlib import Path

import pytest

from jobdesk import config

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("tailorbird_update", ROOT / "scripts" / "update.py")
update = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(update)

# A stand-in for jobdesk/main.py with the same command line. Files in its data folder control it.
STAND_IN = '''
import asyncio, json, os, signal
from contextlib import asynccontextmanager
from pathlib import Path
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Route

DATA = Path(os.environ["JOBDESK_DATA_DIR"])
VERSION = (Path(__file__).parent / "version.txt").read_text().strip()


@asynccontextmanager
async def lifespan(app):
    if (DATA / "ignore-sigterm").exists():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if (DATA / "start-delay").exists():
        await asyncio.sleep(float((DATA / "start-delay").read_text()))
    info = {"version": VERSION, "pid": os.getpid(), "port": os.environ.get("JOBDESK_PORT"),
            "data_dir": os.environ["JOBDESK_DATA_DIR"], "no_browser": os.environ.get("JOBDESK_NO_BROWSER"),
            "no_workers": os.environ.get("JOBDESK_NO_WORKERS")}
    (DATA / "started.json").write_text(json.dumps(info))
    yield


async def page(request):
    return PlainTextResponse(VERSION)


async def tasks(request):
    sequence = DATA / "tasks-sequence.json"
    if sequence.exists():
        bodies = json.loads(sequence.read_text())
        body = bodies.pop(0) if len(bodies) > 1 else bodies[0]
        sequence.write_text(json.dumps(bodies))
        return Response(body, media_type="application/json")
    if (DATA / "tasks-delay").exists():
        await asyncio.sleep(float((DATA / "tasks-delay").read_text()))
    status = int((DATA / "tasks-status").read_text()) if (DATA / "tasks-status").exists() else 200
    body = (DATA / "tasks.json").read_text() if (DATA / "tasks.json").exists() else "[]"
    return Response(body, status_code=status, media_type="application/json")


app = Starlette(routes=[Route("/", page), Route("/library", page), Route("/api/tasks", tasks)], lifespan=lifespan)
'''

RUN_SH = """#!/bin/sh
cd "$(dirname "$0")"
exec {python} -m uvicorn jobdesk.main:app --host 127.0.0.1 --port "$JOBDESK_PORT" --log-level warning
"""


def sh(cmd: list[str], cwd: Path | None = None) -> str:
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def free_port() -> int:
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert port != 8765
    return port


def make_db(path: Path, rows: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        for table in update.CORE_TABLES:
            conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, note TEXT)")
        conn.executemany("INSERT INTO library_entries (note) VALUES (?)", [(f"entry {i}",) for i in range(rows)])
        conn.commit()


def notes(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as conn:
        return [r[0] for r in conn.execute("SELECT note FROM library_entries ORDER BY id")]


def schema(db: Path) -> list[str]:
    with closing(sqlite3.connect(db)) as conn:
        return [r[0] for r in conn.execute("SELECT sql FROM sqlite_master ORDER BY name")]


def alive(pid: int) -> bool:
    return update.alive(pid)


class World:
    """A fake GitHub (bare repo), a work clone for new commits, and the copy to update."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.work = tmp / "work"
        self.origin = tmp / "origin.git"
        self.parent = tmp / "parent"
        self.copy = self.parent / "copy"
        self.data = self.copy / "data"
        self.backups = self.parent / "tailorbird-backups"
        self.port = free_port()
        self.ports = [self.port]
        self.work.mkdir()
        sh(["git", "init", "-q", "-b", "main"], cwd=self.work)
        self.v1 = self.commit("v1", push=False)
        sh(["git", "clone", "-q", "--bare", str(self.work), str(self.origin)])
        sh(["git", "remote", "add", "origin", str(self.origin)], cwd=self.work)
        self.parent.mkdir()
        sh(["git", "clone", "-q", str(self.origin), str(self.copy)])
        make_db(self.data / "jobdesk.db")
        self.fake_pip(0)

    def write_app(self, version: str, broken: bool, requirements: str, files: dict[str, str]) -> None:
        pkg = self.work / "jobdesk"
        pkg.mkdir(exist_ok=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "main.py").write_text("raise RuntimeError('broken on purpose')\n" if broken else STAND_IN)
        (pkg / "version.txt").write_text(version + "\n")
        run_sh = self.work / "run.sh"
        run_sh.write_text(RUN_SH.format(python=shlex.quote(sys.executable)))
        run_sh.chmod(0o755)
        (self.work / "requirements.txt").write_text(requirements)
        (self.work / ".gitignore").write_text(".venv/\ndata/\nnotes.md\n__pycache__/\n")
        for name, text in files.items():
            (self.work / name).write_text(text)

    def commit(self, version: str, broken: bool = False, requirements: str = "starlette\n",
               files: dict[str, str] | None = None, push: bool = True) -> str:
        files = files or {}
        self.write_app(version, broken, requirements, files)
        sh(["git", "add", "-A"], cwd=self.work)
        for name in files:
            sh(["git", "add", "-f", name], cwd=self.work)
        sh(["git", "commit", "-q", "-m", version], cwd=self.work)
        if push:
            sh(["git", "push", "-q", "origin", "main"], cwd=self.work)
        return sh(["git", "rev-parse", "HEAD"], cwd=self.work)

    def fake_pip(self, exit_code: int) -> None:
        pip = self.copy / ".venv" / "bin" / "pip"
        pip.parent.mkdir(parents=True, exist_ok=True)
        pip.write_text(f"#!/bin/sh\necho fake pip >&2\nexit {exit_code}\n")
        pip.chmod(0o755)

    def head(self) -> str:
        return sh(["git", "rev-parse", "HEAD"], cwd=self.copy)

    def start_app(self, folder: Path | None = None) -> int:
        """Start run.sh detached, as the user's terminal would, and wait until it answers."""
        folder = folder or self.copy
        env = {k: v for k, v in os.environ.items() if not k.startswith("JOBDESK_")}
        env.update(JOBDESK_PORT=str(self.port), JOBDESK_DATA_DIR=str(folder / "data"))
        (folder / "data").mkdir(exist_ok=True)
        subprocess.run(["/bin/sh", "-c", "./run.sh >/dev/null 2>&1 &"], cwd=folder, env=env, check=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            pids = update.listeners(self.port)
            if pids and update.answers(argparse.Namespace(port=self.port), "/"):
                return pids[0]
            time.sleep(0.1)
        raise AssertionError("the stand-in app didn't start")

    def started(self) -> dict:
        return json.loads((self.data / "started.json").read_text())

    def set_tasks(self, tasks: list[dict]) -> None:
        (self.data / "tasks.json").write_text(json.dumps(tasks))

    def backups_made(self) -> list[Path]:
        return sorted(p for p in self.backups.iterdir() if p.is_dir()) if self.backups.is_dir() else []

    def args(self, *extra: str) -> list[str]:
        return ["--dir", str(self.copy), "--port", str(self.port), *extra]

    def stop_all(self) -> None:
        for port in self.ports:
            for pid in update.listeners(port):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text("[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    w = World(tmp_path)
    yield w
    w.stop_all()


# ------------------------------------------------------------------ the backup


def test_backup_includes_wal_rows_and_restores_as_a_whole_folder(tmp_path):
    data = tmp_path / "data"
    make_db(data / "jobdesk.db")
    (data / "resume_template.docx").write_bytes(b"template")
    (data / "ai-scratch").mkdir()
    writer = sqlite3.connect(data / "jobdesk.db")
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("INSERT INTO library_entries (note) VALUES ('only in the WAL')")
    writer.commit()
    assert (data / "jobdesk.db-wal").stat().st_size > 0

    args = argparse.Namespace(data_dir=data, backup_dir=tmp_path / "backups")
    backup = update.make_backup(args, "a" * 40, "b" * 40)
    writer.close()

    assert "only in the WAL" in notes(backup / "data" / "jobdesk.db")
    assert not (backup / "data" / "jobdesk.db-wal").exists()
    assert (backup / "data" / "resume_template.docx").read_bytes() == b"template"
    assert not (backup / "data" / "ai-scratch").exists()
    assert f"old commit: {'a' * 40}" in (backup / "info.txt").read_text()
    assert (tmp_path / "backups").stat().st_mode & 0o777 == 0o700

    # The README's restore: move the whole data folder aside, then copy the backup's folder in.
    before_notes, before_schema = notes(data / "jobdesk.db"), schema(data / "jobdesk.db")
    data.rename(tmp_path / "data-aside")
    shutil.copytree(backup / "data", data)
    assert notes(data / "jobdesk.db") == before_notes
    assert schema(data / "jobdesk.db") == before_schema


def test_the_apps_own_database_can_be_updated(env, tmp_path):
    """make_db builds its tables from CORE_TABLES, so only the app's real database shows a table that is gone."""
    args = argparse.Namespace(dir=tmp_path / "copy", data_dir=config.DATA_DIR, backup_dir=tmp_path / "backups")
    update.check_folders(args)
    copy = tmp_path / "copy.db"
    update.copy_database(config.db_path(), copy)
    update.check_backup(config.db_path(), copy)


def test_backup_with_wrong_row_counts_stops_before_the_merge(world, monkeypatch, capsys):
    world.start_app()
    v2 = world.commit("v2")

    def empty_copy(src, dst):
        make_db(dst, rows=0)

    monkeypatch.setattr(update, "copy_database", empty_copy)
    assert update.main(world.args("--to", v2)) == 1
    assert "row counts differ in library_entries" in capsys.readouterr().out
    assert world.head() == world.v1
    assert world.started()["version"] == "v1"


def test_failed_backup_starts_the_old_app_again(world, capsys):
    old_pid = world.start_app()
    v2 = world.commit("v2")
    world.backups.write_text("a file where the backup folder should be")
    assert update.main(world.args("--to", v2)) == 1
    assert "the backup failed" in capsys.readouterr().out
    assert world.head() == world.v1
    assert not alive(old_pid)
    assert world.started()["version"] == "v1" and alive(world.started()["pid"])


# ------------------------------------------------------------------ normal updates


def test_update_moves_to_the_commit_backs_up_and_restarts(world, capsys):
    old_pid = world.start_app()
    v2 = world.commit("v2")
    assert update.main(world.args("--to", v2)) == 0
    out = capsys.readouterr().out
    assert world.head() == v2
    started = world.started()
    assert started["version"] == "v2" and started["pid"] != old_pid and not alive(old_pid)
    assert started["no_browser"] == "1"
    [backup] = world.backups_made()
    assert notes(backup / "data" / "jobdesk.db") == notes(world.data / "jobdesk.db")
    assert f"new commit: {v2}" in (backup / "info.txt").read_text()
    assert out.strip().splitlines()[-1] == "Refresh your Tailorbird tab."


def test_only_the_given_commit_is_installed(world):
    world.start_app()
    v2 = world.commit("v2")
    world.commit("v3")
    assert update.main(world.args("--to", v2)) == 0
    assert world.head() == v2
    assert world.started()["version"] == "v2"


def test_shell_jobdesk_values_are_ignored(world, monkeypatch, tmp_path):
    # The app isn't running here, so this also covers starting it from nothing.
    monkeypatch.setenv("JOBDESK_DATA_DIR", str(tmp_path / "someone-elses-data"))
    monkeypatch.setenv("JOBDESK_PORT", str(free_port()))
    monkeypatch.setenv("JOBDESK_NO_WORKERS", "1")  # would start the real app without its task workers
    v2 = world.commit("v2")
    assert update.main(world.args("--to", v2)) == 0
    started = world.started()
    assert started["port"] == str(world.port)
    assert Path(started["data_dir"]) == world.data.resolve()
    assert started["no_workers"] is None
    assert not (tmp_path / "someone-elses-data").exists()


def test_check_changes_nothing(world, capsys):
    pid = world.start_app()
    v2 = world.commit("v2")
    assert update.main(world.args("--check")) == 0
    out = capsys.readouterr().out
    assert v2 in out and "Packages change: no" in out and "no AI task running or queued" in out
    assert world.head() == world.v1 and alive(pid) and world.backups_made() == []


def test_already_up_to_date(world, capsys):
    world.start_app()
    assert update.main(world.args("--to", world.v1)) == 0
    assert "Nothing to do" in capsys.readouterr().out


def test_wrapper_runs_the_script(world):
    world.commit("v2")
    proc = subprocess.run(
        [str(ROOT / "scripts" / "update.sh"), *world.args("--check")], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "New commits" in proc.stdout


# ------------------------------------------------------------------ refusals: nothing changes


def test_refuses_without_to_or_check(world):
    with pytest.raises(SystemExit) as exc:
        update.main(world.args())
    assert exc.value.code == 1


def test_refuses_a_commit_that_isnt_on_origin_main(world, capsys):
    pid = world.start_app()
    sh(["git", "switch", "-q", "-c", "side"], cwd=world.work)
    side = world.commit("side", push=False)
    sh(["git", "push", "-q", "origin", "side"], cwd=world.work)
    sh(["git", "fetch", "-q", "origin", "side"], cwd=world.copy)  # known here, but not on main
    assert update.main(world.args("--to", side)) == 1
    assert "isn't on origin/main" in capsys.readouterr().out
    assert world.head() == world.v1 and alive(pid)


def test_refuses_when_the_copy_cant_fast_forward(world, capsys):
    v2 = world.commit("v2")
    (world.copy / "local.txt").write_text("local")
    sh(["git", "add", "local.txt"], cwd=world.copy)
    sh(["git", "commit", "-q", "-m", "local"], cwd=world.copy)
    local = world.head()
    assert update.main(world.args("--to", v2)) == 1
    assert "can't fast-forward" in capsys.readouterr().out
    assert world.head() == local


@pytest.mark.parametrize("status", ["running", "queued"])
def test_busy_tasks_block_the_update(world, capsys, status):
    pid = world.start_app()
    v2 = world.commit("v2")
    world.set_tasks([{"id": 7, "label": "Read project", "status": status}])
    assert update.main(world.args("--to", v2)) == 1
    assert f"Read project ({status})" in capsys.readouterr().out
    assert world.head() == world.v1 and alive(pid) and world.backups_made() == []


def test_waiting_tasks_dont_block(world, capsys):
    world.start_app()
    v2 = world.commit("v2")
    world.set_tasks([{"id": 7, "label": "Tailor resume", "status": "waiting"}])
    assert update.main(world.args("--to", v2)) == 0
    assert "Tailor resume (waiting)" in capsys.readouterr().out
    assert world.head() == v2


def test_task_that_becomes_busy_between_the_checks_stops_it(world):
    pid = world.start_app()
    v2 = world.commit("v2")
    busy = json.dumps([{"id": 1, "label": "Read project", "status": "running"}])
    (world.data / "tasks-sequence.json").write_text(json.dumps(["[]", busy]))
    assert update.main(world.args("--to", v2)) == 1
    assert alive(pid) and world.head() == world.v1 and world.backups_made() == []


@pytest.mark.parametrize(
    "files",
    [
        {"tasks.json": "{}"},
        {"tasks.json": '[{"id": 1, "label": "x", "status": "paused"}]'},
        {"tasks.json": "not json"},
        {"tasks-status": "500"},
        {"tasks-delay": "3"},
    ],
    ids=["object", "unknown-status", "not-json", "http-500", "timeout"],
)
def test_bad_task_answers_stop_it_without_a_signal(world, monkeypatch, files):
    monkeypatch.setattr(update, "HTTP_TIMEOUT", 1)
    pid = world.start_app()
    v2 = world.commit("v2")
    for name, text in files.items():
        (world.data / name).write_text(text)
    assert update.main(world.args("--to", v2)) == 1
    assert alive(pid) and world.head() == world.v1


def test_app_that_doesnt_exit_gives_the_steps_before_the_backup(world, monkeypatch, capsys):
    # The signal was sent, so it can't say "unchanged": the app may be on its way down.
    monkeypatch.setattr(update, "STOP_SECONDS", 2)
    (world.data / "ignore-sigterm").write_text("")
    pid = world.start_app()
    v2 = world.commit("v2")
    assert update.main(world.args("--to", v2)) == 2
    out = capsys.readouterr().out
    assert "hadn't exited after 2 seconds" in out and "Manual steps" in out
    assert "unchanged" not in out and "reset --keep" not in out
    assert alive(pid) and world.head() == world.v1 and world.backups_made() == []


@pytest.mark.parametrize("problem", ["missing-db", "missing-table", "backup-in-data", "backup-in-copy"])
def test_bad_folders_are_refused(world, capsys, problem):
    v2 = world.commit("v2")
    extra: list[str] = []
    if problem == "missing-db":
        (world.data / "jobdesk.db").unlink()
    elif problem == "missing-table":
        with closing(sqlite3.connect(world.data / "jobdesk.db")) as conn:
            conn.execute("DROP TABLE jobs")
    elif problem == "backup-in-data":
        extra = ["--backup-dir", str(world.data / "backups")]
    else:
        extra = ["--backup-dir", str(world.copy / "backups")]
    assert update.main(world.args("--to", v2, *extra)) == 1
    assert "Refused" in capsys.readouterr().out
    assert world.head() == world.v1


def test_refuses_another_program_on_the_port(world, tmp_path, capsys):
    other = subprocess.Popen(
        [sys.executable, "-m", "http.server", str(world.port), "--bind", "127.0.0.1"],
        cwd=tmp_path, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not update.listeners(world.port) and time.monotonic() < deadline:
            time.sleep(0.1)
        v2 = world.commit("v2")
        assert update.main(world.args("--to", v2)) == 1
        assert "used by another program" in capsys.readouterr().out
        assert other.poll() is None and world.head() == world.v1
    finally:
        other.kill()
        other.wait()


def test_refuses_the_app_of_another_copy(world, tmp_path, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    sh(["git", "clone", "-q", str(world.origin), str(elsewhere / "copy")])
    pid = world.start_app(elsewhere / "copy")
    v2 = world.commit("v2")
    assert update.main(world.args("--to", v2)) == 1
    assert "used by another program" in capsys.readouterr().out
    assert alive(pid)


@pytest.mark.parametrize("problem", ["dirty", "branch"])
def test_refuses_a_dirty_copy_or_another_branch(world, problem):
    pid = world.start_app()
    v2 = world.commit("v2")
    if problem == "dirty":
        with open(world.copy / "requirements.txt", "a") as fh:
            fh.write("# local edit\n")
    else:
        sh(["git", "switch", "-q", "-c", "other"], cwd=world.copy)
    assert update.main(world.args("--to", v2)) == 1
    assert alive(pid) and world.backups_made() == []


def test_failed_merge_starts_the_old_app_again(world, capsys):
    world.start_app()
    v2 = world.commit("v2", files={"extra.txt": "from the commit"})
    (world.copy / "extra.txt").write_text("an untracked local file")
    assert update.main(world.args("--to", v2)) == 1
    assert "the merge failed" in capsys.readouterr().out
    assert world.head() == world.v1
    assert (world.copy / "extra.txt").read_text() == "an untracked local file"
    assert world.started()["version"] == "v1"


def test_merge_never_overwrites_local_ignored_files(world):
    world.start_app()
    (world.copy / "notes.md").write_text("my local notes")
    v2 = world.commit("v2", files={"notes.md": "from the commit"})
    assert update.main(world.args("--to", v2)) == 1
    assert (world.copy / "notes.md").read_text() == "my local notes"
    assert world.head() == world.v1 and world.started()["version"] == "v1"


# ------------------------------------------------------------------ failures after the pull


def test_new_commit_that_wont_start_prints_the_manual_steps(world, capsys):
    world.start_app()
    v2 = world.commit("v2", broken=True)
    assert update.main(world.args("--to", v2)) == 2
    out = capsys.readouterr().out
    assert "The app may be down" in out
    assert f"lsof -nP -iTCP:{world.port} -sTCP:LISTEN" in out
    assert f"reset --keep {world.v1}" in out
    [backup] = world.backups_made()
    assert str(backup / "data") in out
    assert out.index("cp -Rp") < out.index(f"JOBDESK_PORT={world.port}")  # restore before the start command


def test_failed_pip_gives_safe_steps_for_this_copy(world, capsys):
    world.start_app()
    world.fake_pip(1)
    v2 = world.commit("v2", requirements="starlette\nsomething-new\n")
    assert update.main(world.args("--to", v2)) == 2
    out = capsys.readouterr().out
    assert "pip install failed" in out
    steps = out[out.index("Manual steps"):]
    # Old code, then no .venv, then the data, and only then anything that starts the app.
    start = steps.index(f"JOBDESK_PORT={world.port}")
    assert steps.index("reset --keep") < steps.index("rm -rf") < steps.index("cp -Rp") < start
    assert str(world.data.resolve()) in steps
    assert "8765" not in steps
    assert update.listeners(world.port) == []


# ------------------------------------------------------------------ never "unchanged" once the app was stopped


@pytest.mark.parametrize("problem", ["pip-missing", "pip-not-executable", "run-sh-not-executable"])
def test_a_program_that_cant_run_after_the_merge_gives_the_steps(world, capsys, problem):
    world.start_app()
    if problem == "run-sh-not-executable":
        world.commit("v2")
        (world.work / "run.sh").chmod(0o644)
        sh(["git", "commit", "-q", "-am", "run.sh not executable"], cwd=world.work)
        sh(["git", "push", "-q", "origin", "main"], cwd=world.work)
        target = sh(["git", "rev-parse", "HEAD"], cwd=world.work)
    else:
        target = world.commit("v2", requirements="starlette\nsomething-new\n")
        pip = world.copy / ".venv" / "bin" / "pip"
        if problem == "pip-missing":
            pip.unlink()
        else:
            pip.chmod(0o644)
    assert update.main(world.args("--to", target)) == 2
    out = capsys.readouterr().out
    assert "The app may be down" in out and "unchanged" not in out
    assert f"reset --keep {world.v1}" in out and "cp -Rp" in out
    assert world.head() == target


@pytest.mark.parametrize("where", ["make_backup", "start_app"])
def test_ctrl_c_after_the_stop_gives_the_steps(world, monkeypatch, capsys, where):
    world.start_app()
    v2 = world.commit("v2")

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(update, where, interrupted)
    assert update.main(world.args("--to", v2)) == 2
    out = capsys.readouterr().out
    assert "stopped with Ctrl+C" in out and "Manual steps" in out and "unchanged" not in out
    if where == "make_backup":
        assert world.head() == world.v1 and "reset --keep" not in out
    else:
        assert world.head() == v2 and f"reset --keep {world.v1}" in out and "cp -Rp" in out


def test_restore_steps_keep_the_data_outside_the_copy(world, capsys):
    world.start_app()
    before = notes(world.data / "jobdesk.db")
    v2 = world.commit("v2", broken=True)
    assert update.main(world.args("--to", v2)) == 2
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    mv = next(line for line in lines if line.startswith("mv "))
    cp = next(line for line in lines if line.startswith("cp -Rp "))
    [backup] = world.backups_made()
    aside = Path(shlex.split(mv)[2])
    assert backup.resolve() in aside.parents and world.copy.resolve() not in aside.parents

    # Follow the two lines as printed, after something changed the data.
    with closing(sqlite3.connect(world.data / "jobdesk.db")) as conn:
        conn.execute("INSERT INTO library_entries (note) VALUES ('after the update')")
        conn.commit()
    subprocess.run(mv, shell=True, check=True)
    subprocess.run(cp, shell=True, check=True)
    assert notes(world.data / "jobdesk.db") == before
    assert "after the update" in notes(aside / "jobdesk.db")
    assert sh(["git", "status", "--porcelain", "--untracked-files=all"], cwd=world.copy) == ""


def test_running_again_after_a_failure_doesnt_say_nothing_to_do(world, capsys):
    world.start_app()
    world.fake_pip(1)
    v2 = world.commit("v2", requirements="starlette\nsomething-new\n")
    assert update.main(world.args("--to", v2)) == 2
    capsys.readouterr()
    assert update.main(world.args("--to", v2)) == 2
    out = capsys.readouterr().out
    assert f"doesn't answer on port {world.port}" in out and "Manual steps" in out
    assert "Nothing to do" not in out


def test_app_that_starts_too_slowly_is_stopped_before_the_steps(world, monkeypatch, capsys):
    monkeypatch.setattr(update, "START_SECONDS", 0.5)
    world.start_app()
    v2 = world.commit("v2")
    (world.data / "start-delay").write_text("2")
    assert update.main(world.args("--to", v2)) == 2
    assert "Manual steps" in capsys.readouterr().out
    time.sleep(3)  # past the delay: an app left running would be up by now, maybe in the middle of a restore
    assert update.listeners(world.port) == []
