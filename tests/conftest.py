from pathlib import Path

import pytest
import yaml

from faraday_compute.config import Settings
from faraday_compute.models import spec_adapter
from faraday_compute.service import Service

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def evaluation():
    return spec_adapter.validate_python(
        yaml.safe_load((ROOT / "examples/evaluation.yaml").read_text())
    )


@pytest.fixture
def model():
    return spec_adapter.validate_python(yaml.safe_load((ROOT / "examples/model.yaml").read_text()))


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, token="test-only-token-" + "x" * 32, context="test-cluster")


@pytest.fixture
def training(evaluation):
    data = yaml.safe_load((ROOT / "examples/training.yaml.template").read_text())
    data["image"] = evaluation.image  # Structural test only; this image is not a trainer.
    return spec_adapter.validate_python(data)


class RecordingDriver:
    def __init__(self):
        self.applies = 0
        self.deletes = 0
        self.fail_apply = False

    def preflight(self, plan):
        pass

    def require_writes(self):
        pass

    def apply(self, plan):
        self.applies += 1
        if self.fail_apply:
            raise RuntimeError("uncertain apply outcome")

    def observe(self, plan):
        return {"phase": "pending"}

    def check_ownership(self, plan):
        return False

    def delete(self, plan):
        self.deletes += 1


@pytest.fixture
def driver():
    return RecordingDriver()


@pytest.fixture
def service(settings, driver):
    return Service(settings, driver)


@pytest.fixture
def offline_model_kernels(monkeypatch):
    """Exercise real training/serving while rejecting optional Hub kernel activation."""
    pytest.importorskip("trl")
    from transformers import PreTrainedModel

    original = PreTrainedModel.set_use_kernels

    def packaged_operations(model, use_kernels, *args, **kwargs):
        if use_kernels:
            raise AssertionError("An isolated worker tried to enable Hub kernels")
        return original(model, use_kernels, *args, **kwargs)

    monkeypatch.setattr(PreTrainedModel, "set_use_kernels", packaged_operations)
