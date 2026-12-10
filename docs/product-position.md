# Where Faraday can be different

**Current scope, per Datta, Compute build chat, 9 December 2026:** API-first post-training and
managed inference are the core. Data services and customer-VPC deployment are optional paid
services. Harbor belongs under the hood; LoRA, SFT and RLHF are required capabilities. The
[product contract](product-contract.md) supersedes earlier positioning that makes bespoke
enterprise integration or customer infrastructure a prerequisite. The comparisons below inform
the market, but are not evidence of a speed, price or quality advantage.

Product direction, reviewed 7 December 2026. This is a strategy to validate, not a claim of
competitive superiority or customer results. Per Datta's product requests: make setup simple,
let private compute come later, and prioritize cost and data governance.

## Existing products already cover much of the infrastructure

| Product | Documented overlap | Implication for Faraday |
| --- | --- | --- |
| River | Managed SFT/RL and inference, downloadable weights, deployment on customer GPUs, custom Python tools and stateful environments | API training, ownership, private infrastructure and environment support already overlap. Prove lower customer engineering effort and better task economics. |
| Baseten | Managed training, SFT/RL SDKs, owned artifacts, inference, self-host/VPC options | Private hosting and a train-to-deploy flow alone are insufficient differentiation. |
| Fireworks | SFT/preference tuning/RL, held-out evaluations, inference and downloadable weights | Even eval-first model ownership substantially overlaps. |
| Together AI | LoRA/full fine-tuning, configurable SFT/RL, downloadable weights, serverless/dedicated inference and enterprise VPC/on-prem options | Model ownership, hidden infrastructure and private deployment are already part of its offering. |
| Amazon Bedrock | SFT, reinforcement fine-tuning, distillation and VPC-connected customization | Enterprise privacy and customization are established capabilities, especially within AWS. |
| Palantir AIP | Governed enterprise data, model choice, tool execution, evaluations and auditability | Company workflows, governance and model agnosticism alone are not unique. |

Primary sources: [River platform](https://river.ai/),
[River tools and environments](https://docs.river.ai/guides/rl-tools/) (checked 10 December 2026),
[Baseten training](https://www.baseten.co/products/training/),
[Baseten deployment options](https://www.baseten.co/pricing/),
[Fireworks fine-tuning/evaluation](https://fireworks.ai/solutions/fine-tuning-evaluation),
[Together post-training](https://www.together.ai/post-training),
[Together fine-tuning](https://www.together.ai/fine-tuning),
[Together enterprise deployments](https://www.together.ai/blog/introducing-the-together-enterprise-platform),
[Bedrock customization](https://docs.aws.amazon.com/en_en/bedrock/latest/userguide/custom-models.html),
[Bedrock VPC options](https://docs.aws.amazon.com/bedrock/latest/userguide/model-customization-submit.html),
[AIP capabilities](https://www.palantir.com/docs/foundry/platform-overview/aip-capabilities),
[AIP permissions](https://www.palantir.com/docs/foundry/logic/overview), and
[AIP evaluation of operational changes](https://www.palantir.com/docs/foundry/aip-evals/ontology-edits).
Vendor descriptions are not independently measured performance. Availability varies by plan/model.

## The proposition to test

Make one bounded company workflow cheaper and more reliable, while keeping its improvements
portable. Start with an approved export or repository, turn expert corrections into reviewed
examples, freeze independent tests, compare a frontier baseline to an open model, and train only
when the evidence supports it. Allow the customer to move the resulting data, tests, lessons and
artifacts between infrastructure providers.

An initial candidate is ERP exception review: recognize an exception, explain the relevant policy,
and propose the next action for human approval. This is a proposed wedge, not a confirmed customer's
requirement. Keep external writes behind customer-specific authorization. Generic foundation-model
training, GPU scheduling and broad enterprise application replacement are not the first wedge.

Relative to AIP, test whether a narrower product can be installed alongside existing systems without
first adopting a broader operational platform. Relative to inference/training providers, test whether
Faraday can remove the work of producing trusted training data and useful evaluations. Use providers
as interchangeable execution backends where that helps; do not compete on unmeasured GPU economics.

## Faster and cheaper than the alternatives

### Competing with River

Per Datta, Compute build chat, 10 December 2026: compete with River while making the
product simple and supplying reusable primitives. River already documents the core
train/host/own flow and custom tools/environments. A similar console, Harbor integration
or support for SFT/LoRA/RLHF is not sufficient differentiation.

The hypothesis to validate is less customer engineering between approved work and a
useful model: reviewed examples or traces, reusable tasks and graders, independent
evaluations, a bounded training recipe and a serving result with clear evidence.
Prepared data through the API remains the core; ERP integration and VPC operation
remain optional services. Start by proving one repeatable workflow, rather than making
bespoke integration a requirement for every user.

Compare against the customer's strongest eligible baseline, including River tuning
where appropriate. Count data preparation, review, training, evaluation, serving,
idle capacity, retries, fallback and Faraday's fee. Success means meeting the agreed
quality/privacy gates with less setup effort and lower full cost per successful task;
an unsupported per-token price claim is not a substitute. Keep the existing model
when specialization does not win. No such production win has been established here.

Potential defensibility is repeatable domain task design, reliable grading and
recovery, and customer distribution. Portable examples, tests and corrections should
compound across base models. Harbor is reusable infrastructure, not an exclusive
moat, and customer data must not be pooled without authorization. River may also be
an optional execution backend if its terms, economics and data boundary fit; no
River backend integration or provider-data transfer is implied by this strategy.

### Measurement

Per Datta, 7 December 2026: Faraday should be faster and cheaper than Fireworks, Baseten and
Bedrock; Together AI belongs in the comparison too. This is a product objective, not an achieved
result. The first release gate is a [reproducible comparison](competitive-benchmark.md) at the
same quality, privacy boundary and workload volume. Track setup time separately from response
latency. Include Faraday's own fee and operating effort in the comparison.

Our hypothesis is that less model work can lower cost and latency: smaller task models, shorter
context, fewer calls and retries, and less human rework. Test each change against a strong baseline,
including the provider's own tuning and optimization options where available. An untouched large
model is not the only alternative. Merely serving the same model through another UI does not
establish a performance advantage. Private capacity can cost more at low or irregular volume.

Together is a close competitor and a possible backend. Its post-training service leaves the
customer responsible for data, rewards and the training recipe, while managing training and
generation. Faraday can test a more complete workflow from approved business examples to an
evaluated, deployable task model. This is a difference in intended scope, not proof that Together
cannot support the same workflow, and it still needs evidence of customer value.

## Proof required

- **Setup:** measure time from approved data to the first valid evaluation and the operator time to
  connect private compute. Local data preparation must not require a VPC.
- **Economics:** compare full cost per successful task at a stated volume, including review, retries,
  scoring, idle infrastructure and training. A frontier API may be the correct answer.
- **Governance:** prove access enforcement, allowed use, lineage, retention and deletion across
  derived artifacts. Metadata declarations and bearer-token access are not enterprise RBAC.
- **Ownership:** load an exported artifact and run its tests outside Faraday. Record base-model
  license constraints. Exportability of files alone is not zero-cost migration.
- **Quality:** hold out entities/tasks, test failure slices and measure real operational outcomes.
  Synthetic smoke tests do not establish customer value.

The present repository includes governed imports/traces, immutable artifacts, retention controls,
Harbor comparisons, training adapters and a managed-run controller qualified on synthetic CPU data.
The private Studio uses company sign-in. These are not evidence of complete enterprise RBAC,
qualified customer GPU operation, online Harbor policy optimization or a competitive production
win. Those limits remain explicit in the [product contract](product-contract.md).
