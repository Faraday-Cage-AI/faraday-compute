"""Read a declared, flat JSON record from a finished model response."""

import json
from typing import Literal

from .scalar_completion import ScalarFormat

_FENCE = chr(96) * 3


def _payload(raw: str) -> str | None:
    raw = raw.replace("\r\n", "\n").strip()
    if raw.startswith("{") or _FENCE not in raw:
        return raw
    if not raw.endswith(_FENCE):
        return None
    prefix, _, block = raw.removesuffix(_FENCE).partition(_FENCE)
    # Check wrappers only outside the JSON. Code and tags can be literal field text.
    if "<think>" in prefix or "</think>" in prefix:
        return None
    if "{" in prefix or "}" in prefix or prefix.rpartition("\n")[2].strip(" \t"):
        return None
    header, _, body = block.partition("\n")
    body, sep, indent = body.rpartition("\n")
    if header.rstrip(" \t").lower() not in ("", "json") or not sep or indent.strip(" \t"):
        return None
    return body


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON object key")
    return obj


def parse_record(
    text: str,
    *,
    finish: str,
    fields: dict[str, ScalarFormat | Literal["text"]],
) -> dict[str, int | str] | None:
    """Return every requested field together, or None on an invalid response.

    Use one declaration for every model in a comparison. The parser does
    no calculations or retries. Treat the result as an untrusted prediction.
    """
    if (
        type(fields) is not dict
        or not 1 <= len(fields) <= 128
        or any(
            type(k) is not str
            or not k.strip()
            or not (isinstance(v, ScalarFormat) or (type(v) is str and v == "text"))
            for k, v in fields.items()
        )
    ):
        raise ValueError("Declare 1 to 128 named text or scalar fields")
    if type(finish) is not str or finish != "stop" or type(text) is not str or len(text) > 16384:
        return None
    raw = _payload(text)
    if not raw:
        return None
    try:
        record = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return None
    if type(record) is not dict or record.keys() != fields.keys():
        return None
    result: dict[str, int | str] = {}
    for name, spec in fields.items():
        value = record[name]
        if isinstance(spec, ScalarFormat) and spec.kind == "integer" and type(value) is int:
            value = str(value)
        if type(value) is not str or not value.strip():
            return None
        if isinstance(spec, ScalarFormat):
            parsed = spec.match_literal(value)
            if parsed is None:
                return None
            result[name] = int(parsed) if spec.kind == "integer" else parsed
        else:
            # Escaped lone surrogates pass json.loads but cannot be sent as UTF-8.
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                return None
            result[name] = value
    return result
