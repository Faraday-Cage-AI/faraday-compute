import { expect, it } from "vitest";
import { sha256 } from "../data/logic.ts";
import {
    orderPrompt,
    orderTestDigest,
    sampleOrders,
} from "../environments/workflow/sample-orders.ts";
import { orderEndpoint } from "./order-check.ts";
import { managedRun, runId } from "./testing/fixtures.ts";

it("reproduces the public Harbor order fixture with the same rows in every project", async () => {
    const body = await sampleOrders("demo", "shipping");
    // sha256 of scripts/harbor_orders.py orders(...)[“content”]
    expect(await sha256(new Blob([body.content]))).toBe(
        "3416e1ecdbef239493e7d68b169b27e488b4eee3ad6dc4684e31349ce38547d4",
    );
    expect(orderPrompt("ord-0200")).toContain(
        "Read the current order (ord-0200). Return its status.",
    );
    expect(body.content).not.toContain("ord-0200");
});
it("shows the one-click check only on a live, evaluated synthetic order endpoint", () => {
    const model = "managed-" + runId;
    const run = managedRun("serving");
    run.request.source = { kind: "environments", id: "demo" };
    const training = { steps: 32, evidence_kind: "synthetic" };
    const evaluation = {
        execution_contract: { engine: "harbor", version: "0.28.0" },
        model,
        passed: 37,
        total: 37,
        gate_passed: true,
        dataset_sha256: orderTestDigest,
    };
    run.progress = {
        training,
        evaluation,
        endpoint: { model },
        lease_expires_at: 200,
    };
    expect(orderEndpoint(run, 100000)).toBe(model);
    expect(orderEndpoint(run, 200000)).toBeUndefined();
    expect(
        orderEndpoint({ ...run, stop_requested: true }, 100000),
    ).toBeUndefined();
    training.evidence_kind = "customer";
    expect(orderEndpoint(run, 100000)).toBeUndefined();
    training.evidence_kind = "synthetic";
    evaluation.dataset_sha256 = "other";
    expect(orderEndpoint(run, 100000)).toBeUndefined();
});
