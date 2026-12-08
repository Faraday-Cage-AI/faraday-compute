"""Provider configuration commands. Never create accounts or make model requests."""

from pathlib import Path

import typer
import yaml

from .cli_support import handled, output
from .provider_config import provider_catalog
from .providers import ProviderComparison

providers = typer.Typer(help="Configure model providers without making inference requests.")


@providers.command("list")
def catalog():
    """Show documented presets and their credential environment-variable names."""
    output(provider_catalog())


@providers.command()
@handled
def configure(file: Path):
    """Convert explicit model choices to a validated comparison config on stdout."""
    selection = ProviderComparison.model_validate(yaml.safe_load(file.read_text()))
    output(selection.configuration().model_dump(mode="json"))
