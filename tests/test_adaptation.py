import time
import core.adaptation as ad
import core.long_tasks as lt


def test_tool_health_degrades_and_recovers(tmp_path):
    p = tmp_path / "h.json"
    for _ in range(3):
        ad.record_tool_outcome(p, "a", False, "boom", now=1000)
    assert ad.tool_health(p, "a", now=1010)["degraded"]
    assert not ad.tool_health(p, "a", now=1000 + ad.RECOVERY_SECONDS + 1)["degraded"]
    ad.record_tool_outcome(p, "a", True, now=1020)
    assert not ad.tool_health(p, "a", now=1030)["degraded"]


def test_preferred_strategy_only_moves_when_degraded(tmp_path):
    p = tmp_path / "h.json"
    strategies = [{"tool": "a"}, {"tool": "b"}]
    assert ad.preferred_strategy(p, strategies) == 0
    for _ in range(3):
        ad.record_tool_outcome(p, "a", False)
    assert ad.preferred_strategy(p, strategies) == 1
    for _ in range(3):
        ad.record_tool_outcome(p, "b", False)
    assert ad.preferred_strategy(p, strategies) == 0  # nothing healthier


def test_skill_feedback_lessons_and_warning(tmp_path):
    lp, calls = tmp_path / "l.json", []
    rec = lambda n, v: calls.append((n, v))
    ad.record_skill_feedback("x", False, "Check login first", lp, rec)
    out = ad.record_skill_feedback("x", False, "check  login FIRST", lp, rec)
    assert not out["lesson_stored"] and len(ad.skill_lessons("x", lp)) == 1
    assert calls == [("x", False), ("x", False)]
    rel = {"verified": 0, "failed": 3, "score": 0.0, "sample_size": 3}
    ctx = ad.skill_context("x", rel, lp)
    assert "WARNING" in ctx and "Check login first" in ctx
    assert ad.skill_context("none", {"sample_size": 0}, lp) == ""


def test_lessons_are_capped(tmp_path):
    lp = tmp_path / "l.json"
    for i in range(30):
        ad.record_skill_feedback("x", True, f"lesson {i}", lp, lambda *_: None)
    assert len(ad.skill_lessons("x", lp)) == ad.MAX_LESSONS


def test_workflow_preselects_healthy_strategy(tmp_path, monkeypatch):
    monkeypatch.setattr(lt, "desktop_notify", lambda *_: True)
    mgr = lt.LongTaskManager(tmp_path / "t.json", poll_seconds=60)
    for _ in range(3):
        ad.record_tool_outcome(mgr.health_path, "flaky", False)
    calls = []
    mgr.set_executor(lambda tool, params: calls.append(tool) or "ok")
    rec = mgr.create_workflow([{"tool": "flaky", "params": {}, "fallback_safe": True,
                                "alternatives": [{"tool": "steady", "params": {}}]}])
    deadline = time.time() + 3
    while time.time() < deadline and (mgr.get(rec["id"]) or {}).get("status") != "completed":
        time.sleep(.02)
    mgr.stop()
    assert calls == ["steady"]
    assert any(e["type"] == "strategy_preselected" for e in mgr.get(rec["id"])["events"])
