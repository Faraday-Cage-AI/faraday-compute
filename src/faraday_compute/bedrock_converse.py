"""Bounded Bedrock text inference with explicit, reviewed regional routing.

Per Datta, Compute build chat, 11 December 2026: frontier task comparisons must
work through Studio with their costs recorded. No silent cross-region fallback.
"""

import hashlib
import json
import urllib.request
from contextlib import closing

from botocore.exceptions import BotoCoreError, ClientError

from .aws_inference import AwsFailure, aws_failure
from .evaluator import MAX_RESPONSE_BYTES
from .portability import Completion, _identifier


def profile_arn(endpoint):
    aws = endpoint.aws
    return (
        f"arn:aws:bedrock:{aws.region}:{aws.account_id}:inference-profile/"
        + aws.inference_profile.identifier
    )


def profile_access(connection):
    endpoint, aws = connection.endpoint, connection.aws
    expected = aws.inference_profile
    try:
        with closing(connection.client("bedrock")) as client:
            profile = client.get_inference_profile(inferenceProfileIdentifier=expected.identifier)
    except (BotoCoreError, ClientError, OSError) as exc:
        raise aws_failure(exc) from None
    destinations = [m.get("modelArn") for m in profile.get("models", [])]
    approved = {
        f"arn:aws:bedrock:{region}::foundation-model/{endpoint.model}"
        for region in expected.destination_regions
    }
    if (
        profile.get("inferenceProfileId") != expected.identifier
        or profile.get("inferenceProfileArn") != profile_arn(endpoint)
        or profile.get("type") != "SYSTEM_DEFINED"
        or profile.get("status") != "ACTIVE"
        or len(destinations) != len(approved)
        or set(destinations) != approved
    ):
        raise AwsFailure("profile")
    snapshot = {"arn": profile["inferenceProfileArn"], "model_arns": sorted(approved)}
    digest = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    matched = digest == expected.reviewed_sha256
    return {
        "status": "available" if matched else "review_required",
        "model_id": endpoint.model,
        "inference_profile": expected.identifier,
        "destination_regions": sorted(expected.destination_regions),
        "profile_sha256": digest,
        "profile_review": "matched" if matched else "required",
        "note": "AWS may use any listed region. Invoke permission needs a smoke test.",
    }


def payload(target, messages, max_tokens, *, tools=None):
    if tools or target.reasoning_effort is not None:
        raise ValueError("Converse supports text or JSON actions with default reasoning")
    body = {"messages": [], "inferenceConfig": {"maxTokens": max_tokens}}
    if target.temperature is not None:
        body["inferenceConfig"]["temperature"] = target.temperature
    for message in messages:
        role, text = message.get("role"), message.get("content")
        if not isinstance(text, str) or not text or message.get("tool_calls"):
            raise ValueError("Converse requires nonempty text messages")
        if role == "system" and not body["messages"]:
            body.setdefault("system", []).append({"text": text})
        elif role in {"user", "assistant"}:
            if body["messages"] and body["messages"][-1]["role"] == role:
                body["messages"][-1]["content"].append({"text": text})
            else:
                body["messages"].append({"role": role, "content": [{"text": text}]})
        else:
            raise ValueError(
                "Converse accepts leading system messages, then user and assistant text"
            )
    if not body["messages"] or body["messages"][0]["role"] != "user":
        raise ValueError("Converse requires a user message after any system instructions")
    return body


def parse_response(value, request_id):
    if not isinstance(value, dict):
        raise ValueError("Expected a Converse response")
    message = value["output"]["message"]
    content = message["content"]
    if message.get("role") != "assistant" or not isinstance(content, list):
        raise ValueError("Expected assistant text")
    text = []
    for block in content:
        if not isinstance(block, dict) or len(block) != 1:
            raise ValueError("Unexpected Converse content")
        if "text" in block and isinstance(block["text"], str):
            text.append(block["text"])
        elif "reasoningContent" not in block:
            raise ValueError("Unexpected tool or non-text Converse response")
    if not text:
        raise ValueError("No answer text returned")
    usage = value.get("usage", {})
    if not isinstance(usage, dict):
        raise ValueError("Invalid token usage")
    counts = {}
    for key in ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheWriteInputTokens"):
        count = usage.get(key, 0)
        if type(count) is not int or not 0 <= count <= 10**12:
            raise ValueError("Invalid token usage")
        counts[key] = count
    if counts["cacheWriteInputTokens"]:
        raise ValueError("Unexpected cache-write charge; retain the request hold for review")
    stop = value.get("stopReason")
    finishes = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "max_tokens": "length",
        "guardrail_intervened": "content_filter",
        "content_filtered": "content_filter",
    }
    if stop not in finishes:
        raise ValueError("Converse did not return a completed text response")
    return Completion(
        text="".join(text),
        prompt_tokens=counts["inputTokens"] + counts["cacheReadInputTokens"],
        completion_tokens=counts["outputTokens"],
        cached_prompt_tokens=counts["cacheReadInputTokens"],
        usage_reported="inputTokens" in usage and "outputTokens" in usage,
        request_id=request_id,
        # Converse does not attest a returned model revision. Keep this unknown.
        response_model=None,
        finish_reason=finishes[stop],
    )


def complete(transport, target, messages, *, tools=None):
    data = json.dumps(payload(target, messages, transport.spec.max_tokens, tools=tools)).encode()
    request = urllib.request.Request(
        transport.request_url(target),
        data=data,
        headers=transport.request_headers(target, data),
    )
    with transport.open_request(request) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        identifier = _identifier(getattr(response, "headers", {}).get("x-amzn-requestid"))
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Response exceeds limit")
    return parse_response(json.loads(raw), identifier)


def profile_access_plan(endpoint):
    aws, profile = endpoint.aws, endpoint.aws.inference_profile
    model_arns = [
        f"arn:aws:bedrock:{region}::foundation-model/{endpoint.model}"
        for region in sorted(set(profile.destination_regions + [aws.region]))
    ]
    condition = {"StringEquals": {"aws:RequestedRegion": aws.region}}
    if aws.private_route:
        condition["StringEquals"]["aws:SourceVpce"] = aws.private_route.endpoint_id
    invoke_profile = {
        "Effect": "Allow",
        "Action": "bedrock:InvokeModel",
        "Resource": [profile_arn(endpoint)],
        "Condition": condition,
    }
    invoke_models = {
        "Effect": "Allow",
        "Action": "bedrock:InvokeModel",
        "Resource": model_arns,
        "Condition": {"StringEquals": {"bedrock:InferenceProfileArn": profile_arn(endpoint)}},
    }
    checks = [
        {
            "Effect": "Allow",
            "Action": "bedrock:GetInferenceProfile",
            "Resource": profile_arn(endpoint),
        },
        {"Effect": "Allow", "Action": "bedrock:GetFoundationModel", "Resource": model_arns},
        {"Effect": "Allow", "Action": "bedrock:GetFoundationModelAvailability", "Resource": "*"},
    ]
    if aws.private_route:
        checks.append(
            {
                "Effect": "Allow",
                "Action": ["ec2:DescribeVpcEndpoints", "ec2:DescribeNetworkInterfaces"],
                "Resource": "*",
            }
        )
    for check in checks:
        check["Condition"] = {"StringEquals": {"aws:RequestedRegion": aws.region}}
    from .aws_inference import policy_digest

    endpoint_policy = None
    if aws.private_route:
        endpoint_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    **statement,
                    "Principal": "*",
                    "Condition": {
                        "StringEquals": {
                            "aws:PrincipalAccount": aws.account_id,
                            **(
                                {"bedrock:InferenceProfileArn": profile_arn(endpoint)}
                                if statement is invoke_models
                                else {}
                            ),
                        }
                    },
                }
                for statement in (invoke_profile, invoke_models)
            ],
        }
    return {
        "endpoint": endpoint.name,
        "account_id": aws.account_id,
        "region": aws.region,
        "destination_regions": sorted(profile.destination_regions),
        "resources_changed": 0,
        "model_requests_made": 0,
        "runtime_policy": {"Version": "2012-10-17", "Statement": [invoke_profile, invoke_models]},
        "readiness_policy": {"Version": "2012-10-17", "Statement": checks},
        "vpc_endpoint_policy": endpoint_policy,
        "vpc_endpoint_policy_sha256": policy_digest(endpoint_policy) if endpoint_policy else None,
        "review": [
            "Review every listed destination region for this data before approving its digest.",
            "Use a dedicated workload role. No training or hosting permissions are granted.",
            "The exact profile and destination set are checked again before every request.",
            "No inference, fallback, retry or policy attachment is performed by this plan.",
            "Converse supports complete text replies and JSON actions, without streaming or tools.",
        ],
    }
