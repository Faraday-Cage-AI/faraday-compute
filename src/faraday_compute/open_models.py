"""Search host-configured endpoints and training snapshots alongside open model recipes.

A repository ID is a lookup key. Nothing here fetches weights, authorizes an
endpoint, changes a training profile, or substitutes one model for another.
"""

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, TypeAdapter, ValidationError, field_validator

from .learning_models import Contract, Digest, Name
from .models import TrainingMethod
from .provider_config import Provider
from .trace_redaction import redact


def _repository(value: str) -> str:
    if ".." in value or "--" in value or value.endswith(".git") or redact(value)[1]:
        raise ValueError("Supply one owner/model identifier")
    return value


_PART = r"[a-zA-Z0-9_](?:[a-zA-Z0-9._-]{0,94}[a-zA-Z0-9_])?"
Repository = Annotated[str, Field(pattern=rf"^{_PART}/{_PART}$"), AfterValidator(_repository)]
repository = TypeAdapter(Repository)

# Hosted identifiers are provider-specific. The operator still verifies
# availability, model revision, terms, region and limits before registration.
# A private compatible server should advertise the repository ID verbatim.
HOSTED = {
    "thinkingmachines/Inkling": {"fireworks": "accounts/fireworks/models/inkling"},
    "thinkingmachines/Inkling-Small": {},
    "thinkingmachines/Inkling-2-Mini": {},
    "Qwen/Qwen3-4B": {},
    "Qwen/Qwen3-8B": {},
    "Qwen/Qwen3-14B": {},
    "Qwen/Qwen3-32B": {"bedrock": "qwen.qwen3-32b-v1:0"},
    "Qwen/Qwen3-Coder-30B-A3B-Instruct": {"bedrock": "qwen.qwen3-coder-30b-a3b-v1:0"},
    "meta-llama/Llama-3.1-8B-Instruct": {},
    "meta-llama/Llama-3.1-70B-Instruct": {},
    "openai/gpt-oss-20b": {"bedrock": "openai.gpt-oss-20b-1:0"},
    "openai/gpt-oss-120b": {"bedrock": "openai.gpt-oss-120b-1:0"},
    "moonshotai/Kimi-K2.5": {"bedrock": "moonshotai.kimi-k2.5"},
    "deepseek-ai/DeepSeek-V3.2": {"bedrock": "deepseek.v3.2"},
    "mistralai/Ministral-3-8B-Instruct-2512": {"bedrock": "mistral.ministral-3-8b-instruct"},
    "google/gemma-3-4b-it": {"bedrock": "google.gemma-3-4b-it"},
    "google/gemma-3-12b-it": {"bedrock": "google.gemma-3-12b-it"},
    "google/gemma-3-27b-it": {"bedrock": "google.gemma-3-27b-it"},
}


class Search(Contract):
    query: str = Field(default="", max_length=193, pattern=r"^[a-zA-Z0-9._ /-]*$")
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=20, ge=1, le=50, strict=True)

    @field_validator("query")
    @classmethod
    def valid_query(cls, value):
        if redact(value)[1]:
            raise ValueError("Use a model name only")
        if "/" in value:
            return repository.validate_python(value)
        return value


class Route(Contract):
    provider: Literal["bedrock", "fireworks", "custom"]
    model: str = Field(min_length=1, max_length=200)


class Endpoint(Contract):
    name: Name
    provider: Provider
    model_revision: str = Field(min_length=1, max_length=200)
    state: Literal[
        "paused", "request_limit", "credentials_missing", "budget_blocked", "busy", "configured"
    ]


class Snapshot(Contract):
    name: Name
    sha256: Digest
    methods: list[TrainingMethod]


class Card(Contract):
    repository: Repository
    source: Literal["preset", "workspace", "unlisted"]
    routes: list[Route]
    endpoints: list[Endpoint] = Field(default_factory=list)
    training: list[Snapshot] = Field(default_factory=list)


class Results(Contract):
    items: list[Card]
    next_offset: int | None
    training_available: bool
    endpoint_limit: Literal[200] = 200
    provider_checked: Literal[False] = False


def routes(repo):
    return [
        Route(provider=provider, model=model)
        for provider, model in {**HOSTED.get(repo, {}), "custom": repo}.items()
    ]


def _state(item):
    if not item["enabled"]:
        return "paused"
    if not item["requests_remaining"]:
        return "request_limit"
    if item["credential_configured"] is False:
        return "credentials_missing"
    if item.get("funded_requests") == 0 or not (item.get("budget") or {}).get("can_dispatch"):
        return "budget_blocked"
    if item["pending"] >= item["config"]["limits"]["max_concurrency"]:
        return "busy"
    return "configured"


def search(request: Search, endpoints, catalog) -> Results:
    cards = {repo: Card(repository=repo, source="preset", routes=routes(repo)) for repo in HOSTED}

    def workspace(repo):
        if repo not in cards:
            cards[repo] = Card(repository=repo, source="workspace", routes=routes(repo))
        return cards[repo]

    known = {
        (route.provider, route.model): repo for repo, card in cards.items() for route in card.routes
    }
    for item in endpoints:
        config = item["config"]
        provider, model = config["provider"], config["model"]
        repo = known.get((provider, model))
        if not repo:
            if provider not in {"custom", "together", "baseten", "river"}:
                continue
            try:
                repo = repository.validate_python(model)
            except ValidationError:
                continue
        workspace(repo).endpoints.append(
            Endpoint(
                name=config["name"],
                provider=provider,
                model_revision=config["model_revision"],
                state=_state(item),
            )
        )
    # A snapshot may support more methods than the host can currently run.
    # The managed catalog excludes workflow methods when Harbor is disabled.
    allowed = {
        (name, option["method"])
        for option in catalog.get("training_options", [])
        for name in option["models"]
    }
    for model in catalog["models"]:
        if not model.get("repository") or model["kind"] != "causal-lm":
            continue
        methods = [m for m in model["methods"] if (model["name"], m) in allowed]
        if methods:
            workspace(model["repository"]).training.append(
                Snapshot(name=model["name"], sha256=model["sha256"], methods=methods)
            )
    if "/" in request.query:
        # Full IDs are exact and case-sensitive. A typo never selects a sibling.
        if request.query not in cards:
            cards[request.query] = Card(
                repository=request.query, source="unlisted", routes=routes(request.query)
            )
        matches = [cards[request.query]]
    else:
        tokens = request.query.casefold().split()
        matches = [
            card
            for card in cards.values()
            if all(token in card.repository.casefold() for token in tokens)
        ]
        matches.sort(key=lambda item: not (item.endpoints or item.training))
    end = request.offset + request.limit
    return Results(
        items=matches[request.offset : end],
        next_offset=end if end < len(matches) else None,
        training_available=catalog["available"],
    )
