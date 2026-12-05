# Security model

Faraday Compute is an early operator tool, not a production-certified shared service. Use one
installation per customer with private network access and customer-controlled credentials.
Report vulnerabilities through the repository's private security reporting feature when enabled;
otherwise contact the maintainers privately without posting credentials or customer data in issues.

## Controls implemented

- Operational API routes require a random bearer token of at least 32 characters; loopback bind by default.
- Workload specs reject unknown fields, unpinned images and unbounded resource/job parameters.
- Apply requires an exact reviewed digest, explicit cluster context, enabled writes and prepared resources.
- Dedicated plan namespaces enforce restricted Pod Security and resource quotas.
- Non-root containers, read-only root filesystems, dropped capabilities, RuntimeDefault seccomp,
  and no automatically mounted Kubernetes token.
- Training and serving have default-deny egress. Evaluation allows the specified model namespace
  on TCP 8000 and configured cluster DNS. Model ingress requires both tenant namespace and Pod labels.
- Datasets are content-hashed and verified. Secrets are references, not embedded values.
- Jobs have deadlines, no automatic workload retries, and completed-job TTL. Apply retries cannot
  rerun a submitted job. Namespace deletion checks plan ownership.

## Limits to preserve

The operator is trusted and can supply images. A single API token does not separate requesters
from approvers. The SQLite audit trail can be edited by someone with filesystem access; it is not
cryptographically tamper-proof. Kubeconfig context names can be repointed by their owner.

NetworkPolicies require an enforcing CNI and do not replace VPC controls, private registry access,
node hardening or cloud metadata protections. Images are pinned but not signature-verified.
Raw weights on a PVC are not yet bound to a signed artifact digest. CUDA/image compatibility and
GPU isolation need customer-cluster qualification. The starter uses in-cluster HTTP; apply the
customer's TLS/service-mesh requirements before production use.

No secrets, customer datasets, kubeconfigs, cloud credentials or real model weights belong in
this public repository. Local state belongs in `.faraday/` or an external protected directory.
API error messages may contain Kubernetes resource names; protect access and downstream logs.
