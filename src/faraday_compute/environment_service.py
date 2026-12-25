"""Environment imports and durable, budgeted workflow comparisons."""

import json
import uuid
from decimal import Decimal

from . import comparison_traces, dataset_history, environment_timeouts, prompt_search
from .comparison_protocol import comparison_contract, comparison_session
from .config import Settings
from .environment_accounting import project_requests
from .environment_checks import ComparisonBlocked, issue
from .environment_data import EnvironmentStore
from .environment_metrics import measurements
from .environment_models import DatasetBenchmarkPreview, EnvironmentBenchmark, EnvironmentSpec
from .environment_runtime import (
    act_tool,
    native_action,
)
from .environment_schedule import batches, pacing_expiry, selected_tasks
from .inference import InferenceService
from .inference_budget import micro
from .inference_models import ChatRequest
from .provider_config import personal_destination
from .source_data import encode, sha
from .source_eligibility import SourceEligibility
from .store import Conflict, now
from .workspace_budget import BudgetExceeded, require_funds


class EnvironmentService:
    def __init__(self, settings: Settings, inference: InferenceService | None = None):
        self.tenant = settings.tenant
        self.settings = settings
        self.inference = inference or InferenceService(settings)
        self.store = self.inference.store
        self.eligibility = SourceEligibility(settings, self.store)
        self.artifacts = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
        from .workflow_evaluations import WorkflowEvaluations

        self.evaluations = WorkflowEvaluations(self)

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
        if spec.source_ref.startswith("dataset:"):
            raise Conflict("Build directly from the approved dataset")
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
            **({"dataset_id": manifest["dataset_id"]} if manifest.get("dataset_id") else {}),
            "source_eligibility": self.eligibility.inspect(manifest),
        }

    @staticmethod
    def specification(spec):
        # Preserve existing approvals when optional fields are unused.
        return spec.model_dump(
            mode="json",
            exclude={
                k
                for k in ("personal_providers", "prompt_search", "task_deadline_ms")
                if not getattr(spec, k)
            },
        )

    def plan(
        self,
        identifier: str,
        spec: EnvironmentBenchmark,
        *,
        remaining_by_model=None,
        include_budget_details=False,
    ) -> dict:
        return self._plan(
            self.artifacts, identifier, spec, remaining_by_model, include_budget_details
        )

    def estimate_dataset(
        self, artifacts: EnvironmentStore, identifier: str, preview: DatasetBenchmarkPreview
    ):
        """Price the temporary tasks using workspace limits. Never export a runnable plan."""
        plan = self._plan(artifacts, identifier, preview.benchmark, None, False)
        budgets = plan["budgets"]
        # Several models may share a budget. A partial price would understate the hold.
        total = None
        if budgets and all(plan["budget_contracts"].values()):
            total = format(sum(Decimal(b["reserved_usd"]) for b in budgets.values()), ".6f")
        return {
            "spec": plan["spec"],
            "partition_size": plan["partition_size"],
            "unique_tasks_per_model": plan["unique_tasks_per_model"],
            "maximum_model_requests": plan["maximum_model_requests"],
            "maximum_hold_usd": total,
            "issues": plan["issues"],
            "reserved": False,
            "retained": False,
        }

    def _plan(
        self,
        artifacts: EnvironmentStore,
        identifier: str,
        spec: EnvironmentBenchmark,
        remaining_by_model,
        include_budget_details: bool,
    ) -> dict:
        from .harbor_rollouts import execution_contract

        manifest = artifacts.load("environments", identifier)
        self.eligibility.require(manifest)
        engine = execution_contract(self.settings)
        if spec.blind_review and not manifest.get("dataset_id"):
            raise Conflict("Choose an environment built from an approved dataset for blind review.")
        if spec.protocol == "direct_answer" and manifest["tool_names"]:
            raise Conflict("Choose a tool protocol for environments with recorded calls")
        tasks = selected_tasks(artifacts.tasks(identifier, spec.split), spec.max_cases)
        schedule = batches(tasks, spec)
        if spec.prompt_search:
            schedule = prompt_search.schedule(
                schedule[0], manifest["metric"], artifacts.tasks(identifier, "train"), tasks
            )
        per_model = sum(b["maximum_requests"] for b in schedule if b["model"] == spec.models[0])
        maximum = per_model * len(spec.models)
        if maximum > spec.max_requests:
            limit = issue("comparison_allowance")
            limit["message"] = (
                f"This comparison needs up to {maximum} requests for {len(tasks)} tasks "
                f"per model. The selected limit is {spec.max_requests}."
            )
            if maximum > 256:
                limit["next_step"] = (
                    "Choose fewer tasks, models or repeats. The run limit is 256 requests."
                )
            raise ComparisonBlocked([limit])
        endpoints = []
        for name in spec.models:
            try:
                endpoints.append(self.inference.endpoint(name))
            except (KeyError, ValueError):
                raise ComparisonBlocked([issue("endpoint_unavailable", endpoint=name)]) from None
        if set(spec.personal_providers) - {e["config"]["provider"] for e in endpoints}:
            raise ComparisonBlocked([issue("personal_provider")])
        reservations, issues, capture_contracts = {}, [], {}
        if expired := pacing_expiry(schedule, spec):
            issues.append(issue("comparison_rate_deadline", endpoint=expired))
        if len(tasks) < spec.concurrency:
            issues.append(issue("comparison_tasks"))
        for endpoint in endpoints:
            name, budget = endpoint["config"]["name"], endpoint["budget"]
            capture_contracts[name], compatible = comparison_traces.capture_contract(
                endpoint, manifest, blind_review=spec.blind_review
            )
            if spec.blind_review and (
                not compatible or "output" not in capture_contracts[name]["fields"]
            ):
                issues.append(issue("reply_capture_required", endpoint=name))
            elif not compatible:
                issues.append(issue("capture_policy_mismatch", endpoint=name))
            if (
                spec.protocol == "native_tools"
                and endpoint["config"].get("tool_calling") != "native"
            ):
                issues.append(issue("native_tools", endpoint=name))
            if not endpoint["enabled"]:
                issues.append(issue("endpoint_paused", endpoint=name))
            required = per_model if remaining_by_model is None else remaining_by_model[name]
            if endpoint["requests_remaining"] < required:
                issues.append(issue("request_allowance", endpoint=name))
            if endpoint["config"]["limits"]["max_concurrency"] < spec.concurrency:
                issues.append(issue("comparison_concurrency", endpoint=name))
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
                        "max_concurrency": budget["config"]["max_concurrency"],
                    },
                )
                item["reserved_usd"] += required * Decimal(
                    budget["config"]["reserve_per_request_usd"]
                )
            config = endpoint["config"]
            if config["provider"] in spec.personal_providers:
                if not personal_destination(
                    config["provider"], config["base_url"], config.get("aws")
                ):
                    issues.append(issue("personal_provider", endpoint=name))
            elif endpoint["credential_configured"] is False:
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
                    fits = all(
                        self.chat_request(name, reference, spec, prefix).input_characters()
                        <= endpoint["config"]["limits"]["max_input_chars"]
                        for prefix in {b.get("prompt_prefix", "") for b in schedule}
                    )
                except ValueError:
                    fits = False
                if not fits:
                    issues.append(issue("context_limit", endpoint=name))
                    break
        # Combine all endpoints, including different budgets under the same project.
        projects = {
            e["budget"]["config"]["name"]: e["budget"]["config"]["project"]
            for e in endpoints
            if e["budget"]
        }
        required_by_project = {}
        for name, item in reservations.items():
            project = projects[name]
            required_by_project[project] = required_by_project.get(project, 0) + micro(
                item["reserved_usd"]
            )
            if item["max_concurrency"] < spec.concurrency:
                issues.append(issue("comparison_budget_concurrency", budget=name))
            if not item["enabled"]:
                issues.append(issue("budget_paused", budget=name))
            if item["reserved_usd"] > Decimal(item["available_usd"]):
                issues.append(issue("budget_allowance", budget=name))
            item["reserved_usd"] = str(item["reserved_usd"])
        with self.store.connection() as db:
            db.execute("BEGIN")
            try:
                require_funds(db, required_by_project)
            except BudgetExceeded as exc:
                blocked = issue("monthly_budget", budget=exc.scope)
                # Only budget admins may inspect project balances. Report the figures
                # checked here, before other submissions have a chance to change them.
                if include_budget_details:
                    blocked.update(available_usd=exc.available, required_usd=exc.required)
                issues.append(blocked)
        body = {
            "environment_id": identifier,
            **({"dataset_id": manifest["dataset_id"]} if manifest.get("dataset_id") else {}),
            "evidence_kind": manifest["evidence_kind"],
            "spec": self.specification(spec),
            "cases_per_model": sum(
                len(b["task_ids"])
                for b in schedule
                if b["model"] == spec.models[0] and b["phase"] != "candidate"
            ),
            "partition_size": manifest["counts"][spec.split],
            "unique_tasks_per_model": len(tasks),
            "measured_cases_per_model": len(tasks) * spec.repetitions,
            "batches": schedule,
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
            "protocol_contract": comparison_contract(spec.protocol),
            "execution_contract": engine,
            "model_contracts": {
                e["config"]["name"]: {
                    k: e["config"].get(k)
                    for k in (
                        "model",
                        "model_revision",
                        "provider",
                        "base_url",
                        "chat_template_ref",
                        "chat_template_sha256",
                        "temperature",
                        "reasoning_effort",
                        "pricing",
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
        self.evaluations.bind(body)
        if spec.split == "test":
            with self.store.connection() as db:
                body["test_used"] = self.evaluations.used(db, identifier)
        body["digest"] = sha(encode(body))
        # Bind approval to the data, model, protocol and allowance contracts.
        # Current availability can change while queued; it is rechecked at dispatch.
        body["approval_digest"] = self.approval_digest(body)
        return body

    @staticmethod
    def approval_digest(body):
        return sha(
            encode(
                {
                    key: body[key]
                    for key in (
                        "environment_id",
                        "evidence_kind",
                        "spec",
                        "cases_per_model",
                        "unique_tasks_per_model",
                        "measured_cases_per_model",
                        "batches",
                        "maximum_model_requests",
                        "endpoint_digests",
                        "budget_contracts",
                        "capture_contracts",
                        "protocol_contract",
                        "execution_contract",
                        "model_contracts",
                    )
                    + (("evaluation_policy",) if body.get("evaluation_policy") else ())
                }
            )
        )

    @staticmethod
    def session(task, spec):
        return comparison_session(task, spec.protocol)

    @staticmethod
    def chat_request(name, session, spec, prefix=""):
        messages = session.messages
        if prefix:
            if not spec.prompt_search or len(messages) != 1 or messages[0]["role"] != "user":
                raise ValueError("Prompt search requires a single direct input")
            messages = [{"role": "user", "content": prefix + messages[0]["content"]}]
        return ChatRequest(
            model=name,
            messages=messages,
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
            dataset_history.register(db, report["id"], report["plan"])
            return
        with self.store.connection() as db:
            self._save(report, db)

    def reports(self):
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT body FROM environment_benchmarks ORDER BY rowid DESC LIMIT 100"
            ).fetchall()
        return [self.report(json.loads(r["body"])["id"]) for r in rows]

    def report(self, identifier: str, db=None):
        from .environment_runs import execution

        if db is None:
            with self.store.connection() as connection:
                connection.execute("BEGIN")
                return self.report(identifier, connection)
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
        if (
            control
            and control.get("state") == "interrupted"
            and control.get("reason") == "operator_restarted"
            and not control.get("stop_requested_at")
            and not report.get("stop_reason")
        ):
            from .environment_resume import remaining

            try:
                remaining(report)
            except (ValueError, KeyError, TypeError):
                pass
            else:
                report["continuation_available"] = True
        if (
            control
            and control.get("state") == "completed"
            and not control.get("stop_requested_at")
            and not report.get("original_timeouts")
            and any(
                a.get("failure_code") in environment_timeouts.TIMEOUTS
                for a in report.get("request_attempts", [])
            )
        ):
            try:
                details, _, _ = environment_timeouts.schedule(report, self, db)
            except (KeyError, ValueError, TypeError):
                pass
            else:
                report["retryable_timeouts"] = details["remaining_requests"]
        if report["plan"]["spec"].get("prompt_search"):
            report["comparison_metrics"] = prompt_search.baseline_metrics(report)
            report["prompt_search"] = prompt_search.results(report)
        else:
            report["comparison_metrics"] = measurements(report)
        evaluation = self.evaluations.assess(report, db)
        if evaluation is not None:
            report["evaluation"] = evaluation
        return report

    @staticmethod
    def new_report(plan, run_id=None):
        return {
            "id": str(uuid.UUID(run_id)) if run_id else str(uuid.uuid4()),
            "created_at": now(),
            "status": "incomplete",
            "plan": plan,
            "cases": [],
            "batches": [],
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
        provider_keys=None,
    ) -> dict:
        if set(spec.personal_providers) != set(provider_keys or {}):
            raise ComparisonBlocked([issue("personal_provider")])
        limits = None
        if prepared and prepared.get("resume"):
            from .environment_resume import remaining

            if prepared.get("original_timeouts"):
                details = environment_timeouts.check_dispatch(self, prepared)
            else:
                details, _, _ = remaining(prepared)
            if details != prepared["resume"]:
                raise ComparisonBlocked([issue("resume_unavailable")])
            limits = details["remaining_by_model"]
        plan = (
            self.plan(identifier, spec, remaining_by_model=limits)
            if limits is not None
            else self.plan(identifier, spec)
        )
        if plan["blockers"]:
            raise ComparisonBlocked(plan["issues"])
        if prepared and (
            plan["approval_digest"] != prepared["plan"]["approval_digest"]
            or (
                (provider_keys or spec.prompt_search or limits is not None)
                and self.approval_digest(prepared["plan"]) != plan["approval_digest"]
            )
        ):
            raise ComparisonBlocked([issue("choices_changed")])
        tasks = selected_tasks(self.artifacts.tasks(identifier, spec.split), spec.max_cases)
        manifest = self.artifacts.load("environments", identifier)
        report = prepared or self.new_report(plan, run_id)
        if prepared:
            report["status"] = "incomplete"
        else:
            self._insert_report(report)
        return self._execute(spec, tasks, manifest, report, authorize, provider_keys)

    def _insert_report(self, report):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM environment_benchmarks WHERE id=?", (report["id"],)
            ).fetchone():
                raise Conflict(
                    "Benchmark ID already used; inspect the saved report before retrying"
                )
            self.evaluations.claim(report["plan"], report["id"], db)
            db.execute(
                "INSERT INTO environment_benchmarks VALUES (?,?)",
                (report["id"], json.dumps(report)),
            )
            dataset_history.register(db, report["id"], report["plan"])

    def _execute(self, spec, tasks, manifest, report, authorize, provider_keys=None):
        from .environment_execution import ComparisonExecution

        execution = ComparisonExecution(
            self, spec, tasks, manifest, report, authorize, provider_keys
        )
        if self.settings.workflow_engine == "harbor":
            from .harbor_rollouts import run

            run(execution)
        else:
            execution.run()
        return execution.finish()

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
                        and r.get("phase") != "candidate"
                        and r["status"]
                        not in ("pending", "running", "awaiting_verification", "interrupted")
                        and (r["status"] != "cancelled" or r["requests"] > 0)
                    ]
                ),
                "planned_cases": report["plan"]["cases_per_model"],
                "passed": sum(r["passed"] for r in selected),
                "coverage_gaps": sum(r["status"] == "out_of_coverage" for r in selected),
            }
            for name in report["plan"]["spec"]["models"]
        ]
