import urllib.request

import pytest

from core import safe_url


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "ftp://example.com/x", "gopher://x", "/just/a/path", "data:text/plain,hi"])
def test_non_http_schemes_are_blocked(bad):
    with pytest.raises(ValueError):
        safe_url.check_url(bad)
    with pytest.raises(ValueError):
        safe_url.safe_urlopen(bad)


def test_request_objects_are_checked_and_http_passes(monkeypatch):
    assert safe_url.check_url("https://example.com/a") == "https://example.com/a"
    req = urllib.request.Request("file:///etc/hosts")
    with pytest.raises(ValueError):
        safe_url.safe_urlopen(req)
    seen = {}
    monkeypatch.setattr(urllib.request, "urlopen", lambda t, *a, **k: seen.setdefault("t", t) or "ok")
    safe_url.safe_urlopen("http://example.com", timeout=1)
    assert seen["t"] == "http://example.com"
