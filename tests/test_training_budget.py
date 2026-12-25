from unittest.mock import Mock

import pytest

from faraday_compute.compute_policy import CLOUD_REQUIRED, cloud_only
from faraday_compute.models import TrainingSpec
from faraday_compute.store import Conflict


@pytest.fixture(params=["cloud"] if cloud_only() else ["local", "cloud"])
def placement(request, monkeypatch, driver):
    # Exercise the stricter policy on CI too. Never relax a host restriction.
    if request.param == "cloud":
        monkeypatch.setenv("FARADAY_CLOUD_ONLY", "1")
    monkeypatch.setattr(driver, "preflight", Mock(wraps=driver.preflight))
    return request.param


def test_training_budget_blocks_submission_before_cluster_access(
    service, training, driver, placement
):
    plan = service.create(training)
    service.approve(plan["id"], plan["digest"])
    with pytest.raises(
        Conflict, match=CLOUD_REQUIRED if placement == "cloud" else "compute budget"
    ):
        service.apply(plan["id"])
    driver.preflight.assert_not_called()
    assert driver.applies == 0 and service.get(plan["id"])["status"] == "approved"


def test_training_estimate_cannot_exceed_reviewed_budget(training):
    body = {
        **training.model_dump(),
        "compute_budget": {
            "gpu_hourly_usd": 2,
            "max_compute_usd": 1,
            "price_ref": "synthetic price fixture",
        },
    }
    with pytest.raises(ValueError, match="exceeds compute budget"):
        TrainingSpec.model_validate(body)


def test_training_submission_requires_digest_bound_affordable_budget(
    service, training, driver, placement
):
    spec = TrainingSpec.model_validate(
        {
            **training.model_dump(),
            "compute_budget": {
                "gpu_hourly_usd": 2,
                "max_compute_usd": 4,
                "price_ref": "synthetic price fixture",
            },
        }
    )
    plan = service.create(spec)
    service.approve(plan["id"], plan["digest"])
    if placement == "cloud":
        with pytest.raises(Conflict, match=CLOUD_REQUIRED):
            service.apply(plan["id"])
        driver.preflight.assert_not_called()
        assert driver.applies == 0 and service.get(plan["id"])["status"] == "approved"
        return
    assert service.apply(plan["id"])["status"] == "submitted"
    driver.preflight.assert_called_once()
    assert driver.applies == 1
