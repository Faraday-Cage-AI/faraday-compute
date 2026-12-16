# Connect an open model

In **Studio → Inference → Browse**, search for a family such as `Inkling`.
For a model outside the presets, paste its exact, case-sensitive `owner/model` ID.
Select **Connect server** if you already run an OpenAI-compatible chat server
such as vLLM or llama.cpp. It must accept that ID as the model in a chat
completion. Set the server's model alias to the ID when necessary.

**Set up Fireworks** and **Set up Bedrock** fill in a known provider model ID.
Verify region, deployment, account access, licensing and pricing with the provider.
For example, [Inkling on Fireworks](https://fireworks.ai/models/fireworks/inkling)
may require provisioning. If your deployment has its own ID, use the standard
endpoint setup with the ID your provider issued. Full Inkling, Inkling Small
and Inkling 2 Mini are separate models. Faraday never substitutes one for another.

1. Confirm the revision, destination, data policy and limits. Attach an inference
   budget. Enter the name of a host environment variable for the provider key,
   or select the approved AWS identity. Keep keys on the host.
2. Save the setup. The operator reviews and applies that exact version on the host
   following the [inference setup guide](inference.md). Search and setup alone
   do not download weights, rent hardware or send prompts.
3. For a configured endpoint, select **Try model**. Send a non-sensitive test
   and inspect the receipt before routing production traffic. The operator is
   responsible for verifying which weights the server actually loaded.

## Workspace MCP and API

Call `find_open_models` on the [workspace MCP server](workspace-mcp.md), or
POST the same JSON to `/v1/inference/open-models/search` with operator access.

```json
{"query":"thinkingmachines/Inkling-2-Mini","limit":20,"offset":0}
```

- `routes` lists setup options. An `unlisted` result echoes a valid identifier
  without checking whether it exists. Partial family searches cover the local
  catalog only. Follow `next_offset` until null. Discovery considers the same
  200 most recent endpoints as the workspace endpoint list.
- `endpoints` lists matching registered names, revisions and local status.
  `configured` means local checks passed. Discovery never contacts a provider.
  Pass the **endpoint name** to `endpoint_readiness` and `quote_inference`.
  Review the quote and approve `start_inference` separately. Check each request
  with `inference_status`. Application credentials retain their existing grants.
- `training` lists only causal model snapshots explicitly mapped by the operator.
  Set the optional `repository` on a reviewed managed model alongside its
  existing name, SHA-256 and allowed methods. Confirm the snapshot matches the
  repository before publishing it. Use `training_catalog` to check the compute
  target and available methods. An empty list means there is no mapped snapshot.
  Serving a model grants no training capability.

## Operator CLI

Generate a reviewable endpoint configuration for an existing server. Replace the
example values with the exact reviewed revision, budget and policy in your workspace.

```sh
faraday inference setup from-model thinkingmachines/Inkling-2-Mini \
  --name inkling-mini --revision reviewed-revision --budget team \
  --data-policy-ref synthetic --base-url https://models.example.com/v1 \
  --api-key-env PRIVATE_MODEL_API_KEY > endpoint.json
faraday inference setup save endpoint.json
faraday inference setup apply SETUP_UUID --expected-digest DIGEST
```

Review the preview before repeating the last command with `--approve`.
For a hosted preset replace the base URL and key options with
`--provider fireworks` or `--provider bedrock --aws-account ACCOUNT_ID --region REGION`.
Use HTTPS for remote destinations.

## Test a local GGUF through MCP

With a reviewed single-file chat GGUF and a recent `llama-server` binary installed,
run this from the checkout. Verify the expected file digest against the source.
The label comes from the operator, so use the correct repository for the file.

```sh
uv run --locked --extra mcp python examples/mcp_open_model.py \
  thinkingmachines/Inkling-2-Mini /path/to/model.gguf \
  --sha256 "$EXPECTED_SHA256" --server /path/to/llama-server
```

The example verifies the file before starting two loopback servers. It creates
a temporary workspace, discovers the registered model over stdio MCP, approves
two synthetic inventory requests at a combined local test limit of $0.02, and
checks the receipts. The holds are local accounting entries. No provider is billed.
It prints JSON with the outputs and exact matches, then releases the servers.
A successful exit confirms both receipts. Check the separate `exact` fields
for answer quality. Two prompts are a smoke test.
