import pytest

from faraday_compute.scalar_completion import ScalarFormat


@pytest.mark.parametrize(
    ("output", "value"),
    [
        ("0", "0"),
        ("-13", "-13"),
        ("**3**.", "3"),
        ("I combined the quantities.\n\n42", "42"),
        ("An intermediate value is 27.\n**Answer: 31**", "31"),
        ("### Final Answer:\n$$\n\\boxed{406}\n$$", "406"),
        ("### ✅ Answer: **4**", "4"),
        ("**Answer:** \x6012\x60", "12"),
        ("Two explanations.\r\n**1**\r\n**1**", "1"),
    ],
)
def test_integer_completion(output, value):
    assert ScalarFormat("integer").parse(output, finish="stop") == value


@pytest.mark.parametrize(
    "output",
    [
        "",
        "01",
        "-0",
        "1" * 19,
        "1.0",
        "٣",
        "1 unit",
        "### Final Answer: 2 or 3",
        "Final answer: 12\nMore text",
        "Previous answer: 22",
        "Answer: 1\nFinal answer: 2",
        "2\n\n3",
        "**1**\n**2**",
        "The remaining count is 6.",
        "Final answer: 1**2",
        "Answer: 1$2",
        "Answer: \x601\x602",
        "<think>Answer: 2",
        "<think>2</think>\n\n17",
        "x" * 16384 + "\n\n1",
        None,
    ],
)
def test_does_not_guess_from_partial_or_ambiguous_text(output):
    assert ScalarFormat("integer").parse(output, finish="stop") is None


def test_requires_finished_generation():
    value = ScalarFormat("date")
    for reason in ("error", "length", "aborted", None):
        assert value.parse("2028-02-29", finish=reason) is None
    assert value.parse("2028-02-29", finish="stop") == "2028-02-29"
    for invalid in ("2027-02-29", "20280101", "2027-2-1", "2027-02-01T00:00"):
        assert value.parse(invalid, finish="stop") is None


def test_choice_uses_declared_spelling_and_requires_a_whole_label():
    value = ScalarFormat("choice", ("Oak", "Oak Park", "Hill"))
    assert value.parse("**Answer: OAK PARK**", finish="stop") == "Oak Park"
    assert value.parse("I counted four.\n\nhill", finish="stop") == "Hill"
    for invalid in ("unknown", "Oak Park or Hill", "the answer is Oak", "Oak\n\nHill"):
        assert value.parse(invalid, finish="stop") is None


@pytest.mark.parametrize(
    "choices",
    [
        (),
        ("yes",),
        ("a", "A"),
        ("ok", 1),
        ("Y", "N\n"),
        ("a", "a "),
        ("a", "〇"),
        ("a", "x" * 81),
        tuple(map(str, range(257))),
        ["one", "two"],
    ],
)
def test_reject_invalid_choice_sets(choices):
    with pytest.raises(ValueError):
        ScalarFormat("choice", choices)


def test_types_are_explicit():
    with pytest.raises(ValueError):
        ScalarFormat("string")
    with pytest.raises(ValueError):
        ScalarFormat("date", ("yes", "no"))
