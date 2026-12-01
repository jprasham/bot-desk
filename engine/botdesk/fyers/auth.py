"""Fyers authentication without a browser.

`get_access_token` does a full TOTP login (web-login endpoints, unofficial but proven on GitHub
runners). The refresh-token route is tried first only if config fyers.refresh_token_api_enabled is
true — Fyers disabled that API for SEBI compliance (probe, 2026-12-01).

Nothing here prints or logs a secret. Errors carry the step name, HTTP status and Fyers'
own code/message only.
"""
from __future__ import annotations

import base64
import hashlib
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

import pyotp
import requests

from botdesk import config

TIMEOUT = 20
BROWSER_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
}


class FyersAuthError(RuntimeError):
    def __init__(self, step: str, status: int | None, detail: str):
        super().__init__(f"{step}: HTTP {status} {detail}")
        self.step, self.status, self.detail = step, status, detail


@dataclass
class Credentials:
    client_id: str            # app id incl. type suffix, e.g. ABCD1234-100
    secret_key: str
    fy_id: str                # Fyers client code
    pin: str
    totp_key: str | None = None
    redirect_uri: str | None = None

    @property
    def app_id(self) -> str:
        return self.client_id.rsplit("-", 1)[0]

    @property
    def app_type(self) -> str:
        parts = self.client_id.rsplit("-", 1)
        return parts[1] if len(parts) == 2 else "100"

    @property
    def app_id_hash(self) -> str:
        return hashlib.sha256(f"{self.client_id}:{self.secret_key}".encode()).hexdigest()


@dataclass
class Tokens:
    access_token: str
    refresh_token: str | None
    method: str                                   # "refresh" | "totp"
    trail: list[dict] = field(default_factory=list)  # step log, no secrets


def _detail(resp: requests.Response) -> str:
    try:
        j = resp.json()
        return f"code={j.get('code')} message={j.get('message')}"
    except ValueError:
        return resp.text[:200]


def _b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def refresh_access_token(creds: Credentials, refresh_token: str, trail: list | None = None) -> str:
    cfg = config.load()["fyers"]
    url = f"{cfg['api_base']}/validate-refresh-token"
    body = {"grant_type": "refresh_token", "appIdHash": creds.app_id_hash,
            "refresh_token": refresh_token, "pin": creds.pin}
    r = requests.post(url, json=body, timeout=TIMEOUT)
    ok = r.status_code == 200 and r.json().get("s") == "ok"
    if trail is not None:
        trail.append({"step": "validate_refresh_token", "url": url, "http": r.status_code, "ok": ok,
                      **({} if ok else {"detail": _detail(r)})})
    if not ok:
        raise FyersAuthError("validate_refresh_token", r.status_code, _detail(r))
    return r.json()["access_token"]


def _fresh_totp(key: str) -> str:
    # Avoid sending a code that expires in flight.
    remaining = 30 - (int(time.time()) % 30)
    if remaining < 4:
        time.sleep(remaining + 1)
    return pyotp.TOTP(key).now()


def totp_login(creds: Credentials, trail: list | None = None) -> Tokens:
    if not creds.totp_key:
        raise FyersAuthError("totp_login", None, "FYERS_TOTP_KEY not set")
    cfg = config.load()["fyers"]
    trail = trail if trail is not None else []
    s = requests.Session()
    s.headers.update(BROWSER_HEADERS)

    def post(step: str, url: str, body: dict, expect: int = 200, headers: dict | None = None):
        r = s.post(url, json=body, headers=headers, timeout=TIMEOUT)
        ok = r.status_code == expect
        trail.append({"step": step, "url": url, "http": r.status_code, "ok": ok,
                      **({} if ok else {"detail": _detail(r)})})
        if not ok:
            raise FyersAuthError(step, r.status_code, _detail(r))
        return r.json()

    # Pick the first login variant whose send-OTP call answers. Nothing secret is spent until it does.
    variant, j = None, None
    for v in cfg["login_variants"]:
        enc = _b64 if v["b64"] else (lambda s: s)
        try:
            j = post(f"{v['name']}.send_otp", f"{cfg['login_base']}/{v['send_otp']}",
                     {"fy_id": enc(creds.fy_id), "app_id": "2"})
            variant = v
            break
        except FyersAuthError:
            continue
    if variant is None:
        raise FyersAuthError("send_otp", None, "no login variant answered")
    enc = _b64 if variant["b64"] else (lambda s: s)
    otp = _fresh_totp(creds.totp_key)
    j = post(f"{variant['name']}.verify_otp", f"{cfg['login_base']}/verify_otp",
             {"request_key": j["request_key"], "otp": int(otp) if variant["otp_as"] == "int" else otp})
    j = post(f"{variant['name']}.verify_pin", f"{cfg['login_base']}/{variant['verify_pin']}",
             {"request_key": j["request_key"], "identity_type": "pin", "identifier": enc(creds.pin)})
    web_token = j["data"]["access_token"]

    body = {"fyers_id": creds.fy_id, "app_id": creds.app_id,
            "redirect_uri": creds.redirect_uri or cfg["redirect_uri_default"],
            "appType": creds.app_type, "code_challenge": "", "state": "botdesk",
            "scope": "", "nonce": "", "response_type": "code", "create_cookie": True}
    auth_code, last_err = None, None
    for url in cfg["token_endpoints"]:
        try:
            j = post("token", url, body, expect=308, headers={"Authorization": f"Bearer {web_token}"})
            auth_code = parse_qs(urlparse(j["Url"]).query)["auth_code"][0]
            break
        except FyersAuthError as e:
            last_err = e
    if auth_code is None:
        raise last_err or FyersAuthError("token", None, "no token endpoint answered")

    j = post("validate_authcode", f"{cfg['api_base']}/validate-authcode",
             {"grant_type": "authorization_code", "appIdHash": creds.app_id_hash, "code": auth_code})
    if j.get("s") != "ok":
        raise FyersAuthError("validate_authcode", 200, f"code={j.get('code')} message={j.get('message')}")
    return Tokens(j["access_token"], j.get("refresh_token"), "totp", trail)


def get_access_token(creds: Credentials, refresh_token: str | None) -> Tokens:
    """Full TOTP login; the refresh route first only when config enables it."""
    trail: list[dict] = []
    if refresh_token and config.load()["fyers"].get("refresh_token_api_enabled"):
        try:
            return Tokens(refresh_access_token(creds, refresh_token, trail), refresh_token, "refresh", trail)
        except FyersAuthError:
            pass  # recorded in trail; fall through
    return totp_login(creds, trail)
