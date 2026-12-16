"""Greedy constrained sampling from one caller's literal choices or integers on MLX."""


def _compile(tokenizer, choices, stops, vocab_size, max_tokens):
    """Compile exact token paths. A label may be the prefix of a longer label."""
    if not 2 <= len(choices) <= 256 or any(
        not 1 <= len(word) <= 128 or not word.isprintable() or word != word.strip()
        for word in choices
    ):
        raise ValueError("Supply 2 to 256 nonblank literal answers up to 128 characters each")
    forbidden = set(stops).union(getattr(tokenizer, "all_special_ids", ()))
    # Node 1 absorbs the generator's speculative step just after stopping.
    nodes = [{}, dict.fromkeys(stops, 1)]
    for word in choices:
        ids = tokenizer.encode(word, add_special_tokens=False)
        if (
            not ids
            or len(ids) >= max_tokens
            or any(type(i) is not int or not 0 <= i < vocab_size or i in forbidden for i in ids)
            or tokenizer.decode(ids) != word
        ):
            raise ValueError("Every label must round-trip and leave space for a stop token")
        node = 0
        for token in ids:
            if token not in nodes[node]:
                nodes[node][token] = len(nodes)
                nodes.append({})
            node = nodes[node][token]
        if any(token in nodes[node] for token in stops):
            raise ValueError("Labels must have distinct token paths")
        nodes[node].update(dict.fromkeys(stops, 1))

    return _tables(nodes)


def _integer(tokenizer, stops, vocab_size, max_tokens):
    """Compile the signed 18-digit format without enumerating any answers."""
    if max_tokens < 20:
        raise ValueError("Integer answers need room for a sign, 18 digits and a stop token")
    forbidden = set(stops).union(getattr(tokenizer, "all_special_ids", ()))
    ids = []
    for symbol in "-0123456789":
        encoded = tokenizer.encode(symbol, add_special_tokens=False)
        if (
            len(encoded) != 1
            or type(encoded[0]) is not int
            or not 0 <= encoded[0] < vocab_size
            or encoded[0] in forbidden
            or encoded[0] in ids
            or tokenizer.decode(encoded) != symbol
        ):
            raise ValueError("Expected single round-trip tokens for minus and decimal digits")
        ids.append(encoded[0])
    sign, zero, *nonzero = ids
    # State 1 can only stop. It represents both a single zero and a
    # completed answer. State 2 is behind the sign and must take 1-9.
    first = dict.fromkeys(nonzero, 3)
    end = dict.fromkeys(stops, 1)
    nodes = [{sign: 2, zero: 1, **first}, end, first]
    for _ in range(1, 18):
        nodes.append({**end, **dict.fromkeys(ids[1:], len(nodes) + 1)})
    nodes.append(end)
    return _tables(nodes)


def _tables(nodes):
    # Only the next legal tokens are compared. Pad by repeating one legal edge.
    # Sorting by ID preserves MLX's lower-index tie break independently of label order.
    width = max(map(len, nodes))
    if width * len(nodes) > 65536:
        raise ValueError("Choice set is too large for a local batch")
    tokens = []
    transitions = []
    for node in nodes:
        row = sorted(node)
        row += [row[0]] * (width - len(row))
        tokens.append(row)
        transitions.append([node[i] for i in row])
    return tokens, transitions


class _Choose:
    """Per-request position. The read-only tables may be shared within a batch."""

    def __init__(self, mx, tokens, transitions):
        self.mx = mx
        self.tokens = tokens
        self.transitions = transitions
        self.state = mx.array([0], dtype=mx.int32)

    def __call__(self, logprobs):
        mx = self.mx
        legal = self.tokens[self.state]
        scores = mx.take_along_axis(logprobs, legal, axis=-1)
        choice = mx.argmax(scores, axis=-1, keepdims=True)
        following = self.transitions[self.state]
        self.state = mx.take_along_axis(following, choice, axis=-1).reshape(-1)
        return mx.take_along_axis(legal, choice, axis=-1).reshape(-1)


def choice_samplers(mx, tokenizer, labels, order, stops, vocab_size, max_tokens):
    if type(labels) is not list or len(labels) != len(order):
        raise ValueError("Supply one answer format or None per conversation")
    tables = {}
    samplers = []
    for i in order:
        choices = labels[i]
        if choices is None:
            samplers.append(None)
            continue
        integer = type(choices) is str and choices == "integer"
        if not integer and (type(choices) is not tuple or any(type(x) is not str for x in choices)):
            raise ValueError("Expected integer or a tuple of literal labels")
        if choices not in tables:
            if integer:
                tokens, transitions = _integer(tokenizer, stops, vocab_size, max_tokens)
            else:
                tokens, transitions = _compile(tokenizer, choices, stops, vocab_size, max_tokens)
            tables[choices] = (
                mx.array(tokens, dtype=mx.int32),
                mx.array(transitions, dtype=mx.int32),
            )
        samplers.append(_Choose(mx, *tables[choices]))
    return samplers
