"""CloudFormation for one CPU operator, with no public inbound ports."""

import json
from pathlib import Path


def ref(name):
    return {"Ref": name}


def sub(value):
    return {"Fn::Sub": value}


def arn(name):
    return {"Fn::GetAtt": [name, "Arn"]}


def template(*, private=False):
    body = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "One private-access Faraday Compute CPU operator; no GPUs or model calls.",
        "Parameters": {
            "VpcId": {"Type": "AWS::EC2::VPC::Id"},
            "SubnetId": {"Type": "AWS::EC2::Subnet::Id"},
            "AvailabilityZone": {"Type": "AWS::EC2::AvailabilityZone::Name"},
            "AmiId": {"Type": "AWS::EC2::Image::Id"},
            "SourceCommit": {"Type": "String", "AllowedPattern": "[a-f0-9]{40}"},
            "SourceSha256": {"Type": "String", "AllowedPattern": "[a-f0-9]{64}"},
            "Tenant": {"Type": "String", "AllowedPattern": "[a-z][a-z0-9-]{0,47}"},
            # An existing secret holding the runtime role's Postgres connection string.
            "DatabaseUrlSecret": {
                "Type": "String",
                "AllowedPattern": "arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+",
            },
        },
        "Resources": {
            "Artifacts": {
                "Type": "AWS::S3::Bucket",
                "DeletionPolicy": "Retain",
                "UpdateReplacePolicy": "Retain",
                "Properties": {
                    "PublicAccessBlockConfiguration": {
                        "BlockPublicAcls": True,
                        "IgnorePublicAcls": True,
                        "BlockPublicPolicy": True,
                        "RestrictPublicBuckets": True,
                    },
                    "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
                    "BucketEncryption": {
                        "ServerSideEncryptionConfiguration": [
                            {
                                "ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"},
                            }
                        ]
                    },
                    "VersioningConfiguration": {"Status": "Enabled"},
                    "LifecycleConfiguration": {
                        "Rules": [
                            {
                                "Id": "BoundBackupRetention",
                                "Status": "Enabled",
                                "Prefix": "backups/",
                                "ExpirationInDays": 30,
                                "NoncurrentVersionExpiration": {"NoncurrentDays": 7},
                                "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
                            }
                        ]
                    },
                },
            },
            "ArtifactsPolicy": {
                "Type": "AWS::S3::BucketPolicy",
                "Properties": {
                    "Bucket": ref("Artifacts"),
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Deny",
                                "Principal": "*",
                                "Action": "s3:*",
                                "Resource": [arn("Artifacts"), sub("${Artifacts.Arn}/*")],
                                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                            }
                        ],
                    },
                },
            },
            "OperatorToken": {
                "Type": "AWS::SecretsManager::Secret",
                "DeletionPolicy": "Retain",
                "UpdateReplacePolicy": "Retain",
                "Properties": {
                    "Description": "Faraday operator token; retrieve into a private file only.",
                    "GenerateSecretString": {"PasswordLength": 64, "ExcludePunctuation": True},
                },
            },
            "HostRole": {
                "Type": "AWS::IAM::Role",
                "Properties": {
                    "AssumeRolePolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Principal": {"Service": "ec2.amazonaws.com"},
                                "Action": "sts:AssumeRole",
                            }
                        ],
                    },
                    "ManagedPolicyArns": [
                        sub("arn:${AWS::Partition}:iam::aws:policy/AmazonSSMManagedInstanceCore")
                    ],
                    "Policies": [
                        {
                            "PolicyName": "OperatorBootstrapAndBackup",
                            "PolicyDocument": {
                                "Version": "2012-10-17",
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Action": "secretsmanager:GetSecretValue",
                                        "Resource": [
                                            ref("OperatorToken"),
                                            ref("DatabaseUrlSecret"),
                                        ],
                                    },
                                    {
                                        "Effect": "Allow",
                                        "Action": "s3:GetObject",
                                        "Resource": sub(
                                            "${Artifacts.Arn}/releases/${SourceCommit}.tar.gz"
                                        ),
                                    },
                                    {
                                        "Effect": "Allow",
                                        "Action": ["s3:PutObject", "s3:AbortMultipartUpload"],
                                        "Resource": sub("${Artifacts.Arn}/backups/*"),
                                    },
                                ],
                            },
                        }
                    ],
                },
            },
            "HostProfile": {
                "Type": "AWS::IAM::InstanceProfile",
                "Properties": {
                    "Roles": [ref("HostRole")],
                },
            },
            "HostSecurityGroup": {
                "Type": "AWS::EC2::SecurityGroup",
                "Properties": {
                    "GroupDescription": "No inbound ports; use authenticated SSM sessions",
                    "VpcId": ref("VpcId"),
                    "SecurityGroupIngress": [],
                    "SecurityGroupEgress": [
                        {
                            "IpProtocol": "tcp",
                            "FromPort": 443,
                            "ToPort": 443,
                            "CidrIp": "0.0.0.0/0",
                        },
                        # Postgres over TLS; Neon endpoints have no fixed addresses.
                        {
                            "IpProtocol": "tcp",
                            "FromPort": 5432,
                            "ToPort": 5432,
                            "CidrIp": "0.0.0.0/0",
                        },
                    ],
                },
            },
            "DataVolume": {
                "Type": "AWS::EC2::Volume",
                "DeletionPolicy": "Retain",
                "UpdateReplacePolicy": "Retain",
                "Properties": {
                    "AvailabilityZone": ref("AvailabilityZone"),
                    "Size": 20,
                    "VolumeType": "gp3",
                    "Encrypted": True,
                    "Tags": [{"Key": "Name", "Value": sub("${AWS::StackName}-data")}],
                },
            },
            "Host": {
                "Type": "AWS::EC2::Instance",
                "DependsOn": "ArtifactsPolicy",
                "Properties": {
                    "InstanceType": "t3.small",
                    "ImageId": ref("AmiId"),
                    "IamInstanceProfile": ref("HostProfile"),
                    "CreditSpecification": {"CPUCredits": "standard"},
                    "MetadataOptions": {"HttpTokens": "required", "HttpPutResponseHopLimit": 1},
                    "NetworkInterfaces": [
                        {
                            "DeviceIndex": "0",
                            "SubnetId": ref("SubnetId"),
                            "AssociatePublicIpAddress": True,
                            "GroupSet": [ref("HostSecurityGroup")],
                        }
                    ],
                    "BlockDeviceMappings": [
                        {
                            "DeviceName": "/dev/xvda",
                            "Ebs": {
                                "Encrypted": True,
                                "VolumeSize": 20,
                                "VolumeType": "gp3",
                                "DeleteOnTermination": True,
                            },
                        }
                    ],
                    "Tags": [{"Key": "Name", "Value": sub("${AWS::StackName}-operator")}],
                    "UserData": {
                        "Fn::Base64": sub(Path(__file__).with_name("bootstrap.sh").read_text())
                    },
                },
            },
            "DataAttachment": {
                "Type": "AWS::EC2::VolumeAttachment",
                "Properties": {
                    "Device": "/dev/sdf",
                    "InstanceId": ref("Host"),
                    "VolumeId": ref("DataVolume"),
                },
            },
        },
        "Outputs": {
            "InstanceId": {"Value": ref("Host")},
            "ArtifactsBucket": {"Value": ref("Artifacts")},
            "DataVolumeId": {"Value": ref("DataVolume")},
            "OperatorSecretArn": {"Value": ref("OperatorToken")},
            "SourceCommit": {"Value": ref("SourceCommit")},
            "Region": {"Value": ref("AWS::Region")},
        },
    }

    if private:
        private_runtime(body)
    return body


def private_runtime(body):
    """Stage an isolated operator. Starting a second writer is a separate cutover step."""
    body["Parameters"].update(
        RuntimeClientGroup={"Type": "AWS::EC2::SecurityGroup::Id"},
        DatabaseHost={"Type": "String", "AllowedPattern": r"[a-z0-9.-]+\.rds\.amazonaws\.com"},
        BundleSha256={"Type": "String", "AllowedPattern": "[a-f0-9]{64}"},
    )
    resources = body["Resources"]
    # Only the dedicated client group provides database egress.
    security = resources["HostSecurityGroup"]["Properties"]
    security["SecurityGroupEgress"] = [
        rule for rule in security["SecurityGroupEgress"] if rule["FromPort"] == 443
    ]
    instance = resources["Host"]["Properties"]
    instance["InstanceType"] = "t3a.small"
    interface = instance["NetworkInterfaces"][0]
    interface["AssociatePublicIpAddress"] = False
    interface["GroupSet"].append(ref("RuntimeClientGroup"))
    script = instance["UserData"]["Fn::Base64"]["Fn::Sub"]
    start = "systemctl enable --now faraday-compute faraday-backup.timer"
    if script.count(start) != 1 or script.count("# RDS_PREFLIGHT") != 1:
        raise ValueError("Review the private bootstrap before preparing this host")
    preflight = Path(__file__).with_name("studio").joinpath("runtime-check.sh").read_text()
    script = script.replace("# RDS_PREFLIGHT", preflight).replace(
        start, "/usr/local/sbin/faraday-check-runtime"
    )
    backup = "'faraday-compute:${SourceCommit}' host backup "
    if script.count(backup) != 1:
        raise ValueError("Review the private backup command before preparing this host")
    script = script.replace(
        backup,
        "-e AWS_EC2_METADATA_DISABLED=true "
        "-e FARADAY_DATABASE_URL_FILE=/run/database-url "
        "-v /etc/faraday-compute/database-url:/run/database-url:ro "
        "-v /etc/faraday-compute/rds:/etc/faraday/rds:ro " + backup + "--pair-postgres ",
    )
    instance["UserData"] = {"Fn::Base64": sub(script)}


if __name__ == "__main__":
    print(json.dumps(template(), indent=2))
