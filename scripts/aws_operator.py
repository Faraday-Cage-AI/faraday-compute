"""Review, create and inspect a single AWS operator host using the AWS CLI.

prepare is read-only in AWS. create and verify-staged require a reviewed plan
digest and a non-root identity in its account. The host uses an instance role.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def file_digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(args, *, timeout=60):
    result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Command failed")
    return result.stdout


def aws(profile, region, service, operation, body=None, extra=()):
    args = [
        "aws",
        "--profile",
        profile,
        "--region",
        region,
        "--no-cli-pager",
        service,
        operation,
        "--output",
        "json",
    ]
    if body is not None:
        args += ["--cli-input-json", json.dumps(body)]
    args += list(extra)
    return json.loads(command(args))


def write(file, value):
    file.write_text(json.dumps(value, indent=2) + "\n")
    file.chmod(0o600)


def subnet_evidence(profile, region, subnet_id, *, private=False):
    subnet = aws(profile, region, "ec2", "describe-subnets", {"SubnetIds": [subnet_id]})["Subnets"][
        0
    ]
    tables = aws(
        profile,
        region,
        "ec2",
        "describe-route-tables",
        {
            "Filters": [{"Name": "vpc-id", "Values": [subnet["VpcId"]]}],
        },
    )["RouteTables"]
    explicit = [
        table
        for table in tables
        if any(assoc.get("SubnetId") == subnet_id for assoc in table["Associations"])
    ]
    selected = explicit or [
        table for table in tables if any(assoc.get("Main") for assoc in table["Associations"])
    ]
    if private:
        if (
            subnet["State"] != "available"
            or subnet["MapPublicIpOnLaunch"]
            or len(selected) != 1
            or any(
                r["State"] != "active" or r.get("GatewayId", "").startswith("igw-")
                for r in selected[0]["Routes"]
            )
            or not any(
                r.get("DestinationCidrBlock") == "0.0.0.0/0"
                and r.get("NatGatewayId", "").startswith("nat-")
                for r in selected[0]["Routes"]
            )
        ):
            raise ValueError("Private Studio needs an existing private subnet with NAT egress")
    elif len(selected) != 1 or not any(
        route.get("DestinationCidrBlock") == "0.0.0.0/0"
        and route.get("GatewayId", "").startswith("igw-")
        and route.get("State") == "active"
        for route in selected[0]["Routes"]
    ):
        raise ValueError(
            "This low-cost host needs an existing subnet with an active internet-gateway route"
        )
    return {
        "VpcId": subnet["VpcId"],
        "SubnetId": subnet_id,
        "AvailabilityZone": subnet["AvailabilityZone"],
    }


def private_evidence(profile, region, account, subnet_id, stack, secret):
    from botocore.exceptions import BotoCoreError, ClientError
    from botocore.session import Session

    if not re.fullmatch(
        rf"arn:aws:secretsmanager:{re.escape(region)}:{re.escape(account)}:"
        r"secret:faraday/studio/postgres/runtime-[a-zA-Z0-9]{6}",
        secret,
    ):
        raise ValueError("Use the Studio runtime secret for this account and region")
    network = subnet_evidence(profile, region, subnet_id, private=True)
    spec = importlib.util.spec_from_file_location(
        "check_postgres", ROOT / "deploy/aws/studio/check_postgres.py"
    )
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    session = Session(profile=profile)
    session.set_config_variable("region", region)
    try:
        cfn = session.create_client("cloudformation")
        data = cfn.describe_stacks(StackName=stack)["Stacks"][0]
        parameters = {p["ParameterKey"]: p["ParameterValue"] for p in data["Parameters"]}
        subnets = [parameters["PrivateSubnetA"], parameters["PrivateSubnetB"]]
        if network["VpcId"] != parameters["Vpc"] or subnet_id not in subnets:
            raise ValueError("Choose a reviewed private subnet of the database stack")
        target = checks.verify(
            session, data["StackId"], account, network["VpcId"], subnets, runtime=True
        )
        # Only metadata is read during planning. Credentials remain on the host.
        meta = session.create_client("secretsmanager").describe_secret(SecretId=secret)
        if (
            meta["ARN"] != secret
            or meta.get("DeletedDate")
            or not any("AWSCURRENT" in stages for stages in meta["VersionIdsToStages"].values())
        ):
            raise ValueError("The runtime secret needs a current version")
        return {**network, **target}, data["StackId"]
    except (BotoCoreError, ClientError, KeyError, IndexError) as exc:
        raise ValueError(f"Could not verify database access ({type(exc).__name__})") from None


def render_template(*, private=False):
    spec = importlib.util.spec_from_file_location(
        "operator_template", ROOT / "deploy/aws/template.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.template(private=private)


def prepare(args):
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,63}", args.name):
        raise ValueError("Use a stack name of 1-64 letters, numbers and hyphens")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", args.tenant):
        raise ValueError("Use a lowercase tenant name of at most 48 characters")
    if command(["git", "-C", str(ROOT), "status", "--porcelain"]).strip():
        raise ValueError("Commit or isolate source changes before preparing a deployment")
    identity = aws(args.profile, args.region, "sts", "get-caller-identity")
    if identity["Account"] != args.account:
        raise ValueError("AWS identity does not match the expected account")
    private = bool(args.studio_database_stack)
    if private != bool(args.rds_ca_bundle):
        raise ValueError("Set --studio-database-stack and --rds-ca-bundle together")
    if private:
        import ssl

        parameters, stack_id = private_evidence(
            args.profile,
            args.region,
            args.account,
            args.subnet,
            args.studio_database_stack,
            args.database_url_secret,
        )
        ssl.create_default_context(cafile=str(args.rds_ca_bundle))
        parameters["BundleSha256"] = file_digest(args.rds_ca_bundle)
    else:
        parameters = subnet_evidence(args.profile, args.region, args.subnet)
    ami = aws(
        args.profile,
        args.region,
        "ssm",
        "get-parameter",
        {
            "Name": "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64",
        },
    )["Parameter"]["Value"]
    image = aws(
        args.profile,
        args.region,
        "ec2",
        "describe-images",
        {
            "ImageIds": [ami],
            "Owners": ["amazon"],
        },
    )["Images"][0]
    if image["Architecture"] != "x86_64" or image["State"] != "available":
        raise ValueError("The Amazon Linux image is not an available x86_64 image")
    if image.get("RootDeviceName") != "/dev/xvda":
        raise ValueError("The image root device differs from the reviewed template")
    revision = command(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).strip()
    files = command(["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", revision]).splitlines()
    for name in files:
        file = Path(name)
        private_env = file.name.startswith(".env.") and file.name not in {
            ".env.example",
            ".env.sample",
        }
        if private_env or file.name in {".env", "credentials"} or file.suffix in {".pem", ".key"}:
            raise ValueError(
                "Source contains a credential-like filename; inspect it before packaging"
            )
    directory = args.output.absolute()
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    archive = directory / "source.tar.gz"
    command(
        [
            "git",
            "-C",
            str(ROOT),
            "archive",
            "--format=tar.gz",
            "--prefix=source/",
            "--output",
            str(archive),
            revision,
        ]
    )
    archive.chmod(0o600)
    parameters.update(
        {
            "AmiId": ami,
            "SourceCommit": revision,
            "SourceSha256": file_digest(archive),
            "Tenant": args.tenant,
            "DatabaseUrlSecret": args.database_url_secret,
        }
    )
    body = render_template(private=private)
    write(directory / "template.json", body)
    validation = aws(
        args.profile,
        args.region,
        "cloudformation",
        "validate-template",
        {
            "TemplateBody": json.dumps(body),
        },
    )
    plan = {
        "format": "faraday-aws-operator/1",
        "account": args.account,
        "region": args.region,
        "stack_name": args.name,
        "parameters": parameters,
        "template_sha256": digest(body),
        "prepared_by": identity["Arn"],
        "non_root_identity_observed": not identity["Arn"].endswith(":root"),
        "required_capabilities": validation.get("Capabilities", []),
        "resources": {
            "instance": "t3.small",
            "replicas": 1,
            "cpu_credit_mode": "standard",
            "encrypted_root_gib": 20,
            "encrypted_data_gib": 20,
            "public_ipv4_for_egress": 1,
            "public_inbound_ports": [],
            "managed_secrets": 1,
            "private_versioned_s3_buckets": 1,
            "backup_expiration_days": 30,
            "backup_noncurrent_days": 7,
            "access": "AWS Session Manager port forwarding",
            "paid_model_calls": 0,
        },
        "cost": {
            "base_monthly_usd": "22.434" if args.region == "us-east-2" else None,
            "basis": "2026-12-08 Ohio list prices; 730 hours; 40 GiB gp3; one IPv4 and secret",
            "excludes": [
                "S3 storage and requests",
                "Secrets Manager requests",
                "data transfer",
                "taxes",
                "operator labor",
                "training",
                "model inference",
            ],
            "billing_cap": False,
        },
        "retained_after_stack_delete": ["data volume", "artifact/backup bucket", "operator secret"],
        "verification": "Template validated; cloud bootstrap and recovery remain unverified",
    }
    if private:
        plan["database_stack"] = stack_id
        plan["resources"].update(instance="t3a.small", public_ipv4_for_egress=0, auto_start=False)
        plan["cost"].update(
            base_monthly_usd=None,
            basis="730 on-demand hours, 40 GiB gp3, one operator secret, existing NAT and RDS",
        )
        plan["cost"]["excludes"].extend(["NAT usage", "RDS and database secrets"])
    plan["digest"] = digest(plan)
    write(directory / "plan.json", plan)
    return plan


def load_plan(file, confirmation=None):
    plan = json.loads(file.read_text())
    expected = plan.pop("digest")
    if digest(plan) != expected or (confirmation is not None and confirmation != expected):
        raise ValueError("Plan changed or confirmation digest does not match")
    plan["digest"] = expected
    if plan["format"] != "faraday-aws-operator/1":
        raise ValueError("Unsupported deployment plan")
    body = json.loads(file.with_name("template.json").read_text())
    if digest(body) != plan["template_sha256"]:
        raise ValueError("Template differs from the reviewed plan")
    if file_digest(file.with_name("source.tar.gz")) != plan["parameters"]["SourceSha256"]:
        raise ValueError("Source archive differs from the reviewed plan")
    return plan, body


def selected_identity(profile, plan, *, write_access=False):
    identity = aws(profile, plan["region"], "sts", "get-caller-identity")
    if identity["Account"] != plan["account"]:
        raise ValueError("AWS identity does not match the reviewed account")
    if write_access and identity["Arn"].endswith(":root"):
        raise ValueError(
            "Sign in with the reviewed non-root deployment profile; root creation is refused"
        )
    return identity


def read_stack(profile, plan):
    try:
        stacks = aws(
            profile,
            plan["region"],
            "cloudformation",
            "describe-stacks",
            {
                "StackName": plan["stack_name"],
            },
        )["Stacks"]
    except ValueError as exc:
        if "does not exist" in str(exc):
            return None
        raise
    stack = stacks[0]
    tags = {tag["Key"]: tag["Value"] for tag in stack.get("Tags", [])}
    if tags.get("FaradayPlanSha256") != plan["digest"]:
        raise ValueError("An existing stack has a different plan; no changes were made")
    parameters = {item["ParameterKey"]: item["ParameterValue"] for item in stack["Parameters"]}
    if parameters != plan["parameters"]:
        raise ValueError("Existing stack parameters differ from the reviewed plan")
    saved = aws(
        profile,
        plan["region"],
        "cloudformation",
        "get-template",
        {
            "StackName": stack["StackId"],
            "TemplateStage": "Original",
        },
    )["TemplateBody"]
    if isinstance(saved, str):
        saved = json.loads(saved)
    if digest(saved) != plan["template_sha256"]:
        raise ValueError("Existing stack template differs from the reviewed plan")
    return stack


def outputs(stack):
    return {value["OutputKey"]: value["OutputValue"] for value in stack.get("Outputs", [])}


def create(args):
    plan, body = load_plan(args.plan, args.confirm)
    selected_identity(args.profile, plan, write_access=True)
    params = plan["parameters"]
    if "database_stack" in plan:
        fresh, stack_id = private_evidence(
            args.profile,
            plan["region"],
            plan["account"],
            params["SubnetId"],
            plan["database_stack"],
            params["DatabaseUrlSecret"],
        )
        if stack_id != plan["database_stack"] or body != render_template(private=True):
            raise ValueError("Private operator template or database stack changed")
    else:
        fresh = subnet_evidence(args.profile, plan["region"], params["SubnetId"])
    if any(plan["parameters"][key] != value for key, value in fresh.items()):
        raise ValueError("Subnet or availability zone changed; prepare a new plan")
    stack = read_stack(args.profile, plan)
    if stack is None:
        aws(
            args.profile,
            plan["region"],
            "cloudformation",
            "create-stack",
            {
                "StackName": plan["stack_name"],
                "TemplateBody": json.dumps(body),
                "Parameters": [
                    {"ParameterKey": key, "ParameterValue": value}
                    for key, value in plan["parameters"].items()
                ],
                "Capabilities": ["CAPABILITY_IAM"],
                "OnFailure": "DO_NOTHING",
                "ClientRequestToken": "faraday-" + plan["digest"][:32],
                "Tags": [{"Key": "FaradayPlanSha256", "Value": plan["digest"]}],
            },
        )
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        stack = read_stack(args.profile, plan)
        if stack and stack["StackStatus"] == "CREATE_COMPLETE":
            break
        if stack and stack["StackStatus"] != "CREATE_IN_PROGRESS":
            raise ValueError(
                f"Stack is {stack['StackStatus']}; inspect its events and retained resources"
            )
        time.sleep(10)
    else:
        raise ValueError("Stack is still creating; inspect status before resuming this exact plan")
    values = outputs(stack)
    aws(
        args.profile,
        plan["region"],
        "s3api",
        "put-object",
        extra=[
            "--bucket",
            values["ArtifactsBucket"],
            "--key",
            f"releases/{plan['parameters']['SourceCommit']}.tar.gz",
            "--body",
            str(args.plan.with_name("source.tar.gz")),
            "--server-side-encryption",
            "AES256",
        ],
    )
    receipt = {
        "stack_id": stack["StackId"],
        "outputs": values,
        "plan_digest": plan["digest"],
        "state": "infrastructure_created_bootstrap_pending",
    }
    write(args.plan.with_name("receipt.json"), receipt)
    return receipt


def status(args):
    plan, _ = load_plan(args.plan)
    selected_identity(args.profile, plan)
    stack = read_stack(args.profile, plan)
    if stack is None:
        return {"state": "not_created", "cloud_ready": False}
    values = outputs(stack)
    managed = []
    if values.get("InstanceId"):
        managed = aws(
            args.profile,
            plan["region"],
            "ssm",
            "describe-instance-information",
            {
                "Filters": [{"Key": "InstanceIds", "Values": [values["InstanceId"]]}],
            },
        )["InstanceInformationList"]
    return {
        "stack_status": stack["StackStatus"],
        "outputs": values,
        "ssm_status": managed[0]["PingStatus"] if managed else "not_registered",
        "cloud_ready": False,
        "next": (
            "Run verify-staged with the reviewed digest before changing writers"
            if "database_stack" in plan
            else "Connect and verify authenticated Studio, restart and off-host recovery"
        ),
    }


def staged_command(commit, archive, volume):
    # Everything interpolated into SSM must be a reviewed hex identifier.
    if not (
        re.fullmatch("[0-9a-f]{40}", commit)
        and re.fullmatch("[0-9a-f]{64}", archive)
        and re.fullmatch("vol-[0-9a-f]{17}", volume)
    ):
        raise ValueError("Invalid source revision, archive or volume")
    return f"""#!/bin/bash
set -euo pipefail
# Only report the current check. Never forward logs or connection details to SSM.
exec 3>&1 >/dev/null 2>&1
echo boot >&3
test "$(cloud-init status)" = 'status: done'
echo disk >&3
mountpoint -q /var/lib/faraday-compute/volume
device=$(findmnt --noheadings --mountpoint /var/lib/faraday-compute/volume -o SOURCE)
test "$(lsblk -dn -o SERIAL "$device")" = '{volume.replace("-", "")}'
echo release >&3
cd /opt/faraday-compute
printf '%s  %s\\n' '{archive}' source.tar.gz | sha256sum --check
docker image inspect 'faraday-compute:{commit}'
stopped() {{
    echo stopped >&3
    for unit in faraday-compute.service faraday-backup.timer faraday-backup.service; do
        test "$(systemctl show "$unit" -p LoadState --value)" = loaded
        test "$(systemctl show "$unit" -p ActiveState --value)" = inactive
        expected=disabled
        if [[ "$unit" == faraday-backup.service ]]; then expected=static; fi
        test "$(systemctl show "$unit" -p UnitFileState --value)" = "$expected"
    done
    running=$(docker ps -q --filter 'name=^/faraday-compute$')
    test -z "$running"
}}
stopped
echo runtime >&3
/usr/local/sbin/faraday-check-runtime |
    grep -Fx 'Verified the private runtime, TLS and schema versions.'
stopped
echo verified >&3"""


def run_staged_check(ssm, instance, script):
    from botocore.exceptions import BotoCoreError, ClientError

    if not re.fullmatch("i-[0-9a-f]{17}", instance):
        raise ValueError("Invalid operator instance")
    try:
        command_id = ssm.send_command(
            InstanceIds=[instance],
            DocumentName="AWS-RunShellScript",
            Comment="Check a stopped Studio host and its read-only PostgreSQL connection",
            Parameters={"commands": [script], "executionTimeout": ["90"]},
            TimeoutSeconds=90,
        )["Command"]["CommandId"]
        for _ in range(55):
            time.sleep(2)
            try:
                response = ssm.get_command_invocation(CommandId=command_id, InstanceId=instance)
            except ssm.exceptions.InvocationDoesNotExist:
                continue
            if response["Status"] in ("Pending", "InProgress", "Delayed"):
                continue
            steps = response.get("StandardOutputContent", "").splitlines()
            expected = ["boot", "disk", "release", "stopped", "runtime", "stopped", "verified"]
            if (
                response["Status"] == "Success"
                and response["ResponseCode"] == 0
                and steps == expected
                and response["InstanceId"] == instance
                and response["CommandId"] == command_id
            ):
                return
            last = steps[-1] if steps and steps[-1] in expected[:-1] else "SSM"
            raise ValueError(f"Private Studio verification failed at {last}")
    except (BotoCoreError, ClientError, KeyError) as exc:
        raise ValueError(f"Cannot verify host through SSM ({type(exc).__name__})") from None
    raise ValueError("Studio verification timed out. Inspect the existing SSM command.")


def verify_staged(args):
    from botocore.session import Session

    plan, template = load_plan(args.plan, args.confirm)
    if not plan.get("database_stack") or template != render_template(private=True):
        raise ValueError("Requires a reviewed private Studio stack")
    selected_identity(args.profile, plan, write_access=True)
    stack = read_stack(args.profile, plan)
    if not stack or stack["StackStatus"] != "CREATE_COMPLETE":
        raise ValueError("Wait for the reviewed private stack to finish provisioning")
    values = outputs(stack)
    params = plan["parameters"]
    if values["SourceCommit"] != params["SourceCommit"]:
        raise ValueError("Deployed revision differs from the reviewed plan")
    verified, stack_id = private_evidence(
        args.profile,
        plan["region"],
        plan["account"],
        params["SubnetId"],
        plan["database_stack"],
        params["DatabaseUrlSecret"],
    )
    if stack_id != plan["database_stack"] or any(params[k] != v for k, v in verified.items()):
        raise ValueError("Private database or network differs from the reviewed plan")
    script = staged_command(params["SourceCommit"], params["SourceSha256"], values["DataVolumeId"])
    ssm = Session(profile=args.profile).create_client("ssm", region_name=plan["region"])
    run_staged_check(ssm, values["InstanceId"], script)
    return {
        "state": "staged",
        "source_commit": params["SourceCommit"],
        "database_check": "passed",
        "operator_running": False,
        "cloud_ready": False,
        "next": "Verify the gateway and migrate the stopped source before switching traffic",
    }


def connect(args):
    if not 1024 <= args.port <= 65535:
        raise ValueError("Use a local port between 1024 and 65535")
    plan, _ = load_plan(args.plan)
    selected_identity(args.profile, plan)
    stack = read_stack(args.profile, plan)
    if not stack or stack["StackStatus"] != "CREATE_COMPLETE":
        raise ValueError("The reviewed stack has not finished creating")
    if not shutil.which("session-manager-plugin"):
        raise ValueError("Install the AWS Session Manager plugin before connecting")
    instance = outputs(stack)["InstanceId"]
    os.execvp(
        "aws",
        [
            "aws",
            "--profile",
            args.profile,
            "--region",
            plan["region"],
            "ssm",
            "start-session",
            "--target",
            instance,
            "--document-name",
            "AWS-StartPortForwardingSession",
            "--parameters",
            json.dumps({"portNumber": ["8080"], "localPortNumber": [str(args.port)]}),
        ],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="faraday-sso")
    commands = parser.add_subparsers(dest="action", required=True)
    prep = commands.add_parser(
        "prepare", help="Read-only preflight and exact source/template review"
    )
    prep.add_argument("--account", required=True)
    prep.add_argument("--region", required=True)
    prep.add_argument("--subnet", required=True)
    prep.add_argument("--name", default="faraday-compute")
    prep.add_argument("--tenant", default="faraday")
    prep.add_argument(
        "--database-url-secret",
        required=True,
        help="Secrets Manager ARN holding the runtime role's Postgres connection string",
    )
    prep.add_argument("--studio-database-stack", help="Stage a private operator for this RDS stack")
    prep.add_argument("--rds-ca-bundle", type=Path, help="Reviewed regional AWS RDS PEM bundle")
    prep.add_argument("--output", type=Path, required=True)
    for name in ["create", "status", "connect", "verify-staged"]:
        cmd = commands.add_parser(name)
        cmd.add_argument("plan", type=Path)
        if name in ("create", "verify-staged"):
            cmd.add_argument("--confirm", required=True, help="Exact digest printed by prepare")
        elif name == "connect":
            cmd.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    try:
        result = {
            "prepare": prepare,
            "create": create,
            "status": status,
            "connect": connect,
            "verify-staged": verify_staged,
        }[args.action](args)
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
