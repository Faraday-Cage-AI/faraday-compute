"""Local, offline data preparation. No model or cloud account required."""

from pathlib import Path
from typing import Annotated

import typer
import yaml

from .cli_support import handled, output
from .config import Settings
from .source_data import SourceStore
from .source_demo import run_data_demo
from .source_models import DatasetSpec, SourceSpec

data_app = typer.Typer(
    help="Snapshot local company sources and build versioned training/eval data."
)
StoreOption = Annotated[
    Path | None, typer.Option(help="Artifact directory; defaults to this instance's tenant store.")
]


def open_store(directory: Path | None) -> SourceStore:
    settings = Settings.from_env()
    return SourceStore(directory or settings.data_dir / settings.tenant / "sources")


@data_app.command()
@handled
def demo(destination: Path):
    """Generate synthetic ERP data and validate separate training/dev/test artifacts."""
    output(run_data_demo(destination))


@data_app.command()
@handled
def snapshot(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    store: StoreOption = None,
):
    """Read a source YAML and save a content-addressed snapshot. Never modifies the source."""
    spec = SourceSpec.model_validate(yaml.safe_load(file.read_text()))
    # Portable configs resolve paths relative to the config file, not the caller's cwd.
    selected = Path(spec.path).expanduser()
    if not selected.is_absolute():
        spec = spec.model_copy(update={"path": str(file.resolve().parent / selected)})
    source_store = open_store(store)
    output(source_store.summary(source_store.snapshot(spec)))


@data_app.command()
@handled
def build(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False)],
    store: StoreOption = None,
):
    """Map approved source records into group-separated training, dev and test files."""
    spec = DatasetSpec.model_validate(yaml.safe_load(file.read_text()))
    source_store = open_store(store)
    output(source_store.summary(source_store.build(spec)))


@data_app.command()
@handled
def verify(kind: str, identifier: str, store: StoreOption = None):
    """Verify a snapshots/datasets manifest and every file hash, without printing examples."""
    source_store = open_store(store)
    output(source_store.summary(source_store.load(kind, identifier)))
