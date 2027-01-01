from __future__ import annotations

import base64
import email.utils
import itertools
import json
import urllib.parse

from google_fakes import FakeTransport, json_response, token_response
from support import TempDirTestCase

from scribe.errors import ConfigError
from scribe.gmail_client import GmailClient, base64url_message
from scribe.google_http import GoogleApiError, HttpResponse
from scribe.google_oauth import AccessTokenProvider, GoogleCredentials

COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
MODIFY = "https://www.googleapis.com/auth/gmail.modify"


def make_client(*responses, scopes=(COMPOSE, MODIFY), sleeps=None, wall_clock=None):
    transport = FakeTransport(token_response(), *responses)
    creds = GoogleCredentials("synthetic-client", "synthetic-secret", "synthetic-refresh", frozenset(scopes))
    client = GmailClient(
        AccessTokenProvider(creds, transport),
        transport,
        sleep=(sleeps if sleeps is not None else []).append,
        wall_clock=lambda: 1_000_000.0,
    )
    return client, transport


class GmailClientTests(TempDirTestCase):
    def test_draft_create_posts_raw_message_with_bearer_token(self) -> None:
        client, transport = make_client(json_response(200, {"id": "d1", "message": {"id": "m1", "threadId": "t1"}}))
        raw = base64url_message(b"Subject: hi\r\n\r\nhello")
        result = client.create_draft(raw)
        self.assertEqual(result["id"], "d1")
        request = transport.api_requests()[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.url, "https://gmail.googleapis.com/gmail/v1/users/me/drafts")
        self.assertEqual(request.headers["Authorization"], "Bearer synthetic-access-1")
        self.assertEqual(json.loads(request.body), {"message": {"raw": raw}})
        self.assertNotIn("=", raw)
        self.assertEqual(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)), b"Subject: hi\r\n\r\nhello")

    def test_query_parameters_are_encoded_and_lists_paginate(self) -> None:
        client, transport = make_client(
            json_response(200, {"messages": [{"id": "a"}], "nextPageToken": "p2"}),
            json_response(200, {"messages": [{"id": "b"}]}),
        )
        ids = [m["id"] for m in client.iter_messages("label:demo & x", max_results=1)]
        self.assertEqual(ids, ["a", "b"])
        first, second = transport.api_requests()
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(first.url).query)["q"], ["label:demo & x"])
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(second.url).query)["pageToken"], ["p2"])

    def test_missing_scope_fails_before_any_api_call(self) -> None:
        client, transport = make_client(scopes=(COMPOSE,))
        with self.assertRaises(ConfigError):
            client.trash_message("m1")
        self.assertEqual(transport.api_requests(), [])

    def test_unauthorized_refreshes_the_token_once_and_retries(self) -> None:
        client, transport = make_client(
            json_response(401, {"error": {"message": "synthetic body"}}),
            token_response("synthetic-access-2"),
            json_response(200, {"id": "m1"}),
        )
        self.assertEqual(client.get_message("m1")["id"], "m1")
        self.assertEqual(transport.api_requests()[-1].headers["Authorization"], "Bearer synthetic-access-2")

    def test_rate_limit_retries_with_bounded_backoff_then_raises_without_body(self) -> None:
        slept: list[float] = []
        busy = json_response(429, {"error": {"errors": [{"reason": "rateLimitExceeded"}], "message": "secret body"}})
        client, transport = make_client(busy, busy, busy, sleeps=slept)
        with self.assertRaises(GoogleApiError) as caught:
            client.get_message("m1")
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(caught.exception.reason, "rateLimitExceeded")
        self.assertNotIn("secret body", str(caught.exception))
        self.assertEqual(len(transport.api_requests()), 3)
        self.assertEqual(len(slept), 2)
        self.assertTrue(all(0 <= s <= 30 for s in slept))

    def test_server_errors_do_not_retry_a_send_to_avoid_duplicates(self) -> None:
        client, transport = make_client(json_response(503, {}))
        with self.assertRaises(GoogleApiError):
            client.send_message(base64url_message(b"x"))
        self.assertEqual(len(transport.api_requests()), 1)

    def test_server_errors_retry_idempotent_reads(self) -> None:
        client, transport = make_client(json_response(503, {}), json_response(200, {"id": "m1"}))
        self.assertEqual(client.get_message("m1")["id"], "m1")
        self.assertEqual(len(transport.api_requests()), 2)

    def test_modify_trash_and_labels_use_expected_endpoints(self) -> None:
        client, transport = make_client(*(json_response(200, {"id": "m1"}) for _ in range(4)))
        client.modify_message("m1", add_labels=["Label_1"], remove_labels=["INBOX"])
        client.trash_message("m1")
        client.untrash_message("m1")
        client.create_label("Synthetic")
        urls = [r.url.removeprefix("https://gmail.googleapis.com/gmail/v1/users/me/") for r in transport.api_requests()]
        self.assertEqual(urls, ["messages/m1/modify", "messages/m1/trash", "messages/m1/untrash", "labels"])
        self.assertEqual(
            json.loads(transport.api_requests()[0].body), {"addLabelIds": ["Label_1"], "removeLabelIds": ["INBOX"]}
        )

    def test_non_json_success_and_error_bodies_are_handled(self) -> None:
        client, _ = make_client(HttpResponse(200, {}, b"not json"))
        with self.assertRaises(GoogleApiError):
            client.get_message("m1")

    def test_message_ids_are_validated_before_use_in_a_path(self) -> None:
        client, transport = make_client()
        with self.assertRaises(ValueError):
            client.get_message("../labels")
        self.assertEqual(transport.api_requests(), [])

    def test_retry_after_http_date_is_honored_and_clamped(self) -> None:
        slept: list[float] = []
        when = email.utils.formatdate(1_000_010.0, usegmt=True)
        busy = json_response(429, {}, {"Retry-After": when})
        client, _ = make_client(busy, json_response(200, {"id": "m1"}), sleeps=slept)
        client.get_message("m1")
        self.assertEqual(slept, [10.0])
        far = json_response(429, {}, {"Retry-After": email.utils.formatdate(1_900_000.0, usegmt=True)})
        client, _ = make_client(far, json_response(200, {"id": "m1"}), sleeps=slept)
        client.get_message("m1")
        self.assertEqual(slept[-1], 30)

    def test_search_that_exceeds_the_page_bound_raises_instead_of_silently_truncating(self) -> None:
        page = json_response(200, {"messages": [{"id": "a"}], "nextPageToken": "more"})
        client, _ = make_client(page)
        with self.assertRaises(GoogleApiError) as caught:
            list(client.iter_messages("label:demo", max_pages=1))
        self.assertEqual(caught.exception.reason, "pagination-limit")


class GmailClientCleanupSearchTests(TempDirTestCase):
    """The_scribe#z4mx: the shared client sends the cleanup exclusion terms verbatim and can stop paginating early."""

    def test_exclusion_terms_are_sent_verbatim_and_a_bounded_read_stops_after_one_page(self) -> None:
        client, transport = make_client(
            json_response(200, {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "p2"}),
            json_response(200, {"messages": [{"id": "c"}]}),
        )
        query = 'from:news@example.org older_than:30d -label:Cleaned -label:"Keep Forever"'
        ids = [m["id"] for m in itertools.islice(client.iter_messages(query, max_results=2), 2)]
        self.assertEqual(ids, ["a", "b"])
        requests = transport.api_requests()
        self.assertEqual(len(requests), 1)  # never fetched the second page
        sent = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[0].url).query)
        self.assertEqual(sent["q"], [query])


class CleanupSurfaceTests(TempDirTestCase):
    def test_metadata_fetch_asks_only_for_labels_date_and_from(self) -> None:
        client, transport = make_client(json_response(200, {"id": "m1", "labelIds": ["INBOX"]}))
        client.get_message_metadata("m1")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(transport.api_requests()[0].url).query)
        self.assertEqual(query["format"], ["metadata"])
        self.assertEqual(query["metadataHeaders"], ["From"])
        self.assertNotIn("snippet", query["fields"][0])
        self.assertNotIn("Subject", str(query))

    def test_batch_modify_posts_ids_and_label_deltas(self) -> None:
        client, transport = make_client(json_response(204, {}))
        client.batch_modify_messages(["a", "b"], add_labels=["L1"], remove_labels=["INBOX"])
        request = transport.api_requests()[0]
        self.assertTrue(request.url.endswith("/messages/batchModify"))
        self.assertEqual(
            json.loads(request.body), {"ids": ["a", "b"], "addLabelIds": ["L1"], "removeLabelIds": ["INBOX"]}
        )

    def test_batch_modify_rejects_empty_and_oversized_batches(self) -> None:
        client, transport = make_client()
        for ids in ([], [f"m{i}" for i in range(1001)]):
            with self.assertRaises(ValueError):
                client.batch_modify_messages(ids, add_labels=["L1"])
        self.assertEqual(transport.api_requests(), [])
