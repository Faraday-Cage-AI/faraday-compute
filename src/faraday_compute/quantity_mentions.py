"""Suggest ordered quantities in short records from the words around reviewed numbers."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import permutations

_TOKEN = re.compile(r"[A-Za-z]+|[0-9]+|[@+]|[;|~\r\n]|(?<!\.)\.(?!\.)")
_UNSUPPORTED = re.compile(
    r"[^\x20-\x7e\t\r\n]|[A-Za-z_./$%+\-]\d|\d[A-Za-z_/$%+\-]|\d[.,:]\d|[-+]\s+\d"
)


@dataclass(frozen=True, slots=True)
class ReviewedMentions:
    """Positions are one-based, in target order, including skipped numbers in the count."""

    text: str = field(repr=False)
    positions: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class MentionSuggestion:
    """An unapproved choice. The score gap is not a probability."""

    positions: tuple[int, ...]
    values: tuple[int, ...] = field(repr=False)
    score_gap: float


def _parse(text):
    if (
        type(text) is not str
        or not 1 <= len(text) <= 2048
        or not text.isascii()
        or _UNSUPPORTED.search(text)
    ):
        raise ValueError("Expected a short ASCII record with unsigned whole numbers")
    # A number can start a new field or sentence. Keep each word window
    # inside it, ignoring runs of dots used to align labels and values.
    tokens = ["" if term in ";|~\r\n." else term for term in _TOKEN.findall(text.lower())]
    indices = [i for i, t in enumerate(tokens) if t.isdigit()]
    if not 2 <= len(indices) <= 12:
        raise ValueError("Expected 2 to 12 numbers in the record")
    values = []
    for i in indices:
        if len(tokens[i]) > 10 or int(tokens[i]) > 10**9:
            raise ValueError("Quantity exceeds one billion")
        values.append(int(tokens[i]))
        tokens[i] = ""
    # Numbers and field boundaries both stop the window.
    contexts = []
    for i in indices:
        left = tuple(reversed(tokens[max(0, i - 4) : i]))
        right = tuple(tokens[i + 1 : i + 4])
        contexts.append(
            tuple(side[: side.index("")] if "" in side else side for side in (left, right))
        )
    return values, tuple(contexts)


def _features(context):
    # In label-first records nearer words carry more weight. Word pairs separate
    # similar labels, and three-character substrings tolerate inflection.
    weights = {}
    for side, words, decay in (
        (-1, context[0], (1, 0.82, 0.58, 0.32)),
        (1, context[1], (0.5, 0.37, 0.24)),
    ):
        for i, word in enumerate(words):
            weight = decay[i]
            weights.setdefault((side, word), weight)
            weights[side * (i + 1), word, "distance"] = 0.65 * weight
            if i:
                weights[side, "pair", words[i - 1], word] = weight
            if len(word) >= 4:
                part = 0.46 * weight / math.sqrt(len(word) - 2)
                for j in range(len(word) - 2):
                    key = (side, word[j : j + 3], "part")
                    weights[key] = max(weights.get(key, 0), part)
    norm = math.sqrt(sum(w * w for w in weights.values())) or 1
    return {key: w / norm for key, w in weights.items()}


class QuantityMentionIndex:
    """One in-memory index per authorized source, workflow and version.

    Remove IDs and normalize units before indexing. Supply 2 or 3 roles in
    the same order for every review. Unselected numbers are distractors.
    The index contains words from the examples and must stay private.
    """

    def __init__(self, reviews: list[ReviewedMentions]):
        if type(reviews) is not list or not 1 <= len(reviews) <= 512:
            raise ValueError("Expected 1 to 512 reviewed examples")
        self._arity = None
        self._roles = []
        postings = defaultdict(list)
        seen = set()
        selections = {}
        for review in reviews:
            if type(review) is not ReviewedMentions:
                raise ValueError("Expected reviewed number positions")
            _, contexts = _parse(review.text)
            p = review.positions
            if (
                type(p) is not tuple
                or len(p) not in (2, 3)
                or self._arity not in (None, len(p))
                or any(type(i) is not int or not 1 <= i <= len(contexts) for i in p)
                or len(set(p)) != len(p)
            ):
                raise ValueError(
                    "Expected distinct one-based positions for the same two or three roles"
                )
            self._arity = len(p)
            if selections.setdefault(contexts, p) != p:
                raise ValueError("Conflicting reviews for the same word windows")
            for i, context in enumerate(contexts, 1):
                role = p.index(i) if i in p else self._arity
                if (context, role) in seen:
                    continue
                seen.add((context, role))
                index = len(self._roles)
                self._roles.append(role)
                for term, value in _features(context).items():
                    postings[term].append((index, value))
        self._postings = dict(postings)

    def _scores(self, context):
        matches = defaultdict(float)
        for term, weight in _features(context).items():
            for index, value in self._postings.get(term, ()):
                matches[index] += weight * value
        best = [0.0] * (self._arity + 1)
        for index, score in matches.items():
            role = self._roles[index]
            best[role] = max(best[role], score)
        return best

    def _assignment(self, contexts, cache):
        if len(contexts) < self._arity:
            return None
        scores = []
        for context in contexts:
            if context not in cache:
                cache[context] = self._scores(context)
            scores.append(cache[context])
        # Assign distinct positions jointly. A frequently ignored number needs
        # more supporting evidence than one selected consistently in past work.
        first = second = -math.inf
        winner = None
        for indices in permutations(range(len(scores)), self._arity):
            score = sum(scores[i][k] - scores[i][-1] for k, i in enumerate(indices))
            if score > first:
                second, first, winner = first, score, indices
            elif score > second:
                second = score
        if (
            winner is None
            or first - second <= 1e-7
            or any(scores[i][k] == 0 for k, i in enumerate(winner))
        ):
            return None
        return winner, first - second

    def suggest(self, text: str) -> MentionSuggestion | None:
        """Return no suggestion for a tie or a role without matching evidence."""
        return self.suggest_many([text])[0]

    def suggest_many(self, texts: list[str]) -> list[MentionSuggestion | None]:
        """Share scores for identical word windows only during this file."""
        if type(texts) is not list or not 1 <= len(texts) <= 1024:
            raise ValueError("Expected one file of 1 to 1024 records")
        scores = {}
        assignments = {}
        results = []
        for text in texts:
            values, contexts = _parse(text)
            if contexts not in assignments:
                assignments[contexts] = self._assignment(contexts, scores)
            choice = assignments[contexts]
            if choice is None:
                results.append(None)
                continue
            # Identical wording can share positions. Always read the numbers anew.
            indices, gap = choice
            results.append(
                MentionSuggestion(
                    tuple(i + 1 for i in indices),
                    tuple(values[i] for i in indices),
                    gap,
                )
            )
        return results
