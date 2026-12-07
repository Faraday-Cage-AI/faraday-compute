"""Prepare private compute without implicit cloud provisioning."""

from pathlib import Path

import typer
import yaml

from .cli_support import handled, output
from .cluster import ClusterProfile, ClusterSetup, check_cluster
from .config import Settings
from .service import Service

cluster = typer.Typer(help="Configure, inspect and prepare your private Kubernetes compute.")


@cluster.command("check")
@handled
def check():
    """Read cluster pools and storage; does not provision or attest isolation."""
    output(check_cluster(Settings.from_env()))


@cluster.command("profile")
@handled
def profile(path: Path):
    """Save reusable images and storage settings for the explicit cluster context."""
    output(
        ClusterSetup(Settings.from_env()).save(
            ClusterProfile.model_validate(yaml.safe_load(path.read_text()))
        )
    )


@cluster.command("prepare")
@handled
def prepare(plan_id: str, profile_id: str):
    """Render namespace, isolation and PVCs. No workloads or cluster writes."""
    settings = Settings.from_env()
    service = Service(settings)
    plan = service.get(plan_id)
    service._verify(plan)
    package = ClusterSetup(settings).prepare(plan, profile_id)
    typer.echo(yaml.safe_dump_all(package["resources"], sort_keys=False))
