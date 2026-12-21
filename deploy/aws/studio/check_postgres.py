"""Read-only checks for the private Studio Postgres CloudFormation stack."""

import argparse
import sys
from datetime import UTC, datetime, timedelta

from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import get_session


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_subnets(vpc, subnets, tables):
    require(
        len(subnets) == 2 and len({s["AvailabilityZone"] for s in subnets}) == 2,
        "Select two subnets in separate availability zones.",
    )
    routes = {}
    for table in tables:
        if table["VpcId"] != vpc:
            continue
        for link in table["Associations"]:
            if link.get("Main"):
                routes[None] = table
            elif "SubnetId" in link:
                routes[link["SubnetId"]] = table
    for subnet in subnets:
        require(
            subnet["VpcId"] == vpc
            and subnet["State"] == "available"
            and not subnet["MapPublicIpOnLaunch"],
            "Expected a private subnet in the Studio VPC.",
        )
        table = routes.get(subnet["SubnetId"], routes.get(None))
        require(
            table
            and table["Routes"]
            and all(
                route["State"] == "active" and not route.get("GatewayId", "").startswith("igw-")
                for route in table["Routes"]
            ),
            "Missing, inactive or public subnet route.",
        )


def _peers(rules):
    peers = set()
    for rule in rules:
        require(
            rule["IpProtocol"] == "tcp"
            and rule.get("FromPort") == rule.get("ToPort") == 5432
            and rule.get("UserIdGroupPairs")
            and not any(rule.get(k) for k in ("IpRanges", "Ipv6Ranges", "PrefixListIds")),
            "Database traffic must use security group references on TCP 5432 only.",
        )
        peers.update(pair["GroupId"] for pair in rule["UserIdGroupPairs"])
    return peers


def check_groups(vpc, groups, db_group, clients):
    require(
        len(clients) == 2 and db_group not in clients, "Expected three distinct security groups."
    )
    by_id = {g["GroupId"]: g for g in groups}
    require(set(by_id) == clients | {db_group}, "Missing or unexpected security groups.")
    require(all(g["VpcId"] == vpc for g in groups), "Security group outside Studio VPC.")
    db = by_id[db_group]
    require(_peers(db["IpPermissions"]) == clients, "Unexpected database clients.")
    for rule in db["IpPermissionsEgress"]:
        require(
            [r["CidrIp"] for r in rule.get("IpRanges", [])] == ["127.0.0.1/32"]
            and not any(rule.get(k) for k in ("Ipv6Ranges", "PrefixListIds", "UserIdGroupPairs")),
            "Unexpected database egress.",
        )
    for group in clients:
        require(
            not by_id[group]["IpPermissions"]
            and _peers(by_id[group]["IpPermissionsEgress"]) == {db_group},
            "Unexpected client traffic rules.",
        )


def check_instance(db, vpc, subnets, group, parameters, now):
    require(
        db["DBInstanceStatus"] == "available"
        and db["Engine"] == "postgres"
        and db["EngineVersion"].startswith("17.")
        and db["DBName"] == "faraday_studio"
        and db["Endpoint"]["Port"] == 5432
        and not db.get("PendingModifiedValues"),
        "Database is not ready or has pending changes.",
    )
    require(
        db["DBInstanceClass"] == "db.t4g.small"
        and db["StorageType"] == "gp3"
        and db["AllocatedStorage"] == 20
        and not db.get("MaxAllocatedStorage"),
        "Database size changed. Recheck the cost estimate.",
    )
    require(
        db["MultiAZ"]
        and db.get("SecondaryAvailabilityZone")
        and {db["AvailabilityZone"], db["SecondaryAvailabilityZone"]}
        == {s["AvailabilityZone"] for s in subnets},
        "Multi-AZ standby is not ready.",
    )
    network = db["DBSubnetGroup"]
    require(
        not db["PubliclyAccessible"]
        and network["VpcId"] == vpc
        and {s["SubnetIdentifier"] for s in network["Subnets"]} == {s["SubnetId"] for s in subnets}
        and db["VpcSecurityGroups"] == [{"VpcSecurityGroupId": group, "Status": "active"}],
        "Database networking differs from the approved groups or subnets.",
    )
    require(
        db["StorageEncrypted"]
        and db["DeletionProtection"]
        and db["CopyTagsToSnapshot"]
        and db["AutoMinorVersionUpgrade"]
        and db.get("MasterUserSecret", {}).get("SecretStatus") == "active"
        and db["DBParameterGroups"]
        == [{"DBParameterGroupName": parameters, "ParameterApplyStatus": "in-sync"}],
        "Database protections, master secret or parameter group are not ready.",
    )
    require(
        db["BackupRetentionPeriod"] >= 7
        and db.get("LatestRestorableTime")
        and timedelta(0) <= now - db["LatestRestorableTime"] <= timedelta(minutes=30),
        "Missing or stale point-in-time restore window.",
    )


def verify(session, stack, account, vpc, subnet_ids, *, runtime=False):
    require(
        session.create_client("sts").get_caller_identity()["Account"] == account,
        "Unexpected AWS account.",
    )
    ec2 = session.create_client("ec2")
    for attr, key in (
        ("enableDnsSupport", "EnableDnsSupport"),
        ("enableDnsHostnames", "EnableDnsHostnames"),
    ):
        require(
            ec2.describe_vpc_attribute(VpcId=vpc, Attribute=attr)[key]["Value"], "VPC DNS disabled."
        )
    subnets = ec2.describe_subnets(SubnetIds=subnet_ids)["Subnets"]
    pages = ec2.get_paginator("describe_route_tables").paginate(
        Filters=[{"Name": "vpc-id", "Values": [vpc]}]
    )
    check_subnets(vpc, subnets, [t for page in pages for t in page["RouteTables"]])
    if not stack:
        require(all(s["AvailableIpAddressCount"] >= 16 for s in subnets), "Low subnet capacity.")
        return "Private subnet and DNS checks passed."
    cfn = session.create_client("cloudformation")
    data = cfn.describe_stacks(StackName=stack)["Stacks"][0]
    require(data["StackStatus"] in ("CREATE_COMPLETE", "UPDATE_COMPLETE"), "Stack is not ready.")
    resources = {
        item["LogicalResourceId"]: item["PhysicalResourceId"]
        for item in cfn.list_stack_resources(StackName=data["StackId"])["StackResourceSummaries"]
    }
    group = resources["DatabaseAccess"]
    clients = {resources["StudioClients"], resources["MigrationClients"]}
    groups = ec2.describe_security_groups(GroupIds=[group, *sorted(clients)])["SecurityGroups"]
    check_groups(vpc, groups, group, clients)
    rds = session.create_client("rds")
    instance = resources["StudioDatabase"]
    db = rds.describe_db_instances(DBInstanceIdentifier=instance)["DBInstances"][0]
    params = resources["PostgresSettings"]
    now = datetime.now(UTC)
    check_instance(db, vpc, subnets, group, params, now)
    tls = rds.describe_db_parameters(
        DBParameterGroupName=params,
        Filters=[{"Name": "parameter-name", "Values": ["rds.force_ssl"]}],
    )["Parameters"]
    require(
        any(p["ParameterName"] == "rds.force_ssl" and p.get("ParameterValue") == "1" for p in tls),
        "Postgres must require TLS.",
    )
    backups = rds.get_paginator("describe_db_snapshots").paginate(
        DBInstanceIdentifier=instance, SnapshotType="automated"
    )
    require(
        any(
            s["Status"] == "available"
            and s["Encrypted"]
            and s["DbiResourceId"] == db["DbiResourceId"]
            and timedelta(0) <= now - s["SnapshotCreateTime"] < timedelta(hours=48)
            for page in backups
            for s in page["DBSnapshots"]
        ),
        "No recent encrypted automated snapshot for this instance.",
    )
    if runtime:
        require(db["Endpoint"]["Port"] == 5432, "Unexpected database port.")
        return {
            "RuntimeClientGroup": resources["StudioClients"],
            "DatabaseHost": db["Endpoint"]["Address"],
        }
    return "Database, network and backup checks passed. Verify runtime access separately."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--vpc", required=True)
    parser.add_argument("--subnets", nargs=2, required=True)
    parser.add_argument("--stack", help="Include deployed database checks")
    args = parser.parse_args()
    session = get_session()
    session.set_config_variable("region", args.region)
    try:
        print(verify(session, args.stack, args.account, args.vpc, args.subnets))
    except ValueError as error:
        sys.exit(str(error))
    except (BotoCoreError, ClientError, KeyError, IndexError) as error:
        sys.exit(f"Could not verify AWS database configuration ({type(error).__name__}).")


if __name__ == "__main__":
    main()
