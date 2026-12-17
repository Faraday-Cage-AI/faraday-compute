# Batch individual decisions

Use one queue per operator, model archive and authorized data boundary.
These queues serve the seven structured schemas through the existing
authenticated operator. For open-ended generation, use the inference API.

Install the MCP extra for HTTPX. Supply a dedicated client with a trusted
operator origin, no base path and stable authentication. Use the SHA-256
from `list_compiled_models`. Keep the queue open while handling concurrent
requests. A single sequential producer can set `wait_ms=0`.

```python
import asyncio
import os

import httpx
from faraday_compute.efficiency.batching import DecisionBatcher


async def main():
    headers = {"Authorization": "Bearer " + os.environ["FARADAY_API_TOKEN"]}
    async with httpx.AsyncClient(
        base_url=os.environ["FARADAY_URL"], headers=headers, trust_env=False
    ) as operator:
        async with DecisionBatcher(operator, os.environ["FARADAY_ARCHIVE"]) as model:
            results = await asyncio.gather(
                model.predict({"task": "available", "available": 8, "required": 12}),
                model.predict({"task": "available", "available": 25, "required": 12}),
            )
            print(results)


asyncio.run(main())
```

The first pending item starts a 20 ms collection timer. A full batch of
32 dispatches immediately. Results return to the originating callers in
input order within each batch. The timer only controls collection. Network
and server queueing can still dominate latency. Pending work is bounded to
256 decisions by default and raises `asyncio.QueueFull` on overflow.
Exiting the context flushes queued work. Cancellation after dispatch does
not prevent the server from processing that example. A failed or mismatched
response raises `BatchError` for all live callers in that batch.
There are no automatic retries, redirects or alternate model calls.

## Batch a trained CPU classifier

In Studio, go to **Inference → Benchmarks**, select a completed run under
**Results** and try a synthetic case. Open **Use this classifier in Python**
to copy an example with the exact run ID, precision and SHA-256. Supply only
synthetic fields. Set the operator URL and token in your environment.

For concurrent callers use one `StudentBatcher` per operator, run, precision
and digest. A study result from the MCP `inference_study` tool includes the
run ID and a `students` list. For a two-column support example with a tier
field, reuse the authenticated HTTPX client from the example above.

```python
import asyncio

from faraday_compute.efficiency.batching import StudentBatcher


async def predict_cases(operator, result, student):
    async with StudentBatcher(
        operator,
        run_id=result["run"]["id"],
        bits=student["bits"],
        sha256=student["sha256"],
        evidence_kind="synthetic",
    ) as model:
        return await asyncio.gather(
            model.predict({"Elapsed": 129, "Paused": 114, "Tier": "urgent"}),
            model.predict({"Elapsed": 129, "Paused": 114, "Tier": "standard"}),
        )
```

The timer and pending limits are the same as for `DecisionBatcher`.
One invalid category can fail a whole batch. Validate categories before
submission. The client checks the run, digest, precision, synthetic scope,
CPU execution, zero provider calls and response length before returning
any label. Independent runs stay in separate queues even if their files
are byte-identical. A successful call is a prediction, never a business action.
