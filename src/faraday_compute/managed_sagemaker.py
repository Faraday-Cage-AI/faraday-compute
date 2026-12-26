"""AWS lifecycle adapter: immutable names, recorded dispatch and independent cleanup."""

import copy
import re
import time
from datetime import datetime

import botocore.session
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ParamValidationError

from .managed_sagemaker_contracts import (
    check_receipt,
    check_resource,
    job_name,
    schedule,
    serving_contracts,
    training_contracts,
)
from .managed_sagemaker_models import L4_TYPES
from .managed_sagemaker_storage import SageMakerStorage
from .managed_wait import (
    PlacementMismatch,
    ProviderWait,
    QuotaWait,
    ShutdownGuardLost,
    StoppedTraining,
)
from .source_data import encode, sha
from .store import Conflict

TRANSIENT = {
    "Throttling",
    "ThrottlingException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
    "ServiceUnavailable",
    "ServiceUnavailableException",
    "InternalFailure",
    "InternalError",
}
REJECTED = {"Throttling", "ThrottlingException", "TooManyRequestsException", "RequestLimitExceeded"}


def _endpoint_failure(reason):
    # AWS errors can include private resource names and customer paths. Persist
    # only a fixed code, including after cleanup deletes the endpoint.
    text = (reason or "").casefold()
    if any(x in text for x in ("quota", "resource limit", "resourcelimitexceeded")):
        return "quota_exceeded"
    if any(
        x in text
        for x in (
            "insufficient capacity",
            "insufficientcapacity",
            "insufficientinstancecapacity",
            "capacityerror",
            "not enough capacity",
        )
    ):
        return "capacity_unavailable"
    if "download" in text and ("model" in text or "s3" in text):
        return "model_download_failed"
    if "health check" in text or "healthcheck" in text:
        return "health_check_failed"
    return "startup_failed"


def _missing_resource(exc):
    # SageMaker uses ValidationException for missing named resources as well
    # as invalid input. An arbitrary validation error is not proof of absence.
    error = exc.response["Error"]
    message = error.get("Message", "").lower()
    return error["Code"] == "ResourceNotFoundException" or (
        error["Code"] == "ValidationException"
        and any(x in message for x in ("could not find", "does not exist", "not found"))
    )


def contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            contains(actual.get(k), v) for k, v in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(contains(a, b) for a, b in zip(actual, expected, strict=True))
        )
    return actual == expected


def final_training_usage(job, allowed):
    """Only a verified, single-instance on-demand job can supply billable time."""
    resource = job.get("ResourceConfig", {})
    instance = resource.get("SelectedInstanceType")
    seconds = job.get("BillableTimeInSeconds")
    status = job.get("TrainingJobStatus")
    if (
        status not in ("Completed", "Stopped", "Failed")
        or job.get("SecondaryStatus") != status
        or job.get("EnableNetworkIsolation") is not True
        or job.get("EnableManagedSpotTraining") is not False
        or job.get("WarmPoolStatus") is not None
        or resource.get("KeepAlivePeriodInSeconds")
        or resource.get("TrainingPlanArn")
        or type(resource.get("SelectedInstanceCount")) is not int
        or resource["SelectedInstanceCount"] != 1
        or type(resource.get("InstanceCount")) is not int
        or resource["InstanceCount"] != 1
        or instance not in allowed
        or instance
        not in [
            choice.get("InstanceType")
            for choice in resource.get("InstancePreferences", [])
            if isinstance(choice, dict)
        ]
        or type(seconds) is not int
        or seconds < 1
    ):
        return None
    return StoppedTraining(status, instance, seconds)


class SageMakerBackend:
    uses_iam = True

    def __init__(self, runs, session=None):
        self.runs, self.aws = runs, runs.profile.compute.aws
        self.session = session or botocore.session.Session()
        self.session.set_config_variable("region", self.aws.region)
        self.session.set_config_variable("sts_regional_endpoints", "regional")
        self.clients = {}
        self.storage = SageMakerStorage(self)
        self._guard_checks = {}

    def client(self, service):
        if service not in self.clients:
            quotas = service == "service-quotas"
            host = {"sagemaker": "api.sagemaker", "service-quotas": "servicequotas"}.get(
                service, service
            )
            self.clients[service] = self.session.create_client(
                service,
                region_name=self.aws.region,
                endpoint_url=f"https://{host}.{self.aws.region}.amazonaws.com",
                config=Config(
                    signature_version="v4",
                    connect_timeout=2 if quotas else 5,
                    read_timeout=4 if quotas else 30,
                    retries={"total_max_attempts": 1},
                    proxies={},
                    ignore_configured_endpoint_urls=True,
                ),
            )
        return self.clients[service]

    def identity(self):
        credentials = self.session.get_credentials()
        if not credentials or credentials.method not in {
            "container-role",
            "iam-role",
            "assume-role-with-web-identity",
        }:
            raise Conflict("Managed AWS requires automatically renewed workload credentials")
        identity = self.client("sts").get_caller_identity()
        role = self.aws.workload_role_arn.rsplit("/", 1)[-1]
        if identity.get("Account") != self.aws.account_id or not re.fullmatch(
            rf"arn:aws:sts::{self.aws.account_id}:assumed-role/{re.escape(role)}/[^/]+",
            identity.get("Arn", ""),
        ):
            raise Conflict("Managed AWS identity does not match the configured workload role")

    def preflight(self):
        # Even a restart in the same process must prove the guard is still armed.
        self._guard_checks.clear()
        if not self.runs.settings.apply_enabled:
            raise Conflict("Managed AWS provisioning is disabled on this host")
        self.verify_destination()

    def verify_destination(self):
        self.identity()
        s3 = self.client("s3")
        bucket = {"Bucket": self.aws.bucket}
        if self.runs.profile.customer_cloud:
            bucket["ExpectedBucketOwner"] = self.aws.account_id
        block = s3.get_public_access_block(**bucket)["PublicAccessBlockConfiguration"]
        if any(
            block.get(k) is not True
            for k in (
                "BlockPublicAcls",
                "IgnorePublicAcls",
                "BlockPublicPolicy",
                "RestrictPublicBuckets",
            )
        ):
            raise Conflict("Managed artifacts require all S3 public access blocks")
        encryption = s3.get_bucket_encryption(**bucket)
        rules = encryption.get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
        if not rules or any(
            r.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm")
            not in {"AES256", "aws:kms"}
            for r in rules
        ):
            raise Conflict("Managed artifacts require encrypted storage")
        location = s3.get_bucket_location(**bucket).get("LocationConstraint") or "us-east-1"
        if location != self.aws.region:
            raise Conflict("Managed artifacts must stay in the configured AWS region")

    def verify_before_intent(self, identifier, name, kind):
        """Recheck customer storage before staging data and committing a paid launch intent."""
        if kind not in {"Inputs", "Archive", "Job"}:
            return
        with self.runs.store.connection() as db:
            previous = self.runs.journal.operation(db, identifier, name)
        if previous and (
            previous["state"] == "observed"
            or previous.get("retry_at", 0) > time.time()
            # Recovery of an unconfirmed paid create must still discover the original job.
            or (kind == "Job" and previous["state"] != "rejected")
        ):
            return
        try:
            self.verify_destination()
        except (
            BotoCoreError,
            ClientError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            raise PlacementMismatch(
                "Cannot verify AWS account and storage. Check the connection in Training."
            ) from None

    def contracts(self, run, role, deadline, token):
        return (
            training_contracts(self, run, deadline)
            if role == "training"
            else serving_contracts(self, run, deadline)
        )

    def resource(self, contract):
        kind, request = contract["kind"], contract["request"]
        if kind == "Schedule":
            return self.client("scheduler"), "schedule", {"Name": request["Name"]}, "Arn"
        if kind == "Job":
            if contract["role"] == "training":
                return (
                    self.client("sagemaker"),
                    "training_job",
                    {"TrainingJobName": request["TrainingJobName"]},
                    "TrainingJobArn",
                )
            return (
                self.client("sagemaker"),
                "endpoint",
                {"EndpointName": request["EndpointName"]},
                "EndpointArn",
            )
        if kind == "Model":
            return (
                self.client("sagemaker"),
                "model",
                {"ModelName": request["ModelName"]},
                "ModelArn",
            )
        if kind == "EndpointConfig":
            return (
                self.client("sagemaker"),
                "endpoint_config",
                {"EndpointConfigName": request["EndpointConfigName"]},
                "EndpointConfigArn",
            )
        raise Conflict("Unknown managed AWS resource")

    def read(self, contract):
        check_resource(self, contract)
        client, resource, arguments, _ = self.resource(contract)
        try:
            return getattr(client, ("get_" if resource == "schedule" else "describe_") + resource)(
                **arguments
            )
        except ClientError as exc:
            if _missing_resource(exc):
                return None
            if exc.response["Error"]["Code"] in TRANSIENT:
                raise ProviderWait() from None
            raise
        except BotoCoreError:
            raise ProviderWait() from None

    def owned(self, contract, current, uid=None):
        client, resource, _, arn_key = self.resource(contract)
        arn = current.get(arn_key, "")
        service = "scheduler" if resource == "schedule" else "sagemaker"
        path = {"training_job": "training-job", "endpoint_config": "endpoint-config"}.get(
            resource, resource
        )
        expected_arn = f"arn:aws:{service}:{self.aws.region}:{self.aws.account_id}:{path}/"
        if resource == "schedule":
            expected_arn += "default/"
        if arn != expected_arn + contract["name"]:
            raise Conflict("AWS resource is outside this run's identity")
        request = copy.deepcopy(contract["request"])
        tags = request.pop("Tags", None)
        request.pop("ClientToken", None)
        if resource == "model":
            # DescribeModel omits the optional ETag in us-east-1. Keep the
            # original pin in the signed contract tag, check S3 on dispatch,
            # and still reject any *different* ETag returned by the provider.
            source = request["PrimaryContainer"].get("ModelDataSource", {}).get("S3DataSource")
            if source and "ETag" in source:
                observed = current.get("PrimaryContainer", {}).get("ModelDataSource", {})
                if "ETag" not in observed.get("S3DataSource", {}):
                    source.pop("ETag")
        if not contains(current, request):
            raise Conflict("AWS resource no longer matches its admitted contract")
        if resource == "training_job" and current.get("RetryStrategy", {}).get(
            "MaximumRetryAttempts", 0
        ):
            raise Conflict("Automatic optimizer replay is outside this run's contract")
        if tags is not None:
            try:
                found = client.list_tags(ResourceArn=arn)
            except ClientError as exc:
                if exc.response["Error"]["Code"] in TRANSIENT:
                    raise ProviderWait() from None
                raise
            except BotoCoreError:
                raise ProviderWait() from None
            if found.get("NextToken") or not all(tag in found.get("Tags", []) for tag in tags):
                raise Conflict("AWS resource ownership tags do not match this run")
        created = (
            current.get("CreationTime") if resource != "schedule" else current.get("CreationDate")
        )
        if not isinstance(created, datetime):
            raise Conflict("AWS resource has no creation identity")
        observed = sha(encode({"arn": arn, "created_at": created.isoformat()}))
        if uid is not None and uid != observed:
            raise Conflict("AWS resource was replaced after dispatch")
        return {**contract, "uid": observed}

    def guard_current(self, identifier):
        """Admission reads memory only, never AWS inside a database transaction."""
        checked = self._guard_checks.get(identifier)
        return checked is not None and time.monotonic() - checked < 30

    def _existing_guard(self, contract, current, uid):
        if current is None:
            raise ShutdownGuardLost()
        try:
            return self.owned(contract, current, uid)
        except Conflict:
            raise ShutdownGuardLost() from None

    def verify_serving_guard(self, run, *, force=False):
        """Only the original enabled delete schedule can authorize more traffic."""
        identifier = run["id"]
        checked = self._guard_checks.get(identifier)
        if not force and checked is not None and time.monotonic() - checked < 15:
            return
        expected = schedule(self, run, "candidate", run["result"]["lease_expires_at"])
        with self.runs.store.connection() as db:
            operation = self.runs.journal.operation(db, identifier, "candidate/Schedule")
        receipt = (operation or {}).get("receipt")
        try:
            if not receipt or not receipt.get("uid") or operation["contract"] != expected:
                raise ShutdownGuardLost()
            self._existing_guard(expected, self.read(expected), receipt["uid"])
        except Exception:
            self._guard_checks.pop(identifier, None)
            raise
        self._guard_checks[identifier] = time.monotonic()

    def ensure(self, contract, *, allow_create, uid=None):
        if contract["kind"] in {"Inputs", "Archive"}:
            check_resource(self, contract)
        if contract["kind"] == "Inputs":
            if uid == sha(encode(contract)):
                return {
                    "kind": "Inputs",
                    "run_id": contract["run_id"],
                    "role": contract["role"],
                    "uid": uid,
                }
            return self.storage.ensure_inputs(contract)
        if contract["kind"] == "Archive":
            if uid == contract["sha256"] and "output_etag" not in contract:
                return {**contract, "uid": uid}
            if "source_run_id" in contract or "output_etag" in contract:
                # Recover a pending intent with a fresh read. Never upload or
                # overwrite the training run's object from a serving session.
                run = self.runs.journal.get(contract["run_id"])
                if contract != self.storage.serving_archive(run):
                    raise Conflict("The saved archive contract changed")
                return {**contract, "uid": contract["sha256"]}
            self.storage.upload(
                self.runs.files.folder(contract["run_id"]) / "serving.tar.gz",
                contract["key"],
                contract["sha256"],
                contract["bytes"],
            )
            return {**contract, "uid": contract["sha256"]}
        try:
            current = self.read(contract)
        except ProviderWait:
            raise ProviderWait(retry_create=allow_create) from None
        if contract["kind"] == "Schedule" and uid is not None:
            # A job may already be running. Clean up owned compute before
            # escalating any changed schedule to an operator for review.
            return self._existing_guard(contract, current, uid)
        if current is not None:
            return self.owned(contract, current, uid)
        if uid is not None:
            raise Conflict("Recorded AWS resource disappeared; it will not be recreated")
        if contract["kind"] == "Job" and not allow_create:
            # A lost response is an unknown outcome, never permission to launch again.
            raise ProviderWait()
        if time.time() >= contract["deadline"]:
            raise Conflict("AWS operation deadline passed before allocation")
        self.identity()
        run = self.runs.controller.check(contract["run_id"])
        client, resource, _, _ = self.resource(contract)
        if resource == "endpoint" and "ready_at" in run.get("serving_from", {}):
            self.runs.controller.check_scheduled_launch(run)
        try:
            getattr(client, "create_" + resource)(**contract["request"])
        except ClientError as exc:
            # Only a definitive refusal of this single create is safe to retry.
            # A failed read or an accepted job that later fails is different.
            meta = exc.response.get("ResponseMetadata", {})
            if (
                resource in {"training_job", "endpoint"}
                and exc.response["Error"]["Code"] == "ResourceLimitExceeded"
                and meta.get("HTTPStatusCode") == 400
                and meta.get("RetryAttempts", 0) == 0
            ):
                raise QuotaWait() from None
            if exc.response["Error"]["Code"] in REJECTED:
                raise ProviderWait(retry_create=True) from None
            if exc.response["Error"]["Code"] not in TRANSIENT | {
                "ConflictException",
                "ResourceInUse",
            }:
                raise
            # Read the same immutable name after a conflict or ambiguous service error.
        except ParamValidationError:
            raise
        except BotoCoreError:
            pass
        current = self.read(contract)
        if current is None:
            raise ProviderWait()
        return self.owned(contract, current)

    def observe(self, identifier, role, receipt):
        check_receipt(identifier, role, receipt)
        current = self.read(receipt)
        if current is None:
            return {"phase": "absent"}
        self.owned(receipt, current, receipt["uid"])
        if role == "training":
            status = current["TrainingJobStatus"]
            resource = current.get("ResourceConfig", {})
            if (
                resource.get("TrainingPlanArn")
                or resource.get("KeepAlivePeriodInSeconds")
                or current.get("WarmPoolStatus")
            ):
                raise PlacementMismatch("Expected on-demand training without a retained worker")
            if status == "Completed":
                run = self.runs.journal.get(identifier)
                instance = resource.get("SelectedInstanceType")
                if selected := run["request"].get("instance_type"):
                    if instance != selected or resource.get("SelectedInstanceCount") != 1:
                        raise PlacementMismatch("Could not verify the selected GPU for training")
                archive = self.storage.collect(run, current)
                result = {"phase": "succeeded"}
                if archive is not None:
                    result["training_archive"] = archive
                seconds = current.get("BillableTimeInSeconds")
                if (
                    instance in self.aws.instance_types
                    and resource.get("SelectedInstanceCount") == 1
                    and type(seconds) is int
                    and seconds >= 0
                ):
                    result["training_usage"] = {"instance": instance, "seconds": seconds}
                return result
            stage = {
                "Starting": "allocating",
                "Pending": "allocating",
                "Downloading": "loading_data",
                "Training": "optimizing",
                "Uploading": "saving_weights",
            }.get(current.get("SecondaryStatus"), "allocating")
            return {
                "phase": "running" if status in {"InProgress", "Stopping"} else "failed",
                "provider_status": stage,
            }
        status = current["EndpointStatus"]
        if status == "InService":
            return {"phase": "running", "provider_status": "ready"}
        if status not in {"Creating", "Updating", "SystemUpdating"}:
            return {
                "phase": "failed",
                "provider_status": _endpoint_failure(current.get("FailureReason")),
                "endpoint_failed": status == "Failed",
            }
        # Desired capacity alone does not mean SageMaker has allocated a worker.
        allocated = any(
            item.get("CurrentInstanceCount", 0) > 0
            for variant in current.get("ProductionVariants", [])
            for item in (variant, *variant.get("InstancePools", []))
        )
        return {
            "phase": "pending",
            "provider_status": "loading_model" if allocated else "allocating",
        }

    def discover(self, contract, identifier, role):
        check_receipt(identifier, role, contract)
        if contract["kind"] in {"Inputs", "Archive"}:
            return contract
        current = self.read(contract)
        if current is not None:
            return self.owned(contract, current)
        # Keep the independent stop guard after a lost paid-create reply. Absence
        # immediately after dispatch is not proof that AWS never accepted it.
        return {**contract, "uncertain": True} if contract["kind"] == "Job" else None

    def remove(self, identifier, role, receipt):
        check_receipt(identifier, role, receipt)
        if role == "candidate":
            self._guard_checks.pop(identifier, None)
        if receipt["kind"] in {"Inputs", "Archive"}:
            # Retain private artifacts under the operator's storage retention policy.
            return True
        current = self.read(receipt)
        if current is None:
            return (
                not receipt.get("uncertain")
                or time.time() > receipt["deadline"] + self.aws.cleanup_seconds
            )
        try:
            self.owned(receipt, current, receipt.get("uid"))
        except ClientError as exc:
            # A serving resource can disappear between Describe and ListTags.
            # Never infer deletion from a tag error or issue a write against a
            # stale snapshot. Only a fresh Describe may release this dependency.
            if (
                role != "candidate"
                or not receipt.get("uid")
                or receipt.get("uncertain")
                or exc.operation_name != "ListTags"
                or not _missing_resource(exc)
            ):
                raise
            confirmed = self.read(receipt)
            if confirmed is None:
                return True
            if receipt["kind"] == "Job" and confirmed.get("EndpointStatus") == "Deleting":
                return False
            raise
        client, resource, arguments, _ = self.resource(receipt)
        if resource == "training_job":
            if current["TrainingJobStatus"] in {"Completed", "Failed", "Stopped"}:
                # A completed job may still have a separately billable warm pool.
                # Never follow ReusedByJob or modify another job's worker.
                warm = current.get("WarmPoolStatus")
                keep = current["ResourceConfig"].get("KeepAlivePeriodInSeconds", 0)
                if warm is None:
                    # Keep the terminal Describe result even when the user stopped
                    # during allocation. Never derive seconds from elapsed time.
                    if not keep and receipt.get("uid") and not receipt.get("uncertain"):
                        usage = final_training_usage(current, self.aws.instance_types)
                        if usage is not None:
                            return usage
                    return keep == 0
                if warm.get("Status") == "Terminated":
                    return True
                if warm.get("Status") != "Available" or not keep or warm.get("ReusedByJob"):
                    return False
                action = "update_training_job"
                arguments = {**arguments, "ResourceConfig": {"KeepAlivePeriodInSeconds": 0}}
            elif current["TrainingJobStatus"] == "Stopping":
                return False
            else:
                action = "stop_training_job"
        else:
            if resource == "endpoint" and current["EndpointStatus"] == "Deleting":
                return False
            action = "delete_" + resource
        self.identity()
        try:
            getattr(client, action)(**arguments)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            # AWS may temporarily reject deletion while provisioning. The durable
            # controller and independent schedule both retain the obligation.
            if code in TRANSIENT | {"ConflictException", "ResourceInUse", "ValidationException"}:
                return False
            raise
        except BotoCoreError:
            return False
        return False  # Only a subsequent describe confirms deletion/termination.

    def candidate_url(self, run):
        return f"https://runtime.sagemaker.{self.aws.region}.amazonaws.com/endpoints/" + job_name(
            self, run, "candidate"
        )

    def endpoint(self, run, digest=None):
        from .inference_models import InferenceEndpoint

        name = job_name(self, run, "candidate")
        return InferenceEndpoint(
            name=f"managed-{run['id']}",
            provider="custom",
            model=f"managed-{run['id']}",
            base_url=self.candidate_url(run),
            model_revision=run["result"]["artifact"]["model_sha256"],
            data_policy_ref=self.runs.profile.approval_ref,
            budget=self.runs.profile.inference_budget,
            aws={
                "region": self.aws.region,
                "account_id": self.aws.account_id,
                "service": "sagemaker",
                "deployment": {
                    "endpoint_name": name,
                    "endpoint_config_name": name,
                    "model_name": name,
                    "deployment_sha256": digest or run["result"]["deployment_sha256"],
                    "reuse_batch_prefix": self.aws.reuse_batch_prefix,
                },
            },
            limits={
                # The private evaluation client requires a positive transport limit.
                # Save-only runs never register this endpoint for caller traffic.
                "max_requests": max(1, run["request"]["serving_requests"]),
                "max_concurrency": self.aws.inference_width(run),
                "max_output_tokens": run["request"]["evaluation"]["max_tokens"],
                "timeout_seconds": run["request"]["evaluation"]["request_timeout_seconds"],
            },
        )

    def candidate_ready(self, run):
        from .aws_inference import AwsConnection, AwsFailure

        startup = {}
        for contract in run["result"]["candidate_operations"]:
            if contract["kind"] not in {"Model", "EndpointConfig", "Job"}:
                continue
            current = self.read(contract)
            if current is None or (
                contract["kind"] == "Job" and current["EndpointStatus"] != "InService"
            ):
                return False
            self.owned(contract, current)
            if any(
                variant.get("CapacityReservationConfig")
                for variant in current.get("ProductionVariants", [])
            ):
                raise PlacementMismatch("Expected on-demand endpoint capacity")
            if contract["kind"] == "Job":
                created, ready = current.get("CreationTime"), current.get("LastModifiedTime")
                pools = [
                    pool
                    for variant in current.get("ProductionVariants", [])
                    for pool in variant.get("InstancePools", [])
                    if pool.get("CurrentInstanceCount")
                ]
                if selected := run["request"].get("instance_type"):
                    if (
                        len(pools) != 1
                        or pools[0].get("CurrentInstanceCount") != 1
                        or pools[0].get("InstanceType") != selected
                    ):
                        raise PlacementMismatch("Could not verify the selected GPU on the endpoint")
                if run.get("serving_from", {}).get("l4_only") and (
                    len(pools) != 1
                    or pools[0].get("CurrentInstanceCount") != 1
                    or pools[0].get("InstanceType")
                    not in L4_TYPES.intersection(self.aws.instance_types)
                ):
                    raise PlacementMismatch("Could not verify a single approved L4 on the endpoint")
                if (
                    isinstance(created, datetime)
                    and created.tzinfo
                    and len(pools) == 1
                    and pools[0]["CurrentInstanceCount"] == 1
                    and pools[0].get("InstanceType") in self.aws.instance_types
                ):
                    startup["serving_usage"] = {
                        "instance": pools[0]["InstanceType"],
                        "created_at": created.isoformat(),
                    }
                if (
                    isinstance(created, datetime)
                    and isinstance(ready, datetime)
                    and ready >= created
                ):
                    startup["endpoint_startup_ms"] = round((ready - created).total_seconds() * 1000)
        connection = AwsConnection(self.endpoint(run, "0" * 64))
        try:
            connection.identity()
            checked = connection.model_access()
        except AwsFailure as exc:
            if exc.code in {"denied", "network", "unavailable"}:
                raise ProviderWait() from None
            raise
        self.runs.controller.save(
            run["id"], result={"deployment_sha256": checked["deployment_sha256"], **startup}
        )
        return True

    def completion(self, run):
        from .aws_inference import AwsCompleter
        from .portability import CompletionSettings

        endpoint = self.endpoint(run)
        complete = AwsCompleter(
            CompletionSettings(
                (endpoint,),
                run["request"]["evaluation"]["max_tokens"],
                run["request"]["evaluation"]["request_timeout_seconds"],
            )
        )

        def call(body):
            if isinstance(body, list):
                return complete.evaluate_batch(endpoint, body, explicit=True)
            result = complete(endpoint, body["messages"])
            return {
                "worker_metrics": getattr(result, "worker_metrics", None),
                "choices": [
                    {
                        "finish_reason": result.finish_reason,
                        "message": {
                            "role": "assistant",
                            "content": result.text,
                            "tool_calls": list(result.tool_calls),
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                },
            }

        return call
