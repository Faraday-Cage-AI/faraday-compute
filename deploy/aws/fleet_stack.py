"""Fixed external GPU controllers. Neither MCP nor its executor can override a build."""

import hashlib
import json
import re

BOOT = """import boto3,hashlib,os,zipfile,io,sys,tempfile
s3=boto3.client("s3")
sha=os.environ["RELEASE"]
data=s3.get_object(Bucket=os.environ["POLICY_BUCKET"],Key="studio-cloud/code/"+sha+".zip")["Body"].read()
if hashlib.sha256(data).hexdigest()!=sha:raise ValueError("Release mismatch")
root=tempfile.mkdtemp()
with zipfile.ZipFile(io.BytesIO(data)) as z:
 for n in z.namelist():
  if n.endswith(".py"):z.extract(n,root)
sys.path.insert(0,root)
from cloud.controller import run
run()
"""


def controllers(add, plan, region, account, digest, execution, grants):
    from deploy.aws.cloud_stack import allow, attr, ref, sub

    cfg = execution["fleet"]
    if (
        set(execution["providers"]) != {"aws", "modal", "shadeform"}
        or not execution.get("lora")
        or not re.fullmatch(r"[a-z0-9-]{8,64}", cfg["serial"])
        or type(cfg["qualify_all"]) is not bool
        or execution["tickets"]
    ):
        raise ValueError("Use a dedicated, approved fleet policy")
    workspace = plan["modal_sdk"]["workspace"]
    if not re.fullmatch(r"[a-z0-9-]{1,36}", workspace):
        raise ValueError("Pin a Modal workspace")
    job = hashlib.sha256(
        json.dumps(["qwen3-4b-lora-routed-v1", cfg["serial"]], separators=(",", ":")).encode()
    ).hexdigest()[:32]
    base = "arn:aws:s3:::" + plan["bucket"] + "/studio-cloud/"
    flow_env = {}
    for provider in ("modal", "shadeform"):
        title = provider.title()
        name = "fc-route-" + provider + "-" + job
        arn = f"arn:aws:codebuild:{region}:{account}:project/{name}"
        workflow = f"arn:aws:states:{region}:{account}:stateMachine:{name}"

        def role(key, svc, source, actions):
            add(
                key,
                "IAM::Role",
                AssumeRolePolicyDocument=dict(
                    Version="2012-10-17",
                    Statement=[
                        dict(
                            Effect="Allow",
                            Principal={"Service": svc},
                            Action="sts:AssumeRole",
                            Condition={
                                "StringEquals": {"aws:SourceAccount": account},
                                "ArnEquals": {"aws:SourceArn": source},
                            },
                        )
                    ],
                ),
                Policies=[
                    dict(
                        PolicyName="Dispatch",
                        PolicyDocument=dict(Version="2012-10-17", Statement=actions),
                    )
                ],
            )
            return attr(key)

        folder = base + "dispatch/" + job + "/" + provider + "/"
        parameter = "shadeform" if provider == "shadeform" else "modal-" + workspace + "-deploy"
        actions = [
            allow(
                "ssm:GetParameter",
                f"arn:aws:ssm:{region}:{account}:parameter/faraday/studio/{parameter}",
            ),
            allow(
                "s3:GetObject",
                [
                    base + "code/" + digest + ".zip",
                    sub("arn:aws:s3:::${Recovery}/execution/ledger.json"),
                    folder + "stage.json",
                    folder + "model.tar.gz",
                ],
            ),
            allow(
                "s3:PutObject",
                [folder + f for f in ("claim", "state.json", "stage.json", "model.tar.gz")],
            ),
        ]
        service = role(title + "RunnerRole", "codebuild.amazonaws.com", arn, actions)
        env = dict(
            PROVIDER=provider,
            RELEASE=digest,
            RECOVERY=ref("Recovery"),
            POLICY_BUCKET=plan["bucket"],
            APPROVAL_ID=job,
            WORKSPACE=workspace,
            PARAMETER=parameter,
        )
        spec = dict(
            version=0.2,
            phases=dict(build=dict(commands=["umask 077\npython3 - <<'PY'\n" + BOOT + "PY"])),
        )
        add(
            title + "Runner",
            "CodeBuild::Project",
            Name=name,
            ServiceRole=service,
            ConcurrentBuildLimit=1,
            TimeoutInMinutes=26,
            QueuedTimeoutInMinutes=5,
            Source=dict(Type="NO_SOURCE", BuildSpec=json.dumps(spec)),
            Artifacts=dict(Type="NO_ARTIFACTS"),
            LogsConfig=dict(CloudWatchLogs=dict(Status="DISABLED"), S3Logs=dict(Status="DISABLED")),
            Environment=dict(
                Type="LINUX_CONTAINER",
                Image="aws/codebuild/standard:7.0",
                ComputeType="BUILD_GENERAL1_SMALL",
                PrivilegedMode=False,
                EnvironmentVariables=[
                    dict(Name=k, Value=v, Type="PLAINTEXT") for k, v in env.items()
                ],
            ),
        )
        launcher = role(
            title + "LaunchRole",
            "states.amazonaws.com",
            workflow,
            [allow("codebuild:StartBuild", arn)],
        )
        add(
            title + "Flow",
            "StepFunctions::StateMachine",
            StateMachineName=name,
            RoleArn=launcher,
            Definition=dict(
                StartAt="Dispatch",
                States=dict(
                    Dispatch=dict(
                        Type="Task",
                        Resource="arn:aws:states:::codebuild:startBuild",
                        Parameters={"ProjectName": ref(title + "Runner"), "IdempotencyToken": job},
                        ResultSelector=dict(accepted=True),
                        End=True,
                    )
                ),
            ),
        )
        grants.extend(
            [
                allow("states:StartExecution", workflow),
                allow("s3:GetObject", [folder + "state.json", folder + "model.tar.gz"]),
            ]
        )
        flow_env[provider.upper() + "_FLOW"] = ref(title + "Flow")
    return flow_env
