"""Describe manually parsed requests without moving parsing ahead of authentication."""

from pydantic.json_schema import models_json_schema

ERROR = {
    "type": "object",
    "required": ["detail"],
    "properties": {
        "detail": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "object"}}]}
    },
}


def json_request(model, *, examples, description, limit, credential="operator"):
    """Attach documentation only; the route retains its bounded, strict parser."""
    validated = {
        key: {
            **item,
            "value": model.model_validate(item["value"]).model_dump(
                mode="json", exclude_unset=True
            ),
        }
        for key, item in examples.items()
    }
    descriptions = {
        "401": "Authentication is missing, expired or invalid.",
        "403": "This identity or capture policy does not permit the operation.",
        "409": "The identifier conflicts with existing evidence, or a source is no longer usable.",
        "413": f"The complete request exceeds {limit} bytes.",
        "422": ("Invalid fields, ambiguous JSON or missing data-use permissions.not echoed."),
    }
    responses = {
        code: {"description": text, "content": {"application/json": {"schema": ERROR}}}
        for code, text in descriptions.items()
    }
    if credential == "application":
        responses["429"] = {
            "description": "The scoped credential reached its per-minute record limit.",
            "headers": {
                "Retry-After": {
                    "schema": {"type": "integer"},
                    "description": "Seconds before retrying the identical payload.",
                }
            },
            "content": {"application/json": {"schema": ERROR}},
        }
    return {
        "requestBody": {
            "required": True,
            "description": description,
            "content": {
                "application/json": {
                    "schema": {"$ref": f"#/components/schemas/{model.__name__}"},
                    "examples": validated,
                }
            },
        },
        "responses": responses,
        "x-faraday-max-body-bytes": limit,
        "x-faraday-credential": credential,
    }


def register_json_models(api, models):
    """Register nested component references, including recursive JSON values.

    FastAPI's normal generator does not discover models used only inside a raw
    Request handler. Preserve its existing schemas and reject naming collisions.
    """
    _, schema = models_json_schema(
        [(model, "validation") for model in models],
        ref_template="#/components/schemas/{model}",
    )
    definitions = schema["$defs"]
    original = api.openapi
    complete = None

    def openapi():
        nonlocal complete
        if complete is not None and api.openapi_schema is complete:
            return complete
        document = original()
        existing = document.setdefault("components", {}).setdefault("schemas", {})
        if any(name in existing and existing[name] != value for name, value in definitions.items()):
            raise RuntimeError("Conflicting request schema names")
        existing.update(definitions)
        complete = document
        return document

    api.openapi = openapi
