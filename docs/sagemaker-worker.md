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

SageMaker starts the entrypoint as root. Dropping to UID 10000 resets Linux
dumpability and can leave the process's own `/proc/self/task/*/comm` files owned
by root. CUDA writes those files to name its threads; the live qualification
failed with CUDA error 304 at initialization. The worker restores normal
same-UID process-file ownership after dropping privileges, disables ordinary
core files, and checks its own thread metadata before importing the runtime.
The seccomp socket, ptrace and foreign-descriptor restrictions stay in place.
Keep workers in separate containers; this is not isolation between mutually
untrusted processes sharing a UID. Hosts using a piped core-dump handler must
separately prohibit retention of model-worker memory.

CI exercises both the broken bare `setuid` transition and the corrected worker
as root on Linux, including a new native thread and blocked outbound/foreign
process access. A CPU-only test is not a substitute for the subsequent CUDA run.
See [Linux dumpability](https://man7.org/linux/man-pages/man2/PR_SET_DUMPABLE.2const.html),
[procfs ownership](https://man7.org/linux/man-pages/man5/proc_pid.5.html) and
[NVIDIA's CUDA thread-name compatibility fix](https://github.com/NVIDIA/OpenShell/pull/1522).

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

On stop, disable dispatch first, delete the provider endpoint, and verify absence
before removing its deletion schedule or releasing cost reservations. Retain
request and attempt history. A deleted endpoint should remain visibly paused in
Studio, with its evidence available for inspection. FC-41 owns the managed
training controller; FC-42 owns this serving lifecycle and its failure tests.

Sources: [AWS custom inference container contract](https://docs.aws.amazon.com/sagemaker/latest/dg/your-algorithms-inference-code.html),
[AWS instance pools](https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-heterogeneous.html),
[AWS GPU driver matrix](https://docs.aws.amazon.com/sagemaker/latest/dg/inference-gpu-drivers.html).
