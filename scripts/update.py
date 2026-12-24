"""Update a Tailorbird copy to a commit that was just merged into main.

Run it through scripts/update.sh. The README section "Updating the app" explains it.

It refuses while an AI task is running or queued, stops the app, backs up the data folder,
fast-forwards to the given commit, and starts the app again. If something goes wrong after
the code changed, it stops and prints the manual steps; it never restores data by itself.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

CORE_TABLES = ("settings", "tasks", "source_docs", "library_entries", "jobs", "applications")
TASK_STATUSES = ("queued", "running", "waiting")
NOT_BACKED_UP = {"jobdesk.db", "jobdesk.db-wal", "jobdesk.db-shm", "ai-scratch", "server.log"}
APP_COMMAND = "uvicorn jobdesk.main:app"
HTTP_TIMEOUT = 10
STOP_SECONDS = 60
START_SECONDS = 30
POLL_SECONDS = 0.25


class Refused(Exception):
    """Stopped before the code changed. The app runs as it did before."""


class AppDown(Exception):
    """The app may be down. Carries the manual steps to print."""

    def __init__(self, message: str, steps: str) -> None:
        super().__init__(message)
        self.steps = steps


def say(text: str = "") -> None:
    print(text, flush=True)


# ------------------------------------------------------------------ helpers


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise Refused(f"the program {cmd[0]!r} is needed but wasn't found.") from exc


def git(args: argparse.Namespace, *cmd: str) -> str:
    proc = run(["git", "-C", str(args.dir), *cmd])
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, ["git", *cmd], proc.stdout, proc.stderr)
    return proc.stdout.strip()


def is_ancestor(args: argparse.Namespace, older: str, newer: str) -> bool:
    return run(["git", "-C", str(args.dir), "merge-base", "--is-ancestor", older, newer]).returncode == 0


def open_read_only(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)


def table_names(db: Path) -> list[str]:
    with closing(open_read_only(db)) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
    return [r[0] for r in rows]


def row_counts(db: Path) -> dict[str, int]:
    with closing(open_read_only(db)) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        return {name: conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in names}


def inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


# ------------------------------------------------------------------ the app process


def listeners(port: int) -> list[int]:
    out = run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"]).stdout
    return sorted({int(pid) for pid in out.split()})


def process_folder(pid: int) -> Path | None:
    out = run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"]).stdout
    for line in out.splitlines():
        if line.startswith("n"):
            return Path(line[1:]).resolve()
    return None


def process_command(pid: int) -> str:
    return run(["ps", "-o", "command=", "-p", str(pid)]).stdout.strip()


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A finished process that its parent hasn't collected yet counts as gone.
    return not run(["ps", "-o", "stat=", "-p", str(pid)]).stdout.strip().startswith("Z")


def find_app(args: argparse.Namespace) -> int | None:
    """The PID of this copy's app on the port, None if nothing listens, or Refused."""
    pids = listeners(args.port)
    if not pids:
        return None
    if len(pids) > 1:
        raise Refused(f"several programs listen on port {args.port} (PIDs {pids}). Nothing was stopped.")
    pid = pids[0]
    folder, command = process_folder(pid), process_command(pid)
    if folder != args.dir or APP_COMMAND not in command:
        raise Refused(
            f"port {args.port} is used by another program (PID {pid}: {command or '?'}, "
            f"in {folder or '?'}). Nothing was stopped."
        )
    return pid


def get_tasks(args: argparse.Namespace) -> list[dict]:
    url = f"http://127.0.0.1:{args.port}/api/tasks"
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT) as resp:
            body = resp.read()
    except (urllib.error.URLError, OSError) as exc:
        raise Refused(f"couldn't read the app's task list ({exc}).") from exc
    try:
        tasks = json.loads(body)
    except ValueError as exc:
        raise Refused("the app's task list isn't valid JSON.") from exc
    if not isinstance(tasks, list) or not all(isinstance(t, dict) and t.get("status") in TASK_STATUSES for t in tasks):
        raise Refused("the app's task list has an unexpected shape or status.")
    return tasks


def describe(tasks: list[dict]) -> str:
    return "; ".join(f"{t.get('label') or 'task ' + str(t.get('id', '?'))} ({t['status']})" for t in tasks)


def check_tasks(args: argparse.Namespace) -> list[dict]:
    """Refuse if a task is running or queued. Returns the waiting tasks."""
    tasks = get_tasks(args)
    busy = [t for t in tasks if t["status"] in ("queued", "running")]
    if busy:
        raise Refused(f"AI tasks are busy: {describe(busy)}. Run the update again when they have finished.")
    return [t for t in tasks if t["status"] == "waiting"]


def stop_app(args: argparse.Namespace, pid: int) -> bool:
    """Send SIGTERM. True once the process has exited and the port is free."""
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + STOP_SECONDS
    while time.monotonic() < deadline:
        if not alive(pid) and not listeners(args.port):
            return True
        time.sleep(POLL_SECONDS)
    return False


def app_env(args: argparse.Namespace) -> dict[str, str]:
    # Only the options count: JOBDESK_* values from this shell may belong to another copy.
    env = {k: v for k, v in os.environ.items() if not k.startswith("JOBDESK_")}
    env.update(JOBDESK_PORT=str(args.port), JOBDESK_DATA_DIR=str(args.data_dir), JOBDESK_NO_BROWSER="1")
    return env


def answers(args: argparse.Namespace, path: str) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{args.port}{path}", timeout=HTTP_TIMEOUT) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def start_app(args: argparse.Namespace) -> int | None:
    """Start run.sh in its own session. Returns the PID once / and /library answer, else None.

    An app that doesn't answer in time is stopped first, so it can't come up later in the middle of a restore.
    """
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with open(args.data_dir / "server.log", "ab") as log:
        proc = subprocess.Popen(
            ["./run.sh"],
            cwd=args.dir,
            env=app_env(args),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return None
        if answers(args, "/") and answers(args, "/library") and listeners(args.port) == [proc.pid]:
            return proc.pid
        time.sleep(POLL_SECONDS)
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=STOP_SECONDS)
    except ProcessLookupError:
        pass
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"the app it started (PID {proc.pid}) didn't answer within {START_SECONDS} seconds, and it didn't stop "
            f"within {STOP_SECONDS} seconds after SIGTERM."
        ) from None
    return None


# ------------------------------------------------------------------ backup


def copy_database(src: Path, dst: Path) -> None:
    """SQLite's own backup reads the database and its WAL, and writes one complete file."""
    with closing(open_read_only(src)) as source, closing(sqlite3.connect(dst)) as target:
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")


def check_backup(src: Path, dst: Path) -> None:
    with closing(open_read_only(dst)) as conn:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        raise OSError(f"the backup failed its integrity check ({result})")
    missing = [t for t in CORE_TABLES if t not in table_names(dst)]
    if missing:
        raise OSError(f"the backup has no {', '.join(missing)} table")
    before, after = row_counts(src), row_counts(dst)
    if before != after:
        diff = sorted(t for t in set(before) | set(after) if before.get(t) != after.get(t))
        raise OSError(f"the backup's row counts differ in {', '.join(diff)}")


def make_backup(args: argparse.Namespace, old: str, new: str) -> Path:
    args.backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(args.backup_dir, 0o700)
    dest = args.backup_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{old[:7]}"
    dest.mkdir()
    data_copy = dest / "data"
    data_copy.mkdir()
    for item in sorted(args.data_dir.iterdir()):
        if item.name in NOT_BACKED_UP:
            continue
        if item.is_dir() and not item.is_symlink():
            shutil.copytree(item, data_copy / item.name, symlinks=True)
        else:
            shutil.copy2(item, data_copy / item.name, follow_symlinks=False)
    copy_database(args.data_dir / "jobdesk.db", data_copy / "jobdesk.db")
    check_backup(args.data_dir / "jobdesk.db", data_copy / "jobdesk.db")
    (dest / "info.txt").write_text(
        f"old commit: {old}\nnew commit: {new}\ndata folder: {args.data_dir}\n"
        f"made: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
    )
    return dest


# ------------------------------------------------------------------ manual steps


def manual_steps(args: argparse.Namespace, old: str, backup: Path | None, code_changed: bool) -> str:
    q = shlex.quote
    stamp = time.strftime("%Y%m%d-%H%M%S")
    steps = [
        [
            "Stop the app if it's running, and check that it has exited:",
            f"  lsof -nP -iTCP:{args.port} -sTCP:LISTEN",
            f"Its command must contain \"{APP_COMMAND}\", and its folder must be {args.dir}:",
            "  lsof -a -p <PID> -d cwd",
            "  kill <PID>",
            "Then run the first lsof line again: it must show nothing.",
        ]
    ]
    if code_changed:
        steps.append(["Go back to the old code:", f"  git -C {q(str(args.dir))} reset --keep {old}"])
        steps.append(
            [
                "If packages changed or .venv is broken, delete it. Don't run ./run.sh yet: it would start the app.",
                f"  rm -rf {q(str(args.dir / '.venv'))}",
            ]
        )
        if backup:
            steps.append(
                [
                    "Only with the user's OK, put the data back. This loses everything the app did since the update",
                    "started: the new code's changes at startup, and the results of waiting tasks that resumed.",
                    "The current data goes into the backup's folder, outside the copy, so git can't pick it up.",
                    f"  mv {q(str(args.data_dir))} {q(str(backup / ('data-before-restore-' + stamp)))}",
                    f"  cp -Rp {q(str(backup / 'data'))} {q(str(args.data_dir))}",
                ]
            )
    steps.append(
        [
            "Start the app once:",
            f"  cd {q(str(args.dir))} && JOBDESK_PORT={args.port} JOBDESK_DATA_DIR={q(str(args.data_dir))} ./run.sh",
            f"Its log is in {args.data_dir / 'server.log'}. Then refresh the Tailorbird tab with Cmd+Shift+R.",
        ]
    )
    lines = ['Manual steps (README, "Updating the app"):', ""]
    for number, step in enumerate(steps, 1):
        lines.append(f"{number}. {step[0]}")
        lines += [f"   {line}" for line in step[1:]]
    return "\n".join(lines)


# ------------------------------------------------------------------ the steps


def check_copy(args: argparse.Namespace) -> None:
    try:
        branch = git(args, "rev-parse", "--abbrev-ref", "HEAD")
    except subprocess.CalledProcessError as exc:
        raise Refused(f"{args.dir} isn't a git copy of Tailorbird.") from exc
    if branch != "main":
        raise Refused(f"the copy is on {branch!r}, not main.")
    if git(args, "status", "--porcelain", "--untracked-files=no"):
        raise Refused("the copy has changes to tracked files. Commit or undo them first.")


def check_folders(args: argparse.Namespace) -> None:
    if inside(args.backup_dir, args.data_dir) or inside(args.data_dir, args.backup_dir):
        raise Refused("the data folder and the backup folder overlap.")
    if inside(args.backup_dir, args.dir):
        raise Refused("the backup folder is inside the copy. Put it outside every git repo.")
    db = args.data_dir / "jobdesk.db"
    if not db.is_file():
        raise Refused(f"there's no database at {db}. Is --data-dir right?")
    try:
        tables = table_names(db)
    except sqlite3.Error as exc:
        raise Refused(f"{db} couldn't be read ({exc}).") from exc
    missing = [t for t in CORE_TABLES if t not in tables]
    if missing:
        raise Refused(f"{db} has no {', '.join(missing)} table. Is --data-dir right?")


def fetch(args: argparse.Namespace) -> tuple[str, str]:
    try:
        git(args, "fetch", "--quiet", "origin", "main")
    except subprocess.CalledProcessError as exc:
        raise Refused(f"git fetch failed: {exc.stderr.strip()}") from exc
    return git(args, "rev-parse", "HEAD"), git(args, "rev-parse", "origin/main")


def resolve_target(args: argparse.Namespace, head: str, origin: str) -> str:
    proc = run(["git", "-C", str(args.dir), "rev-parse", "--verify", "--quiet", f"{args.to}^{{commit}}"])
    if proc.returncode != 0:
        raise Refused(f"{args.to!r} isn't a known commit, even after git fetch.")
    target = proc.stdout.strip()
    if not is_ancestor(args, target, origin):
        raise Refused(f"{target[:7]} isn't on origin/main.")
    if not is_ancestor(args, head, target):
        raise Refused(f"the copy (at {head[:7]}) can't fast-forward to {target[:7]}.")
    return target


def packages_change(args: argparse.Namespace, old: str, new: str) -> bool:
    return run(["git", "-C", str(args.dir), "diff", "--quiet", old, new, "--", "requirements.txt"]).returncode != 0


def check(args: argparse.Namespace) -> int:
    check_copy(args)
    check_folders(args)
    head, origin = fetch(args)
    say(f"Copy: {args.dir} (main at {head[:7]})")
    if head == origin:
        say("Already up to date with origin/main.")
        return 0
    if not is_ancestor(args, head, origin):
        raise Refused(f"the copy (at {head[:7]}) can't fast-forward to origin/main ({origin[:7]}).")
    say(f"origin/main: {origin}")
    say("New commits:")
    say(git(args, "log", "--oneline", f"{head}..{origin}"))
    say(f"Packages change: {'yes' if packages_change(args, head, origin) else 'no'}")
    pid = find_app(args)
    if pid is None:
        say(f"App: not running on port {args.port}.")
    else:
        waiting = check_tasks(args)
        say(f"App: running (PID {pid}), no AI task running or queued.")
        if waiting:
            say(f"Waiting tasks (they go on after the restart): {describe(waiting)}")
    say(f"\nTo update: scripts/update.sh --to {origin}")
    return 0


def update(args: argparse.Namespace) -> int:
    check_copy(args)
    check_folders(args)
    head, origin = fetch(args)
    target = resolve_target(args, head, origin)
    if head == target:
        # An earlier update may have stopped part-way and left the app down.
        if find_app(args) is None or not answers(args, "/"):
            raise AppDown(
                f"the copy is already at {target[:7]}, but the app doesn't answer on port {args.port}. If an "
                f"earlier update failed, follow the steps it printed. Its backup is in {args.backup_dir}.",
                manual_steps(args, head, None, False),
            )
        say(f"Already at {target[:7]}, and the app answers. Nothing to do.")
        return 0
    new_packages = packages_change(args, head, target)

    pid = find_app(args)
    if pid is not None:
        waiting = check_tasks(args)
        if waiting:
            say(f"Waiting tasks (they go on after the restart): {describe(waiting)}")
        # Check again right before the signal: the port, the process and the tasks.
        if find_app(args) != pid:
            raise Refused("the app changed while the update was checking it. Run the update again.")
        check_tasks(args)

    # From the stop signal on, there are three ways out: the new app runs, the old app runs again
    # (Refused), or "the app may be down" with the manual steps. Every error and Ctrl+C included.
    backup: Path | None = None
    code_changed = False
    gave_up: str | None = None  # why it went back before the code changed
    try:
        if pid is not None:
            say(f"Stopping the app (PID {pid})...")
            if not stop_app(args, pid):
                raise AppDown(
                    f"the app (PID {pid}) got the stop signal but hadn't exited after {STOP_SECONDS} seconds.",
                    manual_steps(args, head, None, False),
                )

        say("Backing up the data folder...")
        try:
            backup = make_backup(args, head, target)
        except (OSError, sqlite3.Error) as exc:
            gave_up = f"the backup failed: {exc}."
        else:
            say(f"Backup: {backup}")
            code_changed = True  # until git says the merge changed nothing
            merge = run(["git", "-C", str(args.dir), "merge", "--ff-only", "--no-overwrite-ignore", target])
            if merge.returncode != 0:
                code_changed = False
                gave_up = f"the merge failed: {(merge.stderr or merge.stdout).strip()}"

        if gave_up is not None:
            if pid is not None and start_app(args) is None:
                raise AppDown(f"{gave_up} Then the old app didn't start again.", manual_steps(args, head, None, False))
        else:
            if new_packages:
                say("Installing packages...")
                pip = run(
                    [str(args.dir / ".venv" / "bin" / "pip"), "install", "-q", "-r", "requirements.txt"], cwd=args.dir
                )
                if pip.returncode != 0:
                    raise AppDown(
                        f"pip install failed: {(pip.stderr or pip.stdout).strip()[-400:]}",
                        manual_steps(args, head, backup, True),
                    )
            say("Starting the app...")
            new_pid = start_app(args)
            if new_pid is None:
                raise AppDown(
                    f"the new code ({target[:7]}) didn't start or didn't answer. It may have changed the database "
                    "at startup.",
                    manual_steps(args, head, backup, True),
                )
    except AppDown:
        raise
    except BaseException as exc:
        reason = "it was stopped with Ctrl+C." if isinstance(exc, KeyboardInterrupt) else str(exc) or repr(exc)
        raise AppDown(f"the update stopped part-way: {reason}", manual_steps(args, head, backup, code_changed)) from exc
    if gave_up is not None:
        raise Refused(gave_up)

    say("")
    say(f"Updated {head[:7]} -> {target[:7]}.")
    say(f"Backup: {backup}")
    say(f"App: PID {new_pid}, log in {args.data_dir / 'server.log'}")
    say("Refresh your Tailorbird tab with Cmd+Shift+R.")
    return 0


# ------------------------------------------------------------------ entry point


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # exit code 2 means "the app may be down" here
        self.print_usage(sys.stderr)
        say(f"Refused: {message}. Nothing was changed.")
        sys.exit(1)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    here = Path(__file__).resolve().parent.parent
    parser = Parser(prog="scripts/update.sh", description="Update a Tailorbird copy to a merged commit.")
    parser.add_argument("--check", action="store_true", help="show what an update would do; change nothing")
    parser.add_argument("--to", metavar="COMMIT", help="update to this commit; it must be on origin/main")
    parser.add_argument("--dir", type=Path, default=here, help="the copy to update (default: this one)")
    parser.add_argument("--port", type=int, default=8765, help="the app's port (default: 8765)")
    parser.add_argument("--data-dir", type=Path, help="the app's data folder (default: <dir>/data)")
    parser.add_argument("--backup-dir", type=Path, help="where backups go (default: tailorbird-backups next to the copy)")
    args = parser.parse_args(argv)
    if args.check == bool(args.to):
        parser.error("give either --check or --to <commit>")
    args.dir = args.dir.resolve()
    args.data_dir = (args.data_dir or args.dir / "data").resolve()
    args.backup_dir = (args.backup_dir or args.dir.parent / "tailorbird-backups").resolve()
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return check(args) if args.check else update(args)
    except Refused as exc:
        say(f"\nRefused: {exc}\nCode and data are unchanged.")
        return 1
    except AppDown as exc:
        say(f"\nThe app may be down: {exc}\n\n{exc.steps}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
