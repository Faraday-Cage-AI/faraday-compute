"""Build a private, one-job AWS dispatcher. No network calls or credentials."""

import argparse
import base64
import io
import math
import re
import zipfile
from decimal import Decimal
from pathlib import Path

from pydantic import Field

from faraday_compute.config import Settings
from faraday_compute.improvement.contracts import Request
from faraday_compute.improvement.inputs import profile_digest, resolve
from faraday_compute.models import StrictModel
from faraday_compute.source_data import encode, sha
from faraday_compute.training_drafts import TrainingDrafts

HERE = Path(__file__).resolve().parent


class Deployment(StrictModel):
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    prefix: str = Field(pattern=r"^([a-zA-Z0-9_-]+/)+$")
    model_prefix: str = Field(pattern=r"^([a-zA-Z0-9_-]+/)+$")
    image: str
    training_role: str
    hourly_usd: Decimal = Field(gt=0, le=100)


def archive(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, raw in sorted(members.items()):
            z.writestr(zipfile.ZipInfo(name), raw, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def bundle(inputs, package):
    profile = inputs.profile
    if (
        not profile.aws
        or inputs.plan.evidence_kind != "synthetic"
        or inputs.plan.method != "sft"
        or inputs.plan.aws != profile.aws.job
        or inputs.plan.profile_sha256 != profile_digest(profile)
    ):
        raise ValueError("Expected a resolved synthetic AWS preset")
    training = inputs.training.read_bytes()
    if sha(training) != inputs.training_sha256:
        raise ValueError("Training data changed")
    source = {
        p.relative_to(package.parent).as_posix(): p.read_bytes()
        for p in package.rglob("*.py")
        if not p.is_symlink() and p.is_file()
    }
    if "faraday_compute/improvement/search.py" not in source:
        raise ValueError("Provide a clean reviewed source package")
    files = {
        "train.sft.jsonl": training,
        "code.zip": archive(source),
        "inputs.json": encode(
            dict(
                profile=profile.model_dump(mode="json", exclude={"aws"}),
                plan=inputs.plan.model_dump(mode="json"),
                training_sha256=inputs.training_sha256,
                search=inputs.search,
                confirmation=inputs.confirmation,
            )
        ),
    }
    files["index.json"] = encode(
        dict(timeout_seconds=profile.timeout_seconds, files={k: sha(v) for k, v in files.items()})
    )
    if max(map(len, files.values())) > 16 * 1024**2:
        raise ValueError("Exceeds the input limit for a single-job dispatcher")
    return files


def build(inputs, config, package, output):
    files = bundle(inputs, package)
    route = inputs.profile.aws
    account = route.function_arn.split(":")[4]
    job = route.job
    registry = f"{account}.dkr.ecr.{job.region}.amazonaws.com/"
    if not re.fullmatch(
        re.escape(registry) + r"[a-z0-9/_-]+@sha256:[0-9a-f]{64}", config.image
    ) or not re.fullmatch(f"arn:aws:iam::{account}:role/[a-zA-Z0-9_-]+", config.training_role):
        raise ValueError("Use a digest-pinned training image and role in the same account")
    if job.hourly_usd is not None and job.hourly_usd != config.hourly_usd:
        raise ValueError("Hourly rate changed since the reviewed preset")
    if job.hold_cents < math.ceil((job.runtime_seconds + 150) * config.hourly_usd / 36) + 5:
        raise ValueError("Insufficient compute and overhead reservation")
    out = f"s3://{config.bucket}/{config.prefix}outputs/"
    base = f"{config.prefix}inputs/{job.job_name}/"
    payload = {base + "data/" + key: body for key, body in files.items()}
    script = (HERE / "train.py").read_bytes()
    payload[base + "code/train.py"] = script
    # Pin both the bootstrap and the input index in the immutable job definition.
    bootstrap = (
        "import pathlib,hashlib;d=pathlib.Path('/opt/ml/input/data/code/train.py').read_bytes();"
        f"hashlib.sha256(d).hexdigest()=='{sha(script)}' or exit(1);exec(d)"
    )

    def channel(name, key):
        return dict(
            ChannelName=name,
            InputMode="File",
            DataSource={
                "S3DataSource": dict(
                    S3DataType="S3Prefix",
                    S3Uri=f"s3://{config.bucket}/{key}",
                    S3DataDistributionType="FullyReplicated",
                )
            },
        )

    request = dict(
        TrainingJobName=job.job_name,
        RoleArn=config.training_role,
        AlgorithmSpecification=dict(
            TrainingImage=config.image,
            TrainingInputMode="File",
            ContainerEntrypoint=["python", "-I", "-c", bootstrap, sha(files["index.json"])],
        ),
        InputDataConfig=[
            channel("model", config.model_prefix),
            channel("data", base + "data/"),
            channel("code", base + "code/"),
        ],
        OutputDataConfig=dict(S3OutputPath=out),
        ResourceConfig=dict(InstanceType=job.instance_type, InstanceCount=1, VolumeSizeInGB=80),
        StoppingCondition=dict(
            MaxRuntimeInSeconds=job.runtime_seconds, MaxPendingTimeInSeconds=1800
        ),
        EnableNetworkIsolation=True,
        Environment=dict(
            HF_HUB_OFFLINE="1",
            HF_DATASETS_OFFLINE="1",
            HF_HUB_DISABLE_TELEMETRY="1",
            DO_NOT_TRACK="1",
            WANDB_MODE="disabled",
            TOKENIZERS_PARALLELISM="false",
            OMP_NUM_THREADS="4",
            HF_HOME="/tmp/huggingface",
            USE_HUB_KERNELS="0",
        ),
        Tags=[
            dict(Key="data-kind", Value="synthetic"),
            dict(Key="faraday-run", Value=inputs.plan.run_id),
        ],
    )
    spec = dict(
        arn=route.function_arn,
        request=request,
        bucket=config.bucket,
        artifact=out + job.job_name + "/output/model.tar.gz",
        plan=inputs.plan.model_dump(mode="json"),
        hashes={k: sha(v) for k, v in payload.items()},
    )
    code = archive(
        {"dispatcher.py": (HERE / "dispatcher.py").read_bytes(), "spec.json": encode(spec)}
    )
    key = f"{config.prefix}dispatch/{job.job_name}/{sha(code)}.zip"
    template = stack(spec, key, code)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for path, body in {**payload, key: code}.items():
        file = output / "objects" / path
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.write_bytes(body)
    (output / "template.json").write_bytes(encode(template))
    (output / "spec.json").write_bytes(encode(spec))
    return spec


def stack(spec, key, code):
    request = spec["request"]
    arn = spec["arn"].split(":")
    name = request["TrainingJobName"]
    resource = f"arn:aws:sagemaker:{arn[3]}:{arn[4]}:training-job/{name}"
    data = f"arn:aws:s3:::{spec['bucket']}/"
    statements = [
        dict(
            Effect="Allow",
            Action=["sagemaker:DescribeTrainingJob", "sagemaker:AddTags"],
            Resource=resource,
        ),
        dict(
            Effect="Allow",
            Action="sagemaker:CreateTrainingJob",
            Resource=resource,
            Condition={
                "Bool": {"sagemaker:NetworkIsolation": "true"},
                "ForAllValues:StringEquals": {
                    "sagemaker:InstanceTypes": [request["ResourceConfig"]["InstanceType"]]
                },
            },
        ),
        dict(
            Effect="Allow",
            Action="iam:PassRole",
            Resource=request["RoleArn"],
            Condition={"StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}},
        ),
        dict(
            Effect="Allow",
            Action="s3:GetObject",
            Resource=[data + key for key in spec["hashes"]]
            + ["arn:aws:s3:::" + spec["artifact"][5:]],
        ),
    ]
    role = dict(
        Type="AWS::IAM::Role",
        Properties=dict(
            AssumeRolePolicyDocument=dict(
                Version="2012-10-17",
                Statement=[
                    dict(
                        Effect="Allow",
                        Principal={"Service": "lambda.amazonaws.com"},
                        Action="sts:AssumeRole",
                    )
                ],
            ),
            Policies=[
                dict(
                    PolicyName="SingleTrainingJob",
                    PolicyDocument=dict(Version="2012-10-17", Statement=statements),
                )
            ],
        ),
    )
    function = dict(
        Type="AWS::Lambda::Function",
        Properties=dict(
            FunctionName=name,
            Code=dict(S3Bucket=spec["bucket"], S3Key=key),
            Role={"Fn::GetAtt": ["ExecutionRole", "Arn"]},
            Timeout=30,
            MemorySize=256,
            Runtime="python3.12",
            Handler="dispatcher.handler",
        ),
    )
    version = dict(
        Type="AWS::Lambda::Version",
        Properties=dict(
            FunctionName={"Ref": "Dispatcher"},
            CodeSha256=base64.b64encode(bytes.fromhex(sha(code))).decode(),
        ),
    )
    return dict(
        Resources=dict(ExecutionRole=role, Dispatcher=function, Pinned=version),
        Outputs={"DispatcherArn": {"Value": {"Ref": "Pinned"}}},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path)
    parser.add_argument("deployment", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    drafts = TrainingDrafts(Settings.from_env())
    build(
        resolve(drafts, Request.model_validate_json(args.request.read_bytes())),
        Deployment.model_validate_json(args.deployment.read_bytes()),
        HERE.parents[2] / "src/faraday_compute",
        args.output,
    )
