import itertools

import pytest

from faraday_compute.mlx_choices import _compile, choice_samplers


class Characters:
    all_special_ids = [91]

    def encode(self, word, *, add_special_tokens):
        assert not add_special_tokens
        return [ord(ch) for ch in word]

    def decode(self, ids):
        return "".join(chr(i) for i in ids)


def compile_words(words, cap=10):
    return _compile(Characters(), words, {1, 2}, 128, cap)


def test_prefix_labels_and_shared_spelling():
    tokens, transitions = compile_words(("a", "as", "ask", "at", "book", "box"))
    assert set(tokens[0]) == {97, 98}

    # Walk the actual rectangular lookup tables including duplicate padding.
    def visit(state, prefix):
        for token, after in sorted(set(zip(tokens[state], transitions[state], strict=True))):
            if token in {1, 2}:
                assert after == 1
                yield prefix
            else:
                yield from visit(after, prefix + chr(token))

    assert set(visit(0, "")) == {"a", "as", "ask", "at", "book", "box"}
    assert set(tokens[1]) == {1, 2}
    assert set(transitions[1]) == {1}


@pytest.mark.parametrize(
    "words",
    [
        (),
        ("only",),
        ("same", "same"),
        ("yes", ""),
        ("x", " "),
        ("a", "a\tb"),
        ("a", "x "),
        ("1", "["),
        ("a", "ü"),
        ("a", "x" * 129),
        tuple(str(i) for i in range(257)),
    ],
)
def test_invalid_choices(words):
    with pytest.raises(ValueError):
        compile_words(words, 150)


def test_enforce_space_for_stop_and_reject_huge_automata():
    compile_words(("red", "blue"), 5)
    with pytest.raises(ValueError, match="leave space"):
        compile_words(("red", "blue"), 4)
    many = tuple(chr(i) + "a" * 30 for i in range(33, 90))
    with pytest.raises(ValueError, match="too large"):
        compile_words(many, 40)


def test_not_round_trip():
    tok = Characters()
    tok.decode = lambda ids: "other"
    with pytest.raises(ValueError, match="round-trip"):
        _compile(tok, ("yes", "no"), {1, 2}, 128, 4)


@pytest.mark.parametrize("labels", [False, [], [["a", "b"]], [(1, 2)], ["yes"], [None, None]])
def test_one_optional_tuple_per_row(labels):
    with pytest.raises(ValueError):
        choice_samplers(None, Characters(), labels, [0], {1, 2}, 128, 8)


def test_table_encodes_all_and_only_paths():
    # Independent legal successors at each reachable prefix.
    for words in itertools.combinations(("a", "ab", "ba", "ba0", "b", "abc", "AC"), 4):
        matrix, transitions = compile_words(words)
        for word in words:
            state = 0
            for n in range(len(word) + 1):
                legal = set()
                for other in words:
                    if other == word[:n]:
                        legal.update({1, 2})
                    elif other.startswith(word[:n]):
                        legal.add(ord(other[n]))
                assert set(matrix[state]) == legal
                if n < len(word):
                    state = transitions[state][matrix[state].index(ord(word[n]))]


def test_sampler_state_follows_initial_row_across_batch_changes():
    mx = pytest.importorskip("mlx.core")
    options = ("a", "ab", "at", "t")
    a, free, b = choice_samplers(
        mx, Characters(), [options, options, None], [1, 2, 0], {1, 2}, 128, 5
    )
    assert free is None
    assert a is not b and a.tokens is b.tokens

    def pick(sampler, wanted):
        p = [0.0] * 128
        p[ord("z")] = 200.0  # Always invalid.
        p[wanted] = 100.0
        return sampler(mx.array([p])).item()

    assert pick(a, 97) == 97
    assert pick(b, 116) == 116
    assert pick(b, 1) == 1
    assert pick(a, 98) == 98
    assert pick(b, 2) == 2
    assert pick(a, 2) == 2
