"""Re-use an approved dataset split for direct comparisons and Harbor tasks."""

from .connectors import strict_json
from .environment_models import EnvironmentSpec
from .source_data import encode, jsonl, sha
from .source_models import DatasetSpec
from .store import Conflict


def from_dataset(service, identifier, *, destination=None):
    """Verify in the source workspace. Preflight can use a disposable destination."""
    destination = destination or service
    if destination.tenant != service.tenant:
        raise Conflict("Keep dataset checks in the source workspace")
    metadata, files = prepare_dataset(service, identifier)
    return destination.summary(destination.artifacts._write("environments", metadata, files))


def prepare_dataset(service, identifier):
    """Verify permissions, group membership and lineage without retaining another copy."""
    store = service.artifacts
    dataset = store.load("datasets", identifier)
    service.eligibility.require(dataset)
    if dataset.get("trace_source") or len(dataset["sources"]) != 1:
        raise Conflict("Use one independently approved dataset or build from reviewed traces")
    source = dataset["sources"][0]
    policy = source["policy"]
    mapping = DatasetSpec.model_validate(dataset["spec"])
    if (
        policy["tenant"] != service.tenant
        or mapping.snapshot_ids != [source["id"]]
        or any(dataset["policy"][k] != policy[k] for k in ("tenant", "project", "principals"))
    ):
        raise Conflict("The dataset and source permissions do not match")
    if sum(dataset["counts"].values()) > 1000:
        raise Conflict("Choose a dataset with at most 1,000 examples")
    spec = EnvironmentSpec(
        name=mapping.name,
        evidence_kind=dataset["evidence_kind"],
        policy=policy,
        source_ref="dataset:" + identifier,
        train_fraction=mapping.train_fraction,
        dev_fraction=mapping.dev_fraction,
        split_seed=mapping.split_seed,
    )
    folder = store._folder("datasets", identifier)

    def rows(filename):
        content = (folder / filename).read_bytes()
        if sha(content) != dataset["files"][filename]:
            raise Conflict("Dataset changed during conversion")
        return [strict_json(line) for line in content.decode().splitlines()]

    lineage = rows("lineage.jsonl")
    tasks, groups = [], {}
    for split in ("train", "dev", "test"):
        items = rows("train.sft.jsonl" if split == "train" else f"{split}.eval.jsonl")
        partition = [row for row in lineage if row["split"] == split]
        for row, item in zip(partition, items, strict=True):
            group = sha(row["group"].encode())
            supplemental = "review_parent" in row
            if supplemental:
                # A review supplies an independent training-only group. Its record
                # lives in the versioned training files, outside the original snapshot.
                digest = sha(encode([item.get("prompt"), item.get("completion"), row["group"]]))
                if (
                    not dataset.get("training_review")
                    or split != "train"
                    or group in groups
                    or digest != row["source_sha256"]
                    or row["id"] != "case-" + sha(encode([row["review_parent"], digest]))[:40]
                ):
                    raise Conflict("Invalid training review lineage")
            if (
                groups.setdefault(group, split) != split
                or (not supplemental and store._split(row["group"], mapping) != split)
                or row["snapshot_id"] != source["id"]
                or (split != "train" and item["id"] != row["id"])
            ):
                raise Conflict("The saved partition does not match its lineage")
            prompt = item["prompt"] if split == "train" else item["input"]
            answer = item["completion"] if split == "train" else item["expected"]
            if any(
                not isinstance(value, str)
                or not value
                or value != value.strip()
                or len(value) > 16000
                for value in (prompt, answer)
            ):
                raise Conflict("The task format would change an input or answer")
            tasks.append(
                {
                    "id": row["id"],
                    "group": group,
                    "input": prompt,
                    "expected": answer,
                    "metric": mapping.metric,
                    "review_ref": policy["rights_ref"],
                    "approved": True,
                }
            )
    metadata, files = store.prepare_environment(spec, jsonl(tasks).decode(), dataset_splits=groups)
    if (
        metadata["counts"] != dataset["counts"]
        or metadata["group_counts"] != dataset["group_counts"]
        or len(lineage) != len(tasks)
    ):
        raise Conflict("Partition verification failed")
    metadata.update(dataset_id=identifier, split_method=dataset["split_method"])
    if "training_review" in dataset:
        metadata["training_review"] = dataset["training_review"]
    if "training_variants" in dataset:
        metadata["training_variants"] = dataset["training_variants"]
        generated = {r["id"]: r for r in lineage if r.get("synthetic")}
        task_lineage = [strict_json(line) for line in files["lineage.jsonl"].decode().splitlines()]
        for task in task_lineage:
            if row := generated.get(task["source_id"]):
                if task["split"] != "train":
                    raise Conflict("A generated task cannot be used for evaluation")
                task.update(synthetic=True, parent_id=row["parent_id"], recipe=row["recipe"])
        files["lineage.jsonl"] = jsonl(task_lineage)
    return metadata, files
