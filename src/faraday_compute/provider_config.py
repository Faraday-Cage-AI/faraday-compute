"""Documented text-completion endpoints. No discovery, credentials or network access."""

import re
from typing import Literal

Provider = Literal[
    "custom",
    "openai",
    "anthropic",
    "gemini",
    "river",
    "together",
    "fireworks",
    "baseten",
    "bedrock",
]

# These presets deliberately use the common text-action harness for workflow comparisons.
# OpenAI's newest reasoning models require Responses for native tools; Gemini tool turns
# can require opaque thought signatures. Neither continuation protocol is implemented here.
FRONTIER_TEXT_PROVIDERS = frozenset({"openai", "anthropic", "gemini", "river"})

PROVIDERS = {
    "openai": {
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "completion_limit_parameter": "max_completion_tokens",
        "docs_url": "https://developers.openai.com/api/docs/guides/reasoning",
        "note": (
            "Chat Completions text and JSON-action tasks. Native Responses tools are not "
            "supported. Use an explicit compatible model revision."
        ),
    },
    "anthropic": {
        "name": "Anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "api_key_env": "ANTHROPIC_API_KEY",
        "completion_limit_parameter": "max_tokens",
        "docs_url": "https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk",
        "note": (
            "Claude's compatibility API for text and JSON-action tasks. No prompt caching "
            "or configurable thinking; use a workspace-scoped key."
        ),
    },
    "gemini": {
        "name": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key_env": "GEMINI_API_KEY",
        "completion_limit_parameter": "max_completion_tokens",
        "docs_url": "https://ai.google.dev/gemini-api/docs/openai",
        "note": (
            "OpenAI-compatible text and JSON-action tasks. "
            "Native tool thought-signature continuation is not supported."
        ),
    },
    "river": {
        "name": "River",
        "base_url": "https://api.river.ai/v1",
        "api_key_env": "RIVER_API_KEY",
        "completion_limit_parameter": "max_tokens",
        "docs_url": "https://docs.river.ai/guides/inference/",
        "note": "Shared inference. Choose an available model and check its reasoning controls.",
    },
    "together": {
        "name": "Together AI",
        "base_url": "https://api.together.ai/v1",
        "api_key_env": "TOGETHER_API_KEY",
        "completion_limit_parameter": "max_tokens",
        "docs_url": "https://docs.together.ai/docs/inference/openai-compatibility",
        "note": "Shared endpoint. Confirm model availability and data residency before use.",
    },
    "fireworks": {
        "name": "Fireworks",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "api_key_env": "FIREWORKS_API_KEY",
        "completion_limit_parameter": "max_tokens",
        "docs_url": "https://docs.fireworks.ai/tools-sdks/openai-compatibility",
        "note": "Uses an explicit error instead of silently reducing the output token limit.",
    },
    "baseten": {
        "name": "Baseten Model APIs",
        "base_url": "https://inference.baseten.co/v1",
        "api_key_env": "BASETEN_API_KEY",
        "completion_limit_parameter": "max_tokens",
        "docs_url": "https://docs.baseten.co/inference/model-apis/overview",
        "note": "Model APIs use Bearer authentication. Dedicated deployments use a custom target.",
    },
    "bedrock": {
        "name": "Amazon Bedrock",
        "base_url": "https://bedrock-runtime.{region}.amazonaws.com/openai/v1",
        "api_key_env": "AWS_BEARER_TOKEN_BEDROCK",
        "completion_limit_parameter": "max_completion_tokens",
        "docs_url": "https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html",
        "note": "Requires an explicit region and Bedrock API key. SigV4 and Converse are not used.",
    },
    "custom": {
        "name": "Private or custom endpoint",
        "base_url": None,
        "api_key_env": None,
        "completion_limit_parameter": "max_tokens",
        "docs_url": None,
        "note": "Supply an explicit compatible endpoint and credential variable. No discovery.",
    },
}


def personal_destination(provider, base_url, aws):
    return (
        provider in ("openai", "anthropic")
        and not aws
        and base_url == PROVIDERS[provider]["base_url"]
    )


def provider_url(provider: Provider, region: str | None = None) -> str:
    if provider == "custom":
        raise ValueError("Custom providers require an explicit base URL")
    if provider == "bedrock":
        if region is None or not re.fullmatch(r"[a-z]{2}-[a-z]+-\d", region):
            raise ValueError("Choose an explicit commercial AWS region, such as us-east-1")
        return PROVIDERS[provider]["base_url"].format(region=region)
    if region is not None:
        raise ValueError(
            "Region is only used by the Bedrock preset; use custom for other endpoints"
        )
    return PROVIDERS[provider]["base_url"]


def validate_provider_url(provider: Provider, url: str) -> None:
    if provider == "custom":
        return
    if provider == "bedrock":
        valid = re.fullmatch(
            r"https://bedrock-runtime\.[a-z]{2}-[a-z]+-\d\.amazonaws\.com/openai/v1", url
        )
    else:
        valid = url == PROVIDERS[provider]["base_url"]
    if not valid:
        raise ValueError(
            "Provider preset must use its documented HTTPS endpoint; use custom otherwise"
        )


def provider_catalog() -> dict:
    return {
        "reviewed_on": "2026-12-10",
        "providers": [
            {
                "id": key,
                **value,
                "workflow_protocol": "json_actions" if key in FRONTIER_TEXT_PROVIDERS else None,
            }
            for key, value in PROVIDERS.items()
        ],
        "scope": "Text-only, non-streaming Chat Completions; model support is not probed.",
    }
