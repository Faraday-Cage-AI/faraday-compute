"""Render the synthetic workspace edge. No provider credentials or secrets in the template."""

import base64
import hashlib
import json
import re
import secrets
import zlib
from contextlib import contextmanager
from pathlib import Path


def ref(name):
    return {"Ref": name}


def attr(name, key="Arn"):
    return {"Fn::GetAtt": [name, key]}


def sub(value):
    return {"Fn::Sub": value}


def allow(action, resource):
    return dict(Effect="Allow", Action=action, Resource=resource)


def lora_role(add, config, bucket, region, account, grants):
    """Separate input-only SageMaker access from the controller and credential checks."""
    image, worker, model = config["image"], config["worker_sha"], config["model_prefix"]
    if (
        not re.fullmatch(
            rf"{account}\.dkr\.ecr\.{region}\.amazonaws\.com/faraday-training@sha256:[a-f0-9]{{64}}",
            image,
        )
        or not re.fullmatch("[a-f0-9]{64}", worker)
        or not re.fullmatch(r"[a-zA-Z0-9_-]+/inputs/qwen4b/[a-f0-9]{40}/", model)
    ):
        raise ValueError("Pin the reviewed LoRA inputs")
    code = f"studio-cloud/workers/{worker}/"
    store = "arn:aws:s3:::" + bucket
    output = store + "/studio-cloud/results/fc-batch-*/output/"
    logs = f"arn:aws:logs:{region}:{account}:log-group:/aws/sagemaker/TrainingJobs"
    jobs = f"arn:aws:sagemaker:{region}:{account}:training-job/fc-batch-*"
    policies = [
        allow("s3:GetBucketLocation", store),
        dict(
            allow("s3:ListBucket", store),
            Condition={"StringLike": {"s3:prefix": [model + "*", code + "*"]}},
        ),
        allow("s3:GetObject", [store + "/" + model + "*", store + "/" + code + "*"]),
        allow(["s3:PutObject", "s3:AbortMultipartUpload"], output + "*"),
        allow("ecr:GetAuthorizationToken", "*"),
        allow(
            ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"],
            f"arn:aws:ecr:{region}:{account}:repository/faraday-training",
        ),
        allow(["logs:CreateLogStream", "logs:PutLogEvents"], logs + ":log-stream:fc-batch-*"),
        allow("logs:CreateLogGroup", [logs, logs + ":*"]),
        allow("logs:DescribeLogStreams", logs + ":*"),
    ]
    add(
        "BatchWorker",
        "IAM::Role",
        AssumeRolePolicyDocument=dict(
            Version="2012-10-17",
            Statement=[
                dict(
                    Effect="Allow",
                    Principal={"Service": "sagemaker.amazonaws.com"},
                    Action="sts:AssumeRole",
                    Condition={
                        "StringEquals": {"aws:SourceAccount": account},
                        "ArnLike": {"aws:SourceArn": jobs},
                    },
                )
            ],
        ),
        Policies=[
            dict(
                PolicyName="SyntheticLoRA",
                PolicyDocument=dict(Version="2012-10-17", Statement=policies),
            )
        ],
    )
    grants.append(allow("s3:GetObject", output + "model.tar.gz"))
    return dict(LORA_IMAGE=image, LORA_WORKER=worker, LORA_MODEL=model)


def template(plan, identity, operators, tenant, operator_role, digest, study=None, execution=None):
    arn = plan["arn"]
    if not re.fullmatch(
        r"arn:aws:lambda:[a-z0-9-]+:[0-9]{12}:function:faraday-studio-[a-f0-9]{12}:[1-9][0-9]*", arn
    ):
        raise ValueError("Pin the private workspace to one version")
    region, account = arn.split(":")[3:5]
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or not re.fullmatch(
        r"[a-f0-9]{64}", plan["asset"]
    ):
        raise ValueError("Pin both release digests")
    if not operators or not all(
        re.fullmatch("[0-9a-f-]{36}", key) and "@" in v for key, v in operators.items()
    ):
        raise ValueError("Pin Cognito subjects and emails")
    if not re.fullmatch(r"[a-zA-Z0-9_+=,.@-]{1,64}", operator_role):
        raise ValueError("Expected one cloud operator role")
    if not re.fullmatch(r"[a-zA-Z0-9./_-]+", plan["key"]) or not re.fullmatch(
        "[a-z0-9.-]+", plan["bucket"]
    ):
        raise ValueError("Expected one workspace object")
    if not re.fullmatch(re.escape(region) + r"_[a-zA-Z0-9]+", identity["Pool"]):
        raise ValueError("Expected a local pool")
    items = {}

    def add(name, kind, **props):
        items[name] = dict(Type="AWS::" + kind, Properties=props)
        return items[name]

    api = ref("Http")
    add("Http", "ApiGatewayV2::Api", Name=ref("AWS::StackName"), ProtocolType="HTTP")
    store = add(
        "Recovery",
        "S3::Bucket",
        BucketEncryption=dict(
            ServerSideEncryptionConfiguration=[
                dict(ServerSideEncryptionByDefault=dict(SSEAlgorithm="AES256"))
            ]
        ),
        PublicAccessBlockConfiguration=dict(
            BlockPublicAcls=True,
            BlockPublicPolicy=True,
            IgnorePublicAcls=True,
            RestrictPublicBuckets=True,
        ),
        OwnershipControls=dict(Rules=[dict(ObjectOwnership="BucketOwnerEnforced")]),
        VersioningConfiguration=dict(Status="Enabled"),
        LifecycleConfiguration=dict(
            Rules=[
                dict(
                    Id="previous",
                    Status="Enabled",
                    NoncurrentVersionExpiration=dict(NoncurrentDays=7),
                )
            ]
        ),
    )
    store.update(DeletionPolicy="Retain", UpdateReplacePolicy="Retain")
    backup_key = sub("arn:aws:s3:::${Recovery}/studio/workspace.zip")
    add(
        "RecoverySecurity",
        "S3::BucketPolicy",
        Bucket=ref("Recovery"),
        PolicyDocument=dict(
            Version="2012-10-17",
            Statement=[
                dict(
                    Effect="Deny",
                    Principal="*",
                    Action="s3:*",
                    Resource=[attr("Recovery"), sub("arn:aws:s3:::${Recovery}/*")],
                    Condition={"Bool": {"aws:SecureTransport": "false"}},
                )
            ],
        ),
    )

    def function(name, grants, environment, *, layer=None):
        logfile = sub("/aws/lambda/${AWS::StackName}-" + name)
        add(name + "Logs", "Logs::LogGroup", LogGroupName=logfile, RetentionInDays=14)
        grant = allow(["logs:CreateLogStream", "logs:PutLogEvents"], attr(name + "Logs"))
        add(
            name + "Role",
            "IAM::Role",
            AssumeRolePolicyDocument=dict(
                Version="2012-10-17",
                Statement=[
                    dict(
                        Effect="Allow",
                        Action="sts:AssumeRole",
                        Principal={"Service": "lambda.amazonaws.com"},
                    )
                ],
            ),
            Policies=[
                dict(
                    PolicyName="Workspace",
                    PolicyDocument=dict(Version="2012-10-17", Statement=[*grants, grant]),
                )
            ],
        )
        key = "studio-cloud/code/" + digest + ".zip"
        add(
            name,
            "Lambda::Function",
            Runtime="python3.12",
            Timeout=28,
            MemorySize=512,
            FunctionName=sub("${AWS::StackName}-" + name),
            Role=attr(name + "Role"),
            Handler="cloud." + name.lower() + ".handler",
            Environment=dict(Variables=environment),
            Code=dict(S3Bucket=plan["bucket"], S3Key=key),
            **({"Layers": [layer]} if layer else {}),
        )
        stamp = hashlib.sha256(json.dumps(items[name], sort_keys=True).encode()).hexdigest()[:14]
        version = name + "Release" + stamp
        add(
            version,
            "Lambda::Version",
            FunctionName=ref(name),
            CodeSha256=base64.b64encode(bytes.fromhex(digest)).decode(),
        )
        return ref(version)

    backup = function(
        "Backup",
        [
            allow("s3:GetObject", "arn:aws:s3:::" + plan["bucket"] + "/" + plan["key"]),
            allow(["s3:PutObject", "s3:GetObjectVersion"], backup_key),
        ],
        dict(SOURCE=plan["bucket"], WORKSPACE=plan["key"], RECOVERY=ref("Recovery")),
    )
    param = f"arn:aws:ssm:{region}:{account}:parameter/faraday/studio/"
    check_env = dict(PURPOSE="provider-checks")
    check_grants = []
    check_params = [param + "shadeform"]
    if "modal_sdk" in plan:
        sdk = plan["modal_sdk"]
        workspace, layer = sdk["workspace"], sdk["layer"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,37}", workspace) or not re.fullmatch(
            rf"arn:aws:lambda:{region}:{account}:layer:faraday-modal-sdk:[1-9][0-9]*", layer
        ):
            raise ValueError("Pin the Modal workspace and a local SDK layer version")
        verifier = function(
            "ModalCheck",
            [allow("ssm:GetParameter", param + f"modal-{workspace}-deploy")],
            dict(WORKSPACE=workspace),
            layer=layer,
        )
        check_env["MODAL_CHECK"] = verifier
        check_grants.append(allow("lambda:InvokeFunction", verifier))
    else:
        check_params.append(param + "modal")
    targets = function(
        "Targets",
        [allow("ssm:GetParameter", check_params), *check_grants],
        check_env,
    )
    encoded = base64.b64encode(
        zlib.compress(json.dumps(study or [], sort_keys=True).encode())
    ).decode()
    if len(encoded) > 2400:
        raise ValueError("Review the size of the benchmark catalog")
    policy_sha = ""
    job_role = ""
    worker_env = {}
    ledger_arn = sub("arn:aws:s3:::${Recovery}/execution/ledger.json")
    grants = [allow("s3:GetObject", ledger_arn)]
    if execution is not None:
        data = release_policy(execution)
        policy_sha = hashlib.sha256(data).hexdigest()
        grants.append(
            allow(
                "s3:GetObject",
                f"arn:aws:s3:::{plan['bucket']}/studio-cloud/policies/{policy_sha}.json",
            )
        )
        grants.append(
            dict(allow("s3:PutObject", ledger_arn), Condition={"Null": {"s3:if-match": "false"}})
        )
        for provider in execution["providers"]:
            if provider in ("modal", "shadeform"):
                if "fleet" in execution:
                    continue
                grants.append(
                    allow(
                        "ssm:GetParameter",
                        f"arn:aws:ssm:{region}:{account}:parameter/faraday/studio/{provider}",
                    )
                )
            elif provider == "aws":
                if "lora" in execution:
                    if "role" in execution:
                        raise ValueError("The LoRA recipe uses a dedicated stack role")
                    worker_env = lora_role(
                        add, execution["lora"], plan["bucket"], region, account, grants
                    )
                    job_role = attr("BatchWorker")
                else:
                    job_role = execution["role"]
                    if not re.fullmatch(
                        f"arn:aws:iam::{account}:role/faraday-batch-[a-z0-9-]+", job_role
                    ):
                        raise ValueError("Expected dedicated SageMaker role")
                jobs = f"arn:aws:sagemaker:{region}:{account}:training-job/fc-batch-*"
                grants.extend(
                    [
                        allow(["sagemaker:DescribeTrainingJob", "sagemaker:StopTrainingJob"], jobs),
                        dict(
                            allow("sagemaker:CreateTrainingJob", jobs),
                            Condition={
                                "Bool": {"sagemaker:NetworkIsolation": "true"},
                                "NumericEqualsIfExists": {"sagemaker:KeepAlivePeriod": 0},
                            },
                        ),
                        dict(
                            allow("iam:PassRole", job_role),
                            Condition={
                                "StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}
                            },
                        ),
                    ]
                )
            else:
                raise ValueError("Unknown provider")
    if execution and "fleet" in execution:
        from deploy.aws.fleet_stack import controllers

        worker_env.update(controllers(add, plan, region, account, digest, execution, grants))
    executor = function(
        "Execution",
        grants,
        dict(
            POLICY_SHA=policy_sha,
            POLICY_BUCKET=plan["bucket"],
            STUDY=encoded,
            RECOVERY=ref("Recovery"),
            JOB_ROLE=job_role,
            **worker_env,
            ECR_PREFIX=f"{account}.dkr.ecr.{region}.amazonaws.com/faraday-batch/",
            OUTPUT_PREFIX="s3://" + plan["bucket"] + "/studio-cloud/results/",
        ),
    )
    if execution is not None:
        add(
            "PollJobs",
            "Events::Rule",
            State="ENABLED",
            ScheduleExpression="rate(2 minutes)",
            Targets=[
                dict(
                    Id="Execution",
                    Arn=executor,
                    Input='{"action":"sweep","arguments":{}}',
                    RetryPolicy=dict(MaximumEventAgeInSeconds=120, MaximumRetryAttempts=0),
                )
            ],
        )
        add(
            "PollAccess",
            "Lambda::Permission",
            FunctionName=executor,
            Action="lambda:InvokeFunction",
            Principal="events.amazonaws.com",
            SourceArn=attr("PollJobs"),
        )
    recheck = function(
        "Recheck",
        [
            allow(
                "execute-api:Invoke",
                sub(
                    "arn:aws:execute-api:${AWS::Region}:${AWS::AccountId}:${Http}/$default/POST/mcp"
                ),
            ),
            allow("s3:PutObject", sub("arn:aws:s3:::${Recovery}/routing/latest.json")),
        ],
        dict(
            DOMAIN=sub("${Http}.execute-api.${AWS::Region}.amazonaws.com"), RECOVERY=ref("Recovery")
        ),
    )
    gateway = function(
        "Gateway",
        [
            allow("lambda:InvokeFunction", [arn, backup, targets, executor]),
            allow(
                "cognito-idp:DescribeUserPoolClient",
                f"arn:aws:cognito-idp:{region}:{account}:userpool/" + identity["Pool"],
            ),
        ],
        dict(
            STUDIO=arn,
            EXECUTION=executor,
            TARGETS=targets,
            STUDY=encoded,
            BACKUP=backup,
            ASSET=plan["asset"],
            OPERATORS=json.dumps(operators),
            SERVICE_ROLE=sub("arn:aws:sts::${AWS::AccountId}:assumed-role/${RecheckRole}"),
            MCP_ROLE=f"arn:aws:sts::{account}:assumed-role/{operator_role}",
            TENANT=tenant,
            POOL=identity["Pool"],
            CLIENT=identity["Client"],
            DOMAIN=sub("${Http}.execute-api.${AWS::Region}.amazonaws.com"),
        ),
    )
    add(
        "WebAccess",
        "Lambda::Permission",
        FunctionName=gateway,
        Action="lambda:InvokeFunction",
        Principal="apigateway.amazonaws.com",
        SourceAccount=account,
        SourceArn=sub("arn:aws:execute-api:${AWS::Region}:${AWS::AccountId}:${Http}/*"),
    )
    add(
        "ToGateway",
        "ApiGatewayV2::Integration",
        ApiId=api,
        IntegrationType="AWS_PROXY",
        IntegrationUri=gateway,
        PayloadFormatVersion="2.0",
        TimeoutInMillis=29000,
    )
    routes = {
        "Web": "$default",
        "Begin": "POST /login/start",
        "Verify": "POST /login/finish",
        "Mcp": "POST /mcp",
        "Assets": "GET /studio/_app/{file+}",
    }
    for name, key in routes.items():
        add(
            name,
            "ApiGatewayV2::Route",
            ApiId=api,
            RouteKey=key,
            Target=sub("integrations/${ToGateway}"),
            AuthorizationType="AWS_IAM" if name == "Mcp" else "NONE",
        )

    def limit(rate, burst):
        return dict(ThrottlingRateLimit=rate, ThrottlingBurstLimit=burst)

    stage = add(
        "Live",
        "ApiGatewayV2::Stage",
        ApiId=api,
        StageName="$default",
        AutoDeploy=True,
        DefaultRouteSettings=limit(6, 24),
        RouteSettings={
            routes["Begin"]: limit(0.05, 3),
            routes["Verify"]: limit(0.5, 4),
            routes["Mcp"]: limit(3, 8),
            routes["Assets"]: limit(100, 250),
        },
    )
    stage["DependsOn"] = [*routes, "WebAccess"]
    trigger = add(
        "OnCompletion",
        "Events::Rule",
        State="ENABLED",
        EventPattern={
            "source": ["aws.sagemaker"],
            "detail-type": ["SageMaker Training Job State Change"],
            "detail": {
                "TrainingJobName": [{"prefix": "fc-auto-"}, {"prefix": "fc-cb-"}],
                "TrainingJobStatus": ["Completed", "Failed", "Stopped"],
            },
        },
        Targets=[
            dict(
                Id="Recheck",
                Arn=recheck,
                Input='{"action":"recheck"}',
                RetryPolicy=dict(MaximumEventAgeInSeconds=1800, MaximumRetryAttempts=2),
            )
        ],
    )
    trigger["DependsOn"] = ["Live"]
    add(
        "OnCompletionAccess",
        "Lambda::Permission",
        Action="lambda:InvokeFunction",
        FunctionName=recheck,
        Principal="events.amazonaws.com",
        SourceArn=attr("OnCompletion"),
    )

    return dict(
        AWSTemplateFormatVersion="2010-09-09",
        Resources=items,
        Outputs={
            "Url": dict(Value=attr("Http", "ApiEndpoint")),
            "Gateway": dict(Value=gateway),
            "Execution": dict(Value=executor),
            "Backup": dict(Value=backup),
            "Recovery": dict(Value=ref("Recovery")),
            "Recheck": dict(Value=recheck),
        },
    )


def release_policy(policy):
    raw = json.dumps(policy, sort_keys=True, allow_nan=False).encode()
    if (
        len(raw) > 131072
        or policy["synthetic_only"] is not True
        or type(policy["limit_cents"]) is not int
        or policy["limit_cents"] < 0
        or not isinstance(policy["tickets"], dict)
        or not isinstance(policy["providers"], list)
    ):
        raise ValueError("Invalid private release policy")
    return raw


@contextmanager
def deployment_guard(storage, account, outputs):
    """Drain before replacing a worker. Serialize releases with the same CAS as admission."""
    if "Execution" not in outputs:
        yield
        return
    location = dict(
        Bucket=outputs["Recovery"], Key="execution/ledger.json", ExpectedBucketOwner=account
    )
    obj = storage.get_object(**location)
    with obj["Body"] as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or obj.get("VersionId") in (None, "null", ""):
        raise RuntimeError("Expected a bounded versioned ledger")
    data = json.loads(raw)
    if data.get("version") != 1 or not isinstance(data.get("jobs"), dict):
        raise RuntimeError("Check the current release and ledger first")
    if any(
        job.get("state") not in ("stopped", "completed", "failed") for job in data["jobs"].values()
    ):
        raise RuntimeError("Reconcile active GPU jobs before changing the deployment")

    # Old and new executors both reject this version. An in-flight reservation cannot
    # win the same ETag, even after unlock, because the release nonce changes.
    def write(version, etag):
        body = json.dumps(
            dict(data, version=version, release_nonce=secrets.token_hex(16)), sort_keys=True
        ).encode()
        if len(body) > 1024 * 1024:
            raise RuntimeError("Archive job history before deployment")
        return storage.put_object(
            **location,
            IfMatch=etag,
            ServerSideEncryption="AES256",
            ContentType="application/json",
            Body=body,
        )["ETag"]

    locked = write("deploying", obj["ETag"])
    # An interrupted update must remain closed until the stack state is reconciled.
    yield
    write(1, locked)


def deploy(config, release):
    import boto3
    from botocore.exceptions import ClientError

    plan = config["plan"]
    session = boto3.Session()
    account = session.client("sts").get_caller_identity()["Account"]
    if plan["arn"].split(":")[3:5] != [session.region_name, account]:
        raise ValueError("Wrong AWS account or region")
    raw = release.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if config["sha256"] != digest:
        raise ValueError("Wrong GitHub artifact")
    stack = template(
        plan,
        config["identity"],
        config["operators"],
        config["tenant"],
        config["role"],
        digest,
        config.get("study"),
        config.get("execution"),
    )
    storage = session.client("s3")

    def publish(path, raw):
        key = dict(
            Bucket=plan["bucket"],
            Key=path,
            ExpectedBucketOwner=account,
        )
        try:
            storage.put_object(**key, Body=raw, ServerSideEncryption="AES256", IfNoneMatch="*")
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise
            with storage.get_object(**key)["Body"] as stream:
                if stream.read(len(raw) + 1) != raw:
                    raise ValueError("Conflicting release artifact") from None

    if "lora" in (config.get("execution") or {}):
        from zipfile import ZipFile

        with ZipFile(release) as bundle:
            worker = bundle.read("deploy/qualification/gpu.py")
        sha = hashlib.sha256(worker).hexdigest()
        if sha != config["execution"]["lora"]["worker_sha"]:
            raise ValueError("Worker does not match the reviewed release")
        publish(f"studio-cloud/workers/{sha}/gpu.py", worker)
    publish("studio-cloud/code/" + digest + ".zip", raw)
    if config.get("execution") is not None:
        data = release_policy(config["execution"])
        publish("studio-cloud/policies/" + hashlib.sha256(data).hexdigest() + ".json", data)
    cf = session.client("cloudformation")
    args = dict(
        StackName=config["stack"], TemplateBody=json.dumps(stack), Capabilities=["CAPABILITY_IAM"]
    )
    try:
        prior = cf.describe_stacks(StackName=config["stack"])["Stacks"][0]
        initialize = not any(o["OutputKey"] == "Execution" for o in prior["Outputs"])
    except ClientError as exc:
        if "does not exist" not in exc.response["Error"]["Message"]:
            raise
        cf.create_stack(**args)
        mode = "create"
        initialize = True
    else:
        mode = "update"
    outputs = (
        {o["OutputKey"]: o["OutputValue"] for o in prior["Outputs"]} if mode == "update" else {}
    )
    with deployment_guard(storage, account, outputs):
        if mode == "update":
            try:
                cf.update_stack(**args)
            except ClientError as exc:
                if "No updates are to be performed" not in exc.response["Error"]["Message"]:
                    raise
                return
        cf.get_waiter("stack_" + mode + "_complete").wait(
            StackName=config["stack"], WaiterConfig={"Delay": 5, "MaxAttempts": 140}
        )

    if initialize:
        outputs = cf.describe_stacks(StackName=config["stack"])["Stacks"][0]["Outputs"]
        bucket = next(o["OutputValue"] for o in outputs if o["OutputKey"] == "Recovery")
        key = "execution/ledger.json"
        prior = storage.list_object_versions(Bucket=bucket, Prefix=key, ExpectedBucketOwner=account)
        if prior.get("Versions") or prior.get("DeleteMarkers"):
            raise RuntimeError("Existing ledger requires review")
        storage.put_object(
            Bucket=bucket,
            Key=key,
            ExpectedBucketOwner=account,
            ServerSideEncryption="AES256",
            IfNoneMatch="*",
            Body=b'{"version":1,"jobs":{}}',
            ContentType="application/json",
        )


if __name__ == "__main__":
    import sys

    deploy(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]))
