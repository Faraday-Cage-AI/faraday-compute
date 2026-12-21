import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    response,
} from "#lib/test/studio-harness.ts";
import ReleasePanel from "./release-panel.svelte";
import { alias, endpoint } from "./testing/fixtures.ts";
import type { Proposal } from "./releases.ts";

const root = "/v1/inference/aliases/orders/rollout",
    candidate = "managed-" + "e".repeat(32);
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const review = async () => {
    await button("Review candidates").click();
    await page.getByLabelText("Candidate model").selectOptions(candidate);
    await page.getByLabelText("Reason for change").fill("Operator check");
    await button("Review shadow stage").click();
};
function open() {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    const original = alias();
    let active = true;
    const writes: (Proposal & { approval_sha256?: string })[] = [];
    let confirmed = false;
    const stage = {
        percent: 0,
        baseline: { endpoint: "v1" },
        candidate: {
            endpoint: candidate,
            max_input_chars: 256,
            max_output_tokens: 16,
            reserve_usd: "0.01",
        },
        policy: {
            min_samples: 10,
            min_score: 0.95,
            max_error_rate: 0.01,
            max_p95_ms: 3000,
        },
    };
    const destination = endpoint({
        config: { name: candidate, aws: { service: "sagemaker" } },
    });
    const digest = "d".repeat(64);
    h.route = (url, opts) => {
        if (url === "/v1/inference/endpoints")
            return response(200, [destination]);
        if (url === root)
            return response(200, {
                digest: original.digest,
                revision: confirmed ? 2 : 1,
                enabled: true,
                observed: confirmed ? stage : null,
                health: null,
                attempts: [],
            });
        const body = JSON.parse(String(opts.body));
        writes.push(body);
        if (url === root + "/preview")
            return response(200, {
                desired: { ...body, ...stage },
                approval_sha256: digest,
            });
        if (url === root + "/apply") {
            confirmed = true;
            return response(503, { detail: "Reply interrupted" });
        }
        throw Error("Unexpected write " + url);
    };
    render(ReleasePanel, {
        props: {
            alias: original,
            current: () => active,
            refreshAlias: async () => {},
        },
        context: studioContext(h.studio),
    });
    return {
        writes,
        digest,
        leave: () => {
            active = false;
        },
    };
}

it("binds a release to the approved limits, then reads state after a lost response without resubmitting", async () => {
    const { writes, digest } = open();
    await review();
    await expect.element(button("Approve and start shadow")).toBeVisible();
    expect(writes).toHaveLength(1);
    expect(writes[0]).toMatchObject({
        endpoint: candidate,
        policy: {
            min_samples: 10,
            min_score: 0.95,
            max_error_rate: 0.01,
            max_p95_ms: 3000,
        },
    });
    await button("Back").click();
    await page.getByLabelText("Reviews per stage").fill("3");
    await button("Review shadow stage").click();
    await button("Approve and start shadow").click();
    await expect
        .element(page.getByText("Shadow · no customer traffic to candidate"))
        .toBeVisible();
    expect(writes[1].policy?.min_samples).toBe(3);
    expect(writes[2]).toEqual({ ...writes[1], approval_sha256: digest });
    await button("Refresh release").click();
    expect(writes).toHaveLength(3);
});
it("drops a release approval when the operator has left the workspace", async () => {
    const { writes, leave } = open();
    await review();
    await expect.element(button("Approve and start shadow")).toBeVisible();
    leave();
    await button("Approve and start shadow").click();
    expect(writes).toHaveLength(1);
});
