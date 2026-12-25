"""One explicit shipment worksheet per request. Never infer missing values."""

import csv
import io
import json
import re

from .local_lora.orders import HEADER, Order, parse

IMPORT_POLICY = "qa-stock-import-v1"
ALIASES = {
    "order": "order",
    "order qty": "order",
    "order quantity": "order",
    "stock": "stock",
    "on hand": "stock",
    "reserved": "reserved",
    "reserved qty": "reserved",
    "qa": "qa",
    "qa grade": "qa",
}
UNITS = re.compile(r"(?:[0-9]{1,9}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})")


def _pairs(text):
    if text.startswith("{"):
        # Preserve duplicate keys through canonicalization.
        pairs = json.loads(text, object_pairs_hook=tuple)
        if type(pairs) is not tuple:
            raise ValueError
        return pairs
    lines = text.splitlines()
    if (
        len(lines) == 2
        and not re.search(r"[|;:=0-9]", lines[0])
        and ("\t" in lines[0] or "," in lines[0])
    ):
        delim = "\t" if "\t" in lines[0] else ","
        keys, values = csv.reader(
            io.StringIO(text), delimiter=delim, strict=True, skipinitialspace=True
        )
        return list(zip(keys, values, strict=True))
    parts = re.split(r"[|;\n]", text)
    return [re.split(r"\s*[:=]\s*|\s+(?=[0-9A-Za-z,]+$)", p.strip(), maxsplit=1) for p in parts]


def parse_import(text: str) -> Order | None:
    """Read four explicit fields. Accept only unambiguous US integer grouping."""
    if not isinstance(text, str) or len(text) > 1024 or not text.isascii():
        return None
    if text.startswith(HEADER):
        return parse(text)
    if any(c not in "\t\r\n" and not c.isprintable() for c in text):
        return None
    try:
        fields = {}
        for key, raw in _pairs(text.strip().replace("\r\n", "\n")):
            if not key.isascii() or not key.isprintable():
                return None
            key = ALIASES[" ".join(key.lower().replace("_", " ").split())]
            if key in fields or type(raw) not in (str, int):
                return None
            value = str(raw).strip(" \t")
            if key == "qa":
                if not re.fullmatch("[a-zA-Z]", value):
                    return None
                fields[key] = value.upper()
            else:
                if not UNITS.fullmatch(value):
                    return None
                fields[key] = int(value.replace(",", ""))
        return Order(**fields) if len(fields) == 4 else None
    except (KeyError, ValueError, csv.Error, RecursionError):
        return None
