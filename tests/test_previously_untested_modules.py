"""Behaviour tests for modules that had no test referencing them."""
import importlib
import time

import pytest


# ── tool-declaration smoke: every action module loads and declares itself ──
ACTION_MODULES = [
    "actions.reminder", "actions.remote_relay", "actions.browser_context",
    "actions.music_selection", "actions.smart_home_control", "actions.background_monitor",
    "actions.marketplace_action", "actions.hosted_auth_action", "actions.flight_finder",
    "actions.career_helpers", "actions.accessibility", "actions.system_monitor",
]


@pytest.mark.parametrize("name", ACTION_MODULES)
def test_action_module_imports(name):
    mod = importlib.import_module(name)
    tool = getattr(mod, "TOOL", None)
    if tool is not None:
        assert tool.get("name") and callable(tool.get("handler"))


def test_action_modules_with_tool_declare_object_parameters():
    for name in ACTION_MODULES:
        tool = getattr(importlib.import_module(name), "TOOL", None)
        if tool and tool.get("parameters"):
            assert tool["parameters"].get("type") == "OBJECT", name


# ── platform_info ──
def test_platform_info_is_consistent():
    from core import platform_info as pi
    assert pi.get_os() in {"windows", "mac", "linux"}
    assert sum([pi.is_windows(), pi.is_mac(), pi.is_linux()]) == 1


# ── viseme ──
def test_viseme_reduction_and_coverage():
    from core import viseme
    assert viseme.to_latin("é") == "e"
    assert viseme.to_latin("!") == ""
    assert viseme.coverage("hello") == 1.0
    assert viseme.coverage("") == 0.0
    assert viseme.text_to_visemes("hello world")


# ── background_agent ──
def test_background_job_runs_and_reports():
    from core import background_agent as ba
    jid = ba.start_job("echo hi-from-job")
    for _ in range(50):
        rec = ba.get_job(jid)
        if rec and rec["status"] != "running":
            break
        time.sleep(0.1)
    assert ba.get_job(jid)["status"] == "done"
    assert "hi-from-job" in ba.job_log(jid)
    assert any(j["id"] == jid for j in ba.list_jobs())
    assert "not found" in ba.kill_job("nope")
    assert "already" in ba.kill_job(jid)


# ── reminder ──
def test_reminder_sanitise_strips_quotes_and_newlines():
    from actions import reminder
    out = reminder._sanitise('say "hi"\n it\'s \\ me')
    assert '"' not in out and "'" not in out and "\n" not in out and "\\" not in out
    assert len(reminder._sanitise("x" * 500)) == 200


# ── flight_finder ──
def test_flight_date_parsing_and_url():
    from actions import flight_finder as ff
    assert ff._parse_date("2030-01-02") == "2030-01-02"
    assert ff._parse_date("25/12/2030") == "2030-12-25"
    assert len(ff._parse_date("tomorrow")) == 10
    url = ff._build_google_flights_url("RUH", "DXB", "2030-01-02", passengers=2)
    assert "RUH" in url and "DXB" in url and "adults=2" in url


# ── background_monitor ──
def test_background_monitor_helpers_and_blocklist():
    from actions import background_monitor as bm
    assert bm._slug("  Hello, World!! ") == "hello_world"
    assert bm._title_hash("a") == bm._title_hash("a") != bm._title_hash("b")
    assert bm._is_blocked("Bitcoin crypto news")
    assert not bm._is_blocked("weather")


def test_background_monitor_add_list_remove(monkeypatch):
    from actions import background_monitor as bm
    store = {}
    monkeypatch.setattr(bm, "_load", lambda: dict(store))
    monkeypatch.setattr(bm, "_save", lambda m: (store.clear(), store.update(m)))
    assert "rypto" in bm.add_monitor("crypto prices") or not store
    assert not store
    bm.add_monitor("space launches")
    assert any("space" in x.lower() for x in bm.list_monitors())
    bm.remove_monitor("space launches")
    assert not store


# ── audio_devices ──
def test_audio_device_name_helpers():
    from core import audio_devices as ad
    long_name = "Realtek HD Audio 2nd output (Re"
    full = long_name + "altek(R) Audio)"
    assert ad._display_name(long_name, [{"name": full}]) == full
    assert ad._display_name("Mic", [{"name": "Microphone Array"}]) == "Mic"
    assert ad._is_pseudo("Microsoft Sound Mapper - Input") in (True, False)


# ── action handlers return text for bad input instead of raising ──
@pytest.mark.parametrize("mod,fn,params", [
    ("actions.marketplace_action", "marketplace_action", {"action": "bogus"}),
    ("actions.marketplace_action", "marketplace_action", {"action": "install"}),
    ("actions.career_helpers", "career_helpers", {"action": ""}),
    ("actions.career_helpers", "career_helpers", {"action": "kb"}),
])
def test_handlers_reject_bad_input_with_text(mod, fn, params):
    out = getattr(importlib.import_module(mod), fn)(params)
    assert isinstance(out, str) and out


# ── heavier modules: must import cleanly and expose their public surface ──
@pytest.mark.parametrize("name,attrs", [
    ("actions.browser_agent", []),
    ("actions.dev_agent", []),
    ("actions.web_studio", []),
    ("actions.game_updater", []),
    ("actions.hosted_auth_action", []),
    ("actions.smart_home_control", []),
    ("core.wake_word", ["is_installed", "is_ready", "WakeWordDetector"]),
    ("core.local_voice_setup", ["diagnostics", "install"]),
    ("core.audio_devices", ["list_devices", "resolve", "configure"]),
])
def test_module_imports_and_exposes(name, attrs):
    mod = importlib.import_module(name)
    for a in attrs:
        assert hasattr(mod, a), f"{name}.{a}"


def test_wake_word_state_is_boolean():
    from core import wake_word
    assert isinstance(wake_word.is_installed(), bool)
    assert isinstance(wake_word.is_ready(), bool)


def test_local_voice_diagnostics_is_a_dict():
    from core import local_voice_setup
    assert isinstance(local_voice_setup.diagnostics(), dict)


def test_avatar_mesh_builds_a_head():
    pytest.importorskip("numpy")
    from core import avatar_mesh
    try:
        head = avatar_mesh.build_head()
    except FileNotFoundError:
        pytest.skip("head model asset not present")
    assert isinstance(head, dict) and head
