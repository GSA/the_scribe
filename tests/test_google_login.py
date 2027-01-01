from __future__ import annotations

import base64
import hashlib
import socket
import threading
import urllib.parse
import urllib.request

from google_fakes import FakeTransport, json_response
from support import TempDirTestCase

from scribe.errors import ConfigError
from scribe.google_http import GoogleApiError
from scribe.google_login import google_login, resolve_scopes

MODIFY = "https://www.googleapis.com/auth/gmail.modify"
COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
READONLY = "https://www.googleapis.com/auth/gmail.readonly"


class FakeBrowser:
    """Plays the user: follows the consent URL's redirect to the loopback server from a helper thread."""

    def __init__(self, **callback: str) -> None:
        self.callback = callback
        self.url = ""
        self.params: dict[str, str] = {}
        self.threads: list[threading.Thread] = []

    def __call__(self, url: str) -> bool:
        self.url = url
        self.params = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()}
        extra = {"state": self.params["state"], **self.callback}
        target = self.params["redirect_uri"] + "?" + urllib.parse.urlencode(extra)

        def visit() -> None:
            try:
                urllib.request.urlopen(target, timeout=5).read()  # noqa: S310 - loopback test server
            except OSError:
                pass

        thread = threading.Thread(target=visit)
        thread.start()
        self.threads.append(thread)
        return True

    def join(self) -> None:
        for thread in self.threads:
            thread.join(5)


def token_ok(**over):
    payload = {"access_token": "synthetic-access", "refresh_token": "synthetic-refresh", "scope": MODIFY}
    payload.update(over)
    return json_response(200, payload)


class GoogleLoginTests(TempDirTestCase):
    def login(self, browser, transport, scopes=(MODIFY,), **kw):
        try:
            return google_login(
                "synthetic-client.apps.example.org", "synthetic-secret", scopes, transport, browser, **kw
            )
        finally:
            browser.join()

    def test_flow_uses_pkce_loopback_and_returns_credentials_payload(self) -> None:
        browser = FakeBrowser(code="synthetic-code")
        transport = FakeTransport(token_ok())
        creds = self.login(browser, transport)
        self.assertEqual(creds["schema"], "scribe.google-credentials/v1")
        self.assertEqual((creds["refresh_token"], creds["scopes"]), ("synthetic-refresh", [MODIFY]))
        p = browser.params
        self.assertTrue(p["redirect_uri"].startswith("http://127.0.0.1:"))
        self.assertEqual((p["code_challenge_method"], p["scope"], p["access_type"]), ("S256", MODIFY, "offline"))
        form = dict(urllib.parse.parse_qsl(transport.requests[0].body.decode()))
        digest = hashlib.sha256(form["code_verifier"].encode()).digest()
        self.assertEqual(base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), p["code_challenge"])
        self.assertEqual((form["code"], form["redirect_uri"]), ("synthetic-code", p["redirect_uri"]))

    def test_denied_consent_and_missing_refresh_token_fail_without_secrets(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            self.login(FakeBrowser(error="access_denied"), FakeTransport())
        self.assertIn("access_denied", str(caught.exception))
        with self.assertRaises(ConfigError):
            self.login(FakeBrowser(code="c"), FakeTransport(token_ok(refresh_token="")))
        with self.assertRaises(GoogleApiError) as caught:
            self.login(FakeBrowser(code="c"), FakeTransport(json_response(400, {"error": "invalid_grant"})))
        self.assertEqual(caught.exception.reason, "invalid_grant")

    def test_scopes_narrowed_by_google_are_recorded_as_granted(self) -> None:
        creds = self.login(FakeBrowser(code="c"), FakeTransport(token_ok(scope=COMPOSE)), scopes=(MODIFY, COMPOSE))
        self.assertEqual(creds["scopes"], [COMPOSE])
        with self.assertRaises(ConfigError):
            self.login(FakeBrowser(code="c"), FakeTransport(token_ok(scope=READONLY)))

    def test_read_only_scopes_are_refused_before_any_browser_step(self) -> None:
        with self.assertRaises(ConfigError):
            resolve_scopes([READONLY])
        self.assertEqual(resolve_scopes(["compose", "modify", COMPOSE]), (COMPOSE, MODIFY))
        self.assertEqual(resolve_scopes(None), (MODIFY,))

    def test_idle_connection_does_not_block_the_real_callback(self) -> None:
        idle: list[socket.socket] = []

        class IdleThenCallback(FakeBrowser):
            def __call__(self, url: str) -> bool:
                port = int(
                    urllib.parse.urlsplit(
                        urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["redirect_uri"][0]
                    ).port
                )
                idle.append(socket.create_connection(("127.0.0.1", port), timeout=5))
                return super().__call__(url)

        browser = IdleThenCallback(code="synthetic-code")
        try:
            creds = self.login(browser, FakeTransport(token_ok()))
        finally:
            for sock in idle:
                sock.close()
        self.assertEqual(creds["refresh_token"], "synthetic-refresh")

    def test_times_out_when_nobody_signs_in(self) -> None:
        ticks = iter(range(0, 1000, 10))
        with self.assertRaises(ConfigError):
            google_login("c", "s", [MODIFY], FakeTransport(), lambda _u: True, timeout=5, clock=lambda: next(ticks))
