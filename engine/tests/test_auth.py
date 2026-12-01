"""Login flow against a fake Fyers — checks variant fallback never re-spends a TOTP/PIN attempt."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from botdesk.fyers import auth  # noqa: E402


class Resp:
    def __init__(self, status, body):
        self.status_code, self._b = status, body
        self.text = str(body)

    def json(self):
        return self._b


class FakeFyers:
    """Routes by URL tail. `dead` = endpoints that 404; `bad_otp` = verify_otp rejects."""
    def __init__(self, dead=(), bad_otp=False):
        self.dead, self.bad_otp, self.calls = set(dead), bad_otp, []
        self.headers = {}

    def post(self, url, json=None, headers=None, timeout=None):
        tail = url.rsplit("/", 1)[1]
        self.calls.append((tail, json))
        if tail in self.dead:
            return Resp(404, {"code": -1, "message": "not found"})
        if tail.startswith("send_login_otp"):
            return Resp(200, {"request_key": "rk1"})
        if tail == "verify_otp":
            return Resp(400, {"code": -1063, "message": "invalid totp"}) if self.bad_otp else Resp(200, {"request_key": "rk2"})
        if tail.startswith("verify_pin"):
            return Resp(200, {"data": {"access_token": "web"}})
        if tail == "token":
            return Resp(308, {"Url": "https://x/?auth_code=AC&state=botdesk"})
        if tail == "validate-authcode":
            return Resp(200, {"s": "ok", "access_token": "AT", "refresh_token": "RT"})
        raise AssertionError(tail)


@pytest.fixture
def creds():
    return auth.Credentials("ABCD1234-100", "sec", "XY01", "1234", totp_key="JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP")


def run(monkeypatch, fake, creds):
    monkeypatch.setattr(auth.requests, "Session", lambda: fake)
    return auth.totp_login(creds)


def test_happy_path_uses_proven_v1_variant(monkeypatch, creds):
    fake = FakeFyers()
    t = run(monkeypatch, fake, creds)
    assert (t.access_token, t.refresh_token, t.method) == ("AT", "RT", "totp")
    tails = [c[0] for c in fake.calls]
    assert tails[:3] == ["send_login_otp", "verify_otp", "verify_pin"]
    assert fake.calls[0][1]["fy_id"] == "XY01"           # plain, as in the old repo
    assert isinstance(fake.calls[1][1]["otp"], str)


def test_falls_back_to_v2_only_when_send_otp_is_gone(monkeypatch, creds):
    fake = FakeFyers(dead={"send_login_otp"})
    t = run(monkeypatch, fake, creds)
    assert t.access_token == "AT"
    tails = [c[0] for c in fake.calls]
    assert tails[:4] == ["send_login_otp", "send_login_otp_v2", "verify_otp", "verify_pin_v2"]
    assert fake.calls[1][1]["fy_id"] != "XY01"            # base64
    assert isinstance(fake.calls[2][1]["otp"], int)


def test_bad_totp_is_not_retried_on_another_variant(monkeypatch, creds):
    fake = FakeFyers(bad_otp=True)
    with pytest.raises(auth.FyersAuthError) as e:
        run(monkeypatch, fake, creds)
    assert e.value.step == "v1_plain.verify_otp"
    assert [c[0] for c in fake.calls].count("verify_otp") == 1


def test_token_endpoint_fallback(monkeypatch, creds):
    fake = FakeFyers()
    seen = []
    orig = fake.post

    def post(url, **kw):
        seen.append(url)
        if url == "https://api-t1.fyers.in/api/v3/token":
            return Resp(404, {"code": -1, "message": "gone"})
        return orig(url, **kw)
    fake.post = post
    t = run(monkeypatch, fake, creds)
    assert t.access_token == "AT" and "https://api.fyers.in/api/v2/token" in seen


def test_refresh_route_skipped_while_fyers_has_it_disabled(monkeypatch, creds):
    fake = FakeFyers()
    monkeypatch.setattr(auth.requests, "Session", lambda: fake)
    called = []
    monkeypatch.setattr(auth, "refresh_access_token", lambda *a, **k: called.append(1) or "X")
    t = auth.get_access_token(creds, refresh_token="RT_OLD")
    assert t.method == "totp" and not called
