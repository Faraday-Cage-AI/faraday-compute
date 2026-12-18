"""Small, local-first workflow environment commands."""

from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import typer
import yaml
from pydantic import ValidationError

from .cli_support import handled, output
from .company_example import company_example, preview
from .config import Settings
from .environment_demo import example
from .environment_models import EnvironmentBenchmark, EnvironmentSpec
from .environment_runs import ComparisonRuns
from .environment_service import EnvironmentService

environments = typer.Typer(
    help="Turn reviewed workflow traces into RL tasks, evals and benchmarks."
)


def service():
    return EnvironmentService(Settings.from_env())


@environments.command("build")
@handled
def build(
    config: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    traces: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    trace_export: Annotated[
        UUID | None, typer.Option(help="Original inbox export ID, when importing trace files.")
    ] = None,
):
    """Import approved JSONL and freeze group-separated training and eval packages."""
    if config.stat().st_size > 65536 or traces.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Use a configuration under 64 KiB and traces under 8 MiB")
    try:
        spec = EnvironmentSpec.model_validate(yaml.safe_load(config.read_text()))
    except (ValueError, yaml.YAMLError):
        raise ValueError(
            "Check environment configuration fields and data-use permissions"
        ) from None
    svc = service()
    output(svc.summary(svc.create(spec, traces.read_text(), trace_export)))


@environments.command("example")
@handled
def demo():
    """Build an offline synthetic ERP/code example. No model calls or live systems."""
    svc = service()
    spec, content = example(svc.tenant)
    artifact = svc.create(spec, content)
    output(
        {"environment": svc.summary(artifact), "check": svc.artifacts.verify_replay(artifact["id"])}
    )


@environments.command("company-example")
@handled
def demo_company(project: str = "company-example"):
    """Create and check dated synthetic headcount and order tasks locally."""
    svc = service()
    try:
        spec, content = company_example(svc.tenant, project)
        artifact = svc.create(spec, content)
        output(
            {
                "example": preview(),
                "environment": svc.summary(artifact),
                "check": svc.verify(artifact["id"]),
            }
        )
    finally:
        svc.inference.close()


@environments.command("company-eval")
@handled
def company_eval(encoder_dir: Annotated[Path, typer.Argument(exists=True, file_okay=False)]):
    """Run a local sentence encoder against generated company snapshots."""
    from .company_retrieval import local_baseline

    output(local_baseline(encoder_dir))


@environments.command("list")
@handled
def listing():
    output(service().list())


@environments.command("show")
@handled
def detail(identifier: str):
    svc = service()
    output(svc.detail(identifier))


@environments.command("verify")
@handled
def verify(identifier: str):
    """Check reference-path consistency. Does not measure model performance."""
    output(service().verify(identifier))


@environments.command("harbor-check")
@handled
def harbor_check(identifier: str, split: str = "dev", max_cases: int = 3):
    """Check RL task scaffolding through pinned Harbor. No model calls or training."""
    from .harbor_bridge import reference_check

    svc = service()
    try:
        output(reference_check(svc, identifier, split=split, max_cases=max_cases))
    finally:
        svc.inference.close()


@environments.command("benchmark")
@handled
def benchmark(
    identifier: str,
    model: Annotated[list[str], typer.Option("--model")],
    split: str = "dev",
    protocol: str = "native_tools",
    max_cases: int = 3,
    full_split: bool = False,
    max_requests: int = 24,
    repetitions: int = 1,
    concurrency: int = 1,
    warmup_cases: int = 0,
    seed: int = 0,
    deadline_seconds: int = 600,
    rules: UUID | None = None,
    run: bool = False,
    run_id: str | None = None,
):
    """Preview a bounded comparison. --run explicitly permits budgeted model requests."""
    try:
        spec = EnvironmentBenchmark(
            models=model,
            split=split,
            protocol=protocol,
            max_cases="all" if full_split else max_cases,
            max_requests=max_requests,
            repetitions=repetitions,
            concurrency=concurrency,
            warmup_cases=warmup_cases,
            seed=seed,
            deadline_seconds=deadline_seconds,
            evaluation_policy_id=rules,
        )
    except ValidationError:
        raise ValueError(
            "Check model aliases, protocol, dev/test split and benchmark limits"
        ) from None
    svc = service()
    try:
        output(svc.run(identifier, spec, run_id) if run else svc.plan(identifier, spec))
    finally:
        svc.inference.close()


@environments.command("report")
@handled
def report(identifier: str):
    output(service().report(identifier))


@environments.command("rules")
@handled
def rules(
    identifier: str,
    max_cases: int = 20,
    full_split: bool = False,
    template: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
    save: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
):
    """List final-test rules, make --template from preview JSON, or --save reviewed rules."""
    from .connectors import strict_json
    from .workflow_evaluation_models import WorkflowEvaluationSubmission, WorkflowFinalComparison

    if template and save:
        raise ValueError("Choose --template or --save")
    svc = service()
    try:
        path = template or save
        if path:
            with path.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("Use a rules or preview file under 64 KiB")
            body = strict_json(raw.decode())
        if save:
            output(
                svc.evaluations.create(
                    identifier, WorkflowEvaluationSubmission.model_validate(body)
                )
            )
        elif template:
            comparison = WorkflowFinalComparison.model_validate(body["spec"])
            if body["environment_id"] != identifier:
                raise ValueError("Preview belongs to a different environment")
            output(
                {
                    "id": str(uuid4()),
                    "name": "final-test",
                    "comparison": comparison.model_dump(mode="json"),
                    "approved_plan": body["approval_digest"],
                    "criteria": {
                        "min_pass_rate": "0.9",
                        "min_independent_groups": 1,
                        "independence_ref": "",
                        "independence_reviewed": False,
                    },
                }
            )
        else:
            if not 1 <= max_cases <= 256:
                raise ValueError("Select between 1 and 256 test tasks")
            output(svc.evaluations.options(identifier, "all" if full_split else max_cases))
    finally:
        svc.inference.close()


@environments.command("rule")
@handled
def rule(identifier: UUID):
    """Read frozen criteria and their admitted report ID. No model requests."""
    output(service().evaluations.get(str(identifier)))


@environments.command("costs")
@handled
def costs(
    identifier: UUID,
    template: bool = False,
    history: bool = False,
    save: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
):
    """Inspect a cost plan, export --template JSON, or --save edited assumptions. No model calls."""
    from .connectors import strict_json
    from .workflow_cost_models import WorkflowCostSubmission
    from .workflow_costs import WorkflowCosts

    if sum((template, history, save is not None)) > 1:
        raise ValueError("Choose one of --template, --history or --save")
    svc = service()
    try:
        planner = WorkflowCosts(svc)
        if save is not None:
            with save.open("rb") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError("Use a cost plan under 64 KiB")
            body = WorkflowCostSubmission.model_validate(strict_json(raw.decode()))
            output(planner.save(str(identifier), body))
        elif history:
            output(planner.history(str(identifier)))
        else:
            view = planner.get(str(identifier))
            output(
                {
                    "basis_digest": view["basis"]["digest"],
                    "expected_revision": view["revision"],
                    "spec": view["spec"],
                }
                if template
                else view
            )
    finally:
        svc.inference.close()


@environments.command("compare-results")
@handled
def compare_results(identifier: UUID, baseline: str | None = None):
    """Compare saved results with paired group uncertainty. No model calls."""
    from .workflow_comparisons import WorkflowComparisons

    svc = service()
    try:
        output(WorkflowComparisons(svc).get(str(identifier), baseline))
    finally:
        svc.inference.close()


@environments.command("stop")
@handled
def stop(identifier: UUID):
    """Stop a managed comparison after its current request, on the same operator host."""
    svc = service()
    try:
        output(ComparisonRuns(svc).stop(str(identifier)))
    finally:
        svc.inference.close()


@environments.command("regrade")
@handled
def regrade_answers(
    identifier: UUID,
    grader: Annotated[str, typer.Option(help="text-v1, label-v1 or json-v1")],
    approve_digest: Annotated[
        str | None, typer.Option(help="Save the exact scorecard from a prior preview.")
    ] = None,
):
    """Preview new development grades on the operator host. No generation or data export."""
    from pydantic import TypeAdapter

    from .environment_regrade import Grader, SaveRegrade, regrade

    version = TypeAdapter(Grader).validate_python(grader)
    approval = (
        SaveRegrade(grader=version, approval_digest=approve_digest, approved=True)
        if approve_digest is not None
        else None
    )
    svc = service()
    try:
        output(regrade(svc, str(identifier), version, save=approval))
    finally:
        svc.inference.close()
