"""CloudFormation for one CPU operator, with no public inbound ports."""

import json
from pathlib import Path


def ref(name):
    return {"Ref": name}


def sub(value):
    return {"Fn::Sub": value}


def arn(name):
    return {"Fn::GetAtt": [name, "Arn"]}


def template():
    return {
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


if __name__ == "__main__":
    print(json.dumps(template(), indent=2))
