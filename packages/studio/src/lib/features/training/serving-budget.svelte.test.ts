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

async function setup(reply: object, initial = sagemakerCatalog()) {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = initial;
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

const rates = {
    region: "us-east-1",
    reviewed_on: "2026-12-21",
    training: { "ml.g6.xlarge": "1.1", "ml.g5.xlarge": "1.4" },
    serving: { "ml.g6.xlarge": "1.3", "ml.g5.xlarge": "1.2" },
};
const priced = {
    ...quote,
    action: "start" as const,
    quote_sha256: "3".repeat(64),
    profile_sha256: "a".repeat(64),
    customer_compute: {
        provider: "aws",
        owner: "customer",
        workspace: "home",
        reference_suffix: "1234",
    } as const,
    hourly_usd: "1.515",
    cleanup_seconds: 1800,
    gpu_rates: rates,
    session_pricing: {
        overhead_usd: "0.10",
        options: [
            {
                instance_type: "ml.g5.xlarge",
                hourly_usd: "1.2",
                full_session_usd: "1.000000",
            },
            {
                instance_type: "ml.g6.xlarge",
                hourly_usd: "1.3",
                full_session_usd: "1.075000",
            },
        ],
    },
};
const catalog = () =>
    sagemakerCatalog({
        compute: { profile_sha256: priced.profile_sha256, serve_saved: true },
        customer_compute: priced.customer_compute,
        workspace_policy: {
            tenant: "synthetic",
            workspace_role: "operator",
            synthetic_only: true,
            eval_suites: false,
        },
        compute_rate: {
            instance_types: ["ml.g6.xlarge", "ml.g5.xlarge"],
            hourly_usd: "1.515",
            run_overhead_usd: "0.10",
            cleanup_seconds: 1800,
            gpu_rates: structuredClone(rates),
        },
    });

it("shows the full session in placement order and rechecks changed prices without posting", async () => {
    await page.viewport(320, 812);
    const h = connectHarness(createHarness(), {
        workspace_role: "operator",
        synthetic_only: true,
    });
    h.studio.managed.catalog = catalog();
    const reads: string[] = [];
    h.route = async (path) => {
        if (path.startsWith("/v1/managed-runs/catalog?"))
            return h.response(200, catalog());
        if (path === "/v1/managed-runs") return h.response(200, { items: [] });
        if (!path.startsWith("/v1/managed-runs/" + parent.id + "/serve?"))
            return h.normal(path);
        reads.push(path);
        return h.response(200, priced);
    };
    await render(FormHost, { context: studioContext(h.studio) });
    expect(openSavedServing(h.studio, parent)).toBe(true);
    const start = button("Start serving");
    const panel = form().getByRole("region", { name: "Session cost estimate" });
    await expect.element(panel).toBeVisible();
    await expect.element(start).toBeEnabled();
    await expect
        .element(panel)
        .toHaveTextContent(/A10G.*1\.2\/h.*\$1.*L4.*1\.3\/h.*\$1\.075/);
    await expect
        .element(panel)
        .toHaveTextContent(/30m 00s cleanup.*0\.1 overhead/);
    await expect
        .element(form().getByText(/\$1\.23625 compute hold/))
        .toBeVisible();
    expect(panel.element().scrollWidth).toBeLessThanOrEqual(
        panel.element().clientWidth,
    );
    h.studio.managed.catalog.compute_rate!.gpu_rates!.reviewed_on =
        "2026-12-22";
    await expect.element(start).toBeDisabled();
    await expect.element(panel).not.toBeInTheDocument();
    await button("Refresh prices").click();
    await expect.element(start).toBeEnabled();
    await expect.element(panel).toBeVisible();
    expect(reads).toEqual([reads[0], reads[0]]);
    expect(writesOf(h.calls)).toEqual([]);
});

it.each(["wrong cost", "ineligible", "no rates", "less cleanup", "wrong hold"])(
    "rejects %s in a serving preview",
    async (fault) => {
        const reply = structuredClone(priced);
        if (fault === "wrong cost")
            reply.session_pricing.options[0].full_session_usd = "0.000001";
        if (fault === "ineligible") reply.session_pricing.options.reverse();
        if (fault === "no rates") Reflect.deleteProperty(reply, "gpu_rates");
        if (fault === "less cleanup") reply.cleanup_seconds = 60;
        if (fault === "wrong hold") reply.max_serving_usd = "0.01";
        const { h } = await setup(reply, catalog());
        await expect.element(button("Refresh prices")).toBeVisible();
        await expect.element(button("Start serving")).toBeDisabled();
        expect(writesOf(h.calls)).toEqual([]);
    },
);

it("requires a new review if the operator rejects a price at submit time", async () => {
    const h = connectHarness(createHarness(), {
        workspace_role: "operator",
        synthetic_only: true,
    });
    h.studio.managed.catalog = catalog();
    let reads = 0;
    h.route = async (path, options) => {
        if (path.startsWith("/v1/managed-runs/catalog?"))
            return h.response(200, catalog());
        if (path === "/v1/managed-runs") return h.response(200, { items: [] });
        if (path.endsWith("/serve") && options.method === "POST")
            return h.response(409, {
                detail: "Review the current serving limits and cost before starting",
            });
        if (path.includes("/serve?"))
            return h.response(200, {
                ...priced,
                quote_sha256: String(++reads).repeat(64),
            });
        return h.normal(path);
    };
    await render(FormHost, { context: studioContext(h.studio) });
    expect(openSavedServing(h.studio, parent)).toBe(true);
    const start = button("Start serving");
    const panel = form().getByRole("region", { name: "Session cost estimate" });
    await expect.element(start).toBeEnabled();
    await start.click();
    await expect.element(button("Refresh prices")).toBeVisible();
    await expect.element(start).toBeDisabled();
    await expect.element(panel).not.toBeInTheDocument();
    const rejection = form().getByText(
        /Review the current serving limits and cost/,
    );
    await expect.element(rejection).toBeVisible();
    expect(reads).toBe(1);
    await button("Refresh prices").click();
    await expect.element(panel).toBeVisible();
    await expect.element(start).toBeEnabled();
    await expect.element(rejection).not.toBeInTheDocument();
    expect(reads).toBe(2);
    expect(writesOf(h.calls)).toHaveLength(1);
});

it("removes approval when the compute profile changes while viewing prices", async () => {
    const { h } = await setup(priced, catalog());
    const start = button("Start serving");
    await expect.element(start).toBeEnabled();
    h.studio.managed.catalog!.compute!.profile_sha256 = "f".repeat(64);
    await expect.element(start).toBeDisabled();
    await expect
        .element(form().getByText(/Compute account changed/))
        .toBeVisible();
    await expect
        .element(form().getByText(/compute hold/))
        .not.toBeInTheDocument();
    await expect
        .element(form().getByRole("region", { name: "Session cost estimate" }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toEqual([]);
});
