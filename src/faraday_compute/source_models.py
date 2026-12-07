"""Explicit local-source permissions and supervised dataset mappings."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from .learning_models import Actor, Contract, Digest, Name

FieldPath = Annotated[
    str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]*(\.[A-Za-z_][A-Za-z0-9_-]*)*$", max_length=100)
]


class SourcePolicy(Contract):
    """Operator declarations, not authentication or proof of legal rights."""

    tenant: Name
    project: Name
    principals: list[Actor] = Field(min_length=1, max_length=100)
    allowed_uses: list[Literal["reference", "training", "evaluation"]] = Field(min_length=1)
    rights_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    approved_by: Actor

    @model_validator(mode="after")
    def explicit_permissions(self):
        if "*" in self.principals or len(set(self.principals)) != len(self.principals):
            raise ValueError("Principals must be explicit and unique")
        if len(set(self.allowed_uses)) != len(self.allowed_uses):
            raise ValueError("Allowed uses must be unique")
        self.principals = sorted(self.principals)
        self.allowed_uses = sorted(self.allowed_uses)
        return self


class SourceSpec(Contract):
    name: Name
    kind: Literal["erp_jsonl", "erp_csv", "git", "documents"]
    path: Annotated[str, Field(min_length=1, max_length=2000)]
    evidence_kind: Literal["synthetic", "customer"]
    policy: SourcePolicy
    id_field: FieldPath = "id"
    include_fields: list[FieldPath] = Field(default_factory=list, max_length=100)
    max_records: int = Field(default=1000, ge=1, le=10000)
    max_file_bytes: int = Field(default=262144, ge=1, le=2097152)

    @model_validator(mode="after")
    def projection(self):
        if any("." in field for field in self.include_fields):
            raise ValueError("include_fields accepts top-level fields only")
        if len(set(self.include_fields)) != len(self.include_fields):
            raise ValueError("include_fields must be unique")
        if self.kind in ("git", "documents") and self.include_fields:
            raise ValueError("include_fields applies only to ERP exports")
        return self


class DatasetSpec(Contract):
    name: Name
    snapshot_ids: list[Digest] = Field(min_length=1, max_length=20)
    input_field: FieldPath
    target_field: FieldPath
    group_field: FieldPath
    rejected_field: FieldPath | None = None
    metric: Literal["exact_match", "json_match"] = "exact_match"
    train_fraction: float = Field(default=0.6, gt=0, lt=1, allow_inf_nan=False)
    dev_fraction: float = Field(default=0.2, gt=0, lt=1, allow_inf_nan=False)
    split_seed: Annotated[str, Field(min_length=1, max_length=100)] = "faraday-v1"

    @model_validator(mode="after")
    def valid_split(self):
        if self.train_fraction + self.dev_fraction >= 1:
            raise ValueError("Reserve a nonempty test fraction")
        if len(set(self.snapshot_ids)) != len(self.snapshot_ids):
            raise ValueError("Snapshot IDs must be unique")
        fields = [self.input_field, self.target_field, self.group_field]
        if self.rejected_field:
            fields.append(self.rejected_field)
        if len(set(fields)) != len(fields):
            raise ValueError("Input, target, group and rejected fields must be distinct")
        self.snapshot_ids = sorted(self.snapshot_ids)
        return self
