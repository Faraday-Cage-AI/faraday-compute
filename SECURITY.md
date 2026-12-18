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
- Learning state binds to one tenant; corrections require exact-digest review and explicit scope.
- Context activation requires passing, digest-bound customer-labeled HTTP evidence. Synthetic
  fixtures cannot activate guidance. Reports are written by the operator runner, not uploaded by API.
- Portable exports use new owner-only directories and carry integrity hashes. API keys remain
  environment-only; comparison reports do not include raw requests, answers or credentials.
- Inference destinations and credential-variable names are registered only through the host CLI.
  The API accepts registered aliases, never arbitrary dispatch URLs. Durable request reservations
  enforce lifetime attempt and local concurrency limits; duplicate IDs cannot dispatch twice.
  Inference records omit conversation text and provider error bodies. Failed/unknown calls consume
  allowance; missing usage is unknown. No automatic retries, redirect following or environment proxies.
- Interactive inference requires a one-time binding to an immutable USD budget. Request and money
  reservations are atomic across processes sharing the store. Unknown costs retain holds; estimates
  above a hold pause dispatch. Charge reconciliation requires a final request, evidence reference and
  current revision, and appends prior/new amounts to the audit trail. Evidence is operator-provided,
  not independently verified. Separate installations, training/evals and outside API calls are excluded.

## Limits to preserve

The operator is trusted and can supply images. A single API token does not separate requesters
from approvers. The Postgres audit trail can be edited by someone with database owner access; it is not
cryptographically tamper-proof. Kubeconfig context names can be repointed by their owner.
Reviewer names and customer-data labels are operator assertions, not verified identities or evidence
provenance. Context scope must come from trusted application records. Lessons are model guidance,
not a policy enforcement mechanism. Offline exports and application caches need explicit refresh
after policy changes; service-side withdrawal cannot revoke them.

NetworkPolicies require an enforcing CNI and do not replace VPC controls, private registry access,
node hardening or cloud metadata protections. Images are pinned but not signature-verified.
Raw weights on a PVC are not yet bound to a signed artifact digest. CUDA/image compatibility and
GPU isolation need customer-cluster qualification. The starter uses in-cluster HTTP; apply the
customer's TLS/service-mesh requirements before production use.

No secrets, customer datasets, kubeconfigs, cloud credentials or real model weights belong in
this public repository. Local state belongs in `.faraday/` or an external protected directory.
API error messages may contain Kubernetes resource names; protect access and downstream logs.
The shared operator token also permits inference against registered endpoints, even with Kubernetes
apply disabled. That token can also create budgets, bind unbound endpoints and reconcile charges;
it must not be given to untrusted application users. Local budget admission is not a provider billing
cap. Reserved calls may cost more than their holds; pausing does not cancel them. IAM inference verifies the configured
AWS account for every credential snapshot. Private mode requires matching endpoint metadata, DNS and
a reviewed policy digest, then pins TLS to an endpoint ENI; it never falls back to the public route.
Readiness is a point-in-time runtime observation, not proof of effective invoke permissions or complete
deployment isolation. Credential-chain configuration remains trusted host configuration. Provider
retention, live deployment qualification, scoped application credentials and metadata expiry remain
separate work. [AWS access boundaries](docs/aws-access.md).

Workflow environment imports contain explicitly reviewed task content and reference answers.
The operator token can export all partitions; recorded principals do not provide per-user access control.
Redact before import and use customer-controlled storage/retention. Replay never executes uploaded
code or live tool calls. Unrecorded actions are coverage gaps. Only separately approved benchmark
runs transmit task context and revealed observations to registered inference destinations.
