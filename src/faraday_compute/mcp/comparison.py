"""A signed-in MCP client can request one reviewed comparison per deployment.

The cloud identity can enqueue only the configured manifest. Separate provider
workers claim that manifest and publish aggregate receipts. No prompts, cloud
credentials, scripts, host names or storage locations are accepted over MCP.
"""

import asyncio
import hashlib
import json
import time
from typing import Annotated, Literal

from botocore.exceptions import ClientError
from mcp import types
from mcp.server import Server
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .. import __version__

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")]
Positive = Annotated[int, Field(gt=0, le=100_000_000)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Arm(Strict):
    provider: Name
    model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.:/_-]{0,100}$")]
    compute: Name
    ceiling_cents: Positive


class Plan(Strict):
    workspace: Name
    run: Name
    manifest_sha256: Digest
    test_sha256: Digest
    train_rows: Positive
    test_rows: Positive
    expires_at: int = Field(gt=0)
    ceiling_cents: Positive
    arms: dict[Name, Arm] = Field(min_length=2, max_length=16)

    @model_validator(mode="after")
    def within_budget(self):
        if sum(arm.ceiling_cents for arm in self.arms.values()) > self.ceiling_cents:
            raise ValueError("Overcommitted plan")
        return self

    @property
    def digest(self):
        data = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode()).hexdigest()


class Request(Strict):
    run: Name
    quote_sha256: Digest
    ceiling_cents: Positive
    approve: bool


class Metrics(Strict):
    correct: int = Field(ge=0)
    total: Positive
    p50_ms: float = Field(ge=0)
    p95_ms: float = Field(ge=0)
    inference_usd: float = Field(ge=0)
    total_usd: float = Field(ge=0)
    basis: Literal["gpu_active", "api_tokens"]
    evidence_sha256: Digest


class Receipt(Strict):
    quote_sha256: Digest
    arm: Name
    test_sha256: Digest
    phase: Literal["claimed", "starting", "training", "evaluating", "completed", "failed"]
    metrics: Metrics | None = None


class Comparison:
    def __init__(self, s3, bucket, prefix, plan: Plan):
        self.s3, self.bucket, self.prefix, self.plan = s3, bucket, prefix, plan

    def read(self, name):
        try:
            obj = self.s3.get_object(Bucket=self.bucket, Key=self.prefix + name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "NoSuchKey":
                return None
            # S3 masks missing keys as AccessDenied without a bucket-wide List grant.
            if exc.response["Error"]["Code"] == "AccessDenied":
                key = self.prefix + name
                listing = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=key, MaxKeys=1)
                if not any(row["Key"] == key for row in listing.get("Contents", [])):
                    return None
            raise
        raw = obj["Body"].read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized object")
        return json.loads(raw)

    def once(self, name, data):
        try:
            self.s3.put_object(
                Bucket=self.bucket,
                Key=self.prefix + name,
                Body=json.dumps(data).encode(),
                IfNoneMatch="*",
                ServerSideEncryption="AES256",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "PreconditionFailed":
                return False
            raise
        return True

    @property
    def ticket(self):
        return {
            "run": self.plan.run,
            "quote_sha256": self.plan.digest,
            "ceiling_cents": self.plan.ceiling_cents,
            "approve": True,
        }

    def live(self):
        return time.time() < self.plan.expires_at

    def requested(self):
        ticket = self.read("request.json")
        if ticket is None:
            return False
        if Request.model_validate(ticket).model_dump() != self.ticket:
            raise ValueError("Mismatched request")
        return True

    def claim(self, arm):
        """Provider-side only. Never retry a launch on a lost acknowledgement."""
        if arm not in self.plan.arms or not self.live() or not self.requested():
            return False
        return self.once(f"claims/{arm}.json", self.ticket)

    def status(self):
        requested = self.requested()
        arms = {}
        if requested:
            for key, arm in self.plan.arms.items():
                payload = self.read(f"results/{key}.json")
                if payload is None:
                    arms[key] = {"phase": "queued" if self.live() else "unreported"}
                    continue
                receipt = Receipt.model_validate(payload)
                m = receipt.metrics
                if (
                    receipt.arm != key
                    or receipt.quote_sha256 != self.plan.digest
                    or receipt.test_sha256 != self.plan.test_sha256
                    or (receipt.phase == "completed") != (m is not None)
                    or (
                        m
                        and (
                            m.total != self.plan.test_rows
                            or m.correct > m.total
                            or m.p95_ms < m.p50_ms
                            or m.inference_usd > m.total_usd
                            or m.total_usd > arm.ceiling_cents / 100
                        )
                    )
                ):
                    raise ValueError("Mismatched receipt")
                arms[key] = receipt.model_dump(exclude_none=True)
        return {
            "run": self.plan.run,
            "quote_sha256": self.plan.digest,
            "requested": requested,
            "expired": not self.live(),
            "arms": arms,
        }

    def handle(self, name, arguments):
        if name == "start_comparison":
            request = Request.model_validate(arguments)
            if not self.live() or request.model_dump() != self.ticket:
                raise ValueError("Approval mismatch")
            created = self.once("request.json", self.ticket)
            if not created and not self.requested():
                raise ValueError("Check status")
            return {
                "run": self.plan.run,
                "accepted": True,
                "new": created,
                "quote_sha256": self.plan.digest,
            }
        Strict.model_validate(arguments)
        if name == "quote_comparison":
            return {
                **self.plan.model_dump(),
                "quote_sha256": self.plan.digest,
                "expired": not self.live(),
            }
        if name == "comparison_status":
            return self.status()
        raise ValueError("Unsupported tool")


def create_server(comparison):
    tools = {
        "quote_comparison": (Strict, "Review the frozen dataset, model arms and gross spend cap."),
        "start_comparison": (Request, "Enqueue the quoted run once after explicit approval."),
        "comparison_status": (Strict, "Read validated progress and matched results by provider."),
    }

    async def listing(ctx, params):
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=name,
                    description=desc,
                    input_schema=spec.model_json_schema(),
                    annotations=types.ToolAnnotations(
                        read_only_hint=name != "start_comparison",
                        idempotent_hint=True,
                        open_world_hint=True,
                    ),
                )
                for name, (spec, desc) in tools.items()
            ]
        )

    async def invoke(ctx, params):
        try:
            result = await asyncio.to_thread(comparison.handle, params.name, params.arguments or {})
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(result))],
                structured_content=result,
            )
        except Exception:
            return types.CallToolResult(
                is_error=True,
                content=[
                    types.TextContent(
                        type="text",
                        text="Check the quote and status before retrying.",
                    )
                ],
            )

    return Server(
        "faraday-compute-comparisons",
        version=__version__,
        instructions="Quote first. Start only with explicit approval for the exact quote and cap.",
        on_list_tools=listing,
        on_call_tool=invoke,
    )
