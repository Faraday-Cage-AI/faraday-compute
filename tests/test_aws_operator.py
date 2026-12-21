import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("aws_operator", ROOT / "scripts/aws_operator.py")
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


@pytest.fixture
def reviewed_plan(tmp_path):
    template = host.render_template()
    (tmp_path / "source.tar.gz").write_bytes(b"synthetic test archive")
    host.write(tmp_path / "template.json", template)
    plan = {
        "format": "faraday-aws-operator/1",
        "account": "123456789012",
        "region": "us-east-2",
        "stack_name": "test-operator",
        "template_sha256": host.digest(template),
        "parameters": {
            "SourceSha256": host.file_digest(tmp_path / "source.tar.gz"),
            "SubnetId": "subnet-test",
            "VpcId": "vpc-test",
            "AvailabilityZone": "us-east-2a",
        },
    }
    plan["digest"] = host.digest(plan)
    host.write(tmp_path / "plan.json", plan)
    return tmp_path / "plan.json", plan


def test_review_detects_plan_template_and_source_tampering(reviewed_plan):
    file, plan = reviewed_plan
    assert host.load_plan(file, plan["digest"])[0] == plan
    with pytest.raises(ValueError, match="confirmation"):
        host.load_plan(file, "0" * 64)
    archive = file.with_name("source.tar.gz")
    archive.write_bytes(b"changed source")
    with pytest.raises(ValueError, match="Source archive"):
        host.load_plan(file)
    file.with_name("template.json").write_text("{}")
    with pytest.raises(ValueError, match="Template differs"):
        host.load_plan(file)
    changed = dict(plan, account="999999999999")
    host.write(file, changed)
    with pytest.raises(ValueError, match="Plan changed"):
        host.load_plan(file)


@pytest.mark.parametrize(
    "account,arn,message",
    [
        ("123456789012", "arn:aws:iam::123456789012:root", "root creation is refused"),
        ("999999999999", "arn:aws:iam::999999999999:role/deployer", "reviewed account"),
    ],
)
def test_wrong_identity_cannot_mutate_aws(reviewed_plan, monkeypatch, account, arn, message):
    file, plan = reviewed_plan
    calls = []

    def identity_only(profile, region, service, operation, *args, **kwargs):
        calls.append((service, operation))
        assert (service, operation) == ("sts", "get-caller-identity")
        return {"Account": account, "Arn": arn}

    monkeypatch.setattr(host, "aws", identity_only)
    with pytest.raises(ValueError, match=message):
        host.create(SimpleNamespace(plan=file, confirm=plan["digest"], profile="test"))
    assert calls == [("sts", "get-caller-identity")]


def test_existing_stack_with_different_plan_is_not_touched(reviewed_plan, monkeypatch):
    _, plan = reviewed_plan

    def describe_only(profile, region, service, operation, body):
        assert (service, operation) == ("cloudformation", "describe-stacks")
        return {"Stacks": [{"Tags": [{"Key": "FaradayPlanSha256", "Value": "other"}]}]}

    monkeypatch.setattr(host, "aws", describe_only)
    with pytest.raises(ValueError, match="different plan"):
        host.read_stack("test", plan)


def test_private_subnet_does_not_silently_create_nat_or_change_routes(monkeypatch):
    def read_only(profile, region, service, operation, body):
        assert service == "ec2"
        if operation == "describe-subnets":
            return {"Subnets": [{"VpcId": "vpc-test", "AvailabilityZone": "us-east-2a"}]}
        assert operation == "describe-route-tables"
        return {
            "RouteTables": [
                {
                    "Associations": [{"Main": True}],
                    "Routes": [
                        {
                            "DestinationCidrBlock": "0.0.0.0/0",
                            "NatGatewayId": "nat-other",
                            "State": "active",
                        }
                    ],
                }
            ]
        }

    monkeypatch.setattr(host, "aws", read_only)
    with pytest.raises(ValueError, match="internet-gateway route"):
        host.subnet_evidence("test", "us-east-2", "subnet-test")


def test_cloud_resources_keep_data_private_and_retained():
    resources = host.render_template()["Resources"]
    security = resources["HostSecurityGroup"]["Properties"]
    assert security["SecurityGroupIngress"] == []
    assert resources["DataVolume"]["Properties"]["Encrypted"] is True
    instance = resources["Host"]["Properties"]
    assert all(item["Ebs"]["Encrypted"] for item in instance["BlockDeviceMappings"])
    assert instance["CreditSpecification"]["CPUCredits"] == "standard"
    assert instance["MetadataOptions"] == {"HttpTokens": "required", "HttpPutResponseHopLimit": 1}
    for key in ["Artifacts", "DataVolume", "OperatorToken"]:
        assert resources[key]["DeletionPolicy"] == "Retain"
        assert resources[key]["UpdateReplacePolicy"] == "Retain"
    bucket = resources["Artifacts"]["Properties"]
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    policies = resources["HostRole"]["Properties"]["Policies"]
    encoded = json.dumps(policies)
    assert "bedrock:" not in encoded and "s3:DeleteObject" not in encoded
    assert "releases/${SourceCommit}.tar.gz" in encoded and "/backups/*" in encoded
    secrets = policies[0]["PolicyDocument"]["Statement"][0]["Resource"]
    assert secrets == [{"Ref": "OperatorToken"}, {"Ref": "DatabaseUrlSecret"}]
    assert {rule["FromPort"] for rule in security["SecurityGroupEgress"]} == {443, 5432}
    script = instance["UserData"]["Fn::Base64"]["Fn::Sub"]
    assert "FARADAY_DATABASE_URL_FILE=/run/database-url" in script
    assert "${DatabaseUrlSecret}" in script


def test_private_host_is_staged_without_a_second_writer():
    import subprocess

    template = host.render_template(private=True)
    resources = template["Resources"]
    props = resources["Host"]["Properties"]
    (nic,) = props["NetworkInterfaces"]
    assert props["InstanceType"] == "t3a.small"
    assert nic["AssociatePublicIpAddress"] is False
    assert nic["GroupSet"] == [{"Ref": "HostSecurityGroup"}, {"Ref": "RuntimeClientGroup"}]
    security = resources["HostSecurityGroup"]["Properties"]
    assert not security["SecurityGroupIngress"]
    assert [rule["FromPort"] for rule in security["SecurityGroupEgress"]] == [443]
    assert resources["DataVolume"]["DeletionPolicy"] == "Retain"
    assert resources["DataVolume"]["Properties"]["Encrypted"]
    assert "MigrationClients" not in json.dumps(template)
    script = props["UserData"]["Fn::Base64"]["Fn::Sub"]
    # Docker must run the preflight even while the operator and timer stay stopped.
    assert [line for line in script.splitlines() if line.startswith("systemctl enable")] == [
        "systemctl enable --now docker"
    ]
    assert "systemctl start faraday-compute" not in script.split("<<'BACKUP'")[0]
    assert script.rstrip().endswith("/usr/local/sbin/faraday-check-runtime")
    assert "ExecStartPre=/usr/local/sbin/faraday-check-runtime" in script
    assert "/etc/faraday/rds:ro" in script
    assert "FARADAY_APPLY_ENABLED=false" in script
    assert script.count("${BundleSha256}") == 2
    assert "runtime_check.py '${DatabaseHost}'" in script
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    probe = script.split("<<'CHECK'\n")[1].split("\nCHECK\n")[0]
    subprocess.run(["bash", "-n"], input=probe, text=True, check=True)
    # Existing standalone deployments retain their previous launch contract.
    regular = host.render_template()["Resources"]["Host"]["Properties"]
    assert "systemctl enable --now" in regular["UserData"]["Fn::Base64"]["Fn::Sub"]
    assert "RuntimeClientGroup" not in json.dumps(regular)


def test_private_network_requires_nat_and_rejects_public_drift(monkeypatch):
    subnet = dict(
        VpcId="vpc-local",
        State="available",
        MapPublicIpOnLaunch=False,
        AvailabilityZone="us-east-1b",
    )
    route = dict(State="active", NatGatewayId="nat-private", DestinationCidrBlock="0.0.0.0/0")
    table = dict(Associations=[{"Main": True}], Routes=[route])

    def read(_, region, service, operation, params):
        assert region == "us-east-1" and service == "ec2"
        if operation == "describe-subnets":
            return {"Subnets": [subnet]}
        assert operation == "describe-route-tables"
        return {"RouteTables": [table]}

    monkeypatch.setattr(host, "aws", read)

    def verify():
        return host.subnet_evidence("test", "us-east-1", "subnet-a", private=True)

    assert verify()["VpcId"] == "vpc-local"
    for change in ({"MapPublicIpOnLaunch": True}, {"State": "pending"}):
        with monkeypatch.context() as patch:
            for key, value in change.items():
                patch.setitem(subnet, key, value)
            with pytest.raises(ValueError, match="private subnet"):
                verify()
    table["Routes"].append(
        {"State": "active", "GatewayId": "igw-public", "DestinationIpv6CidrBlock": "::/0"}
    )
    with pytest.raises(ValueError, match="private subnet"):
        verify()
    table["Routes"].clear()
    with pytest.raises(ValueError, match="private subnet"):
        verify()


@pytest.mark.parametrize("name", ["owner", "runtime-other", "admin", "runtime"])
def test_wrong_aws_secret_rejected_before_any_lookup(name):
    prefix = "arn:aws:secretsmanager:us-east-1:123456789012:secret:faraday/studio/postgres"
    secret = f"{prefix}/{name}-aBc123"
    account = "000000000000" if name == "runtime" else "123456789012"
    with pytest.raises(ValueError, match="runtime secret"):
        host.private_evidence("probe", "us-east-1", account, "subnet-a", "stack", secret)


def test_runtime_url_rejects_downgrade_override_and_migration_login(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from deploy.aws.studio.runtime_check import connection_url

    target = "db-test.abcdefgh.us-east-1.rds.amazonaws.com"
    url = (
        f"postgresql://faraday_compute:unit%2Ftest@{target}:5432/faraday_studio"
        "?sslmode=verify-full&sslrootcert=/etc/faraday/rds/us-east-1-bundle.pem&connect_timeout=7"
    )
    assert connection_url(url, target, "us-east-1") == url
    for invalid in (
        url.replace("faraday_compute", "faraday_migrator"),
        url.replace("verify-full", "require"),
        url.replace("unit%2Ftest", ""),
        url.replace("db-test", "another"),
        url.replace("faraday_studio", "postgres"),
        url.replace("rds/us-east-1", "rds/other"),
        url + "&sslmode=disable",
        url + "&hostaddr=127.0.0.1",
        url + "#fragment",
    ):
        with pytest.raises(ValueError) as exc:
            connection_url(invalid, target, "us-east-1")
        assert "unit%2Ftest" not in str(exc.value)


def test_staged_probe_is_read_only_and_checks_the_expected_volume():
    import subprocess

    script = host.staged_command("a" * 40, "b" * 64, "vol-" + "c" * 17)
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    assert "vol" + "c" * 17 in script
    assert "faraday-compute:" + "a" * 40 in script
    assert "b" * 64 in script
    assert "cloud-init status" in script
    assert "systemctl start" not in script
    assert "systemctl enable" not in script
    assert script.splitlines().count("stopped") == 2
    assert "faraday-backup.timer" in script
    assert "/usr/local/sbin/faraday-check-runtime" in script
    assert "exec 3>&1 >/dev/null 2>&1" in script
    for values in [
        ("a" * 40 + "\n", "b" * 64, "vol-" + "c" * 17),
        ("a" * 40, "b" * 64 + "'", "vol-" + "c" * 17),
        ("a" * 40, "b" * 64, "vol-1234; false"),
    ]:
        with pytest.raises(ValueError, match="Invalid source"):
            host.staged_command(*values)


def test_staging_rejects_non_private_plans_before_aws(reviewed_plan, monkeypatch):
    path, plan = reviewed_plan
    monkeypatch.setattr(host, "aws", lambda *a, **k: pytest.fail("Unexpected AWS call"))
    with pytest.raises(ValueError, match="private Studio"):
        host.verify_staged(SimpleNamespace(plan=path, confirm=plan["digest"]))
    with pytest.raises(ValueError, match="confirmation"):
        host.verify_staged(SimpleNamespace(plan=path, confirm="0" * 64))


def test_staged_check_requires_synchronous_success_and_discards_logs(monkeypatch):
    monkeypatch.setattr(host.time, "sleep", lambda _: None)

    class NotYet(Exception):
        pass

    instance = "i-" + "a" * 17
    script = host.staged_command("1" * 40, "2" * 64, "vol-" + "3" * 17)
    out = "boot\ndisk\nrelease\nstopped\nruntime\nstopped\nverified\n"
    success = dict(
        Status="Success",
        CommandId="cmd",
        InstanceId=instance,
        ResponseCode=0,
        StandardOutputContent=out,
    )
    sent = []

    def send(**kwargs):
        sent.append(kwargs)
        return dict(Command=dict(CommandId="cmd"))

    replies = [None, {"Status": "InProgress"}, success]

    def read(**kwargs):
        assert kwargs == {"CommandId": "cmd", "InstanceId": instance}
        result = replies.pop(0)
        if result is None:
            raise NotYet()
        return result

    ssm = SimpleNamespace(
        send_command=send,
        get_command_invocation=read,
        exceptions=SimpleNamespace(InvocationDoesNotExist=NotYet),
    )
    host.run_staged_check(ssm, instance, script)
    assert not replies and len(sent) == 1
    assert sent[0]["InstanceIds"] == [instance]
    assert sent[0]["Parameters"]["commands"] == [script]
    assert sent[0]["DocumentName"] == "AWS-RunShellScript"
    for override in [
        dict(
            Status="Failed",
            ResponseCode=1,
            StandardOutputContent="boot\ndisk\n",
            StandardErrorContent="sensitive text",
        ),
        dict(ResponseCode=1),
        dict(InstanceId="i-" + "4" * 17),
        dict(CommandId="other"),
        dict(StandardOutputContent="verified"),
        dict(StandardOutputContent=out + "sensitive text"),
    ]:
        replies.append({**success, **override})
        with pytest.raises(ValueError, match="verification failed") as error:
            host.run_staged_check(ssm, instance, script)
        assert "sensitive" not in str(error.value)
    replies.extend([{"Status": "InProgress"}] * 55)
    with pytest.raises(ValueError, match="timed out"):
        host.run_staged_check(ssm, instance, script)
    with pytest.raises(ValueError, match="instance"):
        host.run_staged_check(ssm, "i-1234", script)
    assert len(sent) == 8


def test_private_stage_is_distinct_from_live_and_rechecks_network(tmp_path, monkeypatch):
    import botocore.session

    body = host.render_template(private=True)
    path = tmp_path / "plan.json"
    archive = tmp_path / "source.tar.gz"
    archive.write_bytes(b"reviewed package")
    param = dict(
        SourceCommit="a" * 40,
        SourceSha256=host.file_digest(archive),
        DatabaseUrlSecret="runtime",
        SubnetId="private",
        RuntimeClientGroup="only",
    )
    plan = dict(
        format="faraday-aws-operator/1",
        account="123456789012",
        region="us-east-1",
        stack_name="test",
        parameters=param,
        database_stack="db",
        template_sha256=host.digest(body),
    )
    plan["digest"] = host.digest(plan)
    host.write(path, plan)
    host.write(tmp_path / "template.json", body)
    args = SimpleNamespace(plan=path, confirm=plan["digest"], profile="test")
    stack = {
        "StackStatus": "CREATE_COMPLETE",
        "Outputs": [
            {"OutputKey": k, "OutputValue": v}
            for k, v in {
                "SourceCommit": param["SourceCommit"],
                "InstanceId": "i-" + "b" * 17,
                "DataVolumeId": "vol-" + "c" * 17,
            }.items()
        ],
    }
    monkeypatch.setattr(host, "selected_identity", lambda *a, **k: None)
    monkeypatch.setattr(host, "read_stack", lambda *a: stack)
    evidence = dict(RuntimeClientGroup="only")
    monkeypatch.setattr(host, "private_evidence", lambda *a: (evidence, "db"))
    monkeypatch.setattr(
        botocore.session,
        "Session",
        lambda **k: SimpleNamespace(create_client=lambda *a, **k: "ssm"),
    )
    verified = []
    monkeypatch.setattr(host, "run_staged_check", lambda *a: verified.append(a))
    result = host.verify_staged(args)
    assert (
        result["state"] == "staged" and not result["cloud_ready"] and not result["operator_running"]
    )
    assert verified[0][:2] == ("ssm", "i-" + "b" * 17)
    assert param["SourceCommit"] in verified[0][2]
    evidence["RuntimeClientGroup"] = "wrong"
    with pytest.raises(ValueError, match="network"):
        host.verify_staged(args)
    stack["StackStatus"] = "CREATE_IN_PROGRESS"
    with pytest.raises(ValueError, match="provisioning"):
        host.verify_staged(args)
    assert len(verified) == 1


def test_private_backup_pairs_files_and_never_activates_a_stopped_writer():
    import subprocess

    for private in [False, True]:
        machine = host.render_template(private=private)["Resources"]["Host"]["Properties"]
        body = machine["UserData"]["Fn::Base64"]["Fn::Sub"]
        backup = body.split("<<'BACKUP'\n")[1].split("\nBACKUP\n")[0]
        subprocess.run(["bash", "-n"], input=backup, text=True, check=True)
        assert (
            backup.index("systemctl is-active --quiet")
            < backup.index("systemctl stop")
            < backup.index("trap 'systemctl start")
        )
        assert backup.index("trap - EXIT") < backup.index("aws s3 cp")
        assert ("host backup --pair-postgres" in backup) == private
        assert ("database-url:/run/database-url:ro" in backup) == private
        assert ("rds:/etc/faraday/rds:ro" in backup) == private
