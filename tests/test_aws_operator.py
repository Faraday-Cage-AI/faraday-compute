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
