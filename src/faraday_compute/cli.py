from pathlib import Path
from typing import Annotated

import typer
import uvicorn
import yaml

from .cli_support import handled, output
from .cluster_cli import cluster
from .config import Settings
from .data import check_overlap, prepare_feedback, read_dataset
from .db_cli import db_app
from .decision_cli import decide
from .environment_cli import environments
from .hosting import hosting
from .inference_cli import inference
from .learning_cli import learn
from .managed_cli import managed
from .models import spec_adapter
from .provider_cli import providers
from .service import Service
from .source_cli import data_app
from .store import Conflict
from .studio_assets import NOT_BUILT, STUDIO_DIRECTORY, studio_built
from .trace_cli import traces
from .training_draft_cli import train

app = typer.Typer(
    help="Faraday Compute: private models, post-training and evaluations in your cloud."
)
app.add_typer(learn, name="learn")
app.add_typer(data_app, name="data")
app.add_typer(decide, name="decide")
app.add_typer(cluster, name="cluster")
app.add_typer(providers, name="providers")
app.add_typer(inference, name="inference")
app.add_typer(environments, name="env")
app.add_typer(hosting, name="host")
app.add_typer(traces, name="trace")
app.add_typer(train, name="train")
app.add_typer(managed, name="managed")
app.add_typer(db_app, name="db")


def service() -> Service:
    return Service(Settings.from_env())


@app.command()
@handled
def plan(file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)]):
    """Validate a workload and save an immutable deployment plan. No cluster access."""
    spec = spec_adapter.validate_python(yaml.safe_load(file.read_text()))
    output(service().create(spec))


@app.command()
@handled
def show(plan_id: str):
    """Show the saved plan, approval digest, namespace, and state."""
    output(service().get(plan_id))


@app.command("list")
@handled
def list_plans():
    """List this customer's saved plans."""
    output(
        [{k: p[k] for k in ("id", "status", "namespace", "created_at")} for p in service().list()]
    )


@app.command()
@handled
def render(plan_id: str, foundation_only: bool = False):
    """Print Kubernetes YAML; --foundation-only excludes workloads and Services."""
    svc = service()
    plan = svc.get(plan_id)
    if not foundation_only:
        svc.eligibility.require_plan(plan)
    manifests = plan["manifests"]
    if foundation_only:
        manifests = [m for m in manifests if m["kind"] not in ("Job", "Deployment", "Service")]
    typer.echo(yaml.safe_dump_all(manifests, sort_keys=False))


@app.command()
@handled
def approve(plan_id: str, digest: Annotated[str, typer.Option()]):
    """Approve exactly the reviewed plan and cluster target."""
    output(service().approve(plan_id, digest))


@app.command()
@handled
def apply(plan_id: str):
    """Submit an approved plan to the explicitly configured customer cluster."""
    output(service().apply(plan_id))


@app.command()
@handled
def status(plan_id: str):
    """Read live workload state. Submitted is not equivalent to ready."""
    output(service().observe(plan_id))


@app.command()
@handled
def events(plan_id: str):
    """Read the local audit trail."""
    svc = service()
    svc.get(plan_id)
    output(svc.store.events(plan_id))


@app.command()
@handled
def delete(plan_id: str, yes: Annotated[bool, typer.Option("--yes")] = False):
    """Delete this plan's entire namespace, including any PVCs and Secrets inside."""
    if not yes:
        raise Conflict("Namespace deletion requires --yes; review the namespace and storage first")
    output(service().delete(plan_id))


@app.command("billing-events")
@handled
def billing_events(port: Annotated[int, typer.Option(min=1024, max=65535)] = 8045):
    """Receive signed Stripe test events on loopback for a local Studio installation."""
    from .billing_events import receiver

    uvicorn.run(
        receiver(Settings.from_env()),
        host="127.0.0.1",
        port=port,
        access_log=False,
        proxy_headers=False,
        limit_concurrency=16,
    )


@app.command("studio")
@app.command()
def serve(host: str = "127.0.0.1", port: int = 8080):
    """Start Studio and the authenticated operator API. Defaults to loopback."""
    settings = Settings.from_env()
    if len(settings.token) < 32:
        typer.echo("Set FARADAY_API_TOKEN to a random token of at least 32 characters", err=True)
        raise typer.Exit(1)
    typer.echo(
        f"Studio: http://{host}:{port}/studio/ (connect with this instance's operator token)"
    )
    if not studio_built(STUDIO_DIRECTORY):
        typer.echo(f"Warning: {NOT_BUILT} The API still starts.", err=True)
    uvicorn.run("faraday_compute.api:create_app", factory=True, host=host, port=port)


@app.command()
@handled
def results(plan_id: str):
    """Collect and retain an evaluation report before the Job's TTL expires."""
    output(service().results(plan_id))


@app.command()
@handled
def release_check(model_id: str, evaluation_id: str, baseline_id: str | None = None):
    """Check evaluation gates and readiness. Does not change production traffic."""
    output(service().release_check(model_id, evaluation_id, baseline_id))


@app.command()
@handled
def dataset_check(file: Path, kind: str = "evaluation"):
    """Validate a local dataset and report its content hash without printing examples."""
    rows, digest = read_dataset(file, kind)
    output({"kind": kind, "rows": len(rows), "sha256": digest})


@app.command()
@handled
def leakage_check(training: Path, evaluation: Path, method: str = "sft"):
    """Detect exact normalized prompt overlap between training and evaluation sets."""
    report = check_overlap(training, evaluation, method)
    output(report)
    if not report["passed"]:
        raise typer.Exit(2)


@app.command()
@handled
def feedback_prepare(source: Path, destination: Path):
    """Create an SFT dataset from explicitly approved feedback corrections."""
    output(prepare_feedback(source, destination))


if __name__ == "__main__":
    app()
