from __future__ import annotations

import json
import os
import unittest.mock

from google_fakes import FakeTransport, json_response, token_response
from support import TempDirTestCase

from scribe.errors import ConfigError
from scribe.google_http import GoogleApiError, HttpRequest, UrllibTransport, _NoRedirect
from scribe.google_oauth import (
    GOOGLE_TOKEN_URI,
    AccessTokenProvider,
    load_google_credentials,
)

COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
READONLY = "https://www.googleapis.com/auth/gmail.readonly"


def credentials_payload(**over):
    payload = {
        "schema": "scribe.google-credentials/v1",
        "client_id": "synthetic-client.apps.example.org",
        "client_secret": "synthetic-client-secret",
        "refresh_token": "synthetic-refresh-token",
        "scopes": [COMPOSE],
    }
    payload.update(over)
    return payload


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class CredentialsFileTests(TempDirTestCase):
    def write(self, payload, mode=0o600):
        path = self.base / "google-write.local.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(path, mode)
        return path

    def test_loads_owner_only_file(self) -> None:
        creds = load_google_credentials(self.write(credentials_payload()))
        self.assertEqual(creds.scopes, frozenset({COMPOSE}))
        self.assertNotIn("synthetic-refresh-token", repr(creds))
        self.assertNotIn("synthetic-client-secret", repr(creds))

    def test_refuses_loose_permissions_symlinks_and_bad_content(self) -> None:
        with self.assertRaisesRegex(ConfigError, "0600"):
            load_google_credentials(self.write(credentials_payload(), mode=0o644))
        real = self.write(credentials_payload())
        link = self.base / "link.json"
        link.symlink_to(real)
        with self.assertRaises(ConfigError):
            load_google_credentials(link)
        for bad in (
            credentials_payload(schema="other/v1"),
            credentials_payload(refresh_token=""),
            credentials_payload(scopes="gmail.compose"),
            credentials_payload(token_uri="https://evil.example.org/token"),
        ):
            with self.assertRaises(ConfigError):
                load_google_credentials(self.write(bad))

    def test_refuses_read_only_scopes_so_collector_style_tokens_cannot_be_reused(self) -> None:
        with self.assertRaisesRegex(ConfigError, "write"):
            load_google_credentials(self.write(credentials_payload(scopes=[READONLY])))


class AccessTokenTests(TempDirTestCase):
    def provider(self, transport, clock=None, scopes=(COMPOSE,)):
        creds = load_google_credentials(self._creds(scopes))
        return AccessTokenProvider(creds, transport, clock=clock or Clock())

    def _creds(self, scopes):
        path = self.base / "google-write.local.json"
        path.write_text(json.dumps(credentials_payload(scopes=list(scopes))), encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def test_refreshes_once_then_caches_until_near_expiry(self) -> None:
        clock = Clock()
        transport = FakeTransport(token_response("a", 3600), token_response("b", 3600))
        provider = self.provider(transport, clock)
        self.assertEqual(provider.token((COMPOSE,)), "a")
        self.assertEqual(provider.token((COMPOSE,)), "a")
        self.assertEqual(len(transport.requests), 1)
        request = transport.requests[0]
        self.assertEqual((request.method, request.url), ("POST", GOOGLE_TOKEN_URI))
        self.assertIn(b"grant_type=refresh_token", request.body)
        clock.now += 3600
        self.assertEqual(provider.token((COMPOSE,)), "b")

    def test_invalidate_forces_a_new_token(self) -> None:
        transport = FakeTransport(token_response("a"), token_response("b"))
        provider = self.provider(transport)
        provider.token((COMPOSE,))
        provider.invalidate()
        self.assertEqual(provider.token((COMPOSE,)), "b")

    def test_required_scope_must_be_in_credentials_and_in_grant(self) -> None:
        provider = self.provider(FakeTransport(), scopes=(COMPOSE,))
        with self.assertRaisesRegex(ConfigError, "scope"):
            provider.token((MODIFY,))
        narrowed = self.provider(FakeTransport(token_response(scope="openid")), scopes=(COMPOSE,))
        with self.assertRaisesRegex(ConfigError, "scope"):
            narrowed.token((COMPOSE,))

    def test_modify_scope_satisfies_a_compose_requirement(self) -> None:
        provider = self.provider(FakeTransport(token_response("a")), scopes=(MODIFY,))
        self.assertEqual(provider.token((COMPOSE, MODIFY)), "a")

    def test_token_endpoint_failure_never_echoes_the_response_body(self) -> None:
        body = {"error": "invalid_grant", "error_description": "synthetic-refresh-token rejected"}
        provider = self.provider(FakeTransport(json_response(400, body)))
        with self.assertRaises(GoogleApiError) as caught:
            provider.token((COMPOSE,))
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(caught.exception.reason, "invalid_grant")
        self.assertNotIn("synthetic-refresh-token", str(caught.exception))


class UrllibTransportTests(TempDirTestCase):
    def test_refuses_non_https_and_foreign_hosts_before_any_network_access(self) -> None:
        transport = UrllibTransport()
        transport._opener = unittest.mock.Mock(side_effect=AssertionError("network must not be reached"))
        for url in ("http://gmail.googleapis.com/gmail/v1/x", "https://evil.example.org/gmail/v1/x"):
            with self.assertRaises(GoogleApiError) as caught:
                transport(HttpRequest("GET", url, {}, None))
            self.assertEqual(caught.exception.reason, "refused-url")

    def test_redirects_are_not_followed(self) -> None:
        handler = _NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example.org/"))
