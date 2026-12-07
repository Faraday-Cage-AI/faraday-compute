import json
from functools import wraps

import typer
import yaml

from .kubernetes import ClusterError


def handled(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (ValueError, ClusterError, KeyError, OSError, yaml.YAMLError) as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc

    return wrapped


def output(value):
    typer.echo(json.dumps(value, indent=2))
