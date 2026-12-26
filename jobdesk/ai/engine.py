"""Runs `claude -p` (Claude Code's non-interactive mode) and returns structured output.

The app never touches the Claude login. It starts the unmodified `claude`
program that the user installed and signed in to, so usage counts toward
the user's Claude plan. Keys that would switch Claude Code to API billing
(ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN) are removed from the child
environment on purpose.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .. import config, db

# Files Claude must never read when it looks at a project folder.
SECRET_RULES = [
    "Read(**/.env*)",
    "Read(**/*.pem)",
    "Read(**/*.key)",
    "Read(**/*.p12)",
    "Read(**/*.pfx)",
    "Read(**/*.keystore)",
    "Read(**/.npmrc)",
    "Read(**/.pypirc)",
    "Read(**/id_rsa*)",
    "Read(**/id_ed25519*)",
    "Read(**/*secret*)",
    "Read(**/*credential*)",
    "Grep(**/.env*)",
]

_LIMIT_RE = re.compile(
    r"usage limit|limit reached|hit your limit|rate limit|rate_limit|out of usage|too many requests",
    re.IGNORECASE,
)


class AIError(Exception):
    """The AI run failed or returned no valid result."""


class UsageLimitError(AIError):
    """The Claude plan's usage limit was reached; retry later."""


@dataclass
class AIResult:
    data: dict[str, Any]
    cost_usd: float = 0.0
    duration_s: float = 0.0


class Engine(Protocol):
    def run(
        self,
        prompt: str,
        schema: dict[str, Any],
        *,
        task: str,
        tools: tuple[str, ...] = (),
        cwd: Path | None = None,
        block_secrets: bool = False,
        deny: tuple[str, ...] = (),
        timeout: int = 900,
    ) -> AIResult: ...


def find_claude(configured: str = "") -> str:
    candidates = [
        configured,
        shutil.which("claude") or "",
        str(Path.home() / ".local/bin/claude"),
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).expanduser().exists():
            return str(Path(candidate).expanduser())
    raise AIError(
        "Claude Code CLI not found. Install it (curl -fsSL https://claude.ai/install.sh | bash), "
        "run `claude` once to sign in, or set its path in Settings."
    )


def child_env() -> dict[str, str]:
    """Environment for the `claude` process.

    Drops variables from a parent Claude Code session (so the run is a fresh,
    independent session) and API-key variables (so usage goes to the plan).
    """
    env = {}
    for key, value in os.environ.items():
        if key == "CLAUDECODE" or key.startswith("CLAUDE_CODE_") or key.startswith("CLAUDE_AGENT_"):
            continue
        if key in {"CLAUDE_PID", "CLAUDE_EFFORT", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}:
            continue
        env[key] = value
    env["PATH"] = os.pathsep.join(
        [str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "/usr/bin:/bin")]
    )
    return env


def cli_status(claude_path: str) -> dict[str, Any]:
    """Version and sign-in state of the `claude` program, as the app's AI runs will see them.

    Uses `claude auth status`, which reports the login without exposing it. Only the
    fields the connection test needs are kept (no email or organization).
    """
    env = child_env()

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([claude_path, *args], capture_output=True, text=True, env=env, timeout=30)

    try:
        version = run("--version").stdout.strip()
        auth = run("auth", "status", "--json")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AIError(f"Could not run Claude Code at {claude_path}: {exc}") from exc
    try:
        data = json.loads(auth.stdout)
    except ValueError:
        data = {}
    return {
        "version": version.split(" ")[0] if version else "unknown",
        "logged_in": data.get("loggedIn") if isinstance(data.get("loggedIn"), bool) else None,
        "auth_method": str(data.get("authMethod") or ""),
        "subscription": str(data.get("subscriptionType") or ""),
    }


class ClaudeCodeEngine:
    def __init__(self, claude_path: str, model: str, effort: str) -> None:
        self.claude_path = claude_path
        self.model = model
        self.effort = effort

    def build_command(self, schema: dict[str, Any], tools: tuple[str, ...], block_secrets: bool,
                      deny: tuple[str, ...] = ()) -> list[str]:
        cmd = [
            self.claude_path,
            "-p",
            "--safe-mode",
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema),
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--no-session-persistence",
            "--permission-mode",
            "dontAsk",
            "--tools",
            ",".join(tools),
        ]
        rules = [*(SECRET_RULES if block_secrets else []), *deny]
        if rules:
            cmd += ["--disallowedTools", ",".join(rules)]
        return cmd

    def run(
        self,
        prompt: str,
        schema: dict[str, Any],
        *,
        task: str,
        tools: tuple[str, ...] = (),
        cwd: Path | None = None,
        block_secrets: bool = False,
        deny: tuple[str, ...] = (),
        timeout: int = 900,
    ) -> AIResult:
        cmd = self.build_command(schema, tools, block_secrets, deny)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=str(cwd or config.scratch_dir()),
                env=child_env(),
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise AIError(f"The AI took longer than {timeout // 60} minutes and was stopped.") from exc
        except OSError as exc:
            raise AIError(f"Could not start Claude Code: {exc}") from exc
        return parse_output(proc.stdout, proc.stderr, time.monotonic() - started)


def parse_output(stdout: str, stderr: str, elapsed: float) -> AIResult:
    payload = None
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
                break
            except ValueError:
                continue
    if payload is None:
        detail = (stderr or stdout).strip()[-400:]
        if _LIMIT_RE.search(detail):
            raise UsageLimitError(f"Claude plan usage limit reached: {detail}")
        raise AIError(f"Claude Code returned no result. {detail}".strip())

    message = str(payload.get("result") or "")
    if payload.get("is_error") or payload.get("subtype") != "success":
        status = payload.get("api_error_status")
        if status == 429 or _LIMIT_RE.search(message):
            raise UsageLimitError(f"Claude plan usage limit reached. {message[:300]}".strip())
        raise AIError(f"Claude Code reported an error: {message[:400] or payload.get('subtype')}")

    data = payload.get("structured_output")
    if not isinstance(data, dict):
        raise AIError("The AI finished without a valid structured result, so nothing was saved.")
    return AIResult(
        data=data,
        cost_usd=float(payload.get("total_cost_usd") or 0.0),
        duration_s=float(payload.get("duration_ms") or elapsed * 1000) / 1000,
    )


_override: Engine | None = None


def set_engine_override(engine: Engine | None) -> None:
    """Used by tests to replace the real CLI with a fake."""
    global _override
    _override = engine


def get_engine() -> Engine:
    if _override is not None:
        return _override
    return ClaudeCodeEngine(
        claude_path=find_claude(db.get_setting("claude_path")),
        model=db.get_setting("model") or "claude-opus-5-5",
        effort=db.get_setting("effort") or "high",
    )
