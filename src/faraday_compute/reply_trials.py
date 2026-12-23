"""Review two direct replies in this tab. Persist only ordinary request accounting."""

from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid5

from pydantic import Field, model_validator

from .inference_budget import dollars, micro
from .learning_models import Digest, Name
from .portable_runtime import content_digest
from .prompt_comparisons import MAX_PROMPTS, PromptSet, SendPrompt, check_funds, prompt_request
from .provider_config import personal_destination
from .reply_drafts import checked
from .store import Conflict


class ReplyTrialRequest(SendPrompt):
    run_id: UUID
    models: tuple[Name, Name]
    evidence_kind: Literal["customer", "synthetic"]
    prompt_digests: list[Digest] = Field(min_length=1, max_length=MAX_PROMPTS)
    personal_provider: Literal["openai", "anthropic"] | None = None

    @model_validator(mode="after")
    def approved_position(self):
        if (
            not self.approve_one_request
            or len(set(self.models)) != 2
            or self.position >= len(self.prompt_digests) * 2
            or self.prompt_digests[self.position // 2] != content_digest(self.prompt)
        ):
            raise ValueError("Check the approved prompt and position")
        return self


def _target(profile):
    config = profile["config"]
    budget = profile.get("budget")
    if config.get("trace") is not None or profile.get("alias"):
        raise Conflict("Use direct endpoints without trace capture for this tab.")
    if not profile["enabled"] or not budget or profile.get("funding_limit") == "unavailable":
        raise Conflict("Check endpoint access and request budgets.")
    personal = None
    if profile.get("credential_configured") is False:
        if not personal_destination(config["provider"], config["base_url"], config.get("aws")):
            raise Conflict("This endpoint needs a credential on the host.")
        personal = config["provider"]
    return {
        "name": config["name"],
        "model": config["model"],
        "revision": config["model_revision"],
        "destination": config["base_url"],
        "data_policy": config["data_policy_ref"],
        "digest": profile["digest"],
        "personal_provider": personal,
        "budget": budget["config"]["name"],
        "budget_digest": budget["digest"],
        "hold_usd": budget["config"]["reserve_per_request_usd"],
    }


def _plan(service, spec, fingerprints, actor, pin):
    profiles = [service.inference.endpoint(name) for name in spec.models]
    endpoints = [_target(p) for p in profiles]
    hold = sum(micro(Decimal(e["hold_usd"])) for e in endpoints) * len(fingerprints)
    plan = {
        "id": str(spec.run_id),
        "mode": "tab",
        "evidence_kind": spec.evidence_kind,
        "endpoints": endpoints,
        "prompt_digests": fingerprints,
        "max_tokens": min(768, *(p["config"]["limits"]["max_output_tokens"] for p in profiles)),
        "hold_usd": dollars(hold),
    }
    approval = content_digest([service.tenant, actor, pin, plan])
    return {**plan, "approval_digest": approval}, profiles


def preview(service, spec: PromptSet, actor, pin):
    plan, profiles = _plan(service, spec, [content_digest(p) for p in spec.prompts], actor, pin)
    if not all(p["budget"]["can_dispatch"] for p in profiles):
        raise Conflict("Check access and funding for both endpoints.")
    check_funds(service, spec.prompts, profiles, plan["endpoints"], plan["max_tokens"])
    return plan


def _answer(choice, keys):
    text = choice["message"]["content"]
    if choice["finish_reason"] != "stop" or not isinstance(text, str) or not text.strip():
        return None
    if any(key.get_secret_value() in text for key in keys.values()):
        return None
    try:
        return checked(text.strip())
    except ValueError:
        return None


def send(service, spec: ReplyTrialRequest, actor, pin, keys):
    plan, _ = _plan(service, spec, spec.prompt_digests, actor, pin)
    target = plan["endpoints"][spec.position % 2]
    provider = target["personal_provider"]
    if (
        spec.approval_digest != plan["approval_digest"]
        or spec.personal_provider != provider
        or set(keys) != ({provider} if provider else set())
    ):
        raise Conflict("Review the current destinations, keys and budget again.")
    # Replaying an approved position hits the same atomic inference reservation, even
    # after a lost response. Keep no additional journal of prompts or answers.
    identifier = str(uuid5(spec.run_id, f"reply-trial:{spec.position}"))
    reply = service.inference.complete(
        prompt_request(target["name"], spec.prompt, plan["max_tokens"]),
        identifier,
        provider_key=(provider, keys[provider]) if provider else None,
    )
    receipt = reply["faraday"]
    return {
        "id": plan["id"],
        "position": spec.position,
        "request_id": identifier,
        "reply": _answer(reply["choices"][0], keys),
        "elapsed_ms": receipt["elapsed_ms"],
        "estimated_token_cost_usd": receipt["estimated_token_cost_usd"],
    }
