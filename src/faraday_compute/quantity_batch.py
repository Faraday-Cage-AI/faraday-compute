"""Local field selection for an approved numeric export and one managed model."""

import json
import re
from dataclasses import dataclass
from uuid import uuid4

from .inference_capacity import MAX_BATCH_SIZE
from .quantity_references import QuantityRow


@dataclass(frozen=True, slots=True)
class ReviewedSelection:
    """A value-independent task with an approved example, using one-based positions."""

    targets: tuple[str, ...]
    example: QuantityRow
    positions: tuple[int, ...]

    def __post_init__(self):
        if type(self.targets) is not tuple or not 1 <= len(self.targets) <= 8:
            raise ValueError("Supply one to eight field names")
        QuantityRow(tuple((name, 0) for name in self.targets))
        if (
            type(self.example) is not QuantityRow
            or type(self.positions) is not tuple
            or any(type(p) is not int for p in self.positions)
        ):
            raise ValueError("Supply a reviewed example and field positions")
        self.example.restore(self._demo(), count=len(self.targets))

    def _demo(self) -> str:
        return json.dumps(self.positions, separators=(",", ":"))

    def messages(self, row: QuantityRow) -> list[dict[str, str]]:
        if type(row) is not QuantityRow or len(row.fields) < len(self.targets):
            raise ValueError("Not enough source fields for this selection")
        return [
            {
                "role": "system",
                "content": (
                    "Extract the numbers for these fields in this exact order: "
                    + ", ".join(self.targets)
                    + ". Return only a JSON array of integers. "
                    "Copy the values without doing arithmetic."
                ),
            },
            {"role": "user", "content": self.example.prompt()},
            {"role": "assistant", "content": self._demo()},
            {"role": "user", "content": row.prompt()},
        ]


@dataclass(frozen=True, slots=True)
class SelectedQuantities:
    request_id: str
    values: tuple[int, ...]


def _responses(client, model, batch):
    names = list(batch)
    items = [{"id": str(uuid4()), "messages": batch[key]} for key in names]
    body = {"model": model, "max_tokens": 32}
    if len(items) == 1:
        item = items[0]
        response = client.post(
            "/v1/chat/completions",
            json={**body, "messages": item["messages"]},
            headers={"Idempotency-Key": item["id"]},
        )
        response.raise_for_status()
        replies = [response.json()]
    else:
        response = client.post("/v1/inference/batches", json={**body, "items": items})
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict) or result.get("model") != model:
            raise ValueError("Unexpected model in batch response")
        replies = result.get("items")
    if type(replies) is not list or len(replies) != len(items):
        raise ValueError("Incomplete response from the managed model")
    for name, item, reply in zip(names, items, replies, strict=True):
        try:
            if reply["id"] != item["id"] or reply["model"] != model:
                raise ValueError("Unexpected request or model in selection response")
            choices = reply["choices"]
            if type(choices) is not list or len(choices) != 1:
                raise ValueError("Expected one response per request")
            choice = choices[0]
            message = choice["message"]
            if (
                choice["finish_reason"] != "stop"
                or message["role"] != "assistant"
                or message.get("tool_calls")
            ):
                raise ValueError("Expected a complete field selection")
            yield name, item["id"], message["content"]
        except (KeyError, TypeError) as exc:
            raise ValueError("Malformed selection response") from exc


def select_quantities(
    client,
    model: str,
    selection: ReviewedSelection,
    rows: list[QuantityRow],
    *,
    width: int = 1,
    canonical_order: bool = False,
) -> list[SelectedQuantities]:
    """Use an authenticated Faraday HTTP client for one file from a single caller.

    Use a model with enough prompt capacity and set width to a supported batch
    size. Each distinct label order is sent once within this call. There are no
    retries. Choose canonical order only if column order is irrelevant.
    The same inferred mapping is then used for every permutation of a label set.
    A failure may follow earlier billable requests.
    """
    if type(model) is not str or not re.fullmatch("managed-[a-f0-9]{32}", model):
        raise ValueError("Use one pinned managed model")
    if (
        type(canonical_order) is not bool
        or type(selection) is not ReviewedSelection
        or type(width) is not int
        or not 1 <= width <= MAX_BATCH_SIZE
    ):
        raise ValueError("Invalid selection or batch width")
    if type(rows) is not list or not 1 <= len(rows) <= 1024:
        raise ValueError("Supply 1 to 1024 numeric rows")
    if any(type(row) is not QuantityRow for row in rows):
        raise ValueError("Expected numeric quantity rows")
    rows = (
        [QuantityRow(tuple(sorted(row.fields))) for row in rows] if canonical_order else list(rows)
    )
    groups = {}
    keys = []
    for row in rows:
        messages = selection.messages(row)
        key = messages[-1]["content"]
        keys.append(key)
        groups.setdefault(key, messages)
    plans = {}
    unique = list(groups)
    by_prompt = dict(zip(keys, rows, strict=True))
    count = len(selection.targets)
    for offset in range(0, len(unique), width):
        chunk = {k: groups[k] for k in unique[offset : offset + width]}
        for key, identifier, content in _responses(client, model, chunk):
            by_prompt[key].restore(content, count=count)
            plans[key] = identifier, content
    return [
        SelectedQuantities(plans[key][0], row.restore(plans[key][1], count=count))
        for row, key in zip(rows, keys, strict=True)
    ]
