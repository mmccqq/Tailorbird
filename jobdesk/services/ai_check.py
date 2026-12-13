"""AI connection test: is Claude Code installed, signed in with a Claude plan, and answering?"""

from __future__ import annotations

from typing import Any

from .. import db, tasks
from ..ai import engine as ai_engine
from ..ai import schemas

TEST_PROMPT = "This is a connection test from Job Desk. Set reply to the single word OK."


def queue() -> int:
    return tasks.enqueue("ai_test", "Test AI connection", "ai_test", 0)


def last() -> dict[str, Any] | None:
    return tasks.latest_for("ai_test", 0)


@tasks.register("ai_test")
def _ai_test(task: dict[str, Any]) -> None:
    path = ai_engine.find_claude(db.get_setting("claude_path"))
    tasks.set_progress(task["id"], "Checking the Claude Code sign-in…")
    info = ai_engine.cli_status(path)
    if info["logged_in"] is False:
        raise ai_engine.AIError(
            f"Claude Code {info['version']} is installed but not signed in. Open Terminal, run `claude`, "
            "and sign in with your Claude account."
        )
    plan = info["auth_method"] == "claude.ai"
    model = db.get_setting("model") or "claude-opus-5-5"
    effort = db.get_setting("effort") or "high"
    tasks.set_progress(task["id"], f"Signed in. Asking {model} a test question…")
    try:
        result = ai_engine.get_engine().run(TEST_PROMPT, schemas.CONNECTION_TEST, task="ai_test", timeout=180)
    except ai_engine.UsageLimitError as exc:
        # A test should report the limit right away instead of waiting to retry.
        raise ai_engine.AIError(f"Claude Code is signed in, but your Claude plan's usage limit is reached. {exc}") from exc
    db.execute(
        "UPDATE tasks SET cost_usd = cost_usd + ?, duration_s = duration_s + ? WHERE id = ?",
        (result.cost_usd, result.duration_s, task["id"]),
    )
    login = (
        f"signed in with your Claude plan{' (' + info['subscription'] + ')' if info['subscription'] else ''}"
        if plan
        else f"signed in with {info['auth_method'] or 'an unknown method'}, so usage may not count toward your Claude plan"
    )
    tasks.set_progress(
        task["id"],
        f"Connected: {model} ({effort} effort) answered in {result.duration_s:.0f} s. "
        f"Claude Code {info['version']}, {login}.",
    )
