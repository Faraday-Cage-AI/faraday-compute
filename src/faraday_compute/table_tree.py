"""Bounded binary classification shared by synthetic table experiments and Studio."""

from itertools import product

from .compute_policy import require_local_compute


def features(columns, quantities):
    # Keep original dimensions and enumerate each signed combination only once up to sign.
    indices = [columns.index(key) for key in quantities]
    terms = [[(i, 1)] for i in range(len(columns))]
    for signs in product((0, 1, -1), repeat=len(indices)):
        terms1 = [(i, s) for i, s in zip(indices, signs, strict=True) if s]
        if len(terms1) > 1 and terms1[0][1] == 1:
            terms.append(terms1)
    return terms


def impurity(size, positive):
    return 2 * positive * (size - positive) / size


def fit(data, labels, depth=0):
    require_local_compute()
    # Greedy Gini gain. Every internal node has at least three observations on each side.
    n = len(labels)
    positives = sum(labels)
    best = None
    threshold = impurity(n, positives)
    if depth < 5 and threshold > 0 and n >= 6:
        for j, column in enumerate(zip(*data, strict=True)):
            ordered = sorted(zip(column, labels, strict=True))
            left = 0
            for i in range(1, n):
                value, label = ordered[i - 1]
                left += label
                right = ordered[i][0]
                if i < 3 or n - i < 3 or value == right:
                    continue
                loss = impurity(i, left) + impurity(n - i, positives - left)
                if loss < threshold:
                    best = (j, (value + right) / 2)
                    threshold = loss
    if best is None:
        return {"prediction": int(positives * 2 > n), "n": n, "positive": positives}
    j, cut = best

    def branch(side):
        ids = [i for i, x in enumerate(data) if (x[j] <= cut) == side]
        return fit([data[i] for i in ids], [labels[i] for i in ids], depth + 1)

    return {"feature": j, "cut": cut, "le": branch(True), "gt": branch(False)}


def transform(row, terms):
    return [sum(row[i] * sign for i, sign in term) for term in terms]


def predict(row, terms, tree):
    """Calculate just the splits on a row's path. No feature matrix at serving time."""
    node = tree
    while "prediction" not in node:
        term = terms[node["feature"]]
        value = sum(row[i] * sign for i, sign in term)
        node = node["le"] if value <= node["cut"] else node["gt"]
    return node["prediction"]
