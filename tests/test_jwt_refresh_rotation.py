"""
A long-running process refreshes its access token more than once.

The server rotates refresh tokens: each refresh blacklists the one it was
given and issues a new one. JWTAuth kept sending the first refresh token
forever, so the first refresh worked and the second got 401 "Token is
blacklisted", about two hours into a run. It now keeps the rotated token,
from the response body or, failing that, from the refresh_token cookie.
"""

import base64
import json
import time

import httpx
import pytest

from pdm_memory.auth.jwt_handler import JWTAuth

REFRESH_URL = "https://api.example.test/api/v1/accounts/token/refresh/"


def _access_token() -> str:
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part({'exp': time.time() + 3600})}.sig"


class RotatingRefreshEndpoint:
    """Stands in for the token refresh endpoint with rotation and blacklist."""

    def __init__(self, first_refresh: str, *, new_refresh_in: str):
        self.valid = {first_refresh}
        self.new_refresh_in = new_refresh_in
        self.issued = 0

    def post(self, url, json, timeout):
        request = httpx.Request("POST", url)
        sent = json["refresh"]
        if sent not in self.valid:
            return httpx.Response(
                401, json={"detail": "Token is blacklisted"}, request=request
            )
        self.valid.discard(sent)
        self.issued += 1
        new_refresh = f"refresh-{self.issued}"
        self.valid.add(new_refresh)

        body = {"access": _access_token()}
        headers = {}
        if self.new_refresh_in == "body":
            body["refresh"] = new_refresh
        else:
            headers["set-cookie"] = (
                f"refresh_token={new_refresh}; HttpOnly; Secure; Path=/; SameSite=Lax"
            )
        return httpx.Response(200, json=body, headers=headers, request=request)


@pytest.mark.parametrize("new_refresh_in", ["body", "cookie"])
def test_two_refreshes_in_a_row_both_succeed(monkeypatch, new_refresh_in):
    endpoint = RotatingRefreshEndpoint("refresh-0", new_refresh_in=new_refresh_in)
    monkeypatch.setattr(httpx, "post", endpoint.post)
    auth = JWTAuth(
        token=_access_token(), refresh_token="refresh-0", refresh_url=REFRESH_URL
    )

    assert auth.refresh() is True
    assert auth.refresh() is True
    assert auth.refresh() is True
    assert endpoint.issued == 3


def test_a_response_without_a_new_refresh_token_keeps_the_old_one(monkeypatch):
    sent = []

    def post(url, json, timeout):
        sent.append(json["refresh"])
        return httpx.Response(
            200, json={"access": _access_token()}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx, "post", post)
    auth = JWTAuth(
        token=_access_token(), refresh_token="long-lived", refresh_url=REFRESH_URL
    )

    assert auth.refresh() is True
    assert auth.refresh() is True
    assert sent == ["long-lived", "long-lived"]


def test_a_local_memory_keeps_one_cloud_session_across_calls(monkeypatch, tmp_path):
    """sync() in local mode built a fresh JWTAuth from the first refresh token
    on every call, so once that token rotated every later call failed."""
    from pdm_memory import Memory

    monkeypatch.chdir(tmp_path)
    endpoint = RotatingRefreshEndpoint("refresh-0", new_refresh_in="body")
    monkeypatch.setattr(httpx, "post", endpoint.post)
    mem = Memory(
        user="u",
        token=_access_token(),
        refresh_token="refresh-0",
        cloud_url="https://api.example.test",
    )

    assert mem._get_cloud_driver(None, None)._auth.refresh() is True
    assert mem._get_cloud_driver(None, None)._auth.refresh() is True


def test_explicit_credentials_are_used_after_a_session_is_kept(monkeypatch, tmp_path):
    """The kept session belongs to the Memory's own credentials. A call that
    names another account or server must not be sent through it."""
    from pdm_memory import Memory

    monkeypatch.chdir(tmp_path)
    mem = Memory(
        user="u",
        token=_access_token(),
        refresh_token="refresh-0",
        cloud_url="https://api.example.test",
    )
    kept = mem._get_cloud_driver(None, None)

    other = mem._get_cloud_driver("https://other.example.test", "other-token")

    assert other is not kept
    assert other._auth.token == "other-token"
    assert mem._get_cloud_driver(None, None) is kept
