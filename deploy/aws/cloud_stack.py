"""Render the synthetic workspace edge. No provider credentials or secrets in the template."""

import base64
import hashlib
import json
import re
import zlib
from pathlib import Path


def ref(name):
    return {"Ref": name}


def attr(name, key="Arn"):
    return {"Fn::GetAtt": [name, key]}


def sub(value):
    return {"Fn::Sub": value}


def allow(action, resource):
    return dict(Effect="Allow", Action=action, Resource=resource)


def template(plan, identity, operators, tenant, operator_role, digest, study=None):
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

    def function(name, grants, environment):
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
    targets = function(
        "Targets",
        [
            allow(
                "ssm:GetParameter",
                [
                    f"arn:aws:ssm:{region}:{account}:parameter/faraday/studio/" + p
                    for p in ("modal", "shadeform")
                ],
            ),
        ],
        dict(PURPOSE="provider-checks"),
    )
    encoded = base64.b64encode(
        zlib.compress(json.dumps(study or [], sort_keys=True).encode())
    ).decode()
    if len(encoded) > 2400:
        raise ValueError("Review the size of the benchmark catalog")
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
            allow("lambda:InvokeFunction", [arn, backup, targets]),
            allow(
                "cognito-idp:DescribeUserPoolClient",
                f"arn:aws:cognito-idp:{region}:{account}:userpool/" + identity["Pool"],
            ),
        ],
        dict(
            STUDIO=arn,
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
            "Backup": dict(Value=backup),
            "Recovery": dict(Value=ref("Recovery")),
            "Recheck": dict(Value=recheck),
        },
    )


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
    )
    storage = session.client("s3")
    key = dict(
        Bucket=plan["bucket"],
        Key="studio-cloud/code/" + digest + ".zip",
        ExpectedBucketOwner=account,
    )
    try:
        storage.put_object(**key, Body=raw, ServerSideEncryption="AES256", IfNoneMatch="*")
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
        with storage.get_object(**key)["Body"] as stream:
            if stream.read(len(raw) + 1) != raw:
                raise ValueError("Conflicting code package") from None
    cf = session.client("cloudformation")
    args = dict(
        StackName=config["stack"], TemplateBody=json.dumps(stack), Capabilities=["CAPABILITY_IAM"]
    )
    try:
        cf.describe_stacks(StackName=config["stack"])
    except ClientError as exc:
        if "does not exist" not in exc.response["Error"]["Message"]:
            raise
        cf.create_stack(**args)
        mode = "create"
    else:
        try:
            cf.update_stack(**args)
        except ClientError as exc:
            if "No updates are to be performed" not in exc.response["Error"]["Message"]:
                raise
            return
        mode = "update"
    cf.get_waiter("stack_" + mode + "_complete").wait(
        StackName=config["stack"], WaiterConfig={"Delay": 5, "MaxAttempts": 140}
    )


if __name__ == "__main__":
    import sys

    deploy(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]))
