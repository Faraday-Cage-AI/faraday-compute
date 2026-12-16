"""Render a private, versioned MCP Lambda stack from one reviewed plan and ZIP.

This only builds artifacts. Upload the ZIP and review the template before deploying.
"""

import argparse
import base64
import hashlib
import json
import re
import zipfile
from pathlib import Path

from faraday_compute.mcp.comparison import Plan

SOURCE = Path(__file__).resolve().parents[2] / "src" / "faraday_compute"
MODULES = ("__init__.py", "mcp/__init__.py", "mcp/comparison.py", "mcp/lambda_transport.py")


def package(path: Path, dependencies: Path):
    if not (dependencies / "mcp").is_dir() or not (dependencies / "httpx").is_dir():
        raise ValueError("Provide a Linux Python 3.12 dependency directory")
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as out:
        for item in sorted(dependencies.rglob("*")):
            relative = item.relative_to(dependencies)
            if item.is_symlink() or relative.parts[0] == SOURCE.name:
                raise ValueError("Unexpected package contents")
            if (
                item.is_file()
                and "__pycache__" not in relative.parts
                and relative.parts[0] != "bin"
            ):
                out.write(item, relative)
        for module in MODULES:
            out.write(SOURCE / module, SOURCE.name + "/" + module)


def stack(plan: Plan, bucket: str, parent: str, function: str, checksum: bytes):
    if not (
        re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
        and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", function)
        and re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)+", parent)
    ):
        raise ValueError("Expected a bucket name, function name and slash-terminated prefix")
    prefix = f"{parent}{plan.digest}/"
    arn = f"arn:aws:s3:::{bucket}"
    path = f"{arn}/{prefix}"
    statements = [
        dict(
            Effect="Allow",
            Action="s3:GetObject",
            Resource=[path + "request.json", path + "results/*.json"],
        ),
        dict(
            Effect="Allow",
            Action="s3:ListBucket",
            Resource=arn,
            Condition={
                "StringLike": {"s3:prefix": [prefix + "request.json", prefix + "results/*.json"]}
            },
        ),
        dict(
            Effect="Allow",
            Action="s3:PutObject",
            Resource=path + "request.json",
            Condition={
                "StringEquals": {
                    "s3:if-none-match": "*",
                    "s3:x-amz-server-side-encryption": "AES256",
                }
            },
        ),
    ]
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
            "Policies": [
                {
                    "PolicyName": "OnlyThisComparison",
                    "PolicyDocument": {"Version": "2012-10-17", "Statement": statements},
                }
            ],
        },
    }
    variables = {
        "FARADAY_COMPARISON_PLAN": plan.model_dump_json(),
        "FARADAY_COMPARISON_PREFIX": prefix,
        "FARADAY_COMPARISON_BUCKET": bucket,
    }
    if sum(len(k) + len(v) for k, v in variables.items()) > 4096:
        raise ValueError("Plan exceeds the Lambda environment limit")
    server = {
        "Type": "AWS::Lambda::Function",
        "Properties": {
            "FunctionName": function,
            "Code": {"S3Bucket": bucket, "S3Key": prefix + "lambda/" + checksum.hex() + ".zip"},
            "Role": {"Fn::GetAtt": ["ExecutionRole", "Arn"]},
            "Timeout": 28,
            "MemorySize": 768,
            "Runtime": "python3.12",
            "Handler": "faraday_compute.mcp.lambda_transport.handler",
            "Environment": {"Variables": variables},
        },
    }
    version = "Version" + checksum.hex()[:12] + plan.digest[:12]
    publish = {
        "Type": "AWS::Lambda::Version",
        "Properties": {
            "FunctionName": {"Ref": "Server"},
            "CodeSha256": base64.b64encode(checksum).decode(),
        },
    }
    return {
        "Resources": {"ExecutionRole": role, "Server": server, version: publish},
        "Outputs": {"McpVersion": {"Value": {"Ref": version}}},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("dependencies", type=Path)
    parser.add_argument("bucket")
    parser.add_argument("prefix")
    parser.add_argument("function")
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    plan = Plan.model_validate_json(args.plan.read_text())
    package(args.archive, args.dependencies)
    with args.archive.open("rb") as file:
        checksum = hashlib.file_digest(file, "sha256").digest()
    print(json.dumps(stack(plan, args.bucket, args.prefix, args.function, checksum), indent=2))
