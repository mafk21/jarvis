import sys
import types

import actions.send_message as sm


def _boom_desktop(*a, **k):
    raise AssertionError("blind keystroke path must not run for WhatsApp")


def test_driver_missing_refuses(monkeypatch):
    monkeypatch.setattr(sm, "_desktop_send", _boom_desktop)
    monkeypatch.setitem(sys.modules, "plugins._whatsapp_core", None)
    out = sm._send_whatsapp("Sam", "hi")
    assert "NOT sent" in out


def test_no_transport_refuses(monkeypatch):
    monkeypatch.setattr(sm, "_desktop_send", _boom_desktop)
    fake = types.SimpleNamespace(get=lambda: (None, "WhatsApp is not running"))
    import plugins
    monkeypatch.setattr(plugins, "_whatsapp_core", fake, raising=False)
    monkeypatch.setitem(sys.modules, "plugins._whatsapp_core", fake)
    out = sm._send_whatsapp("Sam", "hi")
    assert "NOT sent" in out and "not running" in out


def test_other_blind_apps_are_labeled(monkeypatch):
    monkeypatch.setattr(sm, "_desktop_send", lambda app, r, m: f"Message sent to {r} via {app}.")
    assert "Unverified" in sm._send_telegram("Sam", "hi")
