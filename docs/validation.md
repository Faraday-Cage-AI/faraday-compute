# Validation boundaries

Initial development validation on December 4, 2026:

The local suite passed **57 tests**, including both optional CPU training smoke tests, on Python 3.12.

- Local Python tests cover schema/policy generation, authentication, tenant scope, digest approval,
  durable state, concurrent submission, partial failures, cleanup and release eligibility.
- Generated model, evaluation and training manifests are checked against Kubernetes JSON schemas.
- HTTP evaluation tests use a local deterministic test server and deliberately exercise errors.
  They are protocol/metric tests, not evidence about a real model's quality.
- SFT and DPO smoke tests execute actual TRL + PEFT training on a tiny randomly initialized CPU
  model created locally, and inspect exported adapter/merged-model files.
- Formatting, lint, CLI examples and wheel/source builds are checked before publishing.

No customer credentials or systems were used. No VPC, Kubernetes cluster, GPU deployment or
production endpoint was created. The training Dockerfile has not been built in this development
environment because the Docker daemon was unavailable. Container runtime/CUDA qualification,
network-policy enforcement, storage handoff and realistic model/evaluation behavior are required
before a customer deployment. GitHub Actions results are reported separately from local checks.
