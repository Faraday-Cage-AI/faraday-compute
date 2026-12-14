"""Read-only qualification of one reviewed, network-isolated SageMaker deployment."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime

from botocore.exceptions import BotoCoreError, ClientError

from .aws_inference import AwsFailure, aws_failure, policy_digest


def _arn(aws, kind, name):
    return f"arn:aws:sagemaker:{aws.region}:{aws.account_id}:{kind}/{name}"


def _canonical(value):
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items() if k != "ResponseMetadata"}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def deployment_access(connection):
    aws = connection.aws
    expected = aws.deployment
    try:
        with closing(connection.client("sagemaker")) as client:
            if connection.parallel_reads:
                # All names are pinned. Join both futures before closing the
                # client. Four exclusive SDK slots bound this to eight threads.
                with ThreadPoolExecutor(max_workers=2) as pool:
                    cfg = pool.submit(
                        client.describe_endpoint_config,
                        EndpointConfigName=expected.endpoint_config_name,
                    )
                    mdl = pool.submit(client.describe_model, ModelName=expected.model_name)
                    endpoint = client.describe_endpoint(EndpointName=expected.endpoint_name)
                    config, model = cfg.result(), mdl.result()
            else:
                endpoint = client.describe_endpoint(EndpointName=expected.endpoint_name)
                config = client.describe_endpoint_config(
                    EndpointConfigName=expected.endpoint_config_name
                )
                model = client.describe_model(ModelName=expected.model_name)
    except (BotoCoreError, ClientError, OSError) as exc:
        raise aws_failure(exc) from None
    if (
        endpoint.get("EndpointStatus") != "InService"
        or endpoint.get("EndpointName") != expected.endpoint_name
        or endpoint.get("EndpointArn") != _arn(aws, "endpoint", expected.endpoint_name)
        or endpoint.get("EndpointConfigName") != expected.endpoint_config_name
        or not isinstance(endpoint.get("CreationTime"), datetime)
        or config.get("EndpointConfigName") != expected.endpoint_config_name
        or config.get("EndpointConfigArn")
        != _arn(aws, "endpoint-config", expected.endpoint_config_name)
        or model.get("ModelName") != expected.model_name
        or model.get("ModelArn") != _arn(aws, "model", expected.model_name)
        or model.get("EnableNetworkIsolation") is not True
        or model.get("Containers")
        or not model.get("PrimaryContainer")
        or model["PrimaryContainer"].get("Mode", "SingleModel") != "SingleModel"
        or config.get("ShadowProductionVariants")
        or endpoint.get("ShadowProductionVariants")
        or config.get("AsyncInferenceConfig")
        or config.get("ExplainerConfig")
        or config.get("DataCaptureConfig", {}).get("EnableCapture")
        or endpoint.get("DataCaptureConfig", {}).get("CaptureStatus") == "Started"
    ):
        raise AwsFailure("deployment")
    variants = config.get("ProductionVariants", [])
    running = endpoint.get("ProductionVariants", [])
    if (
        len(variants) != 1
        or len(running) != 1
        or variants[0].get("ModelName") != expected.model_name
        or any(
            pool.get("ModelNameOverride", expected.model_name) != expected.model_name
            for pool in variants[0].get("InstancePools", [])
        )
        or not variants[0].get("VariantName")
        or running[0].get("VariantName") != variants[0]["VariantName"]
        or running[0].get("CurrentWeight") != 1
        or running[0].get("CurrentInstanceCount", 0) < 1
    ):
        raise AwsFailure("deployment")
    # Do not expose environment values or model locations. A digest records review of
    # the AWS configuration; it does not attest mutable S3 contents or model quality.
    snapshot = {
        "endpoint_arn": endpoint["EndpointArn"],
        "created_at": endpoint["CreationTime"],
        "config": config,
        "model": model,
    }
    digest = hashlib.sha256(
        json.dumps(_canonical(snapshot), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    matched = digest == expected.deployment_sha256
    return {
        "status": "available" if matched else "review_required",
        "deployment_sha256": digest,
        "deployment_review": "matched" if matched else "required",
        "endpoint_name": expected.endpoint_name,
        "network_isolation": True,
        "message": (
            "Deployment matches the reviewed configuration."
            if matched
            else "Review the deployment and register its digest before sending data."
        ),
        "note": (
            "Point-in-time configuration check. Restrict deployment updates to the operator. "
            "Immutable artifacts, API compatibility and inference still need qualification."
        ),
    }


def sagemaker_access_plan(endpoint):
    aws = endpoint.aws
    deployment = aws.deployment
    resource = _arn(aws, "endpoint", deployment.endpoint_name)
    region_condition = {"StringEquals": {"aws:RequestedRegion": aws.region}}
    invoke_condition = {"StringEquals": dict(region_condition["StringEquals"])}
    if aws.private_route:
        invoke_condition["StringEquals"]["aws:SourceVpce"] = aws.private_route.endpoint_id
    checks = [
        {
            "Effect": "Allow",
            "Action": "sagemaker:" + action,
            "Resource": _arn(aws, kind, name),
            "Condition": region_condition,
        }
        for action, kind, name in [
            ("DescribeEndpoint", "endpoint", deployment.endpoint_name),
            ("DescribeEndpointConfig", "endpoint-config", deployment.endpoint_config_name),
            ("DescribeModel", "model", deployment.model_name),
        ]
    ]
    if aws.private_route:
        checks.append(
            {
                "Effect": "Allow",
                "Action": ["ec2:DescribeVpcEndpoints", "ec2:DescribeNetworkInterfaces"],
                "Resource": "*",
                "Condition": region_condition,
            }
        )
    invoke = {
        "Effect": "Allow",
        "Action": "sagemaker:InvokeEndpoint",
        "Resource": resource,
        "Condition": invoke_condition,
    }
    endpoint_policy = None
    if aws.private_route:
        endpoint_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    **invoke,
                    "Principal": "*",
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
            "Use a dedicated workload role. Keep deployment creation and updates on a separate "
            "operator role; these policies grant no provisioning permissions.",
            "STS checks the active account on every request. No credentials are stored.",
            "Network isolation blocks model-container egress. PrivateLink is a separate "
            "optional private route to the SageMaker runtime service.",
            "Private mode requires sagemaker.runtime private DNS and TCP 443. STS, SageMaker "
            "control plane, EC2 and credential services need separate network access.",
            "Review the observed deployment digest, immutable image and model artifacts. "
            "A matching configuration does not attest S3 object contents or model quality.",
            "This connection invokes an existing endpoint. It does not create, autoscale or "
            "stop GPU hosting. Account for instance time separately from token estimates.",
            "Only non-streaming OpenAI-compatible chat payloads are supported. Effective "
            "invoke permission and response compatibility need a bounded smoke test.",
        ],
    }
