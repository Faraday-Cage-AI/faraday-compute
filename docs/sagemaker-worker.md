# Serve a trained artifact on SageMaker

`faraday_compute.sagemaker_worker` implements SageMaker's `/ping` and
`/invocations` contract using the same verified-artifact runtime as managed
Kubernetes inference. It accepts non-streaming, deterministic text completions.
It requires exactly one CUDA GPU and does not silently fall back to CPU.

This is the model worker. It does not enable the managed training controller,
allocate instances, approve model quality, or stop AWS billing. The provisioning
service must reserve the complete lifecycle cost, arm independent deletion before
creating an endpoint, and reconcile resource absence before releasing its hold.

## Image and artifact

Build `deploy/training.Dockerfile` from the reviewed source and publish its digest.
Use that immutable image as `TRAINING_IMAGE` when building
`deploy/sagemaker.Dockerfile` from the same source. Do not mix dependency locks or
reuse an unqualified driver/runtime combination.

The private model archive contains `run/training-artifact.json`, `run/adapter/`
and `run/merged/`. Preserve the exact file bytes and artifact digest. Every file
and parent directory must be readable/traversable by UID 10000; for example,
use files 0444 and directories 0555 in the archive. SageMaker mounts the extracted
artifact read-only. Never attempt to fix permissions after model loading.

Set these operator-owned model environment values:

- `FARADAY_ARTIFACT_SHA256`: the previously verified training artifact digest,
  independently of the S3 archive's contents.
- `FARADAY_SERVING_LIMITS`: serialized `ServingLimits`, with the model name,
  absolute `expires_at` timestamp, request/input/output limits, and a generation
  timeout of at most 25 seconds. The lease must be unexpired and at most one day.

The fixed entrypoint checks for credential material and installs the Linux x86_64
socket restriction before importing the model runtime. It drops root privileges
and verifies no effective capabilities remain. Model threads and subprocesses
inherit the restriction. This supplements `EnableNetworkIsolation=true`; it is
not a replacement for container, IAM or filesystem isolation. Never mount cloud
credentials or the operator state volume into this worker.

The artifact and adapter bytes are verified before and after loading. Startup
logs record the artifact hash, GPU, request limit and expiry without prompts or
credential values. Invalid requests and generation exceptions return generic
errors. Access logging and interactive API docs are disabled.

CUDA 13 creates an `AF_UNIX` / `SOCK_SEQPACKET` socket during initialization.
The original policy denied that creation, causing CUDA error 304 on the AWS L4
qualification worker. Policy `linux-x86_64-v2` permits creating this local socket
type, including its close-on-exec/nonblocking flags. It still denies connecting
any socket, `sendmsg`, addressed `sendto`, UDP, raw sockets and foreign-process
access. IPv4 and IPv6 remain TCP-only for the inference listener.

Native Linux CI checks this boundary both as an ordinary user and after the
root-to-UID-10000 transition used by SageMaker. A reachable Unix socket is the
negative control: creation must succeed while connecting must return `EPERM`.
Threads and child processes must inherit the restrictions, and inbound HTTP must
still work. These tests do not replace an actual GPU initialization and completion.

## AWS contract and limits

SageMaker supplies `serve` to the entrypoint and performs IAM authentication at
its runtime API. This image deliberately has no public bearer-token API; do not
expose its container port directly outside SageMaker. Keep the Faraday gateway's
durable request accounting, deployment digest review and evaluation gate in front
of invocation. The worker's in-memory request counter resets after restart.

Use a GPU-compatible inference AMI and bound capacity provisioning, model
download, container startup and serving independently. An ordered instance pool
can try compatible GPU types without allocating one instance of each type. A
pool improves placement options; quota alone does not guarantee capacity.

The worker exits when its lease expires and gives accepted requests up to 28
seconds during shutdown. Neither exit nor a failed health check deletes the
SageMaker endpoint. Independent deletion must survive the operator going away
and retry if AWS rejects deletion while an endpoint is still being created.

## Controller handoff

The training controller supplies the run ID, verified artifact digest and private
archive location. The serving controller owns a persisted deployment contract:
image digest, archive identity, model/config/endpoint names, selected region,
ordered instance pools, maximum instance count, price ceiling, request allowance
and absolute deadline. Freeze those values before the first provider mutation.

Reserve the whole attempt, including startup and cleanup retries, and confirm
that independent deletion is armed before allocating compute. Persist a create
intent before sending it. A lost response means an unknown outcome; inspect the
same named resource and its ownership contract rather than allocating a new one.
`Creating` is a capacity or startup wait, never a usable endpoint.

Before routing application traffic, verify AWS network isolation, the exact
image/deployment configuration and the worker's logged artifact/GPU identity.
Then require a bounded completion through Faraday using the deployment-scoped
workload role. Keep its request ID, usage, latency boundary and cost uncertainty
in the durable inference ledger. A successful synthetic transport check does
not establish model quality or approve a production release.

Prepare workload permissions before exposing the endpoint as ready. In the live
qualification, an exact-resource role policy passed a readiness check and one
completion, then `DescribeModel` returned `AccessDenied`. Later read-only checks
and a Studio completion passed without changing the policy. Treat permission
propagation as a setup state: record the denied operation and AWS request ID,
use bounded read-only readiness checks, and do not automatically replay model
requests. A single successful readiness check is insufficient evidence of stable
access immediately after an IAM change.

On stop, disable dispatch first, delete the provider endpoint, and verify absence
before removing its deletion schedule or releasing cost reservations. Retain
request and attempt history. A deleted endpoint should remain visibly paused in
Studio, with its evidence available for inspection. FC-41 owns the managed
training controller; FC-42 owns this serving lifecycle and its failure tests.

## Observed AWS qualification

The [11 December serving receipt](validation/aws-isolated-serving-2026-12-11.json)
records the exact worker image, LoRA artifact, request outcomes and cleanup.
The corrected worker loaded the existing Qwen3-0.6B checkpoint on an L4 with
network isolation, UID 10000 and zero effective capabilities. The deployed
Faraday API and authenticated Studio returned real completions in 1.72 and
1.07 seconds of server time. One intervening request failed its AWS permission
check and remains visible in history with its budget hold.

Cold startup took 351.65 seconds. The provider's two model-latency measurements
were 860.808 and 280.615 milliseconds; these exclude the Faraday checks and
browser path. The entire serving qualification, including the earlier failed
endpoint and two diagnostics, has a conservative compute upper estimate of
USD 1.152368 within its USD 3 reservation and the shared USD 35 pilot. This is
not an invoice or a per-request price.

Dispatch was paused and AWS endpoint, model/configuration, temporary invocation
permission and deletion schedule/role were verified absent. The artifact and
request history remain. Neither response passed its strict output-format check.
This qualifies the bounded serving path, not model quality or automatic managed
provisioning. The controller work above remains open.

Sources: [AWS custom inference container contract](https://docs.aws.amazon.com/sagemaker/latest/dg/your-algorithms-inference-code.html),
[AWS instance pools](https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-heterogeneous.html),
[AWS GPU driver matrix](https://docs.aws.amazon.com/sagemaker/latest/dg/inference-gpu-drivers.html).
