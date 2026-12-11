# Offline model worker entry point

The optional entry point installs a Linux x86_64 kernel socket restriction before
importing the training or serving runtime:

```sh
python -m faraday_compute.isolated_worker train -- --config /run/training.json
python -m faraday_compute.isolated_worker serve -- --artifact /models/run \
  --binding /run/binding.json --sha256 "$ARTIFACT_SHA256" \
  --limits /run/limits.json --token-file /run/inference-token --host 0.0.0.0
```

Run this only as a fresh, dedicated worker with pre-staged models and data. The
restriction is irreversible and inherited by later threads and child processes.
It closes inherited descriptors above stderr, rejects socket-backed standard
streams and existing threads, denies outbound connects, datagram/raw sockets,
alternate send operations and new io_uring instances. Ordinary incoming TCP
requests and replies remain available. It requires a non-root process without
effective Linux capabilities; when started as root it drops to UID/GID 10000.

The wrapper rejects AWS credential values, profiles and credential/config files.
SageMaker's local credential URI pointer may exist; the socket restriction
prevents connecting to it. Unsupported platforms, policy installation failures
and unsafe startup states fail before the model runtime is imported. There is no
unrestricted fallback. Original `training` and `trained_serving` commands remain
available for existing qualified environments; this wrapper is explicitly opt-in.

Mount input artifacts read-only and output directories writable by the worker's
non-root UID. Keep network policy, container isolation, read-only credentials,
artifact verification, resource limits and independent cloud cleanup in place.
This process-level socket policy does not isolate the filesystem, other existing
processes, incoming clients or mounted network filesystems. It is not a complete
container sandbox or an AWS billing cap.

The wrapper can run SFT, DPO, reward training and recorded-environment GRPO with
local data. It cannot call remote tools, model APIs, distributed training peers
or telemetry services. Online Harbor rollouts need a separately governed
controller; this component does not qualify that training loop or human RLHF.

Native Linux tests verify a reachable control destination is denied after the
restriction, inherited sockets are closed, UDP/raw sockets fail, child/thread
restrictions persist and an incoming HTTP request receives a reply. GPU training
and serving still need qualification with this exact worker image. A passing
kernel test does not attest a live AWS deployment.

The architecture and inheritance rules follow the Linux kernel's
[seccomp documentation](https://www.kernel.org/doc/html/latest/userspace-api/seccomp_filter.html)
and [x86_64 syscall table](https://github.com/torvalds/linux/blob/master/arch/x86/entry/syscalls/syscall_64.tbl).
The policy also denies ptrace, cross-process memory access and foreign descriptor
duplication so a worker cannot use those interfaces to borrow another process's
connected sockets.
