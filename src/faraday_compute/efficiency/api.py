"""Authenticated Studio controls. The operator chooses a local device at startup."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request

from ..compute_policy import cloud_only
from . import capacity, distill, record_cpu, shortlist, student_capacity, try_head
from .ledger import Evidence, Prices, estimate, installed
from .offers import Approval, approve, offers
from .runs import Busy, overview, start
from .study import Request as Run


def study_router(tenant):
    router = APIRouter(prefix="/v1/operator/inference-study")
    configured = os.environ.get("FARADAY_INFERENCE_STUDY")
    folder = Path(configured).resolve() if configured else None

    replay = os.environ.get("FARADAY_SERVING_REPLAY")
    source = Path(replay).resolve() if replay else None

    # Per operator only. Always re-read the bounded file, so revocation,
    # replacement and removal take effect on the very next request.
    validate_replay = lru_cache(maxsize=1)(Evidence.model_validate_json)

    @router.get("/replay")
    def replay_evidence() -> Evidence | None:
        try:
            return installed(source, tenant, validate=validate_replay)
        except (ValueError, OSError, RecursionError):
            raise HTTPException(409, "Check the installed replay.") from None

    load = os.environ.get("FARADAY_CAPACITY_REPORT")
    report_path = Path(load).resolve() if load else None
    report_sha = os.environ.get("FARADAY_CAPACITY_SHA256", "")

    student_file = os.environ.get("FARADAY_STUDENT_CAPACITY_REPORT")
    student_path = Path(student_file) if student_file else None
    student_digest = os.environ.get("FARADAY_STUDENT_CAPACITY_SHA256", "")

    @router.get("/capacity")
    def compare_capacity(
        reference_input: float = 0.10,
        reference_output: float = 0.50,
        reserve_hour: float = 0.25,
        p95_ms: float = 50,
        duty: float = 1,
        classifiers: bool = False,
    ):
        try:
            scenario = capacity.Scenario(
                reference_input=reference_input,
                reference_output=reference_output,
                reserve_hour=reserve_hour,
                p95_ms=p95_ms,
                duty=duty,
            )
        except ValueError:
            raise HTTPException(422, "Check the capacity assumptions.") from None
        try:
            if classifiers:
                return student_capacity.estimate(student_path, student_digest, tenant, scenario)
            report = capacity.installed(report_path, report_sha, replay_evidence())
        except (ValueError, OSError, RecursionError, KeyError, TypeError):
            raise HTTPException(409, "Check the capacity report and replay digests.") from None
        return capacity.estimate(report, scenario)

    heads = os.environ.get("FARADAY_COMPILED_PACKAGES")
    packages = Path(heads).resolve() if heads else None

    @router.get("/heads")
    def heads_installed() -> list[try_head.Head]:
        try:
            return list(try_head.available(packages, replay_evidence()).values())
        except (OSError, ValueError):
            raise HTTPException(409, "Check the installed model packages.") from None

    @router.post("/predict-documents")
    def predict_records(trial: record_cpu.Trial) -> record_cpu.Prediction:
        try:
            return record_cpu.serve(folder, tenant, trial)
        except (OSError, ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise HTTPException(409, "Check the document reader and synthetic records.") from None

    @router.post("/predict-student")
    def predict_student(trial: distill.Trial) -> distill.Prediction:
        try:
            return distill.serve(folder, tenant, trial)
        except (OSError, ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise HTTPException(409, "Check the CPU model and its synthetic fields.") from None

    @router.post("/predict")
    def predict_example(trial: try_head.Trial) -> try_head.Prediction:
        try:
            return try_head.predict(packages, replay_evidence(), trial)
        except (ValueError, OSError, RecursionError):
            raise HTTPException(409, "Choose a verified installed checkpoint.") from None

    @router.post("/predict-batch")
    def predict_examples(trial: try_head.BatchTrial) -> try_head.BatchPrediction:
        try:
            return try_head.predict_batch(packages, replay_evidence(), trial)
        except (ValueError, OSError, RecursionError):
            raise HTTPException(409, "Choose a verified installed checkpoint.") from None

    @router.get("/economics")
    def replay_costs(
        traffic: str | None = None,
        reference_input: float = 0.10,
        reference_output: float = 0.50,
        other_hour: float = 0.25,
        session_s: float = 3600,
        correct_only: bool = True,
        gpu_hour: float | None = None,
        build_usd: float = 0,
        min_task_accuracy: float = 0.99,
        max_p95_ms: float = 250,
    ):
        try:
            prices = Prices(
                traffic=traffic,
                reference_input=reference_input,
                reference_output=reference_output,
                other_hour=other_hour,
                session_s=session_s,
                correct_only=correct_only,
                gpu_hour=gpu_hour,
                build_usd=build_usd,
                min_task_accuracy=min_task_accuracy,
                max_p95_ms=max_p95_ms,
            )
            return estimate(replay_evidence(), prices)
        except (ValueError, OSError, KeyError, TypeError, RecursionError):
            raise HTTPException(409, "Check the installed replay and traffic selection.") from None

    @router.get("/shortlist")
    def compare_runs(criteria: Annotated[shortlist.Criteria, Query()]) -> shortlist.Report | None:
        try:
            study = overview(folder, tenant)
            if study["available"]:
                return shortlist.compare(study, criteria)
            return None
        except (ValueError, OSError, KeyError, TypeError, OverflowError):
            raise HTTPException(409, "Check completed inference study measurements.") from None

    @router.get("")
    def read(request: Request, run_id: UUID | None = None):
        admin = getattr(request.state, "workspace_role", "admin") == "admin"
        try:
            return {
                **overview(folder, tenant, run_id),
                **({"student_capacity": True} if student_path else {}),
                "offers": offers(folder, tenant) if run_id is None else [],
                "can_run": admin and not cloud_only(),
                "can_approve_sagemaker": admin,
            }
        except (ValueError, OSError, KeyError, TypeError):
            raise HTTPException(409, "Check the study manifest and synthetic cases.") from None

    @router.post("", status_code=202)
    def submit(run: Run):
        if not folder:
            raise HTTPException(409, "No inference study is installed on this operator.")
        try:
            start(folder, tenant, run)
        except Busy:
            raise HTTPException(409, "Another run is using the GPU.") from None
        except FileExistsError:
            raise HTTPException(
                409, "This run was already submitted. Refresh the results."
            ) from None
        except (ValueError, OSError, KeyError, TypeError):
            raise HTTPException(409, "Check the selected model and refresh the study.") from None
        return {"id": str(run.id)}

    @router.post("/sagemaker", status_code=202)
    def queue(consent: Approval):
        if not folder:
            raise HTTPException(409, "No inference study is installed.")
        try:
            approve(folder, tenant, consent)
        except (ValueError, OSError, KeyError, TypeError):
            raise HTTPException(409, "Refresh the approved job list before submitting.") from None
        return {"job": consent.job, "state": "queued"}

    return router
