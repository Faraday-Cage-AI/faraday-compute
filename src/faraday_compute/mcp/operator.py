"""One fixed origin, operator identity and workspace per compute target."""

import asyncio
import os
import re
from contextlib import asynccontextmanager
from decimal import Decimal
from time import monotonic
from uuid import UUID, uuid4

import httpx
from pydantic import Field, StrictBool, TypeAdapter

from ..config import Settings
from ..connectors import strict_json
from ..inference_budget import USD
from ..learning_models import Contract, Digest
from ..local_lora.issues import WORKER_HEADER, WORKER_HINTS
from ..source_data import encode

money = TypeAdapter(USD).validate_python


class Problem(Exception):
    """Only messages safe for the MCP client belong here."""


class SubmissionDeclined(Problem):
    """The operator explicitly declined this specific managed run POST."""


def _gateway_wait(response):
    value = response.headers.get("Retry-After")
    if value is not None and re.fullmatch(r"[0-9]{1,2}", value):
        return int(value)
    return None


class MissingHoldRoute(Problem):
    """The operator has no stage-level budget report at this path."""


class OperatorConflict(Problem):
    """The selected resource exists but its current state blocks the request."""


class Page(Contract):
    offset: int = Field(default=0, ge=0, strict=True)
    limit: int = Field(default=20, ge=1, le=50, strict=True)

    def select(self, rows):
        end = self.offset + self.limit
        return {"items": rows[self.offset : end], "next_offset": end if end < len(rows) else None}


class Start(Contract):
    run_id: UUID
    approval_digest: Digest
    approved: StrictBool
    max_hold_usd: USD


class Stop(Contract):
    run_id: UUID
    confirm_workspace: str
    approved: StrictBool

    def check(self, operator):
        if not self.approved or self.confirm_workspace != operator.workspace:
            raise Problem("Confirm the run ID and connected workspace before stopping.")


def fields(record, names):
    return {key: record[key] for key in names.split() if key in record}


class PreviewStore:
    """Expiring reviewed projections. No network, database or workspace identity."""

    def __init__(self):
        self.pending = {}

    def contains_token(self, encoded):
        # A standalone preview has no operator credentials. Content redaction is separate.
        return False

    def remember(self, kind, value, identifier=None, *, lifetime=1200):
        # Bound both the number and lifetime of in-memory previews, including while idle.
        identifier = identifier or uuid4()
        if len(self.pending) >= 8:
            self.pending.pop(next(iter(self.pending)))
        self.pending[identifier] = (kind, value)
        asyncio.get_running_loop().call_later(lifetime, self.pending.pop, identifier, None)
        return str(identifier)

    def review(self, kind, identifier):
        entry = self.pending.get(identifier)
        if not entry or entry[0] != kind:
            raise Problem("Missing, expired or used preview. Check Studio before starting again.")
        return entry[1]


class Operator(PreviewStore):
    def __init__(
        self, origin, token, workspace, max_hold=None, *, transport=None, private_studio=False
    ):
        if not re.fullmatch(r"home|ws-[0-9a-f]{16}", workspace):
            raise ValueError("Invalid workspace")
        url = httpx.URL(origin)
        if (
            not re.fullmatch(r"https?://[^\s/@?#\\]+/?", origin)
            or not url.host
            or url.userinfo
            or (url.scheme != "https" and url.host not in {"127.0.0.1", "::1", "localhost"})
        ):
            raise ValueError("Use a trusted HTTPS origin or loopback HTTP")
        if not re.fullmatch(r"[!-~]{32,4096}", token):
            raise ValueError("Missing or invalid operator token")
        self._credential = token
        self.private_studio = private_studio
        self.target = "default"
        self.targets = {self.target: self}
        self.workspace = workspace
        self.tenant = None
        self.max_hold = money(max_hold) if max_hold is not None else None
        prefix = "" if workspace == "home" else f"/w/{workspace}"
        self.http = httpx.AsyncClient(
            base_url=str(url).rstrip("/") + prefix + "/v1/",
            headers={"Authorization": "Bearer " + token},
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            timeout=90,
        )
        super().__init__()
        self.checkpoint_stores = {}

    @classmethod
    def from_env(cls):
        try:
            return cls(
                os.getenv("FARADAY_URL", "http://127.0.0.1:8080"),
                Settings.from_env().token,
                os.getenv("FARADAY_WORKSPACE", "home"),
                os.getenv("FARADAY_MCP_MAX_HOLD_USD"),
            )
        except (ValueError, httpx.InvalidURL, OSError):
            raise SystemExit(
                "Check FARADAY_URL, FARADAY_WORKSPACE, FARADAY_API_TOKEN or its _FILE, "
                "and optional FARADAY_MCP_MAX_HOLD_USD."
            ) from None

    def studio_path(self, page: str) -> str:
        # Include Home explicitly. A browser tab can remember a different project.
        return f"/studio/{page}?workspace={self.workspace}"

    @property
    def budget_path(self):
        return self.studio_path("budgets")

    def contains_token(self, encoded):
        return any(encode(op._credential)[1:-1] in encoded for op in self.targets.values())

    async def check_session(self):
        session = await self.request("session")
        tenant = session.get("tenant")
        if (
            session.get("method") != "operator_token"
            or session.get("role") != "operator"
            or not tenant
            or (self.workspace != "home" and tenant != self.workspace)
            or self.tenant not in {None, tenant}
        ):
            raise Problem("Unexpected operator identity or workspace. Check the connection.")
        self.tenant = tenant

    @asynccontextmanager
    async def _stream(self, method, route, payload, headers, wait_for_restart):
        # Only the two identity reads can repeat. Never replay the enclosing tool.
        retry_read = method == "GET" and route in {"workspaces", "session"} and payload is None
        # A release can return fast 502s for 15 seconds. Count earlier
        # gateway waits toward the 16 s target, but keep retries spaced out.
        started = monotonic()
        deadline = started + 22
        waited = 0
        for attempt, target in enumerate((2, 6, 16, None)):
            async with self.http.stream(method, route, json=payload, headers=headers) as response:
                status = response.status_code
                if (
                    not retry_read
                    or target is None
                    or status not in {502, 503, 504, 530}
                    or (attempt > 0 and status != 502)
                ):
                    yield response
                    return
                # Only a continuous run of 502s gets more than one retry.
                retry_read = status == 502
                delay = max(2, target - waited)
                if "Retry-After" in response.headers:
                    minimum = _gateway_wait(response)
                    # Do not guess about dates, conflicting headers or busy origins.
                    if status != 502 or minimum is None:
                        yield response
                        return
                    delay = max(delay, minimum)
                    # Only an explicit directory lookup may extend the deadline.
                    # Allow one more GET, with no second recovery window.
                    if wait_for_restart and route == "workspaces" and 22 <= minimum <= 60:
                        deadline = started + 65
                        retry_read = False
                if monotonic() + delay > deadline:
                    yield response
                    return
            # Release the failed stream before waiting. Cancellation must stop discovery.
            await asyncio.sleep(delay)
            waited += delay
            if monotonic() > deadline:
                raise Problem(f"Operator HTTP {status}. Workspace discovery timed out.")

    async def request(
        self,
        route,
        payload=None,
        *,
        key=None,
        profile_sha256=None,
        workflow_sha256=None,
        method=None,
        wait_for_restart=False,
    ):
        # Routes are constants, optionally extended with validated UUIDs, digests or slugs.
        headers = {"Idempotency-Key": str(key)} if key else {}
        if profile_sha256 is not None:
            headers["X-Faraday-Profile-SHA256"] = TypeAdapter(Digest).validate_python(
                profile_sha256
            )
        if workflow_sha256 is not None:
            headers["X-Faraday-Workflow-SHA256"] = TypeAdapter(Digest).validate_python(
                workflow_sha256
            )
        verb = method or ("GET" if payload is None else "POST")
        async with self._stream(verb, route, payload, headers, wait_for_restart) as response:
            if not response.is_success:
                # Error pages, validation details and provider failures can include private inputs.
                hint = {
                    401: "Check the installation token.",
                    403: "Access denied.",
                    404: "Check the workspace and resource ID.",
                    409: "Check existing records, permissions, capacity and budgets in Studio.",
                    413: "Reduce the input size.",
                    422: "Check the fields and operator version.",
                }.get(response.status_code, "Check the operator connection and health.")
                if response.status_code in {502, 503, 504, 530}:
                    seconds = _gateway_wait(response)
                    wait = ""
                    if seconds:
                        unit = "second" if seconds == 1 else "seconds"
                        wait = f" Wait at least {seconds} {unit} before another request."
                    if (
                        response.status_code == 503
                        and verb == "POST"
                        and route == "managed-runs"
                        and response.headers.get("X-Faraday-Request-Accepted") == "false"
                    ):
                        raise SubmissionDeclined(
                            f"Operator HTTP 503. This submission was declined.{wait} "
                            "Review and approve a fresh training quote before starting."
                        )
                    hint = "Studio is temporarily unavailable." + wait
                if response.status_code == 404 and route.split("/", 1)[0] == "workspace-budget":
                    hint = (
                        "Monthly budget data unavailable. Check the workspace and Studio "
                        "operator version before assuming funds are available."
                    )
                if (
                    response.status_code == 404
                    and route.endswith("/benchmark-plan")
                    and route.startswith("environments/")
                ):
                    hint = "Check environment_id. Use dataset_id for a dev estimate."
                if response.status_code == 404 and route.endswith("/benchmark-preview"):
                    hint = "Check the dataset_id, workspace and Studio operator version."
                if (
                    response.status_code == 422
                    and route.startswith("workspace-budget/aws-billing?")
                    and "group_by_profile=true" in route
                ):
                    hint = "Check the Studio version or review one profile at a time."
                # Do not forward response text or unknown header values to the client.
                if response.status_code == 409 and route.split("/", 1)[0] == "local-lora":
                    hint = WORKER_HINTS.get(response.headers.get(WORKER_HEADER, ""), hint)
                if response.status_code == 404 and route.partition("?")[0] in {
                    "workspace-budget/compute-holds",
                    "workspace-budget/aws-billing",
                }:
                    raise MissingHoldRoute(f"Operator HTTP 404. {hint}")
                error = OperatorConflict if response.status_code == 409 else Problem
                raise error(f"Operator HTTP {response.status_code}. {hint}")
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                if len(raw) + len(chunk) > 16 * 1024 * 1024:
                    raise Problem("Operator reply too large. Look up an individual run in Studio.")
                raw.extend(chunk)
        return strict_json(raw.decode())

    def approve(self, kind, args: Start):
        preview = self.review(kind, args.run_id)
        if not args.approved or args.approval_digest != preview["approval_digest"]:
            raise Problem("Review and approve this exact preview before starting.")
        if self.max_hold is None:
            raise Problem("Starts disabled. Configure FARADAY_MCP_MAX_HOLD_USD on the MCP host.")
        if money(preview["total_hold_usd"]) > min(self.max_hold, args.max_hold_usd):
            raise Problem("The quoted hold exceeds the approved or host limit.")
        # Consume before the first await. A lost response must never trigger another dispatch.
        self.pending.pop(args.run_id)
        return preview


def host_limit(cap: Decimal | None, hold: str):
    """Compare the entire quote to the MCP host ceiling without changing the Studio quote."""
    amount = money(hold)
    limit = money(cap) if cap is not None else None
    if not limit:
        return {
            "status": "starts_disabled",
            "max_hold_usd": None if limit is None else dollars(limit),
        }
    return {
        "status": "within_limit" if amount <= limit else "exceeds_limit",
        "max_hold_usd": dollars(limit),
        "shortfall_usd": dollars(max(Decimal(0), amount - limit)),
    }


def dollars(amount: Decimal):
    return format(amount, ".6f")
