import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import { openSavedServing } from "./serving.ts";
import { managedRun, sagemakerCatalog, writesOf } from "./testing/fixtures.ts";

afterEach(() => vi.unstubAllGlobals());

const parent = managedRun("stopped");
const quote = {
    run_id: parent.id,
    artifact_sha256: "d".repeat(64),
    idle_seconds: 120,
    serving_seconds: 900,
    serving_requests: 5,
    max_serving_usd: "1.236250",
    inference_reserve_per_request_usd: "0.01",
};
const monthly = {
    reason: "project",
    available_usd: "1.266249",
    required_usd: "1.286250",
    over_limit_usd: "0.000000",
    shortfall_usd: "0.020001",
};
const blocked = {
    ...quote,
    action: "blocked",
    reserved: false,
    launch_blocked: monthly,
    launch_blockers: [monthly],
    inference_hold_usd: "0.050000",
    total_hold_usd: "1.286250",
    request_fit: {
        serving_requests: 2,
        inference_hold_usd: "0.020000",
        total_hold_usd: "1.256250",
    },
};
const form = () => page.getByRole("dialog", { name: "Start inference" });
const button = (name: string) =>
    form().getByRole("button", { name, exact: true });

async function setup(reply: object) {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog();
    const reads: URLSearchParams[] = [];
    const pending = deferred<Response>();
    h.route = async (path) => {
        if (!path.startsWith(`/v1/managed-runs/${parent.id}/serve?`))
            return h.normal(path);
        reads.push(new URL(path, "https://studio.example").searchParams);
        return reads.length === 1 ? h.response(200, reply) : pending.wait();
    };
    await render(FormHost, { context: studioContext(h.studio) });
    expect(openSavedServing(h.studio, parent)).toBe(true);
    return { h, reads, pending };
}

it("keeps the saved session blocked until a new quote for just the lower count arrives", async () => {
    await page.viewport(320, 812);
    const { h, reads, pending } = await setup(blocked);
    const start = button("Start serving");
    await expect
        .element(form().getByText("Monthly project budget"))
        .toBeVisible();
    await expect
        .element(form().getByText("Inference requests · 2 of 5"))
        .toBeVisible();
    await expect.element(start).toBeDisabled();
    await button("Use 2 requests and recheck").click();
    await expect.poll(() => reads.length).toBe(2);
    const original = Object.fromEntries(reads[0]);
    expect(original.include_blocked).toBe("true");
    expect(original.prefer_warm).toBe("true");
    expect(Object.fromEntries(reads[1])).toEqual({
        ...original,
        serving_requests: "2",
    });
    await expect.element(start).toBeDisabled();
    await expect
        .element(button("Use 2 requests and recheck"))
        .not.toBeInTheDocument();
    pending.resolve(
        h.response(200, {
            ...quote,
            serving_requests: 2,
            action: "start",
            quote_sha256: "a".repeat(64),
        }),
    );
    await expect.element(start).toBeEnabled();
    await expect
        .element(form().getByText(/\$0\.02 request hold/))
        .toBeVisible();
    expect(writesOf(h.calls)).toEqual([]);
});

it("rechecks the same limits and opens a newly warm session without submitting", async () => {
    const { h, reads, pending } = await setup({
        ...blocked,
        request_fit: undefined,
    });
    await expect.element(button("Recheck limits")).toBeVisible();
    await expect.element(button("Start serving")).toBeDisabled();
    await button("Recheck limits").click();
    await expect.poll(() => reads.length).toBe(2);
    expect(reads[1].toString()).toBe(reads[0].toString());
    pending.resolve(
        h.response(200, {
            action: "reuse",
            run_id: parent.id,
            artifact_sha256: "d".repeat(64),
            additional_compute_hold_usd: "0",
            serving: { session_id: "c".repeat(32) },
        }),
    );
    await expect.element(button("View session")).toBeEnabled();
    await expect.element(button("Start serving")).not.toBeInTheDocument();
    await button("View session").click();
    expect(h.studio.detail?.key).toBe("managed-run:" + "c".repeat(32));
    expect(writesOf(h.calls)).toEqual([]);
});

it("rejects a start token attached to a blocked quote", async () => {
    const { h } = await setup({ ...blocked, quote_sha256: "c".repeat(64) });
    await expect
        .element(form().getByText(/Unable to verify this estimate/))
        .toBeVisible();
    await expect.element(button("Start serving")).toBeDisabled();
    await expect
        .element(button("Use 2 requests and recheck"))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toEqual([]);
});

it("keeps start disabled when the recheck points to different weights", async () => {
    const { h, pending } = await setup(blocked);
    await button("Use 2 requests and recheck").click();
    pending.resolve(
        h.response(200, {
            ...quote,
            serving_requests: 2,
            action: "start",
            artifact_sha256: "f".repeat(64),
            quote_sha256: "a".repeat(64),
        }),
    );
    await expect
        .element(form().getByText(/Saved weights changed/))
        .toBeVisible();
    await expect.element(button("Start serving")).toBeDisabled();
    expect(writesOf(h.calls)).toEqual([]);
});
