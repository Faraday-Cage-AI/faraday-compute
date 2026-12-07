# Validation boundaries

Studio validation on December 7, 2026:

- **105 tests passed** locally on Python 3.12, including the existing CPU training smoke tests.
  Lint, formatting, JavaScript syntax and source/wheel builds passed; all three Studio assets are
  present in the wheel.
- Authenticated API tests cover import approval, body limits, refusal of server filesystem paths,
  shared CLI/console storage, immutable demo builds, artifact downloads, corruption reporting and
  protection of every operational route. Static UI assets are public and contain no operator token.
- Desktop browser checks exercised connection, synthetic example creation, a 60-record JSONL import,
  an invalid group mapping and recovery, dataset creation, manifest inspection, export preparation,
  developer guidance and honest private-deployment configuration. Customer data was not used.
- The preview runs on loopback with synthetic data and cluster writes disabled. No hosted deployment,
  VPC setup, GPU workload, model-quality improvement or customer cost saving is established.

Local company-data validation on December 7, 2026:

- **100 tests passed** locally on Python 3.12, including tiny CPU SFT/DPO; lint and formatting passed.
- Twenty new cases cover repeatable snapshots, source edits, tamper detection, record/prompt
  duplicates, group holdouts, explicit-use permissions, tenant/project/evidence boundaries,
  CSV validation, Git committed-only reads, excluded symlinks/secrets/binary files, scan errors,
  semantically identical JSON preferences and the complete CLI demo.
- The offline demo imported 120 synthetic ERP observations from 60 entities and produced 92 training,
  18 development and 10 test cases. Exact normalized prompt and entity-group overlap were zero.
- Artifacts pass the existing SFT/DPO/evaluation validators. A repeat snapshot/build returns the same
  identity. The CLI prints metadata rather than source examples.
- The source distribution and wheel built. CI additionally runs the data demo. No new dependency
  was added; these tests do not establish live ERP access, real model gains or private deployment.

Company-learning validation on December 7, 2026:

- `make check`: **80 tests passed** on Python 3.12, including the existing optional tiny CPU
  SFT/DPO smoke tests. Lint and formatting checks passed.
- New checks exercise concurrent correction review, scope/workflow/tenant isolation, immutable
  versions, digest integrity, fixture activation rejection, evidence binding, withdrawal and stale
  activation prevention.
- Paired HTTP comparisons use a local deterministic server. Tests cover credentials preflight,
  common baseline context, redirects, provider errors, exact leakage, critical cases, slices and
  scope coverage. These are transport and gate checks, not real-model performance measurements.
- Exported runtime execution passed under `python -I -S`, without installed packages. Exported
  SFT/DPO/regression files pass the existing dataset validators; file hashes are checked.
- The CLI demo completed without cloud credentials and left its capability in draft. Its programmed
  scores are synthetic and must not be presented as evidence of learning or model portability.
- Source distribution and wheel builds passed. No new runtime dependency was added.

Automatic lesson extraction, real-model quality gains, expert-time savings and transfer across
actual model families remain unvalidated. No customer or cloud environment was modified.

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
