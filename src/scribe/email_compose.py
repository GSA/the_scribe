"""Compose RFC 5322 messages and detect CUI markings (pure functions, no I/O).

The marking detector is a fail-closed heuristic over banner and portion-marking text. It reports marking *kinds*,
never matched text, so results are safe to show and audit.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from email.message import EmailMessage

from scribe.constants import EMAIL_BODY_MAX_BYTES, EMAIL_SUBJECT_MAX_CHARS
from scribe.errors import GateError

_MARKINGS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("cui", re.compile(r"\bcui\b")),
    ("controlled-unclassified-information", re.compile(r"\bcontrolled\s+unclassified\s+information\b")),
    # Banner lines such as `CONTROLLED//SP-PRVCY`, or a line holding only the word; never the word in a sentence.
    ("controlled", re.compile(r"\bcontrolled\s*//|\(controlled\)|^[\s(\[]*controlled[\s)\]]*$", re.MULTILINE)),
    ("fouo", re.compile(r"\bfouo\b|\bfor\s+official\s+use\s+only\b")),
    ("sbu", re.compile(r"\bsbu\b|\bsensitive\s+but\s+unclassified\b")),
)
_FORBIDDEN_HEADER_CHARS = re.compile(r"[\r\n\x00]")


def _normalize(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text)
    stripped = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")  # zero-width and bidi controls
    return stripped.casefold()


def cui_markings(*texts: str) -> list[str]:
    """Return the sorted kinds of CUI/handling markings found in any of `texts`."""
    found: set[str] = set()
    for text in texts:
        normalized = _normalize(text)
        found.update(kind for kind, pattern in _MARKINGS if pattern.search(normalized))
    return sorted(found)


@dataclass(frozen=True)
class MessageSpec:
    to: tuple[str, ...]
    subject: str
    body: str
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()

    @property
    def recipients(self) -> tuple[str, ...]:
        return (*self.to, *self.cc, *self.bcc)


def build_mime(spec: MessageSpec) -> bytes:
    """Serialize a plain-text UTF-8 message. Refuses header injection and oversized or incomplete input."""
    if not spec.to:
        raise GateError("At least one --to recipient is required")
    if not spec.subject.strip():
        raise GateError("A subject is required")
    if len(spec.subject) > EMAIL_SUBJECT_MAX_CHARS:
        raise GateError(f"Subject is longer than {EMAIL_SUBJECT_MAX_CHARS} characters")
    if len(spec.body.encode("utf-8")) > EMAIL_BODY_MAX_BYTES:
        raise GateError(f"Message body is larger than {EMAIL_BODY_MAX_BYTES} bytes")
    for value in (spec.subject, *spec.recipients):
        if _FORBIDDEN_HEADER_CHARS.search(value):
            raise GateError("Headers must not contain line breaks or NUL")
    message = EmailMessage()
    message["To"] = ", ".join(spec.to)
    if spec.cc:
        message["Cc"] = ", ".join(spec.cc)
    if spec.bcc:
        message["Bcc"] = ", ".join(spec.bcc)
    message["Subject"] = spec.subject
    message.set_content(spec.body, charset="utf-8")
    return message.as_bytes()
