"""The AWS database gate must reject partial provisioning and drift."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def checks(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.studio import check_postgres

    return check_postgres


@pytest.fixture
def subnets():
    return [
        dict(
            VpcId="studio",
            State="available",
            SubnetId=key,
            AvailabilityZone=key,
            MapPublicIpOnLaunch=False,
        )
        for key in ("a", "b")
    ]


def test_template_guardrails():
    class CloudFormation(yaml.SafeLoader):
        pass

    CloudFormation.add_multi_constructor(
        "!",
        lambda loader, tag, node: {
            tag: loader.construct_scalar(node)
            if isinstance(node, yaml.ScalarNode)
            else loader.construct_sequence(node)
        },
    )
    path = Path(__file__).resolve().parents[1] / "deploy/aws/studio/postgres.yaml"
    resources = yaml.load(path.read_text(), Loader=CloudFormation)["Resources"]
    instance = resources["StudioDatabase"]
    assert instance["DeletionPolicy"] == instance["UpdateReplacePolicy"] == "Snapshot"
    config = instance["Properties"]
    assert config["DBInstanceClass"] == "db.t4g.small"
    assert config["AllocatedStorage"] == "20" and "MaxAllocatedStorage" not in config
    assert config["StorageEncrypted"] and config["MultiAZ"] and config["DeletionProtection"]
    assert config["BackupRetentionPeriod"] >= 7 and not config["PubliclyAccessible"]
    assert config["ManageMasterUserPassword"] and "MasterUserPassword" not in config
    assert config["VPCSecurityGroups"] == [{"GetAtt": "DatabaseAccess.GroupId"}]
    assert resources["PostgresSettings"]["Properties"]["Parameters"]["rds.force_ssl"] == "1"
    assert "SecurityGroupIngress" not in resources["DatabaseAccess"]["Properties"]
    for name in ("Studio", "Migration"):
        rule = resources[name + "Access"]["Properties"]
        assert rule["SourceSecurityGroupId"] == {"GetAtt": name + "Clients.GroupId"}
        assert rule["GroupId"] == {"GetAtt": "DatabaseAccess.GroupId"}
        assert rule["IpProtocol"] == "tcp" and rule["FromPort"] == rule["ToPort"] == 5432


def test_check_main_and_explicit_routes(checks, subnets):
    main = dict(
        VpcId="studio",
        Associations=[dict(Main=True)],
        Routes=[dict(State="active", GatewayId="local")],
    )
    private = dict(
        VpcId="studio",
        Associations=[dict(SubnetId="a")],
        Routes=[dict(State="active", NatGatewayId="nat-1")],
    )
    checks.check_subnets("studio", subnets, [private, main])
    for table in [main, private]:
        table["Routes"].append(
            dict(State="active", GatewayId="igw-123", DestinationIpv6CidrBlock="::/0")
        )
        with pytest.raises(ValueError, match="public subnet"):
            checks.check_subnets("studio", subnets, [private, main])
        table["Routes"].pop()
    with pytest.raises(ValueError, match="Missing"):
        checks.check_subnets("studio", subnets, [private])
    subnets[0]["AvailabilityZone"] = subnets[1]["AvailabilityZone"]
    with pytest.raises(ValueError, match="separate"):
        checks.check_subnets("studio", subnets, [private, main])


@pytest.fixture
def groups():
    def pg(*peers):
        return dict(
            IpProtocol="tcp",
            FromPort=5432,
            ToPort=5432,
            UserIdGroupPairs=[dict(GroupId=x) for x in peers],
        )

    return [
        dict(
            VpcId="studio",
            GroupId="db",
            IpPermissions=[pg("app", "import")],
            IpPermissionsEgress=[dict(IpProtocol="-1", IpRanges=[dict(CidrIp="127.0.0.1/32")])],
        ),
        *(
            dict(VpcId="studio", GroupId=g, IpPermissions=[], IpPermissionsEgress=[pg("db")])
            for g in ("app", "import")
        ),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"IpRanges": [{"CidrIp": "0.0.0.0/0"}]},
        {"Ipv6Ranges": [{"CidrIpv6": "::/0"}]},
        {"PrefixListIds": [{"PrefixListId": "pl-other"}]},
        {"ToPort": 5433},
        {"UserIdGroupPairs": [{"GroupId": g} for g in ("app", "import", "shared-node")]},
    ],
)
def test_exact_client_permissions(checks, groups, change):
    checks.check_groups("studio", groups, "db", {"app", "import"})
    groups[0]["IpPermissions"][0].update(change)
    with pytest.raises(ValueError):
        checks.check_groups("studio", groups, "db", {"app", "import"})


def test_no_unrelated_client_egress(checks, groups):
    groups[2]["IpPermissionsEgress"].append(
        dict(IpProtocol="-1", IpRanges=[dict(CidrIp="0.0.0.0/0")])
    )
    with pytest.raises(ValueError):
        checks.check_groups("studio", groups, "db", {"app", "import"})


@pytest.mark.parametrize(
    "change",
    [
        {"MultiAZ": False},
        {"SecondaryAvailabilityZone": "a"},
        {"PubliclyAccessible": True},
        {"BackupRetentionPeriod": 1},
        {"StorageEncrypted": False},
        {"MaxAllocatedStorage": 200},
        {"DeletionProtection": False},
        {"MasterUserSecret": {"SecretStatus": "impaired"}},
        {"PendingModifiedValues": {"MultiAZ": True}},
        {"DBInstanceStatus": "modifying"},
        {
            "DBParameterGroups": [
                dict(DBParameterGroupName="pg", ParameterApplyStatus="pending-reboot")
            ]
        },
        {"LatestRestorableTime": None},
        {"LatestRestorableTime": datetime(2026, 1, 1, tzinfo=UTC)},
    ],
)
def test_refuse_incomplete_or_unsafe_instance(checks, subnets, change):
    now = datetime(2026, 1, 2, tzinfo=UTC)
    db = dict(
        DBInstanceStatus="available",
        Engine="postgres",
        EngineVersion="17.9",
        DBName="faraday_studio",
        Endpoint={"Port": 5432},
        DBInstanceClass="db.t4g.small",
        StorageType="gp3",
        AllocatedStorage=20,
        MultiAZ=True,
        AvailabilityZone="a",
        SecondaryAvailabilityZone="b",
        PubliclyAccessible=False,
        DBSubnetGroup=dict(
            VpcId="studio", Subnets=[dict(SubnetIdentifier=s["SubnetId"]) for s in subnets]
        ),
        VpcSecurityGroups=[dict(VpcSecurityGroupId="db", Status="active")],
        StorageEncrypted=True,
        DeletionProtection=True,
        CopyTagsToSnapshot=True,
        AutoMinorVersionUpgrade=True,
        MasterUserSecret={"SecretStatus": "active"},
        DBParameterGroups=[dict(DBParameterGroupName="pg", ParameterApplyStatus="in-sync")],
        BackupRetentionPeriod=7,
        LatestRestorableTime=now - timedelta(minutes=6),
    )
    checks.check_instance(db, "studio", subnets, "db", "pg", now)
    db.update(change)
    with pytest.raises(ValueError):
        checks.check_instance(db, "studio", subnets, "db", "pg", now)
