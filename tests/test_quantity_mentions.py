import pytest

from faraday_compute.quantity_mentions import QuantityMentionIndex, ReviewedMentions

pytestmark = pytest.mark.benchmark


def test_numeric_positions_follow_the_review_not_the_values():
    review = ReviewedMentions("Reference 909. Ordered 12. Sent 12.", (2, 3))
    index = QuantityMentionIndex([review])
    proposed = index.suggest("Reference 35. Ordered 100. Sent 0.")
    assert proposed.positions == (2, 3)
    assert proposed.values == (100, 0)
    assert proposed.score_gap > 0
    assert "Ordered" not in repr(review) and "909" not in repr(review)
    assert "values=" not in repr(proposed)


def test_batch_reuses_context_only_and_restores_every_record(monkeypatch):
    index = QuantityMentionIndex(
        [ReviewedMentions("Target 20. Cartons 2. Per carton 7. Old estimate 16.", (1, 2, 3))]
    )
    items = [
        "Target 120. Cartons 10. Per carton 8. Old estimate 800.",
        "Target 7. Cartons 1. Per carton 6. Old estimate 100.",
    ]
    expected = [index.suggest(s) for s in items]
    seen = []
    score = index._scores

    def inspect(context):
        seen.append(context)
        return score(context)

    monkeypatch.setattr(index, "_scores", inspect)
    assert index.suggest_many(items) == expected
    assert [x.values for x in expected] == [(120, 10, 8), (7, 1, 6)]
    assert len(seen) == 4
    assert not any(c.isdigit() for c in str(seen))
    assert index.suggest_many(items[::-1]) == expected[::-1]
    assert len(seen) == 8


def test_reviews_can_differ_in_order_and_indexes_stay_isolated():
    examples = [
        ReviewedMentions("On hand 2. Pending 1. Required 7.", (3, 1)),
        ReviewedMentions("Required 11. Pending 0. On hand 8.", (1, 3)),
    ]
    index = QuantityMentionIndex(examples)
    other = QuantityMentionIndex([ReviewedMentions(examples[0].text, (1, 3))])
    text = "On hand 90. Pending 1. Required 120."
    assert index.suggest(text).values == (120, 90)
    assert other.suggest(text).values == (90, 120)
    assert index.suggest("Required 10. Pending 0. On hand 8.").values == (10, 8)
    conflict = ReviewedMentions("On hand 3. Pending 2. Required 15.", (1, 3))
    with pytest.raises(ValueError, match="Conflicting"):
        QuantityMentionIndex([*examples, conflict])


@pytest.mark.parametrize("separator", [". ", "\n", "; ", "|", "~"])
def test_number_at_start_of_field_ignores_previous_field(separator):
    index = QuantityMentionIndex(
        [
            ReviewedMentions(
                "We counted 200 items. 4 issues were permitted. "
                "9 shipments failed inspection. 3 issues were overturned.",
                (3, 4, 2),
            )
        ]
    )
    record = separator.join(
        [
            "We counted 409 items",
            "8 issues were overturned",
            "5 deliveries were retested",
            "25 shipments failed inspection",
            "3 issues were permitted",
        ]
    )
    suggestion = index.suggest(record)
    assert suggestion.positions == (4, 2, 5)
    assert suggestion.values == (25, 8, 3)


def test_unsupported_or_tied_matches_are_misses():
    index = QuantityMentionIndex([ReviewedMentions("Sent 4. Need 6.", (2, 1))])
    assert index.suggest("XYZ 3. ABC 4.") is None
    assert index.suggest("9 9") is None
    assert index.suggest("XYZ 3. Sent 8.") is None
    three = QuantityMentionIndex([ReviewedMentions("Sent 4. Need 6. Repair 3.", (2, 1, 3))])
    assert three.suggest("Sent 2. Need 1.") is None
    tied = QuantityMentionIndex([ReviewedMentions("Lot 2 Lot 1 Lot", (1, 2))])
    assert tied.suggest("Lot 3 Lot 2 Lot") is None


@pytest.mark.parametrize(
    "bad",
    [
        "X -3 Y 4",
        "X 3.2 Y 4",
        "X 1,900 Y 3",
        "X 10% Y 9",
        "A-1245 B 3",
        "X 1/2 Y 9",
        "X 1e9 Y 4",
        "X 1000000001 Y 0",
        "X 2 Y \x003",
        "X ١ Y 3",
        "X 0",
        "X 1 Y 2" + " " * 2048,
        "9 " * 13,
        None,
    ],
)
def test_reject_invalid_records_without_partial_output(bad):
    index = QuantityMentionIndex([ReviewedMentions("X 0 Y 1", (1, 2))])
    with pytest.raises(ValueError):
        index.suggest_many(["X 2 Y 1", bad])
    with pytest.raises(ValueError):
        QuantityMentionIndex([ReviewedMentions(bad, (1, 2))])


def test_review_and_file_limits():
    review = ReviewedMentions("X 0 Y 1 Z 2", (1, 2))
    for reviews in ([], [review] * 513, [None], [review, ReviewedMentions(review.text, (1, 2, 3))]):
        with pytest.raises(ValueError):
            QuantityMentionIndex(reviews)
    for positions in ((), (0, 1), (1, 1), (True, 2), (1, 4), [1, 2]):
        with pytest.raises(ValueError):
            QuantityMentionIndex([ReviewedMentions(review.text, positions)])
    index = QuantityMentionIndex([review])
    for items in ([], [review.text] * 1025, review.text):
        with pytest.raises(ValueError):
            index.suggest_many(items)
