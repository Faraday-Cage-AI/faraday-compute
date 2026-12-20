"""Build a private Studio release from reviewed local artifacts without AWS access."""

import argparse
import base64
import hashlib
import io
import json
import zipfile
from pathlib import Path

from pydantic import Field

from faraday_compute.improvement.contracts import Profile
from faraday_compute.models import Slug, StrictModel
from faraday_compute.source_data import encode, sha


class Release(StrictModel):
    account: str = Field(pattern=r"^[0-9]{12}$")
    region: str = Field(pattern=r"^[a-z]{2}-[a-z]+-[1-9]$")
    bucket: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
    prefix: str = Field(pattern=r"^([a-zA-Z0-9_-]+/)+$")
    release: str = Field(pattern=r"^[0-9a-f]{40}$")
    tenant: Slug
    database_schema: str = Field(default="home", pattern=r"^(home|ws_[0-9a-f]{16})$")
    profiles: list[Profile] = Field(min_length=1, max_length=16)


def targets(config):
    prefix = f"arn:aws:lambda:{config.region}:{config.account}:function:"
    arns = []
    for profile in config.profiles:
        route = profile.aws
        if (
            profile.tenant != config.tenant
            or not route
            or not profile.source_id
            or not route.function_arn.startswith(prefix)
            or route.function_arn in arns
        ):
            raise ValueError("Expected unique in-account AWS presets for one workspace")
        arns.append(route.function_arn)
    return arns


def archive(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as out:
        seen = set()
        for name, value in entries:
            if name in seen:
                raise ValueError("Duplicate package member")
            seen.add(name)
            member = zipfile.ZipInfo(name)
            member.external_attr = 0o100644 << 16
            out.writestr(member, value, compress_type=zipfile.ZIP_DEFLATED, compresslevel=4)
    return buf.getvalue()


def files(root):
    for file in sorted(root.rglob("*")):
        if file.is_file() and not file.is_symlink() and "__pycache__" not in file.parts:
            yield file.relative_to(root).as_posix(), file


def package(config, source, dependencies, assets):
    for name, file in files(dependencies):
        if not name.startswith("bin/") and file.suffix != ".pyc":
            yield name, file.read_bytes()
    for name, file in files(source):
        if not name.startswith("studio/") and file.suffix in {
            ".py",
            ".json",
            ".yaml",
            ".txt",
            ".j2",
            ".toml",
            ".sql",
        }:
            yield "faraday_compute/" + name, file.read_bytes()
    yield "runtime.py", Path(__file__).with_name("runtime.py").read_bytes()
    yield "profiles.json", encode([p.model_dump(mode="json") for p in config.profiles])
    yield "assets.zip", assets


def manifest(config, code, assets):
    bucket = config.bucket
    key = config.prefix + "workspace.zip"
    resource = f"arn:aws:s3:::{bucket}/{key}"
    digest = sha(code)
    fn = "faraday-studio-" + digest[:12]
    code_key = config.prefix + "code/" + digest + ".zip"
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            dict(Effect="Allow", Action="s3:GetObject", Resource=resource),
            dict(
                Effect="Allow",
                Action="s3:PutObject",
                Resource=resource,
                Condition={
                    "StringEquals": {"s3:x-amz-server-side-encryption": "AES256"},
                    "Null": {"s3:if-match": "false"},
                },
            ),
            dict(Effect="Allow", Action="lambda:InvokeFunction", Resource=targets(config)),
        ],
    }
    role = {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "AssumeRolePolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "lambda.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            },
            "Policies": [{"PolicyName": "PrivateStudio", "PolicyDocument": policy}],
        },
    }
    server = {
        "Type": "AWS::Lambda::Function",
        "Properties": dict(
            FunctionName=fn,
            Runtime="python3.12",
            Handler="runtime.handler",
            Timeout=65,
            MemorySize=1536,
            Role={"Fn::GetAtt": ["Execution", "Arn"]},
            Code=dict(S3Bucket=bucket, S3Key=code_key),
            Environment={
                "Variables": dict(
                    BUCKET=bucket,
                    WORKSPACE=key,
                    RELEASE=config.release,
                    TENANT=config.tenant,
                    FARADAY_DATABASE_URL={"Ref": "DatabaseUrl"},
                    FARADAY_DATABASE_SCHEMA=config.database_schema,
                    AWS_EC2_METADATA_DISABLED="true",
                )
            },
        ),
    }
    version = {
        "Type": "AWS::Lambda::Version",
        "Properties": dict(
            FunctionName={"Ref": "Server"},
            CodeSha256=base64.b64encode(hashlib.sha256(code).digest()).decode(),
        ),
    }
    template = dict(
        # The runtime role's connection string is supplied at stack creation, never built in.
        Parameters=dict(DatabaseUrl=dict(Type="String", NoEcho=True, MinLength=1)),
        Resources=dict(Execution=role, Server=server, Version=version),
        Outputs=dict(VersionArn={"Value": {"Ref": "Version"}}),
    )
    arn = f"arn:aws:lambda:{config.region}:{config.account}:function:{fn}:1"
    plan = dict(
        bucket=bucket,
        key=key,
        code_key=code_key,
        digest=digest,
        asset=sha(assets),
        release=config.release,
        fn=fn,
        arn=arn,
    )
    return plan, template


def build(config, source, dependencies, output, report=None):
    targets(config)
    if not (source / "studio/200.html").is_file() or not (dependencies / "botocore").is_dir():
        raise ValueError("Provide built Studio assets and clean Lambda dependencies")
    ui = [
        ("studio/" + name, file.read_bytes())
        for name, file in files(source / "studio")
        if file.suffix != ".map"
    ]
    if report:
        ui.append(("benchmark.html", report.read_bytes()))
    assets = archive(ui)
    code = archive(package(config, source, dependencies, assets))
    if len(assets) > 4_000_000 or len(code) > 50_000_000:
        raise ValueError("Private pilot package is too large")
    plan, template = manifest(config, code, assets)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (output / "template.json").write_bytes(encode(template))
    (output / "plan.json").write_bytes(encode(plan))
    (output / "function.zip").write_bytes(code)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("config", "source", "dependencies", "output"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    build(
        Release.model_validate(json.loads(args.config.read_bytes())),
        args.source,
        args.dependencies,
        args.output,
        args.report,
    )
