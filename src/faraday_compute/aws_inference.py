"""Account-bound SigV4 inference and read-only AWS readiness. Never provisions resources."""

import hashlib
import http.client
import ipaddress
import json
import os
import queue
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing, contextmanager
from functools import lru_cache
from urllib.parse import quote, urlsplit
from uuid import uuid4

import botocore.session
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.httpsession import URLLib3Session
from botocore.loaders import create_loader

from .evaluator import MAX_RESPONSE_BYTES, EvaluationFailure, NoRedirect
from .inference_models import InferenceEndpoint
from .portability import HTTPCompleter
from .store import now

MESSAGES = {
    "credentials": "Sign in to the configured AWS profile or attach the workload role on the host.",
    "account": "AWS identity is in a different account. Check the host profile or role.",
    "denied": "AWS denied this check. Review the access plan and the role permissions.",
    "expired": "AWS credentials expired or are invalid. Renew the host session and check again.",
    "unavailable": "Model unavailable in this account or region. No fallback was attempted.",
    "network": "AWS could not be reached. Check regional service access and host networking.",
    "endpoint": (
        "The VPC endpoint must be available, in the configured account and VPC, "
        "with private DNS enabled."
    ),
    "dns": "Runtime DNS must resolve only to the selected VPC endpoint's network interfaces.",
    "policy": "Review the endpoint policy, then register its SHA-256 in a new configuration.",
    "tls": "The runtime TLS connection failed. Check routing and TCP 443 security-group access.",
    "deployment": "The hosted deployment changed or needs review. Check it before sending data.",
    "profile": "Bedrock routing changed or needs review. Check its destination regions.",
    "throttled": "AWS rate limited this request (429). Check the model quota and request rate.",
    "runtime_timeout": "The AWS runtime reported a timeout. Check the receipt before retrying.",
    "runtime_busy": "The AWS runtime is unavailable (503). Check service capacity.",
    "runtime_error": "The AWS runtime returned a server error. Usage may be unknown.",
    "runtime_rejected": "AWS rejected the inference request. Check the model and request settings.",
    "runtime_http": "The AWS runtime returned an unexpected HTTP status.",
}


class AwsFailure(EvaluationFailure):
    def __init__(self, code):
        self.code = code
        kind = "timeout" if code == "runtime_timeout" else "request_failed"
        super().__init__(kind, MESSAGES[code])


def aws_failure(exc):
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code")
        if code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}:
            return AwsFailure("denied")
        if code in {
            "ExpiredToken",
            "ExpiredTokenException",
            "InvalidClientTokenId",
            "UnrecognizedClientException",
        }:
            return AwsFailure("expired")
        if code in {"ResourceNotFoundException", "ValidationException"}:
            return AwsFailure("unavailable")
    return AwsFailure("network")


def policy_digest(policy):
    """Canonical JSON digest, independent of whitespace and object key ordering."""
    try:
        value = json.loads(policy) if isinstance(policy, str) else policy
    except (ValueError, TypeError):
        raise AwsFailure("policy") from None
    if not isinstance(value, dict) or not isinstance(value.get("Statement"), (list, dict)):
        raise AwsFailure("policy")
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


_READS = {
    "sts": ("GetCallerIdentity",),
    "sagemaker": ("DescribeEndpoint", "DescribeEndpointConfig", "DescribeModel"),
}


class _ControlSlot:
    """One exclusive slot. Only regional control-plane sockets survive a request."""

    def __init__(self):
        self.key = None
        self.transport = None
        self.expires = 0

    def prepare(self, aws, timeout):
        key = (os.getpid(), aws.account_id, aws.region, timeout)
        now = time.monotonic()
        if self.key != key or now >= self.expires:
            if self.transport is not None:
                self.transport.close()
            self.transport = URLLib3Session(
                verify=True, timeout=(timeout, timeout), proxies={}, max_pool_connections=3
            )
            self.key, self.expires = key, now + 60

    def send(self, request, event_name, **kwargs):
        # Botocore prepares and signs a new request before this hook. Never
        # handle model traffic, private route probes or redirects here.
        region = self.key[2]
        _, service, operation = event_name.split(".")
        if operation not in _READS.get(service, ()):
            raise AwsFailure("network")
        host = "sts" if service == "sts" else "api.sagemaker"
        if request.url != f"https://{host}.{region}.amazonaws.com/":
            raise AwsFailure("network")
        return self.transport.send(request)


@lru_cache(maxsize=1)
def _loader_slots(pid):
    # The API thread pool is larger than the GPU concurrency limit. Give each
    # active signer exclusive use of a slot, independent of which thread woke up.
    slots = queue.LifoQueue(maxsize=4)
    for _ in range(slots.maxsize):
        slots.put_nowait(_ControlSlot())
    return slots


@contextmanager
def _loader_slot(aws):
    if aws.service != "sagemaker" or aws.profile is not None:
        yield None
        return
    slots = _loader_slots(os.getpid())
    try:
        slot = slots.get_nowait()
    except queue.Empty:
        # Do not make other callers wait behind a slow control-plane check.
        yield None
        return
    try:
        yield slot
    finally:
        slots.task_done()
        slots.put_nowait(slot)


@lru_cache(maxsize=4)
def _sdk_models(pid, slot):
    # Cache local service definitions here. Never reuse clients, credential
    # snapshots, STS results, private route checks or deployment decisions.
    return create_loader()


class AwsConnection:
    def __init__(self, endpoint: InferenceEndpoint, *, loader_slot=None):
        self.endpoint = endpoint
        self._loader_slot = loader_slot
        self.aws = endpoint.aws
        self.timeout = min(endpoint.limits.timeout_seconds, 10)
        self.host = urlsplit(endpoint.base_url).hostname
        # Construction is lazy: registration, list and previews never resolve credentials.
        self.session = None
        self.credentials = None
        self._transport_slot = None

    def client(self, service):
        # Fixed regional HTTPS endpoints ignore SDK endpoint overrides and environment proxies.
        host = "api.sagemaker" if service == "sagemaker" else service
        client = self.session.create_client(
            service,
            region_name=self.aws.region,
            endpoint_url=f"https://{host}.{self.aws.region}.amazonaws.com",
            aws_access_key_id=self.credentials.access_key,
            aws_secret_access_key=self.credentials.secret_key,
            aws_session_token=self.credentials.token,
            config=Config(
                signature_version="v4",
                connect_timeout=self.timeout,
                read_timeout=self.timeout,
                retries={"total_max_attempts": 1},
                proxies={},
                ignore_configured_endpoint_urls=True,
            ),
        )

        if self._transport_slot is not None:
            for operation in _READS.get(service, ()):
                client.meta.events.register(
                    f"before-send.{service}.{operation}", self._transport_slot.send
                )
        return client

    @property
    def parallel_reads(self):
        return self._transport_slot is not None

    def identity(self):
        self._transport_slot = None
        try:
            self.session = botocore.session.Session(profile=self.aws.profile)
            if (
                self._loader_slot is not None
                and self.aws.service == "sagemaker"
                and self.aws.profile is None
                and not self.session.get_config_variable("data_path")
            ):
                self.session.register_component(
                    "data_loader", _sdk_models(os.getpid(), self._loader_slot)
                )
                if not self.session.get_config_variable("ca_bundle"):
                    self._loader_slot.prepare(self.aws, self.timeout)
                    self._transport_slot = self._loader_slot
            self.session.set_config_variable("region", self.aws.region)
            self.session.set_config_variable("sts_regional_endpoints", "regional")
            credentials = self.session.get_credentials()
            if credentials is None:
                raise AwsFailure("credentials")
            # A fresh snapshot is used for BOTH STS and inference. No cached account verdict
            # survives credential rotation, and no key/session token is persisted or returned.
            self.credentials = credentials.get_frozen_credentials()
        except ClientError as exc:
            raise aws_failure(exc) from None
        except (BotoCoreError, RuntimeError, OSError):
            raise AwsFailure("credentials") from None
        try:
            with closing(self.client("sts")) as client:
                identity = client.get_caller_identity()
        except (BotoCoreError, ClientError, OSError) as exc:
            raise aws_failure(exc) from None
        if identity.get("Account") != self.aws.account_id:
            raise AwsFailure("account")
        arn = identity.get("Arn", "")
        if not re.fullmatch(
            r"arn:aws:(?:iam|sts)::" + self.aws.account_id + r":[A-Za-z0-9_+=,.@:/-]{1,512}", arn
        ):
            raise AwsFailure("account")
        return {"account_id": self.aws.account_id, "principal": arn}

    def model_access(self):
        if self.aws.service == "sagemaker":
            from .sagemaker_inference import deployment_access

            return deployment_access(self)
        # Availability can omit the :0 revision (observed for GPT OSS). The catalog
        # must still confirm the exact requested model and regional ARN. Never
        # replace the invocation target with an availability alias or profile.
        availability_ids = {self.endpoint.model, self.endpoint.model.removesuffix(":0")}
        model_arn = f"arn:aws:bedrock:{self.aws.region}::foundation-model/{self.endpoint.model}"
        try:
            with closing(self.client("bedrock")) as client:
                result = client.get_foundation_model_availability(modelId=self.endpoint.model)
                if (
                    result.get("modelId") not in availability_ids
                    or result.get("authorizationStatus") != "AUTHORIZED"
                    or result.get("regionAvailability") != "AVAILABLE"
                    or result.get("entitlementAvailability") != "AVAILABLE"
                    or result.get("agreementAvailability", {}).get("status") != "AVAILABLE"
                ):
                    raise AwsFailure("unavailable")
                details = client.get_foundation_model(modelIdentifier=self.endpoint.model).get(
                    "modelDetails", {}
                )
        except (BotoCoreError, ClientError, OSError) as exc:
            raise aws_failure(exc) from None
        if (
            details.get("modelId") != self.endpoint.model
            or details.get("modelArn") != model_arn
            or ("INFERENCE_PROFILE" if self.aws.inference_profile else "ON_DEMAND")
            not in details.get("inferenceTypesSupported", [])
        ):
            raise AwsFailure("unavailable")
        if self.aws.inference_profile:
            from .bedrock_converse import profile_access

            return profile_access(self)
        return {
            "status": "available",
            "model_id": self.endpoint.model,
            "model_arn": model_arn,
            "note": (
                "AWS confirms availability and the exact regional on-demand model. "
                "Invoke permission and API support still need a bounded smoke test."
            ),
        }

    def private_route(self):
        route = self.aws.private_route
        service = "sagemaker.runtime" if self.aws.service == "sagemaker" else "bedrock-runtime"
        try:
            with closing(self.client("ec2")) as client:
                result = client.describe_vpc_endpoints(VpcEndpointIds=[route.endpoint_id])
                endpoints = result.get("VpcEndpoints", [])
                if len(endpoints) != 1:
                    raise AwsFailure("endpoint")
                endpoint = endpoints[0]
                if (
                    endpoint.get("VpcEndpointId") != route.endpoint_id
                    or endpoint.get("VpcId") != route.vpc_id
                    or endpoint.get("OwnerId") != self.aws.account_id
                    or endpoint.get("State") != "available"
                    or endpoint.get("VpcEndpointType") != "Interface"
                    or endpoint.get("ServiceName") != f"com.amazonaws.{self.aws.region}.{service}"
                    or endpoint.get("PrivateDnsEnabled") is not True
                ):
                    raise AwsFailure("endpoint")
                digest = policy_digest(endpoint.get("PolicyDocument"))
                ids = endpoint.get("NetworkInterfaceIds", [])
                if not ids or len(ids) > 20:
                    raise AwsFailure("endpoint")
                interfaces = client.describe_network_interfaces(NetworkInterfaceIds=ids).get(
                    "NetworkInterfaces", []
                )
        except (BotoCoreError, ClientError, OSError) as exc:
            raise aws_failure(exc) from None
        addresses = set()
        if {i.get("NetworkInterfaceId") for i in interfaces} != set(ids):
            raise AwsFailure("endpoint")
        for interface in interfaces:
            if (
                interface.get("VpcId") != route.vpc_id
                or interface.get("OwnerId") != self.aws.account_id
            ):
                raise AwsFailure("endpoint")
            addresses.update(i["PrivateIpAddress"] for i in interface.get("PrivateIpAddresses", []))
            addresses.update(i["Ipv6Address"] for i in interface.get("Ipv6Addresses", []))
        try:
            resolved = {
                row[4][0] for row in socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
            }
        except OSError:
            raise AwsFailure("dns") from None
        if not resolved or not resolved.issubset(addresses):
            raise AwsFailure("dns")
        for address in resolved:
            ip = ipaddress.ip_address(address)
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise AwsFailure("dns")
        # Pin one observed ENI address. No second DNS resolution and no public fallback.
        return sorted(resolved)[0], {
            "endpoint_id": route.endpoint_id,
            "vpc_id": route.vpc_id,
            "private_dns": "verified",
            "policy_sha256": digest,
            "policy_review": "matched" if digest == route.policy_sha256 else "required",
            "policy_note": (
                "Digest match records operator review; it does not prove effective IAM "
                "or endpoint permissions."
            ),
        }

    def tls_probe(self, address=None):
        try:
            with socket.create_connection(
                (address or self.host, 443), timeout=self.timeout
            ) as sock:
                with ssl.create_default_context().wrap_socket(sock, server_hostname=self.host):
                    pass
        except OSError:
            raise AwsFailure("tls") from None

    def signed_headers(self, data):
        request = AWSRequest(
            method="POST",
            url=aws_request_url(self.endpoint),
            data=data,
            headers={"Content-Type": "application/json", "Host": self.host},
        )
        SigV4Auth(self.credentials, self.aws.service, self.aws.region).add_auth(request)
        return dict(request.headers.items())


def aws_request_url(endpoint):
    if endpoint.aws.service == "bedrock" and endpoint.aws.bedrock_api == "converse":
        identifier = (
            endpoint.aws.inference_profile.identifier
            if endpoint.aws.inference_profile
            else endpoint.model
        )
        return endpoint.base_url + "/model/" + quote(identifier, safe="") + "/converse"
    return endpoint.base_url + (
        "/invocations" if endpoint.aws.service == "sagemaker" else "/chat/completions"
    )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to a verified ENI while retaining the AWS hostname for TLS and HTTP."""

    def __init__(self, host, *, address, **kwargs):
        super().__init__(host, **kwargs)
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, 443), timeout=self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, address):
        super().__init__(context=ssl.create_default_context())
        self.address = address

    def https_open(self, request):
        def connection(host, **kwargs):
            return PinnedHTTPSConnection(host, address=self.address, **kwargs)

        return self.do_open(connection, request, context=self._context)


class AwsCompleter(HTTPCompleter):
    def __init__(self, spec):
        self.spec = spec
        self._openers = threading.local()
        self.address = None

    def __call__(self, target, messages, *, tools=None):
        if target.aws.service == "bedrock" and target.aws.bedrock_api == "converse":
            from .bedrock_converse import complete

            return complete(self, target, messages, tools=tools)
        return super().__call__(target, messages, tools=tools)

    def request_url(self, target):
        return aws_request_url(target)

    def evaluate_batch(self, target, bodies, *, explicit=False):
        """One signed invocation. Only an intentional batch may share a prefix."""
        if target.aws.service != "sagemaker" or not 2 <= len(bodies) <= 32:
            raise ValueError("Use a bounded SageMaker evaluation batch")
        cases = [
            {"id": uuid4().hex, "request": self.payload(target, body["messages"])}
            for body in bodies
        ]
        envelope = {"cases": cases}
        # Older workers reject unknown fields. Only opt in when pinned by the operator.
        if explicit and target.aws.deployment.reuse_batch_prefix:
            envelope["reuse_prefix"] = True
        data = json.dumps(envelope, separators=(",", ":")).encode()
        if len(data) > 2_097_152:
            raise ValueError("Evaluation batch exceeds the worker body limit")
        request = urllib.request.Request(
            self.request_url(target), data=data, headers=self.request_headers(target, data)
        )
        with self.open_request(request) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise EvaluationFailure("invalid_response", "Evaluation batch response exceeds limit")
        result = json.loads(raw)
        rows = result.get("results") if isinstance(result, dict) else None
        if not isinstance(rows, list) or len(rows) != len(cases):
            raise EvaluationFailure("incomplete_batch", "Incomplete evaluation batch")
        replies = []
        for case, row in zip(cases, rows, strict=True):
            if not isinstance(row, dict) or row.get("id") != case["id"]:
                raise EvaluationFailure("invalid_response", "Unmatched evaluation response")
            reply = row.get("response")
            if not isinstance(reply, dict) or reply.get("model") != target.model:
                raise EvaluationFailure("invalid_response", "Unexpected evaluation model")
            usage = reply.get("usage")
            if not isinstance(usage, dict) or any(
                type(usage.get(key)) is not int or usage[key] < 1
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            ):
                raise EvaluationFailure("invalid_usage", "Missing batch token usage")
            if (
                usage["completion_tokens"] > self.spec.max_tokens
                or usage["prompt_tokens"] + usage["completion_tokens"] != usage["total_tokens"]
            ):
                raise EvaluationFailure("invalid_usage", "Inconsistent batch token usage")
            replies.append(reply)
        return replies

    def request_headers(self, target, data):
        with _loader_slot(target.aws) as slot:
            connection = AwsConnection(target, loader_slot=slot)
            connection.identity()
            # Reconfirm the exact destination even when callers skip Studio readiness.
            if connection.model_access()["status"] != "available":
                raise AwsFailure("profile" if target.aws.inference_profile else "deployment")
            if target.aws.private_route:
                self.address, route = connection.private_route()
                if route["policy_review"] != "matched":
                    raise AwsFailure("policy")
            return connection.signed_headers(data)

    def open_request(self, request):
        try:
            if self.address:
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}), NoRedirect(), PinnedHTTPSHandler(self.address)
                )
                return opener.open(request, timeout=self.spec.timeout_seconds)
            return super().open_request(request)
        except urllib.error.HTTPError as exc:
            # Keep only a bounded classification. The URL, headers and body can contain data.
            status = exc.code
            exc.close()
            if status == 429:
                raise AwsFailure("throttled") from None
            if status in {408, 504}:
                raise AwsFailure("runtime_timeout") from None
            if status == 503:
                raise AwsFailure("runtime_busy") from None
            if 500 <= status < 600:
                raise AwsFailure("runtime_error") from None
            if 400 <= status < 500:
                raise AwsFailure("runtime_rejected") from None
            raise AwsFailure("runtime_http") from None


def readiness(endpoint):
    if endpoint.aws is None:
        raise ValueError("Register an IAM endpoint before checking AWS readiness")
    result = {
        "endpoint": endpoint.name,
        "checked_at": now(),
        "state": "configured",
        "region": endpoint.aws.region,
        "model": endpoint.model,
        "model_requests_made": 0,
        "identity": {"status": "not_checked"},
        "model_access": {"status": "not_checked"},
        "route": {"status": "not_checked", "private": endpoint.aws.private_route is not None},
        "ready_for_smoke_test": False,
    }
    connection = AwsConnection(endpoint)
    try:
        result["identity"] = {"status": "verified", **connection.identity()}
    except AwsFailure as exc:
        result["identity"] = {"status": "blocked", "code": exc.code, "message": str(exc)}
        return result
    try:
        result["model_access"] = connection.model_access()
    except AwsFailure as exc:
        result["model_access"] = {"status": "blocked", "code": exc.code, "message": str(exc)}
    route = result["route"]
    try:
        address = None
        if endpoint.aws.private_route:
            address, details = connection.private_route()
            route.update(details)
        connection.tls_probe(address)
        result["state"] = route["status"] = "reachable"
        if endpoint.aws.private_route:
            if route["policy_review"] != "matched":
                raise AwsFailure("policy")
            result["state"] = route["status"] = "privately_verified"
    except AwsFailure as exc:
        route.update(status="blocked", code=exc.code, message=str(exc))
    result["ready_for_smoke_test"] = (
        result["model_access"]["status"] == "available" and route["status"] != "blocked"
    )
    return result


def access_plan(endpoint):
    """Offline proposal only. Deliberately does not attach policies or select a trust principal."""
    if endpoint.aws is None:
        raise ValueError("Register an IAM endpoint before preparing an AWS access plan")
    if endpoint.aws.service == "sagemaker":
        from .sagemaker_inference import sagemaker_access_plan

        return sagemaker_access_plan(endpoint)
    aws = endpoint.aws
    if aws.inference_profile:
        from .bedrock_converse import profile_access_plan

        return profile_access_plan(endpoint)
    resource = f"arn:aws:bedrock:{aws.region}::foundation-model/{endpoint.model}"
    condition = {"StringEquals": {"aws:RequestedRegion": aws.region}}
    if aws.private_route:
        condition["StringEquals"]["aws:SourceVpce"] = aws.private_route.endpoint_id
    invoke = {
        "Effect": "Allow",
        "Action": "bedrock:InvokeModel",
        "Resource": resource,
        "Condition": condition,
    }
    checks = [
        {
            "Effect": "Allow",
            "Action": "bedrock:GetFoundationModelAvailability",
            # This read action does not support resource-level permissions.
            "Resource": "*",
            "Condition": {"StringEquals": {"aws:RequestedRegion": aws.region}},
        },
        {
            "Effect": "Allow",
            "Action": "bedrock:GetFoundationModel",
            "Resource": resource,
            "Condition": {"StringEquals": {"aws:RequestedRegion": aws.region}},
        },
    ]
    if aws.private_route:
        checks.append(
            {
                "Effect": "Allow",
                "Action": ["ec2:DescribeVpcEndpoints", "ec2:DescribeNetworkInterfaces"],
                "Resource": "*",
                "Condition": {"StringEquals": {"aws:RequestedRegion": aws.region}},
            }
        )
    endpoint_policy = None
    if aws.private_route:
        endpoint_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "bedrock:InvokeModel",
                    "Resource": resource,
                    "Condition": {"StringEquals": {"aws:PrincipalAccount": aws.account_id}},
                }
            ],
        }
    return {
        "endpoint": endpoint.name,
        "account_id": aws.account_id,
        "region": aws.region,
        "resources_changed": 0,
        "model_requests_made": 0,
        "runtime_policy": {"Version": "2012-10-17", "Statement": [invoke]},
        "readiness_policy": {"Version": "2012-10-17", "Statement": checks},
        "vpc_endpoint_policy": endpoint_policy,
        "vpc_endpoint_policy_sha256": policy_digest(endpoint_policy) if endpoint_policy else None,
        "review": [
            "Select a dedicated workload role and review its complete effective permissions "
            "before attaching any policy.",
            "STS GetCallerIdentity checks the active account; it needs no identity-policy grant.",
            "Bind EKS trust to the exact cluster, namespace and service account. "
            "Do not reuse the node role.",
            "Grant only required S3 prefix, KMS key and ECR repository permissions for training "
            "or owned-weight serving; Bedrock inference needs none of these.",
            "Private mode needs runtime private DNS and TCP 443 to endpoint security groups. "
            "STS, Bedrock control plane, EC2 and credential services need separate network access.",
            "Restrict endpoint policy to the workload role if required. Hash the actual reviewed "
            "policy; never copy a digest for a different policy.",
            "No policy simulation or inference is performed. Model API compatibility, effective "
            "invoke permissions and cost need an approved bounded smoke test.",
        ],
    }
