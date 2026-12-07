"""Cost policies and model decisions without rerunning model requests."""

from pathlib import Path

import typer
import yaml

from .cli_support import handled, output
from .config import Settings
from .decision_models import DecisionPolicy
from .decisions import DecisionService

decide = typer.Typer(help="Freeze cost assumptions and compare evaluated model options.")


@decide.command("policy")
@handled
def policy(path: Path):
    """Save immutable quality thresholds, model revisions and cost assumptions."""
    output(
        DecisionService(Settings.from_env()).create_policy(
            DecisionPolicy.model_validate(yaml.safe_load(path.read_text()))
        )
    )


@decide.command()
@handled
def assess(report_id: str, policy_id: str):
    """Estimate cost per successful task from a saved paired comparison."""
    output(DecisionService(Settings.from_env()).assess(report_id, policy_id))


@decide.command()
@handled
def show(scorecard_id: str):
    """Read a saved scorecard without calling model providers."""
    output(DecisionService(Settings.from_env()).get("scorecards", scorecard_id))
