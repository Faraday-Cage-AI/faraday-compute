"""Small validation responses without submitted values or framework diagnostics."""

MESSAGES = {
    "missing": "Fill in this field.",
    "extra_forbidden": "Remove the unsupported field.",
    "string_type": "Enter text.",
    "string_too_short": "Enter a longer value.",
    "string_too_long": "Shorten this value.",
    "string_pattern_mismatch": "Use the format shown for this field.",
    "int_parsing": "Enter a whole number.",
    "int_type": "Enter a whole number.",
    "int_from_float": "Enter a whole number.",
    "float_parsing": "Enter a number.",
    "float_type": "Enter a number.",
    "finite_number": "Enter a finite number.",
    "decimal_parsing": "Enter a USD amount.",
    "decimal_type": "Enter a USD amount.",
    "decimal_max_places": "Use at most six decimal places for USD amounts.",
    "greater_than": "Increase this value to the allowed range.",
    "greater_than_equal": "Increase this value to the allowed range.",
    "less_than": "Reduce this value to the allowed range.",
    "less_than_equal": "Reduce this value to the allowed range.",
    "literal_error": "Choose one of the supported options.",
    "list_type": "Provide a list.",
    "dict_type": "Provide an object.",
    "too_short": "Add the required entries.",
    "too_long": "Remove entries above the allowed limit.",
    "json_invalid": "Use valid JSON.",
    "duplicate_target": "Each model needs a unique report name.",
    "reference_target": "Choose a reference from the configured models.",
}

# Only exact application-authored messages are retained for custom validators. Arbitrary
# validator exception text may contain input, so unrecognized messages use a fixed fallback.
SAFE_MESSAGES = {
    "Use a positive reservation within a budget of at most USD 1,000,000",
    "IAM requires the Bedrock runtime URL in the configured region",
    "Choose IAM or an API key, not both",
    "Use a regional foundation model ID for IAM inference",
    "Choose IAM or supply a credential variable name",
    "The AWS regions must match",
    "Start a new conversation or shorten the messages",
    "End the conversation with a user message",
    "Put system instructions first",
    "Use an explicit HTTP(S) endpoint without credentials, query or fragment",
    "Provider preset must use its documented HTTPS endpoint; use custom otherwise",
    "Use distinct model endpoints or model identifiers for comparison",
    "Custom targets need a base URL and credential variable, no region",
    "Do not override a preset URL; select custom for a private endpoint",
    "Choose an explicit commercial AWS region, such as us-east-1",
    "Region is only used by the Bedrock preset; use custom for other endpoints",
    "GRPO requires a reward-model volume, path and manifest SHA-256",
    "Training deadline at the declared GPU rate exceeds compute budget",
    "Completion limit must leave room for prompts",
    "Effective batch size must be divisible by num_generations",
    "Reward-model inputs only apply to GRPO",
    "Reward training requires feedback origin and a review reference",
    "Feedback provenance is recorded by the reward-training stage",
    "Scope keys must be lowercase identifiers",
    "Scope values must be explicit, bounded, nonempty strings",
    "A correction must change the original answer",
    "Input, target, group and rejected fields must be distinct",
    "Reserve a nonempty test fraction",
}


class ValidationIssues(ValueError):
    def __init__(self, issues: list[dict]):
        self.issues = issues
        super().__init__(validation_details(issues, set())[0]["msg"])


def schema_fields(schema: dict) -> set[str]:
    fields = set()
    if isinstance(schema, dict):
        fields.update(schema.get("properties", {}))
        for value in schema.values():
            if isinstance(value, dict):
                fields.update(schema_fields(value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        fields.update(schema_fields(item))
    return fields


def validation_details(errors: list[dict], fields: set[str]) -> list[dict]:
    details = []
    for error in errors[:20]:
        kind = error.get("type", "invalid")
        message = MESSAGES.get(kind, "Check this value and its related fields.")
        own_message = error.get("msg", "").removeprefix("Value error, ")
        if kind == "value_error" and own_message in SAFE_MESSAGES:
            message = own_message
        location = [
            part if (isinstance(part, int) and 0 <= part <= 10000) or part in fields else "field"
            for part in error.get("loc", ())[:12]
            if part not in ("body", "query", "path")
        ]
        details.append(
            {"loc": location, "msg": message, "type": kind if kind in MESSAGES else "invalid"}
        )
    return details
