"""In-memory fake of the Confluence REST surface the writer uses. Synthetic data only; no network."""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from scribe.confluence.client import UpstreamStatus


class FakeConfluence:
    """A `Transport` that records every request. `on_read` lets a test edit a page between plan and apply."""

    def __init__(self) -> None:
        self.pages: dict[str, dict[str, Any]] = {}
        self.attachments: dict[str, dict[str, dict[str, Any]]] = {}
        self.calls: list[tuple[str, str]] = []
        self.next_id = 1000
        self.force_conflict = False

    def add_page(self, page_id: str, space: str, title: str, body: str, version: int = 1) -> None:
        self.pages[page_id] = {
            "id": page_id,
            "title": title,
            "space": {"key": space},
            "version": {"number": version},
            "body": {"storage": {"value": body, "representation": "storage"}},
        }

    def external_edit(self, page_id: str, body: str) -> None:
        page = self.pages[page_id]
        page["body"]["storage"]["value"] = body
        page["version"]["number"] += 1

    @property
    def writes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls if call[0] != "GET"]

    def request(self, method, path, *, params=None, json_body=None, data=None, content_type=None):
        self.calls.append((method, path))
        parts = [unquote(part) for part in path.split("/")[4:]]  # after /rest/api/content
        if method == "GET" and not parts:
            hits = [
                p
                for p in self.pages.values()
                if p["space"]["key"] == params["spaceKey"] and p["title"] == params["title"]
            ]
            return {"results": hits}
        if method == "POST" and not parts:
            self.next_id += 1
            page = {
                "id": str(self.next_id),
                "title": json_body["title"],
                "space": json_body["space"],
                "version": {"number": 1},
                "body": json_body["body"],
                "ancestors": json_body.get("ancestors"),
            }
            self.pages[page["id"]] = page
            return page
        page = self.pages.get(parts[0])
        if page is None:
            raise UpstreamStatus(404)
        if len(parts) == 1 and method == "GET":
            return page
        if len(parts) == 1 and method == "PUT":
            if self.force_conflict or json_body["version"]["number"] != page["version"]["number"] + 1:
                raise UpstreamStatus(409)
            page.update(
                title=json_body["title"], body=json_body["body"], version={"number": json_body["version"]["number"]}
            )
            return page
        files = self.attachments.setdefault(parts[0], {})
        if parts[1:3] == ["child", "attachment"] and method == "GET":
            return {"results": [a for a in files.values() if a["title"] == params["filename"]]}
        if parts[1:3] == ["child", "attachment"] and method == "POST":
            name = _filename(data)
            if len(parts) == 3:
                self.next_id += 1
                files[str(self.next_id)] = {
                    "id": str(self.next_id),
                    "title": name,
                    "version": {"number": 1},
                    "bytes": data,
                }
                return {"results": [files[str(self.next_id)]]}
            att = files[parts[3]]
            att["version"]["number"] += 1
            att["bytes"] = data
            return att
        raise UpstreamStatus(404)


def _filename(data: bytes) -> str:
    marker = b'filename="'
    start = data.index(marker) + len(marker)
    return data[start : data.index(b'"', start)].decode()
