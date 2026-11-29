from dashboard.ratelimit import FailureLimiter


def test_locks_out_after_repeated_failures_and_recovers():
    lim = FailureLimiter(max_failures=3, window=60, lockout=100)
    t = 1000.0
    assert lim.retry_after("a", t) == 0
    for i in range(3):
        lim.record_failure("a", t + i)
    assert lim.retry_after("a", t + 3) > 0
    assert lim.retry_after("b", t + 3) == 0          # other clients unaffected
    assert lim.retry_after("a", t + 200) == 0        # lockout expires


def test_old_failures_age_out_and_success_clears():
    lim = FailureLimiter(max_failures=3, window=10, lockout=100)
    lim.record_failure("a", 0); lim.record_failure("a", 1)
    lim.record_failure("a", 50)                       # first two are outside the window
    assert lim.retry_after("a", 51) == 0
    lim.record_failure("a", 52); lim.record_failure("a", 53)
    assert lim.retry_after("a", 54) > 0
    lim.record_success("a")
    assert lim.retry_after("a", 54) == 0


def test_login_endpoint_returns_429_after_bad_pins():
    import pytest
    pytest.importorskip("fastapi")
    pytest.importorskip("multipart")
    from fastapi.testclient import TestClient
    from dashboard.server import DashboardServer
    client = TestClient(DashboardServer().app)
    codes = [client.post("/login", json={"pin": "WRONG"}).status_code for _ in range(7)]
    assert codes[:5] == [401] * 5
    assert codes[5:] == [429, 429]
