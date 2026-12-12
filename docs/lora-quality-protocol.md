# Fresh LoRA quality qualification

Per Datta, Compute build chat, 12 December 2026 UTC: fix the observed LoRA
regression and evaluate on a fresh held-out set. This is a bounded synthetic
experiment, separate from managed training and hosting qualification.

The [completed 12 December experiment](managed-cloud-proof-2026-12-12.md#fresh-4b-quality-experiment)
passed: Qwen3-4B improved from 87/96 to 96/96 on the new final test. All cases and
timings are in the [result receipt](validation/aws-lora-quality-2026-12-12.json).
That final test is now used evidence, not an untouched set for future selection.

The earlier 20-step maintenance-triage recipes scored 3/12 for Qwen3-4B and
4/12 for Qwen3-8B, versus their base models at 8/12 and 11/12. The 4B candidate
answered `WAIT_FOR_PARTS` on all 12 cases; the 8B candidate did so on 11.
The 35 training examples contained 17 READY, 13 WAIT_FOR_PARTS and 5 SAFETY_HOLD.
These observations establish label collapse and imbalance, not a proven cause.
Those inspected test cases are retired from model selection.

`scripts/lora_quality_pilot.py prepare DIRECTORY` freezes a new deterministic
dataset and writes its protocol and SHA-256 hashes. It refuses to overwrite
an existing experiment. There are 192 training examples, 48 development cases
and 96 final-test cases, equally divided across the three labels. Feature
combinations and work-order IDs do not overlap across partitions; identifiers
do not encode answers. Part requirements exclude the earlier pilot's range.
Only synthetic records are used.

The fixed candidate uses SFT with rank-8 LoRA, 48 optimizer steps, learning rate
0.00005 and effective batch size 4. Training and evaluation use the same
non-thinking chat template. Evaluation uses greedy generation, a 16-token
output cap and exact labels with completed generation. Truncation is not a
correct answer, and responses are not rewritten to remove unwanted content.

Before any test evaluation, the candidate must match or beat the base model
both overall and on every label in development, with at least 90% accuracy
in each group. Only then are base and candidate evaluated on the fresh test.
Test acceptance requires non-regression and at least 95% accuracy overall and
on each label. A failed development gate leaves the final test unused. A failed
final gate rejects the candidate; do not tune and reuse that test for acceptance.

The worker requires externally pinned model and protocol hashes, no AWS
credentials, one CUDA device, an isolated non-root process, private compiler
caches and an 840-second alarm. It saves stages, outputs, timing, adapter
binding and nonzero LoRA-weight checks under `qualification.json`. Run it in
the pinned training image with SageMaker network isolation and independent
deadline cleanup. This script does not create cloud resources, reserve money,
register a production release or automatically promote a candidate.

Reserve the entire paid experiment before launch against the **shared** pilot
ceiling, including failed attempts and cleanup. Keep model-only generation
timing separate from hosted API latency. SageMaker billable seconds and an
estimated hourly cost do not establish a reconciled invoice. Frontier results
must use the same cases and bounds and must be identified as not run until
actual provider requests have been recorded. A small synthetic score does not
establish enterprise quality or a general price/speed advantage.
