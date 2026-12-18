"""Immutable final-test criteria and atomic admission. No model or cloud calls."""

import json
import math
from decimal import Decimal

from .environment_checks import ComparisonBlocked, issue
from .environment_schedule import selected_tasks
from .portable_runtime import content_digest
from .store import Conflict, now
from .workflow_cost_models import COST_FIELDS, WorkflowCostSpec
from .workflow_costs import WorkflowCosts, cost_basis, project
from .workflow_evaluation_models import WorkflowEvaluationCriteria


def group_lower_bound(passed, count):
    if not count:
        return None
    z = 1.959963984540054
    rate = passed / count
    return (
        rate
        + z * z / (2 * count)
        - z * math.sqrt(rate * (1 - rate) / count + z * z / (4 * count * count))
    ) / (1 + z * z / count)


class WorkflowEvaluations:
    def __init__(self, environments):
        self.environments = environments
        self.store = environments.store
        self.costs = WorkflowCosts(environments)
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS workflow_evaluation_policies ("
                "id TEXT PRIMARY KEY, environment_id TEXT NOT NULL, body TEXT NOT NULL, "
                "run_id TEXT UNIQUE)"
            )

    def get(self, identifier, db=None):
        if db is None:
            with self.store.connection() as connection:
                return self.get(identifier, connection)
        row = db.execute(
            "SELECT body,run_id FROM workflow_evaluation_policies WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            raise KeyError(identifier)
        record = json.loads(row["body"])
        digest = record.pop("digest")
        if digest != content_digest(record) or record["id"] != identifier:
            raise Conflict("Evaluation rules failed their integrity check")
        return {**record, "digest": digest, "run_id": row["run_id"]}

    @staticmethod
    def used(db, environment_id, except_run=""):
        # Both admissions run under BEGIN IMMEDIATE on this workspace's store.
        # Neither a worker failure nor deleting a checkpoint restores a blind test.
        if db.execute(
            "SELECT 1 FROM improvement_final_tests WHERE source_id=?", (environment_id,)
        ).fetchone():
            return True
        # Standalone training workers can run without initializing EnvironmentService.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='environment_benchmarks'"
        ).fetchone():
            return False
        # This is an instance-local record of use, not proof of external independence.
        return bool(
            db.execute(
                "SELECT 1 FROM environment_benchmarks WHERE id!=? "
                "AND json_extract(body,'$.plan.environment_id')=? "
                "AND json_extract(body,'$.plan.spec.split')='test' LIMIT 1",
                (except_run, environment_id),
            ).fetchone()
        )

    def task_set(self, identifier, max_cases):
        manifest = self.environments.artifacts.load("environments", identifier)
        tasks = selected_tasks(self.environments.artifacts.tasks(identifier, "test"), max_cases)
        return (
            manifest,
            tasks,
            {
                "test_file_sha256": manifest["files"]["test.tasks.jsonl"],
                "tasks": [
                    {
                        "id": t["id"],
                        "group": content_digest(t["group"]),
                        "tools": sorted({c["name"] for c in t["calls"]}),
                    }
                    for t in tasks
                ],
            },
        )

    def options(self, identifier, max_cases=20):
        manifest, tasks, task_set = self.task_set(identifier, max_cases)
        self.environments.eligibility.require(manifest)
        with self.store.connection() as db:
            db.execute("BEGIN")
            records = db.execute(
                "SELECT id FROM workflow_evaluation_policies WHERE environment_id=? "
                "ORDER BY rowid DESC LIMIT 51",
                (identifier,),
            ).fetchall()
            policies = [self.get(r["id"], db) for r in records[:50]]
            costs = db.execute(
                "SELECT c.run_id,MAX(c.revision) AS revision FROM workflow_cost_plans c "
                "JOIN environment_benchmarks b ON b.id=c.run_id "
                "WHERE json_extract(b.body,'$.plan.environment_id')=? "
                "AND json_extract(b.body,'$.plan.spec.split')='dev' GROUP BY c.run_id "
                "ORDER BY MAX(c.rowid) DESC LIMIT 20",
                (identifier,),
            ).fetchall()
            plans = []
            for item in costs:
                try:
                    view = self.costs._view(
                        self.costs._basis(item["run_id"], db),
                        self.costs._latest(item["run_id"], db),
                    )
                    if not view["stale"] and all(r["complete"] for r in view["projection"]["rows"]):
                        record = view["record"]
                        plans.append(
                            {
                                "run_id": record["run_id"],
                                "revision": record["revision"],
                                "digest": record["digest"],
                                "spec": record["spec"],
                                "created_at": record["created_at"],
                            }
                        )
                except (KeyError, ValueError, OSError):
                    continue
            used = self.used(db, identifier)
        return {
            "policies": policies,
            "truncated": len(records) > 50,
            "test_used": used,
            "task_set": task_set,
            "tasks": [{"id": t["id"], "label": t["input"][:120]} for t in tasks],
            "cost_plans": plans,
            "source_eligibility": self.environments.eligibility.inspect(manifest),
        }

    def create(self, identifier, submission, actor="local-operator"):
        spec, criteria = submission.comparison, submission.criteria
        request = submission.model_dump(mode="json")
        if spec.task_deadline_ms is None:
            # Retried rule submissions from before the optional score target retain their ID.
            request["comparison"].pop("task_deadline_ms", None)
        request_digest = content_digest(request)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                previous = self.get(str(submission.id), db)
            except KeyError:
                previous = None
            if previous:
                if (
                    previous["environment_id"] == identifier
                    and previous["actor"] == actor
                    and previous["request_digest"] == request_digest
                ):
                    return previous
                raise Conflict("This rule ID already belongs to different choices")
            if self.used(db, identifier):
                raise ComparisonBlocked([issue("evaluation_test_used")])
            plan = self.environments.plan(identifier, spec)
            if plan["approval_digest"] != submission.approved_plan:
                raise ComparisonBlocked([issue("choices_changed")])
            manifest, tasks, task_set = self.task_set(identifier, spec.max_cases)
            self.environments.eligibility.require(manifest, db)
            groups = {t["group"] for t in task_set["tasks"]}
            if len(groups) < criteria.min_independent_groups:
                raise ValueError("Selected tasks have fewer independent groups than the criterion")
            if set(criteria.critical_tasks) - {t["id"] for t in tasks}:
                raise ValueError("Critical tasks must belong to this selected test set")
            if {s.tool for s in criteria.tool_slices} - {
                c["name"] for t in tasks for c in t["calls"]
            }:
                raise ValueError("Tool criteria must be represented in the selected test set")
            if any(
                not (revision := (c.get("model_revision") or "").strip())
                or revision.lower() in {"main", "master", "head", "latest", "dev", "trunk"}
                or revision.lower().startswith("refs/heads/")
                for c in plan["model_contracts"].values()
            ):
                raise ValueError("Every endpoint needs an exact reviewed model revision")
            cost_spec = None
            if criteria.cost_plan:
                ref = criteria.cost_plan
                view = self.costs._view(
                    self.costs._basis(str(ref.run_id), db), self.costs._latest(str(ref.run_id), db)
                )
                saved = view["record"]
                if (
                    not saved
                    or saved["revision"] != ref.revision
                    or saved["digest"] != ref.digest
                    or view["stale"]
                    or view["basis"]["environment_id"] != identifier
                    or view["basis"]["partition"] != "dev"
                    or not all(r["complete"] for r in view["projection"]["rows"])
                    or {m["endpoint"]: m["model_contract"] for m in view["basis"]["models"]}
                    != plan["model_contracts"]
                ):
                    raise Conflict("Refresh and review the development cost plan first")
                cost_spec = WorkflowCostSpec.model_validate(saved["spec"])
                if {m.endpoint for m in cost_spec.models} != set(spec.models) or any(
                    getattr(m, k) is None for m in cost_spec.models for k, _, _ in COST_FIELDS
                ):
                    raise ValueError("Use a complete cost plan for exactly the selected endpoints")
            record = {
                "id": str(submission.id),
                "schema_version": 1,
                "request_digest": request_digest,
                "environment_id": identifier,
                "name": submission.name,
                "created_at": now(),
                "actor": actor,
                "comparison": spec.model_dump(mode="json"),
                "criteria": criteria.model_dump(mode="json"),
                "task_set": task_set,
                "base_approval_digest": plan["approval_digest"],
                "model_contracts": plan["model_contracts"],
                "cost_spec": cost_spec.model_dump(mode="json") if cost_spec else None,
            }
            record["digest"] = content_digest(record)
            db.execute(
                "INSERT INTO workflow_evaluation_policies VALUES (?,?,?,NULL)",
                (record["id"], identifier, json.dumps(record)),
            )
            return {**record, "run_id": None}

    def bind(self, plan):
        identifier = plan["spec"].get("evaluation_policy_id")
        if not identifier:
            return
        try:
            record = self.get(identifier)
            base = {**plan, "spec": {**plan["spec"], "evaluation_policy_id": None}}
            _, _, task_set = self.task_set(plan["environment_id"], plan["spec"]["max_cases"])
            if (
                record["base_approval_digest"] != self.environments.approval_digest(base)
                or task_set != record["task_set"]
            ):
                raise ComparisonBlocked([issue("evaluation_rules_changed")])
            plan["evaluation_policy"] = {
                "id": identifier,
                "digest": record["digest"],
                "name": record["name"],
                "criteria": record["criteria"],
            }
        except (KeyError, OSError):
            raise ComparisonBlocked([issue("evaluation_rules_unavailable")]) from None

    def claim(self, plan, run_id, db):
        if plan["spec"]["split"] == "test" and self.used(db, plan["environment_id"], run_id):
            raise ComparisonBlocked([issue("evaluation_test_used")])
        binding = plan.get("evaluation_policy")
        if not binding:
            return
        record = self.get(binding["id"], db)
        if record["digest"] != binding["digest"]:
            raise ComparisonBlocked([issue("evaluation_rules_changed")])
        if record["run_id"] not in (None, run_id) or self.used(db, plan["environment_id"], run_id):
            raise ComparisonBlocked([issue("evaluation_test_used")])
        db.execute(
            "UPDATE workflow_evaluation_policies SET run_id=? WHERE id=?", (run_id, binding["id"])
        )

    def assess(self, report, db):
        binding = report["plan"].get("evaluation_policy")
        if not binding:
            return None
        try:
            record = self.get(binding["id"], db)
            if record["digest"] != binding["digest"] or record["run_id"] != report["id"]:
                raise ValueError()
            base = {k: v for k, v in report["plan"].items() if k != "evaluation_policy"}
            base["spec"] = {**base["spec"], "evaluation_policy_id": None}
            if self.environments.approval_digest(base) != record["base_approval_digest"]:
                raise ValueError()
            manifest = self.environments.artifacts.load("environments", record["environment_id"])
            source = self.environments.eligibility.inspect(manifest, db)
            if manifest["files"]["test.tasks.jsonl"] != record["task_set"]["test_file_sha256"]:
                raise ValueError()
        except (KeyError, ValueError, OSError):
            return {
                "state": "unavailable",
                "policy": binding,
                "rows": [],
                "production_changed": False,
                "recommendation": None,
            }
        criteria = WorkflowEvaluationCriteria.model_validate(record["criteria"])
        cost = (
            project(
                WorkflowCostSpec.model_validate(record["cost_spec"]), cost_basis(report, source)
            )
            if record["cost_spec"]
            else None
        )
        tasks = {t["id"]: t for t in record["task_set"]["tasks"]}
        rows = []
        for metric in report["comparison_metrics"]["rows"]:
            cases = [
                c
                for c in report["cases"]
                if c["model"] == metric["model"] and c.get("phase", "measured") == "measured"
            ]
            complete = metric["complete"] and source["usable"]
            checks = []

            def check(key, actual, limit, passed, checks=checks):
                checks.append(
                    {
                        "key": key,
                        "actual": actual,
                        "limit": limit,
                        "state": "unknown" if passed is None else "passed" if passed else "failed",
                    }
                )

            rate = Decimal(metric["passed"]) / metric["planned_cases"] if complete else None
            check(
                "pass_rate",
                str(rate) if rate is not None else None,
                str(criteria.min_pass_rate),
                rate >= criteria.min_pass_rate if rate is not None else None,
            )
            groups = {t["group"] for t in tasks.values()}
            check(
                "independent_groups",
                len(groups),
                criteria.min_independent_groups,
                len(groups) >= criteria.min_independent_groups if complete else None,
            )
            group_passes = (
                sum(
                    all(c["passed"] for c in cases if tasks[c["task_id"]]["group"] == group)
                    for group in groups
                )
                if complete
                else None
            )
            lower = group_lower_bound(group_passes, len(groups)) if complete else None
            if criteria.min_group_confidence:
                check(
                    "group_confidence_lower",
                    lower,
                    str(criteria.min_group_confidence),
                    lower >= float(criteria.min_group_confidence) if complete else None,
                )
            if criteria.critical_tasks:
                check(
                    "critical_tasks",
                    sum(not c["passed"] for c in cases if c["task_id"] in criteria.critical_tasks)
                    if complete
                    else None,
                    0,
                    all(c["passed"] for c in cases if c["task_id"] in criteria.critical_tasks)
                    if complete
                    else None,
                )
            for rule in criteria.tool_slices:
                selected = [
                    c for c in cases if rule.tool in tasks.get(c["task_id"], {}).get("tools", [])
                ]
                actual = (
                    Decimal(sum(c["passed"] for c in selected)) / len(selected)
                    if complete and selected
                    else None
                )
                check(
                    "tool:" + rule.tool,
                    str(actual) if actual is not None else None,
                    str(rule.min_pass_rate),
                    actual >= rule.min_pass_rate if actual is not None else None,
                )
            if criteria.max_rollout_p95_ms is not None:
                value = metric["rollout_ms"]["p95"] if complete else None
                check(
                    "recorded_rollout_p95_ms",
                    value,
                    criteria.max_rollout_p95_ms,
                    value <= criteria.max_rollout_p95_ms if value is not None else None,
                )
            if cost:
                row = next(r for r in cost["rows"] if r["endpoint"] == metric["model"])
                value = next(s for s in row["scenarios"] if s["name"] == "expected")[
                    "usd_per_passing_task"
                ]
                check(
                    "full_cost_per_pass_usd",
                    value,
                    str(criteria.max_cost_per_pass_usd),
                    Decimal(value) <= criteria.max_cost_per_pass_usd if value is not None else None,
                )
            state = (
                "failed"
                if any(c["state"] == "failed" for c in checks)
                else "incomplete"
                if any(c["state"] == "unknown" for c in checks)
                else "passed"
            )
            rows.append(
                {
                    "endpoint": metric["model"],
                    "state": state,
                    "checks": checks,
                    "independent_groups": len(groups),
                    "groups_passing_all_trials": group_passes,
                    "group_confidence_lower": lower,
                }
            )
        return {
            "state": "assessed",
            "policy": binding,
            "name": record["name"],
            "scope": "recorded_path",
            "independence": "operator_reviewed_not_independently_verified",
            "independence_ref": criteria.independence_ref,
            "evidence_kind": report["plan"]["evidence_kind"],
            "exploratory": report["plan"]["evidence_kind"] != "customer"
            or report["plan"]["execution_contract"]["engine"] != "harbor",
            "source_usable": source["usable"],
            "rows": rows,
            "cost_checked": cost is not None,
            "latency_checked": criteria.max_rollout_p95_ms is not None,
            "production_changed": False,
            "recommendation": None,
            "basis_digest": content_digest(
                {
                    "policy": record["digest"],
                    "rows": rows,
                    "charges": cost_basis(report, source)["digest"],
                }
            ),
        }
