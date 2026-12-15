"""Group identical model inputs for an offline structured extraction job.

Call once per tenant, task version and adapter. The model must consume only
the supplied shape string and return immutable, zero-based slot references.
Record values never become model inputs. There is no state between calls.
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SlotPlan:
    operation: int
    positions: tuple[int, ...]

    def __post_init__(self):
        if type(self.operation) is not int or self.operation < 0:
            raise ValueError("Invalid operation")
        if (
            type(self.positions) is not tuple
            or not self.positions
            or any(type(i) is not int or i < 0 for i in self.positions)
            or len(set(self.positions)) != len(self.positions)
        ):
            raise ValueError("Expected distinct nonnegative slot positions")


def group_plans(shapes, predict, *, width):
    """Predict once per distinct input in an upload and restore the original order.

    Supply the complete normalized input, including every field that affects
    the plan. Never use this for free text or decisions that depend on values.
    """
    if type(width) is not int or width < 1:
        raise ValueError("Expected a positive batch width")
    keys = list(shapes)
    if any(type(s) is not str or not s for s in keys):
        raise ValueError("Expected a nonempty model input per record")
    unique = list(dict.fromkeys(keys))
    plans = {}
    for start in range(0, len(unique), width):
        batch = unique[start : start + width]
        result = list(predict(tuple(batch)))
        if len(result) != len(batch) or any(type(p) is not SlotPlan for p in result):
            raise ValueError("Expected exactly one slot plan per unique input")
        plans.update(zip(batch, result, strict=True))
    return [plans[k] for k in keys]


def resolve_slots(records, predict, *, width, arities):
    """Return (operation, selected values) for each (normalized text, integer tuple).

    arities maps each allowed operation ID to its number of arguments. Evaluate
    business rules separately. Reject the entire batch on an invalid plan.
    """
    if (
        type(arities) is not dict
        or not arities
        or any(
            type(k) is not int or k < 0 or type(v) is not int or v < 1 for k, v in arities.items()
        )
    ):
        raise ValueError("Expected operation IDs and positive argument counts")
    shapes, quantities, sizes = [], [], {}
    for shape, values in records:
        if type(shape) is not str or not shape:
            raise ValueError("Expected a nonempty model input per record")
        if type(values) is not tuple or not values or any(type(x) is not int for x in values):
            raise ValueError("Expected one or more integer quantities")
        if sizes.setdefault(shape, len(values)) != len(values):
            raise ValueError("The same model input has inconsistent quantity counts")
        shapes.append(shape)
        quantities.append(values)
    plans = group_plans(shapes, predict, width=width)
    result = []
    for plan, values in zip(plans, quantities, strict=True):
        if arities.get(plan.operation) != len(plan.positions) or max(plan.positions) >= len(values):
            raise ValueError("Unsupported operation or invalid quantity positions")
        result.append((plan.operation, tuple(values[i] for i in plan.positions)))
    return result
