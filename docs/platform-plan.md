# Faraday Compute platform delivery

Goal: make useful custom models easy to build, inexpensive to operate and owned by the customer,
including private training and inference in customer infrastructure. The initial scope is one bounded
workflow through the complete lifecycle, with ERP, code and documents as its inputs.

**Scope update, 9 December 2026, per Datta in Compute build chat:** the core product accepts prepared
data through an API, post-trains and evaluates a model, hosts it on managed compute, and routes inference
through one API. Bespoke data services and customer-VPC deployment are optional paid services. LoRA,
SFT and RLHF are required; Harbor is the required task/evaluation/rollout integration. This supersedes
earlier customer-VPC-first onboarding. See the [product contract](product-contract.md) for the core,
optional services, terminology and current implementation gaps.

Per Datta, product chat, 7 December 2026, AWS is now the first cloud target. Inference onboarding
starts with Bedrock; private owned-model training/serving targets AWS VPC/EKS. Keep reusable endpoint
and Kubernetes contracts, but defer GCP/Azure/on-premises setup and compatibility qualification.
The [inference workspace](inference.md) supplies bounded operator-hosted text calls, IAM authentication,
read-only AWS readiness, an offline access proposal and shared local USD budget reservations with
manual, audited charge reconciliation. Automatic AWS invoice reconciliation and full operating cost
allocation remain under FC-19. VPC/EKS provisioning, IAM grants and a real
private deployment qualification remain separate deliverables.

The product advantage we should test is **company expertise that improves measured work and survives
model changes**, with a simple private deployment and ownership handoff. Generic fine-tuning and private
hosting alone are established capabilities. Do not promise that a tuned model is always cheaper or better:
compare task success and full operating cost, and retain a frontier baseline where policy permits.

Per Datta, product chat, 8 December 2026, the immediate priority is post-training and workflow RL
environments from approved enterprise traffic/data/tools. FC-32 delivers [recorded-path environments](workflow-environments.md),
group-separated training/eval exports and budgeted model comparisons. FC-33 aligns native tools;
FC-34 adds workflow SFT and blocks signal-free RL exports, with a measured local pretrained
[synthetic check](native-tool-qualification.md#local-pretrained-check-8-december-2026).
Next qualify one authorized customer workflow, full operating cost and private serving under FC-9
before expanding tool coverage. Automatic AWS billing reconciliation remains FC-19.

## Execution order

The working backlog is in [Roma](https://roma.app/lists/b111a351-c86b-4cd3-9a60-2a35e78f2013).
FC-1 is the program plan; numbered titles define execution priority. Each ticket has acceptance criteria
and dependencies. This document describes planned scope, not completed competitor parity.

Per Datta, Compute build chat, 10 December 2026, the immediate customer path is
**upload data → set a budget → train → use the evaluated model**. Hide AWS, GPU,
storage and networking setup. The following order takes precedence over older
VPC-first and platform-expansion work:

1. **FC-39: complete the managed API and Studio journey.** A manual synthetic L4
   run has verified LoRA SFT, reward training and GRPO. Integrate the cloud
   lifecycle behind durable submissions, verified artifacts, held-out evaluation
   and Faraday inference routing. Qualify restart, sign-in recovery, cancellation
   and independent cloud cleanup before enabling production training.
2. **FC-3: prove task quality and total cost.** Freeze the same task evaluation for
   the owned model and eligible frontier baselines. Benchmark River separately
   using current account prices, matched quality/latency targets and all lifecycle
   costs. The [public pricing capture](validation/river-pricing-2026-12-10.json)
   is research, not a price advantage result.
3. **Reduce cost where measurements justify it.** Choose the smallest model that
   passes the task gate; evaluate shared LoRA serving, bounded capacity retries
   and idle shutdown. Record cold-start latency and isolate tenants. These are
   implementation priorities, not capabilities established by the pilot.

The cloud pilot uses SageMaker's independent GPU quota and native container
network isolation. The production controller still targets Kubernetes; adding
the SageMaker backend is part of FC-39. Do not enable the EKS profile based on
SageMaker evidence or ask customers to work around either backend's setup.

| Priority | Tickets | Deliverable |
| --- | --- | --- |
| P0, first | FC-39 | API data to budgeted GPU training, evaluated weights and hosted inference, with recovery and verified cleanup |
| P0, post-training priority | FC-32–FC-34 | Reviewed traces, native tool-call SFT/RL, reward-signal checks, independent evals and bounded benchmarks |
| P0, data foundation | FC-2 | Local ERP/Git/docs snapshots and approved, group-separated train/dev/test data |
| P0 | FC-3 | Fair quality, latency and total-cost comparison before choosing to tune |
| P0 | FC-4 | Bounded SFT/DPO LoRA runs, checkpoints and portable model artifacts |
| P1, optional service | FC-5 | Tested AWS customer-VPC/EKS install and private network profile |
| P0 | FC-6–FC-7 | Private serving, explicit release gates, shadow/canary and rollback |
| P0 | FC-8–FC-9 | Guided onboarding and one authorized workflow with measured results and export/restore |
| P1 | FC-10–FC-13 | Live connectors, permission-aware context/tools, consented traces, expert review/graders |
| P1 | FC-14–FC-16 | Calibrated answer scoring, response controls and bounded improvement loops |
| P1 | FC-17–FC-20 | Base-model portability, enterprise controls, cost/reliability, optional Tinker backend |
| P2 | FC-21–FC-23 | Activation research, disconnected operation, advanced distillation/RL when justified |

FC-2's initial implementation is the [local data workflow](company-data.md). FC-8 now has a working
[developer console](studio.md) for data, plan lifecycle controls, reviews and exports; the complete guided
training/deployment lifecycle remains open. Existing code also provides
training adapters, evaluation, Kubernetes plans, approved scoped lessons and portable exports. The VPC
profile requires live readiness/network/restore verification; rendered YAML is not that verification.
Customer pilots, model quality improvements, GPU economics and private production operation are unverified.

## Current launch gates: 11 December 2026

Per Datta, Compute build chat, 11 December 2026: make the product faster and cheaper,
and identify what prevents availability now. The [recorded synthetic pilot](pilot-benchmark-2026-12-11.md)
separates successful training, model quality, hosted inference and product readiness.

- **FC-39, launch blocker:** implement SageMaker submission/observation/cancellation
  behind the existing durable run controller, then evaluation, artifact handoff,
  endpoint registration and independent cleanup. Use a scoped service identity and
  reconcile recorded resource identities after restart. A successful private pilot
  script is not a customer-accessible training backend. Keep execution disabled
  until the deployed upload-to-inference workflow passes.
- **FC-3, release gate:** tune on development data and evaluate on a new untouched
  set. Both short 4B/8B LoRA recipes regressed, so neither is promoted. Compare
  completed-task quality, p50/p95 latency and total cost at the same request volume,
  output limits and concurrency. Include failed attempts and idle capacity.
- **Performance work after measurement:** use one total GPU with price-bounded
  fallback, reuse verified base weights, measure adapter-only transfers, and test
  shared adapter serving and batching where traffic justifies warm capacity.
  The 8B job took 18m22s overall; the Python program took 130.487s. Queueing and
  transfer overhead are larger than training compute in this pilot.

Routine hosted inference already uses rotating EKS Pod Identity. Customer VPC
onboarding, natural credential-expiry soak, human-feedback RLHF and online Harbor
policy training still require their own qualification. They are not prerequisites
for offering a clearly scoped managed SFT pilot, but must not be advertised as done.

## Reliability and speed acceptance

Per Datta, Compute build chat, 11 December 2026: reliability and speed are the core
product requirements. Evaluate the complete journey, including unsuccessful attempts.

- **Correct release decisions:** the text evaluator requires one completed assistant
  answer with `finish_reason=stop`. Truncation, refusal and unfinished tool calls
  fail the gate; their valid reported token usage remains counted. Native tool-task
  success is evaluated by the workflow evaluator, not by accepting a partial text reply.
- **Responsive, truthful Studio:** show completed replies before secondary accounting
  reads finish. Block new submissions until usage is refreshed; retain the answer and
  offer a read-only recovery action if that refresh fails. Older reads cannot restore
  an outdated allowance. Show saved drafts, managed runs and actual configured endpoints
  on Overview; a configured endpoint is not proof of availability.
- **P0 cloud recovery:** complete the managed SageMaker backend and test lost submit
  responses, controller restart, cancellation during every phase, insufficient capacity,
  expired credentials and independent cleanup. Every admitted run must have one durable
  identity and a bounded maximum lifetime. Unknown outcomes keep their cost holds.
- **P0 operating evidence:** collect request success/error counts, p50/p95/p99 latency,
  first-token time, queue time, time to the first optimizer step, artifact transfer time,
  and cleanup delay. Separate provider failures from task-quality failures and browser
  delay. A short benchmark and a currently healthy pod do not establish an uptime SLO.
- **P1 availability:** the current operator is a single instance with durable local
  state. Qualify backup restore, credential expiry and process restart under traffic;
  design shared state and single-owner dispatch before adding replicas. Replica count
  alone does not make the current local journal highly available.

Prioritize queueing, image/model loading and artifact transfer before optimizer tuning:
the recorded 8B run spent only 130.487 seconds in its training program out of 18m22s
overall. Capacity retries must remain within the approved price and lifetime limits.
Do not claim a speed or cost advantage over another service without a matched test.

## Reuse choices

Primary sources checked 2026-12-07. Version and compatibility pins must be checked again when an optional
component is integrated. Upstream software licenses do not establish rights to every model or dataset.

| Component | Decision | Upstream |
| --- | --- | --- |
| Harbor | Reference checks and model-driven comparisons use the existing API/CLI, permissions, splits and budgets on enabled hosts. Synthetic HTTP integration is qualified; production activation and online policy-optimization integration remain unfinished. | [Adapter](harbor.md), [Harbor](https://github.com/harbor-framework/harbor), [documentation](https://docs.harborframework.com/) |
| TRL + PEFT | Keep existing SFT/DPO and LoRA path. Extend run control and small-model recipes; avoid another trainer in the MVP. | [TRL, Apache-2.0](https://github.com/huggingface/trl), [PEFT, Apache-2.0](https://github.com/huggingface/peft) |
| vLLM | Keep private inference backend; benchmark batching, caching, adapters and quantization against eval gates. | [vLLM, Apache-2.0](https://github.com/vllm-project/vllm) |
| Tinker Cookbook | Assess recipe/data/eval patterns for SFT, preferences and distillation; retain notices for any adapted code. No dependency added in FC-2. | [Cookbook](https://github.com/thinking-machines-lab/tinker-cookbook), [Apache-2.0 license](https://github.com/thinking-machines-lab/tinker-cookbook/blob/main/LICENSE) |
| Tinker SDK/service | Optional managed backend after export, policy and cost validation. Public SDK source is not the distributed training service. | [SDK](https://github.com/thinking-machines-lab/tinker), [Tinker](https://thinkingmachines.ai/tinker/) |
| Inspect AI | Assess an adapter for richer workflow, tool and model-graded evals; keep existing deterministic evaluation for simple cases. | [Inspect, MIT](https://github.com/UKGovernmentBEIS/inspect_ai) |
| Kubernetes Jobs / Kueue | Start with existing Jobs. Consider Kueue when queue fairness, quotas and admission need it. | [Kueue](https://github.com/kubernetes-sigs/kueue) |
| OpenTelemetry | Prefer compatible traces/metrics over a new observability protocol; raw-content capture stays opt-in. | [OpenTelemetry Python](https://github.com/open-telemetry/opentelemetry-python) |

Tinker exposes managed sampling/training/checkpoint primitives and its cookbook includes weight export.
Whether a particular trained model can be exported and privately served must be verified for that model.
PrivateLink or customer-managed encryption should not be equated with the entire service running in the
customer VPC. Our strict-private profile uses local/customer-cluster training and serving; hosted training,
judges and fallback endpoints require an explicit permitted boundary. See [Tinker documentation](https://tinker-docs.thinkingmachines.ai/)
and [current model pricing](https://tinker-docs.thinkingmachines.ai/tinker/models/models_and_pricing/).

## Reference products and our scope

| Reference | Capability informing the backlog | Faraday constraint |
| --- | --- | --- |
| [Interlock platform](https://getinterlock.ai/platform) | Data, training experiments, comparisons and production improvement | Reuse the underlying engines; prove gains per workflow with independent evals |
| [Latent docs](https://runlatent.ai/docs/) | Quality scores, calibration and actions on risky answers | Completed-response scoring first; hidden-state research only for accessible self-hosted models |
| [Munito enterprise](https://munito.ai/enterprise) | Private inference and customer-infrastructure options | Customer-VPC deployment is an optional P1 service; disconnected operations follow later |
| [Munito privacy](https://docs.munito.ai/data-privacy) | Explicit retention boundaries | No raw inference capture by default; customer-owned learning requires separate opt-in |
| [YC RFS](https://www.ycombinator.com/rfs) | Evals, expertise, feedback and portability across model generations | Keep model weights, data, graders, context and workflow configuration usable without Faraday |

ERP facts that change daily belong in authorized retrieval and typed tools. Stable behavior and reviewed
expertise can become training examples. A model answer never grants permission to a business-system write.
No standalone sandbox product is planned; any executable code evaluation uses an existing controlled
CI/job boundary and must be qualified separately.

## Cost and success gates

Before a paid experiment, specify the workflow, critical failures, data eligibility, untouched test split,
latency target, review burden, run cap and allowed destinations. Compare prompt/retrieval fixes, an open
base model and tuning at the same tool/context boundary. Report costs per successful task, including
training amortization, GPU idle capacity, retries, scoring, storage and human review. Record volume,
utilization and price assumptions; do not present vendor-reported benchmark numbers as our results.

The first end-to-end success is an authorized workflow that meets its quality and cost requirements,
serves privately, can roll back, learns from an approved correction and can be exported/restored without
Faraday. Tickets remain open until their own implementation and validation criteria are satisfied.
