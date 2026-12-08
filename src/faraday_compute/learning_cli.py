import json
from pathlib import Path
from typing import Annotated

import typer
import yaml

from .benchmark_cli import benchmark, load_report
from .cli_support import handled, output
from .config import Settings
from .learning import LearningService
from .learning_models import (
    Activation,
    CapabilitySpec,
    ComparisonSpec,
    ContextRequest,
    Correction,
    Deactivation,
    EvaluationSuite,
    Review,
)
from .portability import compare, comparison_preview
from .portable_runtime import matching_lessons

learn = typer.Typer(help="Capture, review, evaluate and export company-owned expertise.")
learn.command("benchmark")(benchmark)
learn.command("load-report")(load_report)


def service() -> LearningService:
    return LearningService(Settings.from_env())


@learn.command()
@handled
def record(file: Path):
    """Record a proposed correction with its scope, lesson and source. Starts pending."""
    output(service().record(Correction.model_validate(yaml.safe_load(file.read_text()))))


@learn.command()
@handled
def corrections():
    """Inspect pending and reviewed corrections, including their approval digests."""
    output(service().corrections())


@learn.command()
@handled
def review(
    correction_id: str,
    digest: Annotated[str, typer.Option()],
    reviewer: Annotated[str, typer.Option()],
    reject: bool = False,
    note: str = "",
):
    """Approve or reject exactly the correction you reviewed."""
    output(
        service().review(
            correction_id,
            Review(
                digest=digest,
                reviewer=reviewer,
                decision="reject" if reject else "approve",
                note=note,
            ),
        )
    )


@learn.command()
@handled
def build(file: Path):
    """Build a new immutable draft from a reviewed selection of correction IDs."""
    output(service().build(CapabilitySpec.model_validate(yaml.safe_load(file.read_text()))))


@learn.command("list")
@handled
def capabilities():
    """List capability versions and their draft, active or retired state."""
    output(service().capabilities())


@learn.command()
@handled
def show(capability_id: str):
    """Inspect a complete capability, its provenance and digest."""
    output(service().capability(capability_id))


@learn.command("compare")
@handled
def compare_models(
    capability_id: str,
    suite: Path,
    targets: Path,
    decision_policy: Annotated[str | None, typer.Option()] = None,
    dry_run: Annotated[bool, typer.Option()] = False,
    approved_plan: Annotated[str | None, typer.Option()] = None,
    max_requests: Annotated[int, typer.Option(min=1, max=5000)] = 2000,
):
    """Preview first with --dry-run, then execute exactly the --approved-plan digest."""
    svc = service()
    evaluation = EvaluationSuite.model_validate(yaml.safe_load(suite.read_text()))
    spec = ComparisonSpec.model_validate(yaml.safe_load(targets.read_text()))
    if spec.decision_policy_digest is not None:
        raise ValueError("Bind a saved policy with --decision-policy, not a hand-written digest")
    if decision_policy:
        from .decisions import DecisionService

        spec = DecisionService(svc.settings).bind(decision_policy, spec, evaluation)
    capability = svc.capability(capability_id)
    preview = comparison_preview(capability, evaluation, spec, max_requests)
    if dry_run:
        output(preview)
        return
    if approved_plan != preview["plan_digest"]:
        raise ValueError("Review --dry-run, then supply its exact --approved-plan digest")
    if not preview["ready"]:
        raise ValueError("Comparison is blocked: " + ", ".join(preview["block_reasons"]))
    report = compare(capability, evaluation, spec, max_requests=max_requests)
    report["approved_plan_digest"] = preview["plan_digest"]
    output(svc.save_report(capability_id, report))
    if not report["gate_passed"]:
        raise typer.Exit(2)


@learn.command()
@handled
def report(report_id: str):
    """Read a saved comparison without rerunning inference."""
    output(service().report(report_id))


@learn.command()
@handled
def export(capability_id: str, destination: Path):
    """Export lessons, provenance, SFT/DPO data and a standalone Python runtime."""
    output(service().export(capability_id, destination))


@learn.command()
@handled
def activate(
    capability_id: str,
    digest: Annotated[str, typer.Option()],
    report_id: Annotated[str, typer.Option()],
    reviewer: Annotated[str, typer.Option()],
):
    """Activate guidance after passing customer evaluations. Does not route model traffic."""
    output(
        service().activate(
            capability_id, Activation(digest=digest, report_id=report_id, reviewer=reviewer)
        )
    )


@learn.command()
@handled
def deactivate(
    capability_id: str,
    digest: Annotated[str, typer.Option()],
    reviewer: Annotated[str, typer.Option()],
    reason: Annotated[str, typer.Option()],
):
    """Withdraw active guidance immediately, preserving history and the reason."""
    output(
        service().deactivate(
            capability_id, Deactivation(digest=digest, reviewer=reviewer, reason=reason)
        )
    )


@learn.command()
@handled
def context(name: str, workflow: str, scope: Annotated[str, typer.Option()]):
    """Get applicable lessons from the active version; missing scope never matches."""
    request = ContextRequest(name=name, workflow=workflow, scope=json.loads(scope))
    output(service().context(request.name, request.workflow, request.scope))


@learn.command()
@handled
def preview(capability_id: str, scope: Annotated[str, typer.Option()]):
    """Inspect a draft or historical version without activating it."""
    capability = service().capability(capability_id)
    request = ContextRequest(
        name=capability["content"]["name"],
        workflow=capability["content"]["workflow"],
        scope=json.loads(scope),
    )
    output(
        {
            "status": capability["status"],
            "digest": capability["digest"],
            "lessons": matching_lessons(capability, request.workflow, request.scope),
        }
    )


@learn.command()
@handled
def events(resource_id: str):
    """Read the correction or capability audit trail."""
    output(service().events(resource_id))


@learn.command()
@handled
def demo(destination: Path):
    """Run an isolated synthetic quoting example. No model, credentials or cloud required."""
    from .learning_demo import run_demo

    output(run_demo(destination))
