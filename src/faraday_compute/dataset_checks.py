"""Check an approved partition and its grader without training, model calls or a saved copy."""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from . import cpu_revisions, cpu_trial, harbor_bridge
from .config import Settings
from .dataset_environment import from_dataset
from .db import scratch_schema
from .environment_models import DatasetBenchmarkPreview
from .environment_runtime import ReplaySession
from .environment_service import EnvironmentService
from .local_lora.orders import HEADER
from .reviewed_uploads import ReviewedUpload, build_reviewed
from .store import Conflict


def grade(task, answer):
    return ReplaySession(task).step({"final": answer})["reward"]


def controls(training, dev):
    # Pick the constant prediction solely from training. Break ties deterministically.
    frequencies = Counter(task["expected"] for task in training)
    ranked = sorted(frequencies, key=lambda answer: (-frequencies[answer], answer))
    guess = ranked[0]
    # Inspect wording on development only. No labels or text leave this check.
    patterns = {cpu_trial.wording_pattern(t["input"]) for t in training}
    accepted = rejected = hits = novel = 0
    for task in dev:
        novel += cpu_trial.wording_pattern(task["input"]) not in patterns
        expected = task["expected"]
        # Prefer a plausible, different training label. Single-label data needs a sentinel.
        wrong = next(
            (label for label in ranked if label != expected),
            "{}" if expected != "{}" else '{"wrong":true}',
        )
        accepted += grade(task, expected) == 1
        negative = grade(task, wrong)
        rejected += negative == 0
        hits += (negative if wrong == guess else grade(task, guess)) == 1
    return {
        "checked": len(dev),
        "correct_accepted": accepted,
        "wrong_rejected": rejected,
        "constant_hits": hits,
        "new_wording": novel,
        "distinct_train_answers": len(frequencies),
        "distinct_dev_answers": len({task["expected"] for task in dev}),
    }


def may_have_gaps(train):
    """A cheap hint for clients. The variant endpoint checks the exact rule and group support."""
    answers = Counter(t["expected"] for t in train)
    if not 2 <= len(answers) <= 12:
        return False
    rare = any(2 <= count <= max(answers.values()) // 4 for count in answers.values())
    return rare or (len(answers) == 2 and all(t["input"].startswith(("{", HEADER)) for t in train))


def check_grader(scratch, package):
    identifier = package["id"]
    train = scratch.artifacts.tasks(identifier, "train")
    dev = scratch.artifacts.tasks(identifier, "dev")
    result = controls(train, dev)
    if result["correct_accepted"] != len(dev) or result["wrong_rejected"] != len(dev):
        raise Conflict("The grader failed a control. Review the answer format before training.")
    engine = scratch.settings.workflow_engine
    harbor = None
    if engine == "harbor":
        run = harbor_bridge.reference_check(scratch, identifier, split="dev", max_cases=3)
        if (
            run["passed"] is not True
            or run["checked"] != min(3, len(dev))
            or any(t["passed"] is not True or t["error"] for t in run["trials"])
        ):
            raise Conflict("Harbor failed the reference check. Check the worker and try again.")
        harbor = {"version": run["harbor_version"], "checked": run["checked"]}
    return {
        "dataset_id": package["dataset_id"],
        "evidence_kind": package["evidence_kind"],
        "metric": package["metric"],
        "counts": package["counts"],
        "group_counts": package["group_counts"],
        "dev_sha256": package["files"]["dev.tasks.jsonl"],
        "split": "dev",
        "controls": result,
        "training_gaps": may_have_gaps(train),
        "model_requests": 0,
        "engine": engine,
        "harbor": harbor,
    }


class DatasetChecks:
    def __init__(self, source: EnvironmentService):
        self.source = source
        # One worker and at most two short waits. Keep the rest of the API responsive.
        self.admission = BoundedSemaphore(3)
        self.slot = BoundedSemaphore(1)

    def run(
        self,
        dataset: str | ReviewedUpload,
        *,
        retain=False,
        expected_dev_sha256=None,
        trial=None,
        can_train=None,
        preview: DatasetBenchmarkPreview | None = None,
    ):
        practice = isinstance(dataset, ReviewedUpload)
        if preview is not None:
            if practice or retain or trial or expected_dev_sha256 is not None:
                raise Conflict("Preview only a saved dataset without training or retention")
            expected_dev_sha256 = preview.expected_dev_sha256
        if trial and (practice or retain or not can_train):
            raise Conflict("Use a saved, approved dataset for CPU training")
        if practice and retain:
            raise Conflict("Practice checks must stay temporary")
        if practice and (dataset.evidence_kind != "synthetic" or dataset.project != "practice"):
            raise Conflict("Use synthetic practice examples only")
        if not self.admission.acquire(blocking=False):
            raise Conflict("Another dataset check is running. Retry in a moment.")
        try:
            if not self.slot.acquire(timeout=6):
                raise Conflict("Another dataset check is running. Retry in a moment.")
            try:
                return self._check(dataset, retain, expected_dev_sha256, trial, can_train, preview)
            finally:
                self.slot.release()
        finally:
            self.admission.release()

    def _check(self, dataset, retain, expected_dev_sha256, trial, can_train, preview):
        source = self.source.settings
        with (
            TemporaryDirectory(prefix="faraday-eval-check-") as folder,
            scratch_schema(source.database_url) as schema,
        ):
            scratch = EnvironmentService(
                Settings(
                    data_dir=Path(folder),
                    tenant=self.source.tenant,
                    workflow_engine=source.workflow_engine,
                    database_url=source.database_url,
                    database_schema=schema,
                )
            )
            try:
                practice = isinstance(dataset, ReviewedUpload)
                if practice:
                    _, built = build_reviewed(dataset, scratch.settings, scratch.artifacts)
                    package = from_dataset(scratch, built["id"])
                else:
                    # Only tasks are copied to scratch. Harbor must check the saved
                    # dataset and approval in the workspace that owns the upload.
                    if not trial:
                        scratch.eligibility = self.source.eligibility
                    package = from_dataset(self.source, dataset, destination=scratch)
                if trial:
                    parent = self.source.artifacts.load("datasets", dataset)
                    if not can_train(parent):
                        raise Conflict("This dataset is not approved for CPU training here")
                    if isinstance(trial, cpu_revisions.Revision):
                        return cpu_revisions.evaluate(
                            self.source, scratch, package, parent, trial, can_train
                        )
                    previous = None
                    if review := parent.get("training_review"):
                        prior = review["source_dataset"]
                        if not can_train(self.source.artifacts.load("datasets", prior)):
                            raise Conflict("Check the previous dataset permissions.")
                        previous = from_dataset(self.source, prior, destination=scratch)
                    result = cpu_trial.run(scratch, package, trial, previous)
                else:
                    result = check_grader(scratch, package)
                if expected_dev_sha256 and expected_dev_sha256 != result["dev_sha256"]:
                    raise Conflict("Development examples changed. Check the dataset again.")
                if not practice:
                    # Recheck the original, including all file hashes, after the worker exits.
                    current = self.source.artifacts.load("datasets", dataset)
                    self.source.eligibility.require(current)
                    if trial:
                        if not can_train(current):
                            raise Conflict("Dataset permissions changed during training")
                        return result
                    result["project"] = current["policy"]["project"]
                    if review := current.get("training_review"):
                        result["previous_dataset"] = review["source_dataset"]
                    if can_train and can_train(current):
                        train = scratch.artifacts.tasks(package["id"], "train")
                        if mode := cpu_trial.offer(train, package["metric"]):
                            result["cpu_trial"] = mode
                if preview is not None:
                    result["estimate"] = self.source.estimate_dataset(
                        scratch.artifacts, package["id"], preview
                    )
                if retain:
                    saved = from_dataset(self.source, dataset)
                    if saved["id"] != package["id"]:
                        raise Conflict("The saved environment differs from the verified tasks")
                    result["environment_id"] = saved["id"]
                return {**result, "practice": practice}
            finally:
                scratch.inference.close()
