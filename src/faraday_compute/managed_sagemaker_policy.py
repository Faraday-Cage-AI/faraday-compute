"""Offline role documents for a single operator-owned AWS compute profile.

Installation belongs to the cloud administrator. The running application cannot
create roles, attach policies, change trust or select another execution identity.
"""


def policies(profile):
    aws = profile.compute.aws
    if profile.compute.backend != "aws-sagemaker" or aws is None:
        raise ValueError("Choose the AWS managed compute profile")
    account, region, prefix = aws.account_id, aws.region, aws.prefix
    base = f"arn:aws:sagemaker:{region}:{account}:"
    resources = {
        kind: base + kind + "/" + prefix + "-*"
        for kind in (
            "training-job",
            "model",
            "endpoint-config",
            "endpoint",
        )
    }
    bucket = "arn:aws:s3:::" + aws.bucket
    root = f"{prefix}/{profile.tenant}"
    schedule = f"arn:aws:scheduler:{region}:{account}:schedule/default/{prefix}-*"
    tags = {
        "StringEquals": {"aws:RequestTag/faraday.compute/tenant": profile.tenant},
        "Null": {
            "aws:RequestTag/faraday.compute/managed-run": "false",
            "aws:RequestTag/faraday.compute/contract-sha256": "false",
        },
    }

    def allow(actions, resource, condition=None):
        statement = {"Effect": "Allow", "Action": actions, "Resource": resource}
        if condition:
            statement["Condition"] = condition
        return statement

    def document(statements):
        return {"Version": "2012-10-17", "Statement": statements}

    owned = {"StringEquals": {"aws:ResourceTag/faraday.compute/tenant": profile.tenant}}
    read_storage = [
        allow(
            ["s3:GetObject"],
            bucket + "/" + root + "/*",
            {"StringEquals": {"s3:ResourceAccount": account}},
        ),
        allow(
            ["s3:ListBucket"],
            bucket,
            {
                # A bare tenant name would also list tenants that start with that name.
                "StringLike": {"s3:prefix": root + "/*"},
                "StringEquals": {"s3:ResourceAccount": account},
            },
        ),
        allow(["s3:GetBucketLocation"], bucket),
    ]
    cleanup = document(
        [
            allow(["sagemaker:StopTrainingJob"], resources["training-job"], owned),
            allow(["sagemaker:DeleteEndpoint"], resources["endpoint"], owned),
        ]
    )
    workload = document(
        [
            *read_storage,
            allow(["s3:GetBucketPublicAccessBlock", "s3:GetEncryptionConfiguration"], bucket),
            allow(
                ["s3:PutObject"],
                [
                    bucket + "/" + root + pattern
                    for pattern in (
                        "/models/*",
                        "/runs/*/control/*",
                        "/runs/*/data/*",
                        "/runs/*/serving/*",
                    )
                ],
                {
                    "StringEquals": {
                        "s3:x-amz-server-side-encryption": "AES256",
                        "s3:ResourceAccount": account,
                    }
                },
            ),
            allow(
                ["sagemaker:CreateTrainingJob"],
                resources["training-job"],
                {
                    **tags,
                    "Bool": {"sagemaker:NetworkIsolation": "true"},
                    "NumericEqualsIfExists": {"sagemaker:KeepAlivePeriod": 0},
                    "NumericLessThanEquals": {
                        "sagemaker:MaxRuntimeInSeconds": aws.max_training_seconds
                    },
                    "ForAllValues:StringEquals": {"sagemaker:InstanceTypes": aws.instance_types},
                },
            ),
            allow(
                ["sagemaker:UpdateTrainingJob"],
                resources["training-job"],
                {
                    **owned,
                    "NumericEquals": {"sagemaker:KeepAlivePeriod": 0},
                    "BoolIfExists": {"sagemaker:EnableRemoteDebug": "false"},
                },
            ),
            allow(
                ["sagemaker:CreateModel"],
                resources["model"],
                {
                    **tags,
                    "Bool": {"sagemaker:NetworkIsolation": "true"},
                },
            ),
            allow(
                ["sagemaker:CreateEndpointConfig"],
                resources["endpoint-config"],
                {
                    **tags,
                    "ForAllValues:StringEquals": {"sagemaker:InstanceTypes": aws.instance_types},
                },
            ),
            allow(
                ["sagemaker:CreateEndpoint"],
                [resources["endpoint"], resources["endpoint-config"]],
                tags,
            ),
            # Tag only on creation. A standalone AddTags must never reassign ownership.
            allow(
                ["sagemaker:AddTags"],
                list(resources.values()),
                {
                    **tags,
                    "StringEquals": {
                        **tags["StringEquals"],
                        "sagemaker:TaggingAction": [
                            "CreateTrainingJob",
                            "CreateModel",
                            "CreateEndpointConfig",
                            "CreateEndpoint",
                        ],
                    },
                },
            ),
            allow(
                [
                    "sagemaker:DescribeTrainingJob",
                    "sagemaker:DescribeModel",
                    "sagemaker:DescribeEndpointConfig",
                    "sagemaker:DescribeEndpoint",
                    "sagemaker:ListTags",
                ],
                list(resources.values()),
            ),
            *cleanup["Statement"],
            allow(["sagemaker:DeleteModel"], resources["model"], owned),
            allow(["sagemaker:DeleteEndpointConfig"], resources["endpoint-config"], owned),
            allow(["sagemaker:InvokeEndpoint"], resources["endpoint"], owned),
            allow(
                ["scheduler:CreateSchedule", "scheduler:GetSchedule", "scheduler:DeleteSchedule"],
                schedule,
            ),
            allow(
                ["iam:PassRole"],
                aws.execution_role_arn,
                {"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
            ),
            allow(
                ["iam:PassRole"],
                aws.cleanup_role_arn,
                {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}},
            ),
        ]
    )
    repositories = sorted(
        {
            f"arn:aws:ecr:{region}:{account}:repository/" + image.split("/", 1)[1].split("@", 1)[0]
            for image in (profile.compute.worker_image, aws.serving_image)
        }
    )
    execution = document(
        [
            *read_storage,
            allow(
                ["s3:PutObject"],
                bucket + "/" + root + "/runs/*/outputs/*",
                {"StringEquals": {"s3:ResourceAccount": account}},
            ),
            allow(["ecr:GetAuthorizationToken"], "*"),
            allow(
                [
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchCheckLayerAvailability",
                ],
                repositories,
            ),
            allow(
                [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:DescribeLogStreams",
                ],
                [
                    f"arn:aws:logs:{region}:{account}:log-group:/aws/sagemaker/TrainingJobs:*",
                    f"arn:aws:logs:{region}:{account}:log-group:/aws/sagemaker/Endpoints/{prefix}-*:*",
                ],
            ),
        ]
    )

    def trust(service, source):
        return document(
            [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": service},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account},
                        "ArnLike": {"aws:SourceArn": source},
                    },
                }
            ]
        )

    return {
        "workload": workload,
        "execution": execution,
        "cleanup": cleanup,
        "execution_trust": trust("sagemaker.amazonaws.com", base + "*"),
        "cleanup_trust": trust(
            "scheduler.amazonaws.com",
            f"arn:aws:scheduler:{region}:{account}:schedule-group/default",
        ),
    }
