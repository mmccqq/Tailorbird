"""Folders on this Mac: the folder and file chooser, and what an AI read of a project folder may see."""

from __future__ import annotations

import fnmatch
import hashlib
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from .. import tasks

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next", ".nuxt",
    "target", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", ".ruff_cache", "coverage", ".gradle",
    ".terraform", "out", ".cache",
}
SECRET_PATTERNS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
    "*secret*", "*credential*", "*.keystore", ".npmrc", ".pypirc",
]
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4", ".mov", ".mp3", ".wav", ".zip", ".gz",
    ".tar", ".rar", ".7z", ".dmg", ".exe", ".dll", ".so", ".dylib", ".class", ".jar", ".pyc", ".o",
    ".bin", ".sqlite", ".db", ".woff", ".woff2", ".ttf", ".otf", ".parquet", ".pkl", ".pt", ".onnx",
}
MAX_FILE_BYTES = 1_000_000


def scan(folder: Path, leave_out: list[str] = ()) -> dict[str, Any]:
    """List the files the AI may read and the ones it must skip, plus a fingerprint for change detection.

    Symbolic links may point outside the folder, and the subfolders in leave_out belong to other entries. Both are also
    in "blocked", because a read needs a deny rule for each.
    """
    readable: list[str] = []
    skipped: list[str] = []
    blocked: list[str] = []
    digest = hashlib.sha256()
    for root, dirs, files in os.walk(folder):
        rel_root = Path(root).relative_to(folder)
        for d in sorted(dirs):
            rel = str(rel_root / d) if str(rel_root) != "." else d
            if (Path(root) / d).is_symlink():
                blocked.append(rel)
                skipped.append(f"{rel}/ (link)")
            elif rel in leave_out:
                blocked.append(rel)
                skipped.append(f"{rel}/ (another entry)")
            elif d in SKIP_DIRS:
                skipped.append(f"{rel}/ (dependencies or build output)")
            elif any(fnmatch.fnmatch(d.lower(), pat) for pat in SECRET_PATTERNS):
                skipped.append(f"{rel}/ (secret folder)")
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not (Path(root) / d).is_symlink()
                         and (rel_root / d).as_posix() not in leave_out
                         and not any(fnmatch.fnmatch(d.lower(), pat) for pat in SECRET_PATTERNS))
        for name in sorted(files):
            rel = str(rel_root / name) if str(rel_root) != "." else name
            path = Path(root) / name
            if path.is_symlink():
                blocked.append(rel)
                skipped.append(f"{rel} (link)")
                continue
            if any(fnmatch.fnmatch(name.lower(), pat) for pat in SECRET_PATTERNS):
                skipped.append(f"{rel} (secret)")
                continue
            if path.suffix.lower() in BINARY_EXTS:
                skipped.append(f"{rel} (binary)")
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > MAX_FILE_BYTES:
                skipped.append(f"{rel} (larger than 1 MB)")
                continue
            readable.append(rel)
            digest.update(f"{rel}:{stat.st_size}:{int(stat.st_mtime)}\n".encode())
    return {"readable": readable, "skipped": skipped, "blocked": blocked, "fingerprint": digest.hexdigest()}


def deny_rules(blocked: list[str]) -> tuple[str, ...]:
    """Claude Code rules for the blocked paths, so a read can't leave the folder through a link or open another project."""
    return tuple(f"{tool}(./{path}{tail})" for path in blocked for tool in ("Read", "Grep") for tail in ("", "/**"))


# The macOS panel to choose a folder or a file, opened from osascript's JavaScript bridge. Creating the panel is the slow part
# (about 0.7 s), so a chooser is started ahead of time: it creates the panel, waits for "go" (a folder) or
# "file" and the file types on its input, and only then shows it. If the app goes away first, its input closes and it ends without showing anything.
CHOOSER = """
function run() {
  ObjC.import("AppKit");
  var app = $.NSApplication.sharedApplication;
  app.setActivationPolicy($.NSApplicationActivationPolicyAccessory);
  var panel = $.NSOpenPanel.openPanel;
  panel.canChooseFiles = false;
  panel.canChooseDirectories = true;
  panel.allowsMultipleSelection = false;
  panel.message = $("Choose the folder this entry comes from");
  panel.prompt = $("Choose");
  var asked = $.NSFileHandle.fileHandleWithStandardInput.availableData;
  if (asked.length == 0) return "";
  var words = $.NSString.alloc.initWithDataEncoding(asked, $.NSUTF8StringEncoding).js.trim().split(" ");
  if (words[0] == "file") {
    panel.canChooseFiles = true;
    panel.canChooseDirectories = false;
    panel.allowedFileTypes = $(words.slice(1));
    panel.message = $("Choose a file to read");
  }
  app.activateIgnoringOtherApps(true);
  return panel.runModal == $.NSModalResponseOK ? panel.URL.path.js : "";
}
"""
_ready: subprocess.Popen | None = None
_ready_lock = threading.Lock()


def _start_chooser() -> subprocess.Popen:
    return subprocess.Popen(["osascript", "-l", "JavaScript", "-e", CHOOSER], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def warm_chooser() -> None:
    """Have a chooser waiting, so the next "Choose folder…" or "Choose file…" shows the panel at once. Quiet if it can't start."""
    global _ready
    with _ready_lock:
        if _ready is None or _ready.poll() is not None:
            try:
                _ready = _start_chooser()
            except OSError:
                _ready = None  # not macOS; _choose says so


def stop_chooser() -> None:
    """End the waiting chooser without showing it (when the app stops)."""
    global _ready
    with _ready_lock:
        proc, _ready = _ready, None
    if proc and proc.poll() is None:
        proc.stdin.close()


def choose_folder(timeout: int = 300) -> str:
    return _choose("folder", "go\n", timeout)


def choose_file(types: set[str], timeout: int = 300) -> str:
    return _choose("file", f"file {' '.join(sorted(t.lstrip('.') for t in types))}\n", timeout)


def _choose(what: str, ask: str, timeout: int) -> str:
    """Open the macOS chooser on this Mac. Returns the chosen path, or "" if the user cancelled.

    A web page can't see a full path, but the app runs on this Mac, so it can ask macOS.
    """
    global _ready
    with _ready_lock:
        proc, _ready = (_ready if _ready and _ready.poll() is None else None), None
    try:
        proc = proc or _start_chooser()
    except OSError as exc:
        raise RuntimeError(f"The {what} chooser needs macOS. Type the {what}'s path instead.") from exc
    try:
        out, err = proc.communicate(input=ask, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise RuntimeError(f"The {what} chooser was open too long and was closed. Try again, or type the path.") from exc
    finally:
        warm_chooser()
    if proc.returncode != 0:
        raise RuntimeError(f"The {what} chooser didn't open ({err.strip()[-200:]}). Type the {what}'s path instead.")
    path = out.strip()
    return path.rstrip("/") or path


def read_folder(task: dict[str, Any], found: dict[str, Any], prompt: str, schema: dict[str, Any], call_kind: str) -> dict[str, Any]:
    """One read-only AI read of a folder that sources.load found."""
    tasks.set_progress(task["id"], f"reading {found['title']}/ · {len(found['readable'])} files")
    return tasks.ai_call(task, prompt, schema, call_kind=call_kind, tools=("Read", "Glob", "Grep"), cwd=found["folder"],
                         block_secrets=True, deny=deny_rules(found["blocked"]), timeout=1200)
