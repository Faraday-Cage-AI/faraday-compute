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

Sources: [AWS custom inference container contract](https://docs.aws.amazon.com/sagemaker/latest/dg/your-algorithms-inference-code.html),
[AWS instance pools](https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-heterogeneous.html),
[AWS GPU driver matrix](https://docs.aws.amazon.com/sagemaker/latest/dg/inference-gpu-drivers.html).
