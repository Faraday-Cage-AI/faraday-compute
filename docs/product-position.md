# Where Faraday can be different

Product direction, reviewed 7 December 2026. This is a strategy to validate, not a claim of
competitive superiority or customer results. Per Datta's product requests: make setup simple,
let private compute come later, and prioritize cost and data governance.

## Existing products already cover much of the infrastructure

| Product | Documented overlap | Implication for Faraday |
| --- | --- | --- |
| Baseten | Managed training, SFT/RL SDKs, owned artifacts, inference, self-host/VPC options | Private hosting and a train-to-deploy flow alone are insufficient differentiation. |
| Fireworks | SFT/preference tuning/RL, held-out evaluations, inference and downloadable weights | Even eval-first model ownership substantially overlaps. |
| Amazon Bedrock | SFT, reinforcement fine-tuning, distillation and VPC-connected customization | Enterprise privacy and customization are established capabilities, especially within AWS. |
| Palantir AIP | Governed enterprise data, model choice, tool execution, evaluations and auditability | Company workflows, governance and model agnosticism alone are not unique. |

Primary sources: [Baseten training](https://www.baseten.co/products/training/),
[Baseten deployment options](https://www.baseten.co/pricing/),
[Fireworks fine-tuning/evaluation](https://fireworks.ai/solutions/fine-tuning-evaluation),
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

The present repository is a trusted-operator starter with local imports, immutable artifacts,
reviewed lessons, comparison scorecards, training adapters and Kubernetes preparation. Enterprise
identity/retention, managed artifact staging, live customer GPU qualification and unattended rollout
remain required before claiming the complete product described here.
