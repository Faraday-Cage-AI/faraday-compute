"""Use one-based field references for value-independent extraction from numeric rows."""

import json
import re
from dataclasses import dataclass

_LABEL = re.compile(r"[a-zA-Z][a-zA-Z _-]{0,63}")


@dataclass(frozen=True, slots=True)
class QuantityRow:
    """One explicitly parsed input. Never infer a mapping from the amounts themselves."""

    fields: tuple[tuple[str, int], ...]

    def __post_init__(self) -> None:
        if type(self.fields) is not tuple or not 1 <= len(self.fields) <= 32:
            raise ValueError("Expected between 1 and 32 named fields")
        labels: set[str] = set()
        for field in self.fields:
            if type(field) is not tuple or len(field) != 2:
                raise ValueError("Expected label and integer pairs")
            name, amount = field
            if type(name) is not str or not _LABEL.fullmatch(name) or name != name.strip():
                raise ValueError("Expected a plain column label")
            key = " ".join(name.lower().replace("_", " ").replace("-", " ").split())
            if key in labels:
                raise ValueError("Repeated column label")
            labels.add(key)
            if type(amount) is not int or not 0 <= amount <= 10**9:
                raise ValueError("Expected a nonnegative integer up to one billion")

    def prompt(self) -> str:
        """Render field names and references only. Keep the raw numbers out of the prompt."""
        return "\n".join(f"[{name}] -> {idx}" for idx, (name, _) in enumerate(self.fields, 1))

    def restore(self, response: str, *, count: int) -> tuple[int, ...]:
        """Resolve a complete, ordered JSON array. The caller must check finish status."""
        if type(count) is not int or not 1 <= count <= len(self.fields):
            raise ValueError("Invalid requested field count")
        if type(response) is not str or len(response) > 256:
            raise ValueError("Expected a short JSON response")
        try:
            refs = json.loads(response)
        except ValueError:
            raise ValueError("Invalid field reference response") from None
        if (
            type(refs) is not list
            or len(refs) != count
            or any(type(n) is not int or not 1 <= n <= len(self.fields) for n in refs)
            or len(set(refs)) != count
        ):
            raise ValueError("Expected distinct in-range field references")
        return tuple(self.fields[i - 1][1] for i in refs)
