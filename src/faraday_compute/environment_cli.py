"""Small, local-first workflow environment commands."""

from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer
import yaml
from pydantic import ValidationError

from .cli_support import handled, output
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
    max_requests: int = 24,
    repetitions: int = 1,
    concurrency: int = 1,
    warmup_cases: int = 0,
    seed: int = 0,
    deadline_seconds: int = 600,
    run: bool = False,
    run_id: str | None = None,
):
    """Preview a bounded comparison. --run explicitly permits budgeted model requests."""
    try:
        spec = EnvironmentBenchmark(
            models=model,
            split=split,
            protocol=protocol,
            max_cases=max_cases,
            max_requests=max_requests,
            repetitions=repetitions,
            concurrency=concurrency,
            warmup_cases=warmup_cases,
            seed=seed,
            deadline_seconds=deadline_seconds,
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


@environments.command("stop")
@handled
def stop(identifier: UUID):
    """Stop a managed comparison after its current request, on the same operator host."""
    svc = service()
    try:
        output(ComparisonRuns(svc).stop(str(identifier)))
    finally:
        svc.inference.close()
