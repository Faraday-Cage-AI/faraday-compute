"""Read a requested scalar from a completed reply without a second model call."""

import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

_ANSWER = re.compile(r"\b(?:final\s+)?answer\s*:", re.IGNORECASE | re.ASCII)
_WORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,79}", re.ASCII)
_NUMBER = re.compile(r"0|-?[1-9][0-9]{0,17}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _unwrap(text: str) -> str:
    if text.endswith("."):
        text = text[:-1]
    for start, end in (
        ("**", "**"),
        (chr(96), chr(96)),
        ("$$", "$$"),
        ("$", "$"),
        ("\\boxed{", "}"),
    ):
        if text.startswith(start) and text.endswith(end) and len(text) > len(start) + len(end):
            text = text[len(start) : -len(end)].strip()
    return text


def _candidate(text: str) -> str:
    # Match whole values. Never hunt for an arbitrary number in the explanation.
    text = text.strip()
    if not text or "<think>" in text or "</think>" in text:
        return ""
    markers = list(_ANSWER.finditer(text))
    if len(markers) > 1:
        return ""
    if markers:
        marker = markers[0]
        prefix = text[: marker.start()].rsplit("\n", 1)[-1].lstrip()
        if not re.fullmatch(r"(?:#{1,6}\s+)?(?:✅\s*)?(?:\*\*)?", prefix):
            return ""
        tail = text[marker.end() :].strip()
        if prefix.endswith("**"):
            if tail.startswith("**"):
                tail = tail[2:].strip()
            elif tail.removesuffix(".").endswith("**"):
                tail = tail.removesuffix(".")[:-2].strip()
            else:
                return ""
        return _unwrap(tail)
    if "\n" in text:
        last = text.rsplit("\n", 1)[-1].strip()
        bold = last.startswith("**") and last.removesuffix(".").endswith("**")
        if not bold and not text.endswith("\n\n" + last):
            return ""
        return _unwrap(last)
    return _unwrap(text)


@dataclass(frozen=True, slots=True)
class ScalarFormat:
    """Declare a response type or the entire allowed choice set before generation.

    No access to prompts or reference answers. Choice matching ignores ASCII case
    and returns the caller's spelling. The output is still an untrusted prediction.
    """

    kind: Literal["integer", "date", "choice"]
    choices: tuple[str, ...] = ()

    def __post_init__(self):
        if (
            type(self.kind) is not str
            or self.kind not in ("integer", "date", "choice")
            or type(self.choices) is not tuple
        ):
            raise ValueError("Expected integer, date or choice with a tuple of choices")
        if self.kind != "choice":
            if self.choices:
                raise ValueError("Only choice formats can supply choices")
            return
        if (
            not 2 <= len(self.choices) <= 256
            or any(
                type(c) is not str or c != c.strip() or not _WORDS.fullmatch(c)
                for c in self.choices
            )
            or len({c.lower() for c in self.choices}) != len(self.choices)
        ):
            raise ValueError("Supply 2 to 256 distinct ASCII labels, ignoring case")

    def parse(self, text: str, *, finish: str) -> str | None:
        """Return the declared scalar or None. Count None as a miss when grading."""
        if finish != "stop" or type(text) is not str or len(text) > 16384:
            return None
        text = text.replace("\r\n", "\n").strip()
        value = self.match_literal(_candidate(text))
        if value is not None and "\n" in text and not _ANSWER.search(text):
            previous = text.split("\n")[:-1]
            if any(
                self.match_literal(_unwrap(line.strip())) not in (None, value) for line in previous
            ):
                return None
        return value

    def match_literal(self, value: str) -> str | None:
        """Check an entire field without extracting prose or stripping Markdown."""
        if type(value) is not str:
            return None
        if self.kind == "integer":
            return value if _NUMBER.fullmatch(value) else None
        if self.kind == "date":
            if not _DATE.fullmatch(value):
                return None
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                return None
        if not value.isascii():
            return None
        return next((c for c in self.choices if c.lower() == value.lower()), None)
