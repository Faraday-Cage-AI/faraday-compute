"""Environment imports and durable, budgeted workflow comparisons."""

import json
import time
import uuid
from decimal import Decimal

from . import comparison_traces
from .config import Settings
from .environment_accounting import failure_code, project_requests
from .environment_checks import ComparisonBlocked, issue
from .environment_data import EnvironmentStore
from .environment_models import EnvironmentBenchmark, EnvironmentSpec
from .environment_runtime import (
    NativeReplaySession,
    ReplaySession,
    act_tool,
    native_action,
    parse_action,
    protocol_metadata,
)
from .inference import InferenceError, InferenceService
from .inference_models import ChatRequest
from .source_data import encode, sha
from .source_eligibility import SourceBlocked, SourceEligibility
from .store import Conflict, now


class EnvironmentService:
    def __init__(self, settings: Settings, inference: InferenceService | None = None):
        self.tenant = settings.tenant
        self.settings = settings
        self.inference = inference or InferenceService(settings)
        self.store = self.inference.store
        self.eligibility = SourceEligibility(settings, self.store)
        self.artifacts = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS environment_benchmarks "
                "(id TEXT PRIMARY KEY, body TEXT NOT NULL)"
            )
        comparison_traces.initialize(self.store)

    def create(
        self, spec: EnvironmentSpec, content: str, trace_export_id=None, actor="local-operator"
    ) -> dict:
        if spec.policy.tenant != self.tenant:
            raise ValueError("Environment data must belong to this tenant")
        if trace_export_id is not None:
            from .trace_environments import TraceEnvironments
            from .traces import TraceService

            return TraceEnvironments(TraceService(self.settings), self.artifacts).import_export(
                trace_export_id, spec, content, actor
            )
        if spec.source_ref.startswith("trace-export:"):
            raise Conflict("Include the trace export ID or build from reviewed traces in the inbox")
        return self.artifacts.build_environment(spec, content)

    def detail(self, identifier):
        manifest = self.artifacts.load("environments", identifier)
        return {**manifest, "source_eligibility": self.eligibility.inspect(manifest)}

    def verify(self, identifier):
        manifest = self.artifacts.load("environments", identifier)
        self.eligibility.require(manifest)
        return self.artifacts.verify_replay(identifier)

    def list(self) -> dict:
        items, errors = [], []
        paths = sorted((self.artifacts.directory / "environments").glob("[a-f0-9]" * 64))
        for path in paths[:200]:
            try:
                manifest = self.artifacts.load("environments", path.name)
                items.append(self.summary(manifest))
            except (ValueError, OSError, KeyError):
                errors.append({"id": path.name, "error": "Integrity check failed"})
        return {"items": items, "errors": errors, "truncated": len(paths) > 200}

    def summary(self, manifest):
        return {
            **self.artifacts.summary(manifest),
            "name": manifest["spec"]["name"],
            "project": manifest["policy"]["project"],
            "group_counts": manifest["group_counts"],
            "tool_names": manifest["tool_names"],
            "metric": manifest["metric"],
            "source_eligibility": self.eligibility.inspect(manifest),
        }

    def plan(self, identifier: str, spec: EnvironmentBenchmark) -> dict:
        manifest = self.artifacts.load("environments", identifier)
        self.eligibility.require(manifest)
        tasks = self.artifacts.tasks(identifier, spec.split)[: spec.max_cases]
        per_model = sum(len(task["calls"]) + 1 for task in tasks)
        maximum = per_model * len(spec.models)
        if maximum > spec.max_requests:
            raise ComparisonBlocked([issue("comparison_allowance")])
        endpoints = []
        for name in spec.models:
            try:
                endpoints.append(self.inference.endpoint(name))
            except (KeyError, ValueError):
                raise ComparisonBlocked([issue("endpoint_unavailable", endpoint=name)]) from None
        reservations, issues, capture_contracts = {}, [], {}
        for endpoint in endpoints:
            name, budget = endpoint["config"]["name"], endpoint["budget"]
            capture_contracts[name], compatible = comparison_traces.capture_contract(
                endpoint, manifest
            )
            if not compatible:
                issues.append(issue("capture_policy_mismatch", endpoint=name))
            if (
                spec.protocol == "native_tools"
                and endpoint["config"].get("tool_calling") != "native"
            ):
                issues.append(issue("native_tools", endpoint=name))
            if not endpoint["enabled"]:
                issues.append(issue("endpoint_paused", endpoint=name))
            if endpoint["requests_remaining"] < per_model:
                issues.append(issue("request_allowance", endpoint=name))
            if not budget:
                issues.append(issue("missing_budget", endpoint=name))
            else:
                budget_name = budget["config"]["name"]
                item = reservations.setdefault(
                    budget_name,
                    {
                        "reserved_usd": Decimal(0),
                        "available_usd": budget["available_usd"],
                        "enabled": budget["enabled"],
                    },
                )
                item["reserved_usd"] += per_model * Decimal(
                    budget["config"]["reserve_per_request_usd"]
                )
            if endpoint["credential_configured"] is False:
                issues.append(issue("credential_missing", endpoint=name))
            for task in tasks:
                reference = self.session(task, spec)
                for index, call in enumerate(task["calls"]):
                    action = {"tool": call["name"], "arguments": call["arguments"]}
                    reference.step(
                        native_action(action, f"call-{index}")
                        if spec.protocol == "native_tools"
                        else action
                    )
                try:
                    request = self.chat_request(name, reference, spec)
                    fits = (
                        request.input_characters()
                        <= endpoint["config"]["limits"]["max_input_chars"]
                    )
                except ValueError:
                    fits = False
                if not fits:
                    issues.append(issue("context_limit", endpoint=name))
                    break
        for name, item in reservations.items():
            if not item["enabled"]:
                issues.append(issue("budget_paused", budget=name))
            if item["reserved_usd"] > Decimal(item["available_usd"]):
                issues.append(issue("budget_allowance", budget=name))
            item["reserved_usd"] = str(item["reserved_usd"])
        body = {
            "environment_id": identifier,
            "evidence_kind": manifest["evidence_kind"],
            "spec": spec.model_dump(mode="json"),
            "cases_per_model": len(tasks),
            "maximum_model_requests": maximum,
            "budgets": reservations,
            "endpoint_digests": {e["config"]["name"]: e["digest"] for e in endpoints},
            "budget_contracts": {
                e["config"]["name"]: (
                    {"name": e["budget"]["config"]["name"], "digest": e["budget"]["digest"]}
                    if e["budget"]
                    else None
                )
                for e in endpoints
            },
            "capture_contracts": capture_contracts,
            "protocol_contract": protocol_metadata(spec.protocol),
            "model_contracts": {
                e["config"]["name"]: {
                    k: e["config"].get(k)
                    for k in (
                        "model",
                        "model_revision",
                        "chat_template_ref",
                        "chat_template_sha256",
                        "temperature",
                        "completion_limit_parameter",
                        "limits",
                    )
                }
                for e in endpoints
            },
            "template_evidence": (
                "Operator declarations; remote templates are not verified by Faraday."
            ),
            "issues": issues,
            "blockers": [
                f"{item.get('endpoint') or item.get('budget')}: {item['message']}"
                for item in issues
            ],
            "model_requests_made": 0,
        }
        body["digest"] = sha(encode(body))
        # Bind approval to the data, model, protocol and allowance contracts.
        # Current availability can change while queued; it is rechecked at dispatch.
        body["approval_digest"] = sha(
            encode(
                {
                    key: body[key]
                    for key in (
                        "environment_id",
                        "evidence_kind",
                        "spec",
                        "cases_per_model",
                        "maximum_model_requests",
                        "endpoint_digests",
                        "budget_contracts",
                        "capture_contracts",
                        "protocol_contract",
                        "model_contracts",
                    )
                }
            )
        )
        return body

    @staticmethod
    def session(task, spec):
        return NativeReplaySession(task) if spec.protocol == "native_tools" else ReplaySession(task)

    @staticmethod
    def chat_request(name, session, spec):
        return ChatRequest(
            model=name,
            messages=session.messages,
            tools=[act_tool()] if spec.protocol == "native_tools" else None,
        )

    def _save(self, report: dict, db=None):
        report["updated_at"] = now()
        if db is not None:
            comparison_traces.register(db, report)
            db.execute(
                "INSERT INTO environment_benchmarks VALUES (?,?) "
                "ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (report["id"], json.dumps(report)),
            )
            return
        with self.store.connection() as db:
            self._save(report, db)

    def reports(self):
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT body FROM environment_benchmarks ORDER BY rowid DESC LIMIT 100"
            ).fetchall()
        return [self.report(json.loads(r["body"])["id"]) for r in rows]

    def report(self, identifier: str):
        from .environment_runs import execution

        with self.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute(
                "SELECT body FROM environment_benchmarks WHERE id=?", (identifier,)
            ).fetchone()
            control = execution(self.store, identifier, db)
            if not row:
                raise KeyError(identifier)
            report = json.loads(row["body"])
            report.update(project_requests(self.inference, report, db))
        report["summary"] = self.summarize(report)
        report["execution"] = control
        return report

    @staticmethod
    def new_report(plan, run_id=None):
        return {
            "id": str(uuid.UUID(run_id)) if run_id else str(uuid.uuid4()),
            "created_at": now(),
            "status": "incomplete",
            "plan": plan,
            "cases": [],
            "request_ids": [],
            "request_attempts": [],
            "responses_received": 0,
            "meaning": (
                "Recorded-path benchmark; unrecorded actions are coverage gaps. "
                "No automatic release or proof of live-system success."
            ),
        }

    def run(
        self,
        identifier: str,
        spec: EnvironmentBenchmark,
        run_id: str | None = None,
        *,
        prepared=None,
        authorize=None,
    ) -> dict:
        plan = self.plan(identifier, spec)
        if plan["blockers"]:
            raise ComparisonBlocked(plan["issues"])
        if prepared and plan["approval_digest"] != prepared["plan"]["approval_digest"]:
            raise ComparisonBlocked([issue("choices_changed")])
        tasks = self.artifacts.tasks(identifier, spec.split)[: spec.max_cases]
        manifest = self.artifacts.load("environments", identifier)
        report = prepared or self.new_report(plan, run_id)
        if prepared:
            report["status"] = "incomplete"
        else:
            self._insert_report(report)
        return self._execute(spec, tasks, manifest, report, authorize)

    def _insert_report(self, report):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM environment_benchmarks WHERE id=?", (report["id"],)
            ).fetchone():
                raise Conflict(
                    "Benchmark ID already used; inspect the saved report before retrying"
                )
            db.execute(
                "INSERT INTO environment_benchmarks VALUES (?,?)",
                (report["id"], json.dumps(report)),
            )

    def _execute(self, spec, tasks, manifest, report, authorize):
        started = time.monotonic()
        stop = False
        for name in spec.models:
            for task in tasks:
                session = self.session(task, spec)
                row = {
                    "model": name,
                    "task_id": task["id"],
                    "status": "pending",
                    "passed": False,
                    "requests": 0,
                    "usage_complete": True,
                    "tokens": 0,
                    "estimated_token_cost_usd": "0",
                }
                report["cases"].append(row)
                case_start = time.monotonic()
                self._save(report)
                for step in range(len(task["calls"]) + 1):
                    if time.monotonic() - started > 600:
                        row["status"], stop = "run_deadline", True
                        report["stop_reason"] = "run_deadline"
                        break
                    request_id = str(uuid.uuid4())
                    try:
                        with self.store.connection() as db:
                            db.execute("BEGIN IMMEDIATE")
                            # Authorization is the boundary: already-authorized calls
                            # may finish, but withdrawal blocks the next dispatch.
                            if authorize and not authorize(db, report["id"]):
                                row["status"], stop = "cancelled", True
                                report["stop_reason"] = "stop_requested"
                                self._save(report, db)
                                break
                            self.eligibility.require(manifest, db)
                            report["request_ids"].append(request_id)
                            attempt = {
                                "id": request_id,
                                "endpoint": name,
                                "task_id": task["id"],
                                "step": step + 1,
                                "at": now(),
                            }
                            report.setdefault("request_attempts", []).append(attempt)
                            self._save(report, db)
                    except SourceBlocked:
                        row["status"], stop = "source_permission_blocked", True
                        report["stop_reason"] = "source_permission_blocked"
                        self._save(report)
                        break
                    try:
                        result = self.inference.complete(
                            self.chat_request(name, session, spec), request_id
                        )
                    except (InferenceError, ValueError, OSError) as error:
                        attempt["failure_code"] = failure_code(getattr(error, "code", None))
                        attempt["before_reservation"] = (
                            isinstance(error, InferenceError) and error.before_reservation
                        )
                        row["status"], stop = "model_request_failed_or_blocked", True
                        report["stop_reason"] = "model_request_failed_or_blocked"
                        row["usage_complete"], row["estimated_token_cost_usd"] = False, None
                        self._save(report)
                        break
                    row["requests"] += 1
                    report["responses_received"] += 1
                    if result["usage"] is None:
                        row["usage_complete"] = False
                    else:
                        row["tokens"] += result["usage"]["total_tokens"]
                    cost = result["faraday"]["estimated_token_cost_usd"]
                    if cost is None or row["estimated_token_cost_usd"] is None:
                        row["estimated_token_cost_usd"] = None
                    else:
                        row["estimated_token_cost_usd"] = str(
                            Decimal(row["estimated_token_cost_usd"]) + Decimal(str(cost))
                        )
                    try:
                        message = result["choices"][0]["message"]
                        session.step(
                            message
                            if spec.protocol == "native_tools"
                            else parse_action(message["content"])
                        )
                    except (ValueError, TypeError, RecursionError):
                        session.status = "invalid_action"
                    row["status"] = session.status
                    self._save(report)
                    if session.status != "running":
                        break
                row["status"] = "step_limit" if row["status"] == "running" else row["status"]
                row["passed"] = row["status"] == "passed"
                row["elapsed_ms"] = round((time.monotonic() - case_start) * 1000, 3)
                self._save(report)
                if stop:
                    break
            if stop:
                break
        report["status"] = "stopped" if stop else "completed"
        report["finished_at"] = now()
        report["summary"] = self.summarize(report)
        self._save(report)
        return self.report(report["id"])

    @staticmethod
    def summarize(report):
        return [
            {
                "model": name,
                "completed_cases": len(
                    selected := [
                        r
                        for r in report["cases"]
                        if r["model"] == name
                        and r["status"] not in ("pending", "running", "interrupted")
                        and (r["status"] != "cancelled" or r["requests"] > 0)
                    ]
                ),
                "planned_cases": report["plan"]["cases_per_model"],
                "passed": sum(r["passed"] for r in selected),
                "coverage_gaps": sum(r["status"] == "out_of_coverage" for r in selected),
            }
            for name in report["plan"]["spec"]["models"]
        ]
