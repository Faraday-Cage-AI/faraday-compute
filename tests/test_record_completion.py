import json

import pytest

from faraday_compute.record_completion import parse_record
from faraday_compute.scalar_completion import ScalarFormat

FIELDS = {
    "id": "text",
    "quantity": ScalarFormat("integer"),
    "phase": ScalarFormat("choice", ("Open", "Closed")),
    "due": ScalarFormat("date"),
}
EXPECTED = {"id": "A-47", "quantity": 25, "phase": "Closed", "due": "2028-02-29"}
RAW = json.dumps(EXPECTED)
FENCE = chr(96) * 3
BLOCK = f"{FENCE}json\n{RAW}\n{FENCE}"


@pytest.mark.parametrize(
    "text",
    [
        RAW,
        "\n\n" + RAW,
        json.dumps(dict(EXPECTED, quantity="25", phase="CLOSED")),
        json.dumps(dict(reversed(list(EXPECTED.items())))),
        BLOCK,
        "Here are the fields.\n" + BLOCK,
        "Answer\n\n" + BLOCK.replace("json", "JSON").replace("\n", "\r\n"),
        BLOCK.replace("json", ""),
    ],
)
def test_read_record(text):
    assert parse_record(text, fields=FIELDS, finish="stop") == EXPECTED


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "   ",
        " " * 16385 + RAW,
        "{}",
        RAW + RAW,
        json.dumps([EXPECTED]),
        RAW.replace('"id":', '"id": "A-47", "id":'),
        RAW.replace('"id":', '"i\\u0064": "A-47", "id":'),
        "Answer: " + RAW,
        "<think>discard</think>\n" + BLOCK,
        RAW + "\n" + BLOCK,
        BLOCK + "\n" + BLOCK,
        BLOCK + "\ntrailing",
        BLOCK.replace("json", "python"),
        BLOCK[:-1],
        BLOCK.replace("json\n", "json"),
        BLOCK.replace("\n" + FENCE, FENCE),
        json.dumps(dict(EXPECTED, extra="unexpected")),
        json.dumps({"quantity": 25}),
        "[" * 2000 + "]" * 2000,
    ],
)
def test_no_partial_ambiguous_or_malformed_answers(text):
    assert parse_record(text, fields=FIELDS, finish="stop") is None


@pytest.mark.parametrize("finish", ["length", "error", "cancelled", "", None])
def test_reject_truncated_even_if_parseable(finish):
    assert parse_record(RAW, fields=FIELDS, finish=finish) is None


@pytest.mark.parametrize(
    "field, value",
    [
        ("quantity", True),
        ("quantity", 25.0),
        ("quantity", "25.0"),
        ("quantity", None),
        ("quantity", 10**18),
        ("quantity", "0025"),
        ("quantity", "Answer: 25"),
        ("quantity", {"count": 25}),
        ("quantity", "**25**"),
        ("quantity", float("nan")),
        ("quantity", float("inf")),
        ("id", ""),
        ("id", 47),
        ("id", "   "),
        ("id", "\ud800"),
        ("phase", True),
        ("phase", "done"),
        ("phase", ["Closed"]),
        ("due", "2027-02-29"),
        ("due", " 2028-02-29"),
    ],
)
def test_bad_field_invalidates_whole_prediction(field, value):
    text = json.dumps({**EXPECTED, field: value})
    assert parse_record(text, fields=FIELDS, finish="stop") is None


@pytest.mark.parametrize(
    "fields",
    [
        None,
        {},
        [],
        {"": "text"},
        {"   ": "text"},
        {3: "text"},
        {"k": "integer"},
        {"k": None},
        {str(i): "text" for i in range(129)},
    ],
)
def test_schema_errors_are_exceptions(fields):
    with pytest.raises(ValueError, match="Declare"):
        parse_record(RAW, finish="stop", fields=fields)


def test_preserve_string_and_normalize_integer_without_markdown_extraction():
    payload = {"name": "Référence 0025", "change": "-14"}
    parsed = parse_record(
        json.dumps(payload),
        fields={"change": ScalarFormat("integer"), "name": "text"},
        finish="stop",
    )
    assert parsed == {"name": "Référence 0025", "change": -14}
    choice = ScalarFormat("choice", ("Y", "N"))
    assert choice.match_literal("y") == "Y"
    assert choice.match_literal(True) is None
    assert choice.match_literal("Answer: Y") is None


@pytest.mark.parametrize("fenced", [False, True])
@pytest.mark.parametrize("note", ["Use " + FENCE + " here", "<think>", "</think>", "a { } b"])
def test_keep_literal_markers_in_text_fields(note, fenced):
    payload = {"note": note}
    text = json.dumps(payload)
    if fenced:
        text = f"Answer\n{FENCE}json\n{text}\n{FENCE}"
    assert parse_record(text, fields={"note": "text"}, finish="stop") == payload
