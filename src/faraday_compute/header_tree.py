"""One-pass causal scoring with a common prefix and separate continuations."""


def _trees(pack):
    # A branch can only attend to its own earlier tokens and the prefix.
    # Reset the position after each branch to preserve rotary embeddings.
    for n, group in pack:
        tokens = group[0][:n]
        positions = list(range(n))
        branches = [0] * n
        ends = []
        for row in group:
            if ends and len(tokens) + len(row) - n > 640:
                yield tokens, positions, branches, ends
                tokens = row[:n]
                positions = list(range(n))
                branches = [0] * n
                ends = []
            tokens.extend(row[n:])
            positions.extend(range(n, len(row)))
            branches.extend([len(ends) + 1] * (len(row) - n))
            ends.append(len(tokens) - 1)
        yield tokens, positions, branches, ends


def _tree_batches(pack, limit):
    # The original limit applies after padding. Keep outputs in input order.
    batch = []
    width = 0
    for tree in _trees(pack):
        size = len(tree[0])
        if batch and (len(batch) + 1) * max(width, size) > limit:
            yield batch
            batch = []
            width = 0
        batch.append(tree)
        width = max(width, size)
    if batch:
        yield batch


def _padded(trees, width, i, fill=0):
    return [tree[i] + [fill] * (width - len(tree[i])) for tree in trees]


def tree_scores(torch, decoder, pack, head, pad, limit):
    device = head.device
    for trees in _tree_batches(pack, limit):
        width = max(len(tree[0]) for tree in trees)

        # One transfer per batch for tokens, positions and branch IDs.
        ids, positions, owners = torch.tensor(
            [_padded(trees, width, 0, pad), _padded(trees, width, 1), _padded(trees, width, 2, -1)],
            device=device,
        )
        same = owners[:, :, None] == owners[:, None, :]
        visible = (same | (owners[:, None, :] == 0)).tril()
        states = decoder(
            input_ids=ids,
            position_ids=positions,
            attention_mask=visible[:, None],
            use_cache=False,
            return_dict=True,
        ).last_hidden_state
        offsets = [i * width + j for i, tree in enumerate(trees) for j in tree[3]]
        last = states.flatten(0, 1).index_select(0, torch.tensor(offsets, device=device))
        yield from (last.float() @ head.T).cpu().tolist()
