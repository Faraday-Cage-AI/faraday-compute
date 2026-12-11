# AWS identity and private inference

Per Datta, product chat, 7 December 2026: AWS first, easy setup, with the VPC connection allowed later.
FC-29 adds host IAM authentication and explicit read-only checks. It does not bootstrap an AWS account,
create a VPC/EKS cluster, attach a role, accept model agreements or make a paid test request.

## Review before granting access

Studio's endpoint review downloads both `endpoint.json` and `aws-access-plan.json`. The CLI can print
the same proposal after local registration: `faraday inference access-plan NAME`. Local registration
and plan generation do not contact AWS. Review the selected account, region, foundation model, workload
principal, network destination and existing effective permissions. A proposed Allow does not remove
broader permissions already granted by other policies.

The default runtime proposal permits only `bedrock:InvokeModel` on the exact regional foundation-model ARN.
For models requiring a geographic inference profile, use the explicit
[Converse connection](aws-inference.md). Its proposal names the exact profile and
every destination model ARN, restricting those models to invocation through that profile.
Private mode adds `aws:SourceVpce`. Readiness separately needs `bedrock:GetFoundationModel`
on that exact model ARN, `bedrock:GetFoundationModelAvailability` and, for private mode,
`ec2:DescribeVpcEndpoints` and `ec2:DescribeNetworkInterfaces`. The availability and EC2 read actions
require `Resource: "*"`; the proposal restricts the requested region. STS identity lookup does not need
an identity-policy Allow. Check SCPs, boundaries, session policies and endpoint policies separately.
The tool does not simulate effective permissions. [AWS authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_bedrock.html).

Availability responses can omit a model's `:0` revision. Faraday also checks the model catalog
for the exact configured ID, regional ARN and on-demand support before a paid request. It does
not rewrite the invocation model or silently select an inference profile. Existing workload roles need
the additional scoped `GetFoundationModel` read permission. Readiness does not accept a model
agreement or establish Chat Completions compatibility; use a bounded qualification request.

The GPT OSS models can return a leading `<reasoning>...</reasoning>` block. Faraday removes
that prefix from assistant content, including across streaming chunks, for the two exact
Bedrock GPT OSS model IDs. Answer text and provider-reported token totals remain unchanged.
An incomplete prefix fails instead of exposing it or counting it as a completed answer.
Other providers and models keep their original content. This format is documented for
InvokeModel and was also observed on the regional Chat Completions route during the
10 December 2026 pilot. [AWS response format](https://docs.aws.amazon.com/bedrock/latest/userguide/model-parameters-openai.html).

For PrivateLink, review the actual endpoint policy before registering its canonical JSON SHA-256.
The downloadable proposal limits invocation to the selected model and account. Narrow its principal
to the workload role as appropriate. The observed policy hash can be obtained by `check-aws` without
an inference request. A digest match records that review; it does not establish that invocation is
authorized. Unknown or changed policies block private dispatch.

## Laptop and EKS credentials

For a laptop, configure a named AWS profile outside Faraday and complete the normal AWS SSO sign-in.
Set `aws.profile` to its name. Faraday never asks for an access key, secret key or session token in
Studio. For workloads, leave the profile unset and use the SDK credential chain. Temporary credentials
are refreshed by the SDK and frozen for each account check/signature pair. No account-check cache
survives a change of credentials. [AWS credential chain](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html).

On EKS, use a dedicated Kubernetes service account for the Faraday process that dispatches Bedrock
requests. Associate it with a dedicated IAM role using EKS Pod Identity or IRSA. The deployment must
name that service account. Review trust for the exact cluster, namespace and service account; do not
copy a trust policy with broad wildcard subjects. Pod Identity needs its agent and an AWS association;
IRSA needs the cluster's OIDC trust and projected web-identity token. Restrict access to node IMDS and
remove static AWS credential environment variables so they cannot supersede the intended workload role.
Service-account credentials are for the application; Kubernetes RBAC and the control plane's authority
to create workloads are separate permissions. [Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-id-association.html),
[IRSA](https://docs.aws.amazon.com/eks/latest/userguide/iam-roles-for-service-accounts.html).

## Artifacts and images are separate boundaries

Bedrock inference needs no S3, KMS or ECR access. For later owned-weight training/serving on EKS, review
these permissions separately before adding them:

| Workload | Scope to review |
| --- | --- |
| Dataset/artifact reader | `s3:GetObject` on the approved bucket prefix; `s3:ListBucket` only if needed, limited by `s3:prefix`; required KMS decrypt permission on the exact key |
| Training artifact writer | `s3:PutObject` on its output prefix, and only required multipart/KMS actions; no bucket-wide delete permission |
| Image pull | Node/Fargate image-pull identity, exact ECR repositories and read actions; ECR authorization-token permission is separate and requires `*` |
| Image publisher | CI identity with push permission to the exact repository; do not give this to model-serving pods |
| Kubernetes operator | Explicit namespace/context and existing plan approval gates; workload IAM does not grant cluster administration |

Existing manifests mount read-only weights and isolate training/evaluation/inference namespaces.
They do not automatically wire an artifact bucket, image registry, service-account association or IAM
grants. Keep datasets, weights, keys and kubeconfigs out of the public repository.

## Private network evidence

The runtime check verifies the endpoint's account, VPC, service, state and private-DNS setting. DNS on
the operator host must resolve only to that endpoint's ENI addresses. A certificate-verified TLS
handshake establishes reachability. Dispatch repeats metadata/DNS/policy checks and connects to a
verified address with the AWS hostname retained for TLS and SigV4. There is no public fallback.

The host still needs approved access to STS, Bedrock control plane, EC2 and its credential provider.
Use their own private endpoints/routing if the environment requires them. Endpoint security groups must
allow TCP 443 from the workload. This release observes runtime TLS, not all security-group rules,
CloudTrail delivery, network-flow logs or complete account isolation. Bedrock PrivateLink does not
transfer ownership of managed model weights. [AWS PrivateLink](https://docs.aws.amazon.com/bedrock/latest/userguide/vpc-interface-endpoints.html).

## Live qualification still required

Before a real smoke test, record the authorized AWS account, region, model, synthetic input scope,
request/output ceiling and small spending limit. Check identity and readiness first. Observe the
runtime route, effective invocation permission, returned usage and provider billing. An actual
private VPC/EKS install, GPU training run, rollback and restore remain separate qualification work.
