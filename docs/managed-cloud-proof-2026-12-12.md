# Managed AWS lifecycle and fresh LoRA quality: 12 December 2026

A submitted managed run completed real LoRA training, artifact verification,
held-out evaluation, API and Studio inference, and automatic GPU shutdown.
A separate Qwen3-4B experiment improved from **87/96 to 96/96** on a newly frozen
synthetic test. These are two distinct runs, not one 4B managed-hosting claim.

Per Datta, Compute build chat, 12 December 2026: qualify automatic SageMaker
training, GPU isolation and start/stop, and repair the LoRA regression using
fresh held-out data within the shared **USD 35 total** pilot allowance.

## Automatic training through serving

Managed run `763ffb25d40c4523b5b6a677c38b2fde`, `qwen-aws-sft-v2`, entered through
`POST /v1/managed-runs`. The deployed operator used automatically renewed EKS
Pod Identity credentials, staged the training partition, armed independent
deadline cleanup and launched SageMaker without a separate manual AWS job.

| Stage | Observed outcome |
| --- | --- |
| Training | Qwen3-0.6B, 92 synthetic examples, rank-16 LoRA SFT, 64 optimizer steps |
| Training GPU | One `ml.g6.xlarge`, NVIDIA L4 |
| Optimizer runtime | 47.94 seconds; 214 AWS billable training seconds |
| Artifact | Verified weights/adapter and immutable input binding; all 64 metric points imported |
| Held-out gate | 10/10 JSON-match cases, zero errors; required score 90% |
| Serving GPU | One `ml.g5.xlarge`, NVIDIA A10G, selected from the allowed price-bounded pool |
| Endpoint cold start | 298.56 seconds from AWS endpoint creation to InService |
| Full cold lifecycle | 856.997 seconds from API submission to evaluated, published inference |
| API completion | Correct JSON; 1,100.079 ms; 44 input / 7 output tokens |
| Studio completion | Correct JSON; 1,000.184 ms; 44 input / 7 output tokens |
| Shutdown | Lease expired 07:43:47 UTC; controller reached Stopped at 07:43:56 |

Training and serving logs verified UID 10000, zero effective capabilities and
denied outbound connections, alongside SageMaker network isolation. Held-out
cases were kept out of the training channel. Anonymous Faraday API access
returned 401. Both successful inference requests retain their provider IDs,
usage and cost holds. Their timers include Faraday checks and AWS transport,
but not the browser-to-Cloudflare network.

AWS confirmed the endpoint, endpoint configuration, model resource and both
cleanup schedules absent. Weights, metrics, evaluation and request records
remain saved. After the operator changed to Porter v75, all 189 source files
matched the published image, workload credentials were still automatic, and
the stopped run and its records were unchanged. This restart happened **after
shutdown**; it does not exercise recovery with a live endpoint.

The first automatic attempt failed before optimization because Triton inherited
a root-owned cache. PR 103 fixed private compiler/cache ownership without
relaxing isolation. Its 139 billable seconds remain in the cost record. The
successful run exposed a second bug: the training drawer treated an IAM model
as missing an API key. PR 106 fixes that inventory check, preserves readiness
and spending checks, passed all 14 CI jobs, and is deployed in v75. The shortcut's
regression tests passed; it was not retested with a newly allocated live GPU.

[Machine-readable lifecycle receipt](validation/aws-managed-lifecycle-2026-12-12.json)
contains hashes, request IDs, isolation evidence, timing boundaries and cleanup.

## Fresh 4B quality experiment

Job `fc-managed-quality-0e9562c099ed4cac99da9fb5` ran separately from the managed
controller, using the committed [quality protocol](lora-quality-protocol.md).
It used 192 balanced training examples, 48 development cases and 96 final-test
cases with disjoint feature combinations and identifiers. The earlier inspected
12-case suite was retired. No customer records were used.

The fixed recipe used rank-8 LoRA SFT, 48 steps, learning rate 0.00005 and effective
batch size 4. Training and evaluation shared non-thinking template mode. The
candidate passed its predeclared development gate before the final test was
opened. Greedy outputs had a 16-token cap; exact labels and completed generation
were required, without rewriting answers.

| Partition / label | Base Qwen3-4B | LoRA candidate |
| --- | --- | --- |
| Development, all labels | 36/48 | 48/48 |
| Final test, READY | 32/32 | 32/32 |
| Final test, WAIT_FOR_PARTS | 30/32 | 32/32 |
| Final test, SAFETY_HOLD | 25/32 | 32/32 |
| Final test, total | **87/96 (90.6%)** | **96/96 (100%)** |

All generations completed. The candidate passed the 95% overall and per-label
test minimum without regressing against the base. The worker verified its
exported artifact and counted 8,847,360 nonzero LoRA-B values. This fixes the
observed collapse for this new synthetic experiment; no ablation isolates which
recipe/data correction caused the gain. The previous 8B candidate remains failed.

The L4 optimizer took 92.25 seconds. The complete program, including base and
candidate development/test evaluation and export, took 252.55 seconds. AWS
reported 596 billable seconds and 934.27 seconds from job creation to completion.
Median GPU generation was 0.2271 seconds for the base and 0.2279 seconds for LoRA.
Those are generation-only measurements, not hosted API or startup latency.

The job completed and its independent stop schedule was removed. No 4B serving
endpoint was created, and the candidate was not promoted. The result is imported
into Studio as recorded training, explicitly distinct from controller-managed
training. No hosted frontier model was run on this fresh suite, so earlier
frontier results cannot be ranked against these scores.

[Machine-readable quality receipt](validation/aws-lora-quality-2026-12-12.json)
includes the frozen protocol, hashes, all 288 development/test outputs, slices,
adapter checks, timings and costs. The 96 final cases are now used evidence;
future recipe selection needs another independent final test.

## Cost and remaining work

| Component | Recorded estimate / allowance |
| --- | --- |
| Failed managed training attempt | USD 0.043503 instance-compute estimate |
| Successful managed training | USD 0.066976 instance-compute estimate |
| Managed serving | USD 0.310263 upper compute estimate, creation through observed absence at the maximum admitted pool rate |
| Separate 4B training and evaluation | USD 0.186531 instance-compute estimate |
| New managed allocation / separate quality allocation | USD 3.50 / USD 1.50, both inside the existing pilot |
| All conservative pilot holds, including prior work | USD 34.95 / USD 35; unknown holds retained |

These compute estimates are not invoices. Storage, registry, transfer and shared
operator costs remain separate; gateway holds are nested inside serving, not
an additional model token tariff. Dividing the entire 4B training/evaluation
job by 96 correct test answers gives USD 0.001943 per answer in that experiment,
not a production inference price or total cost of ownership.

Remaining qualification includes an active-endpoint restart/cancellation drill,
cached or adapter-only startup measurements, a matched hosted frontier comparison
on fresh tasks, invoice reconciliation and actual cloud RLHF/Harbor workflow-RL
runs. No broad speed or price advantage over another provider follows from this
pilot. Most cold-start time was capacity, image/model transfer and packaging;
optimizer work was a small part. PR 105's lower-compression serving archive is
deployed, but its 2.6x packaging improvement was measured on a local sample, not
a repeat cloud run.
