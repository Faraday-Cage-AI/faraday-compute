import pytest

from faraday_compute.models import TrainingSpec
from faraday_compute.store import Conflict


def test_training_budget_blocks_submission_before_cluster_access(service, training, driver):
    plan = service.create(training)
    service.approve(plan["id"], plan["digest"])
    with pytest.raises(Conflict, match="compute budget"):
        service.apply(plan["id"])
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


def test_training_submission_requires_digest_bound_affordable_budget(service, training, driver):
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
    assert service.apply(plan["id"])["status"] == "submitted"
    assert driver.applies == 1
