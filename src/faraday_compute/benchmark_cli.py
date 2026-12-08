"""CLI-only load execution, with read-only reports exposed through Studio."""

import signal
import threading
from pathlib import Path
from typing import Annotated

import typer
import yaml

from .benchmark import LoadSettings, load_preview, run_load
from .benchmark_store import BenchmarkService
from .cli_support import handled, output
from .config import Settings
from .learning_models import ComparisonSpec, EvaluationSuite


@handled
def benchmark(
    capability_id: str,
    suite: Path,
    targets: Path,
    dry_run: Annotated[bool, typer.Option()] = False,
    approved_plan: Annotated[str | None, typer.Option()] = None,
    concurrency: Annotated[int, typer.Option(min=1, max=32)] = 2,
    repetitions: Annotated[int, typer.Option(min=1, max=10)] = 3,
    warmup_requests: Annotated[int, typer.Option(min=0, max=20)] = 1,
    seed: Annotated[int, typer.Option(min=0, max=2**32 - 1)] = 0,
    max_requests: Annotated[int, typer.Option(min=1, max=5000)] = 200,
    dispatch_deadline_seconds: Annotated[int, typer.Option(min=1, max=3600)] = 300,
    max_errors: Annotated[int, typer.Option(min=1, max=5000)] = 5,
):
    """Preview bounded load tests, then approve that digest. Ctrl-C saves partial results."""
    svc = BenchmarkService(Settings.from_env())
    bundle = svc.learning.capability(capability_id)
    evaluation = EvaluationSuite.model_validate(yaml.safe_load(suite.read_text()))
    spec = ComparisonSpec.model_validate(yaml.safe_load(targets.read_text()))
    load = LoadSettings(
        concurrency=concurrency,
        repetitions=repetitions,
        warmup_requests=warmup_requests,
        seed=seed,
        max_requests=max_requests,
        dispatch_deadline_seconds=dispatch_deadline_seconds,
        max_errors=max_errors,
    )
    preview = load_preview(bundle, evaluation, spec, load)
    if dry_run:
        output(preview)
        return
    run_id, record = svc.recorder(capability_id)
    stop = threading.Event()

    def interrupt(*_):
        stop.set()
        typer.echo(
            "Stopping new requests. Waiting for in-flight calls; partial results are saved.",
            err=True,
        )

    def event(kind, value):
        record(kind, value)
        if kind == "started":
            typer.echo(f"Load test {run_id}. Ctrl-C stops new requests.", err=True)
        if kind == "batch":
            s = value["summary"]
            typer.echo(
                f"{value['target']} / {value['arm']} / {value['phase']} "
                f"round {value['repetition']}: {s['completed']} completed, "
                f"{s['errors']} errors",
                err=True,
            )

    previous = signal.signal(signal.SIGINT, interrupt)
    try:
        report = run_load(
            bundle, evaluation, spec, load, approved_plan=approved_plan, stop=stop, event=event
        )
    finally:
        signal.signal(signal.SIGINT, previous)
    output(svc.get(run_id))
    if report["status"] != "completed":
        raise typer.Exit(2)


@handled
def load_report(run_id: str):
    """Read the persisted results, including incomplete runs, without making provider calls."""
    output(BenchmarkService(Settings.from_env()).get(run_id))
