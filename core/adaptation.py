"""Outcome-driven adaptation for tools and skills.

JARVIS used to treat every skill and every workflow strategy as equally
trustworthy forever. This module keeps small, bounded, on-disk records of what
actually happened, and turns them into three adaptive behaviours:

* **Tool health** - rolling success/failure history per tool. Long-task steps
  that declare ``fallback_safe`` alternatives start on a healthy strategy
  instead of re-trying a tool that has failed several times in a row.
* **Skill lessons** - short corrections the model records after following a
  skill. They are shown right under the skill body the next time it is read,
  so a skill gets better after each use without rewriting the whole file.
* **Reliability warnings** - a skill with a poor verified track record says so
  when it is loaded, so the model double-checks instead of trusting it blindly.

Nothing here changes permissions, confirmations, or side-effect policy. Records
hold bounded metadata only (never raw payloads) and every file write is atomic.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
LESSONS_PATH = ROOT / "config" / "skill_lessons.json"

WINDOW = 20             # outcomes remembered per tool
DEGRADED_STREAK = 3     # consecutive failures before a tool counts as degraded
RECOVERY_SECONDS = 1800  # a degraded tool is probed again after this long
MAX_LESSONS = 12        # lessons kept per skill
MAX_LESSON_CHARS = 300
LOW_RELIABILITY = 0.5
MIN_SAMPLE = 3

_LOCK = threading.RLock()


def _load(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


# ── tool health ─────────────────────────────────────────────────────────────

def record_tool_outcome(path: Path, tool: str, ok: bool, error: str = "",
                        now: float | None = None) -> None:
    """Append one outcome to the rolling window for ``tool``."""
    tool = str(tool or "").strip()[:80]
    if not tool:
        return
    now = time.time() if now is None else now
    with _LOCK:
        data = _load(path)
        row = data.setdefault(tool, {"recent": [], "last_error": "", "last_at": 0})
        row["recent"] = (list(row.get("recent") or []) + [1 if ok else 0])[-WINDOW:]
        row["last_at"] = now
        if not ok:
            row["last_error"] = str(error or "")[:200]
        _save(path, data)


def tool_health(path: Path, tool: str, now: float | None = None) -> dict[str, Any]:
    """Summarise a tool's recent record: rate, streak, and degraded flag."""
    now = time.time() if now is None else now
    row = _load(path).get(str(tool or "").strip()[:80]) or {}
    recent = [int(x) for x in (row.get("recent") or [])]
    streak = 0
    for outcome in reversed(recent):
        if outcome:
            break
        streak += 1
    last_at = float(row.get("last_at") or 0)
    # A long-quiet tool gets another chance: the outage may be over.
    degraded = streak >= DEGRADED_STREAK and (now - last_at) < RECOVERY_SECONDS
    return {
        "samples": len(recent),
        "success_rate": (sum(recent) / len(recent)) if recent else None,
        "failure_streak": streak,
        "degraded": degraded,
        "last_error": str(row.get("last_error") or ""),
    }


def preferred_strategy(path: Path, strategies: list[dict[str, Any]],
                       current: int = 0, now: float | None = None) -> int:
    """Index of the strategy to start with.

    Only moves off ``current`` when it is degraded, and only to a strategy that
    is not degraded itself, preferring the best recent success rate. Callers
    must pass strategies that the plan already marked ``fallback_safe``.
    """
    if not strategies or current >= len(strategies):
        return current
    if not tool_health(path, str(strategies[current].get("tool") or ""), now)["degraded"]:
        return current
    best, best_rate = current, -1.0
    for index, strategy in enumerate(strategies):
        if index == current:
            continue
        health = tool_health(path, str(strategy.get("tool") or ""), now)
        if health["degraded"]:
            continue
        rate = health["success_rate"] if health["success_rate"] is not None else 0.5
        if rate > best_rate:
            best, best_rate = index, rate
    return best


# ── skill lessons ───────────────────────────────────────────────────────────

def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def record_skill_feedback(name: str, verified: bool, lesson: str = "",
                          lessons_path: Path | None = None,
                          record_outcome=None) -> dict[str, Any]:
    """Record whether following a skill worked, plus an optional lesson.

    ``verified`` means the task's real outcome was confirmed, not that the
    model felt confident. Lessons are deduplicated, capped, and oldest-first
    evicted so the file cannot grow without bound.
    """
    key = str(name or "").strip().lower()[:64]
    if not key:
        raise ValueError("skill name is required")
    if record_outcome is None:
        from core.skill_governance import record_outcome as record_outcome
    record_outcome(key, bool(verified))
    text = " ".join(str(lesson or "").split())[:MAX_LESSON_CHARS]
    stored = False
    if text:
        path = lessons_path or LESSONS_PATH
        with _LOCK:
            data = _load(path)
            rows = list(data.get(key) or [])
            if not any(_norm(r.get("text")) == _norm(text) for r in rows):
                rows.append({"text": text, "verified": bool(verified), "at": time.time()})
                data[key] = rows[-MAX_LESSONS:]
                _save(path, data)
                stored = True
    return {"skill": key, "recorded": True, "lesson_stored": stored}


def skill_lessons(name: str, lessons_path: Path | None = None) -> list[str]:
    rows = _load(lessons_path or LESSONS_PATH).get(str(name or "").strip().lower()) or []
    return [str(r.get("text") or "") for r in rows if r.get("text")]


def skill_context(name: str, reliability: dict[str, Any] | None = None,
                  lessons_path: Path | None = None) -> str:
    """Text appended below a skill body: track record, warning, lessons."""
    if reliability is None:
        from core.skill_governance import reliability as _reliability
        reliability = _reliability(str(name))
    parts: list[str] = []
    sample = int(reliability.get("sample_size") or 0)
    score = reliability.get("score")
    if sample:
        parts.append(f"Track record: {reliability.get('verified', 0)} verified, "
                     f"{reliability.get('failed', 0)} failed.")
    if score is not None and sample >= MIN_SAMPLE and score < LOW_RELIABILITY:
        parts.append("WARNING: this skill has failed more often than it worked. "
                     "Verify every step against real results, adapt it to the "
                     "situation in front of you, and record what you learn with "
                     "skill_manage action=feedback.")
    lessons = skill_lessons(name, lessons_path)
    if lessons:
        parts.append("Lessons learned from earlier runs (newer overrides older "
                     "when they conflict):")
        parts.extend(f"- {text}" for text in lessons[-6:])
    if not parts:
        return ""
    return "\n\n[ADAPTATION]\n" + "\n".join(parts)
