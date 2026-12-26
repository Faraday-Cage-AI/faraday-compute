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
import type { Proposal, Release } from "./releases.ts";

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
function open(
    health: Release["health"] = null,
    dropServerLimit = false,
    checkpoint = false,
) {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    const original = alias();
    let active = true;
    const writes: (Proposal & { approval_sha256?: string })[] = [];
    let confirmed = false;
    const stage = {
        stage_id: "a".repeat(32),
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
        config: checkpoint
            ? {
                  name: "http-next",
                  model_revision: "a".repeat(64),
                  tool_calling: "disabled",
              }
            : { name: candidate, aws: { service: "sagemaker" } },
    });
    const digest = "d".repeat(64);
    h.route = (url, opts) => {
        if (url === "/v1/inference/endpoints")
            return response(200, [destination]);
        if (url === root)
            return response(200, {
                checkpoint_rollouts: checkpoint,
                digest: original.digest,
                revision: confirmed ? 2 : 1,
                enabled: true,
                observed: confirmed ? stage : null,
                health: confirmed ? health : null,
                attempts: [],
            });
        const body = JSON.parse(String(opts.body));
        writes.push(body);
        if (url === root + "/preview")
            return response(200, {
                desired: {
                    ...stage,
                    ...body,
                    policy: dropServerLimit ? stage.policy : body.policy,
                },
                approval_sha256: digest,
            });
        if (url === root + "/apply") {
            confirmed = true;
            if (body.policy) stage.policy = body.policy;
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
        h,
        stage,
        original,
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
it("checks a new monthly balance on refresh even without a route change", async () => {
    const { h, stage, original, writes } = open();
    let blocked = true;
    h.route = (url) => {
        expect(url).toBe(root);
        return response(200, {
            digest: original.digest,
            revision: 2,
            enabled: true,
            observed: stage,
            monthly_blocker: blocked ? "project" : null,
            attempts: [],
            health: { blockers: [], needs_review: [], metrics: {} },
        });
    };
    await button("Review candidates").click();
    await expect
        .element(page.getByText(/Project budget cannot cover/))
        .toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "Review budgets" }))
        .toBeVisible();
    await page
        .getByLabelText("Reason for change")
        .fill("Verify remaining funds");
    await expect.element(button("Review 10%")).toBeDisabled();
    await expect.element(button("Review rollback")).toBeDisabled();
    await expect
        .element(button("Run one shadow check"))
        .not.toBeInTheDocument();
    blocked = false;
    await button("Refresh release").click();
    await expect.element(button("Review 10%")).toBeEnabled();
    await expect.element(button("Review rollback")).toBeEnabled();
    await expect.element(button("Run one shadow check")).toBeVisible();
    expect(writes).toHaveLength(0);
    expect(h.calls.every((req) => req.options.method !== "POST")).toBe(true);
});

it("drops a release approval when the operator has left the workspace", async () => {
    const { writes, leave } = open();
    await review();
    await expect.element(button("Approve and start shadow")).toBeVisible();
    leave();
    await button("Approve and start shadow").click();
    expect(writes).toHaveLength(1);
});

it("checks the optional server limit through review and approval, keeping dispatch separate", async () => {
    const { writes } = open({
        blockers: ["Server p95 including queue time exceeds the limit"],
        needs_review: [],
        metrics: {
            shadow: {
                total: 2,
                reviewed: 2,
                correct: 2,
                failures: 0,
                pending: 0,
                p95_ms: 52,
                service_timed: 2,
                service_p50_ms: 101,
                service_p95_ms: 851,
            },
            baseline: {
                total: 3,
                reviewed: 0,
                correct: 0,
                failures: 0,
                pending: 1,
                p95_ms: 47,
                service_timed: 2,
                service_p50_ms: null,
                service_p95_ms: null,
            },
        },
    });
    await button("Review candidates").click();
    await page.getByLabelText("Candidate model").selectOptions(candidate);
    await page.getByLabelText("Reason for change").fill("Bound wait time");
    const input = page.getByLabelText(/Max server p95/);
    for (const invalid of ["0", "100.5", "3600001"]) {
        await input.fill(invalid);
        await expect.element(button("Review shadow stage")).toBeDisabled();
    }
    await input.fill("850");
    await button("Review shadow stage").click();
    await expect
        .element(page.getByText(/Server p95 including queue time ≤ 850 ms/))
        .toBeVisible();
    expect(writes[0].policy).toMatchObject({
        max_p95_ms: 3000,
        max_service_p95_ms: 850,
    });
    await button("Approve and start shadow").click();
    await expect
        .element(page.getByRole("group", { name: "Shadow latency" }))
        .toHaveTextContent("101 ms / 851 ms");
    await expect
        .element(page.getByRole("group", { name: "Shadow latency" }))
        .toHaveTextContent("52 ms");
    await expect
        .element(page.getByRole("group", { name: "Baseline latency" }))
        .toHaveTextContent("2 of 3 server timings available");
    expect(writes[1].policy).toEqual(writes[0].policy);
    await expect
        .element(
            page.getByText("Server p95 including queue time exceeds the limit"),
        )
        .toBeVisible();
    await expect.element(button("Review 10%")).toBeDisabled();
    await expect.element(button("Review rollback")).toBeEnabled();
});

it("requires a fresh review when an older operator drops the server limit", async () => {
    const { writes } = open(null, true);
    await button("Review candidates").click();
    await page.getByLabelText("Candidate model").selectOptions(candidate);
    await page.getByLabelText("Reason for change").fill("Check limits");
    await page.getByLabelText(/Max server p95/).fill("900");
    await button("Review shadow stage").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Release limits changed");
    await expect
        .element(button("Approve and start shadow"))
        .not.toBeInTheDocument();
    expect(writes).toHaveLength(1);
});

async function interruptedShadow() {
    const { h, stage, original } = open();
    await review();
    await button("Approve and start shadow").click();
    await expect.element(page.getByLabelText("Approved prompt")).toBeVisible();
    const requests: string[] = [],
        reads: string[] = [];
    let state: "pending" | "complete" | "missing" | "offline" = "pending";
    h.route = (url, opts) => {
        if (url === root + "/shadow") {
            const body = JSON.parse(String(opts.body));
            requests.push(body.id);
            return response(503, { detail: "Interrupted check" });
        }
        if ((url !== root && !url.startsWith(root + "?")) || opts.body)
            throw Error("Unexpected write");
        reads.push(url);
        if (state === "offline")
            return response(503, { detail: "Unavailable" });
        const check = {
            request_id: requests[0],
            stage_id: stage.stage_id,
            started_at: "2026-12-01T18:00:00Z",
            status: state === "pending" ? "pending" : "completed",
            passed: state === "pending" ? null : false,
        };
        return response(200, {
            digest: original.digest,
            revision: 2,
            enabled: true,
            observed: stage,
            attempts: [],
            health: null,
            // Neither a different stage nor a later passing check is this result.
            shadow_check:
                state === "missing"
                    ? { ...check, stage_id: "b".repeat(32), passed: true }
                    : check,
            recent_shadow_checks: [
                {
                    ...check,
                    request_id: "other",
                    status: "completed",
                    passed: true,
                },
            ],
        });
    };
    await page.getByLabelText("Approved prompt").fill("Approved input");
    await page.getByLabelText("Expected answer").fill("Approved output");
    return {
        requests,
        reads,
        set: (next: typeof state) => {
            state = next;
        },
    };
}

it("locates an interrupted check by ID and stage, then reads its verdict without another request", async () => {
    const test = await interruptedShadow();
    await button("Run one shadow check").click();
    await expect
        .element(page.getByText(/Your shadow check\s+· Still pending/))
        .toBeVisible();
    await expect
        .element(button("Run one shadow check"))
        .not.toBeInTheDocument();
    await page.getByLabelText("Reason for change").fill("Review");
    await expect.element(button("Review 10%")).toBeDisabled();
    await expect.element(button("Review rollback")).toBeEnabled();
    test.set("complete");
    await button("Refresh release").click();
    await expect
        .element(page.getByText(/Your shadow check\s+· Answer differed/))
        .toBeVisible();
    await expect
        .element(page.getByText("Interrupted check"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByLabelText("Approved prompt"))
        .toHaveValue("");
    await expect
        .element(page.getByLabelText("Expected answer"))
        .toHaveValue("");
    await expect.element(button("Run one shadow check")).toBeDisabled();
    expect(test.requests).toHaveLength(1);
    const expected = root + "?shadow_request_id=" + test.requests[0];
    expect(test.reads).toEqual([expected, expected]);

    // The saved verdict is immutable even when we cannot verify the current route.
    test.set("offline");
    await button("Refresh release").click();
    await expect.element(button("Review 10%")).not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Your shadow check\s+· Answer differed/))
        .toBeVisible();
    await expect.element(page.getByText(test.requests[0])).toBeVisible();
    expect(test.reads).toEqual([expected, expected, expected]);
    await button("View request & cost").click();
    expect(test.requests).toHaveLength(1);
});

it("keeps the request ID across a failed read and requires a separate action for an unconfirmed result", async () => {
    const test = await interruptedShadow();
    test.set("offline");
    await button("Run one shadow check").click();
    await expect
        .element(page.getByText(/Your shadow check\s+· Unconfirmed/))
        .toBeVisible();
    await expect.element(page.getByText(test.requests[0])).toBeVisible();
    await expect.element(button("Review 10%")).not.toBeInTheDocument();
    test.set("missing");
    await button("Refresh release").click();
    await expect.element(button("Prepare a separate check")).toBeVisible();
    await expect
        .element(button("Run one shadow check"))
        .not.toBeInTheDocument();
    await button("Prepare a separate check").click();
    await expect.element(button("Run one shadow check")).toBeDisabled();
    await page.getByText(/Recent shadow checks/).click();
    await expect
        .element(page.getByText("Exact match", { exact: true }))
        .toBeVisible();
    await page.getByLabelText("Reason for change").fill("Review");
    await expect.element(button("Review 10%")).toBeEnabled();
    test.set("offline");
    await button("Refresh release").click();
    await expect.element(button("Review 10%")).not.toBeInTheDocument();
    expect(test.requests).toHaveLength(1);
});

it("previews pinned HTTP checkpoints on the Go operator", async () => {
    const { writes } = open(null, false, true);
    await button("Review candidates").click();
    await page.getByLabelText("Candidate model").selectOptions("http-next");
    await page.getByLabelText("Reason for change").fill("Reviewed checkpoint");
    await button("Review shadow stage").click();
    await expect.element(button("Approve and start shadow")).toBeVisible();
    expect(writes[0]?.endpoint).toBe("http-next");
});

function withAppIssue() {
    const { h, original, stage } = open();
    const id = "19a95dac-4500-4871-93a2-49a811d59778";
    let missing = "candidate";
    let percent = 0;
    h.route = (url, opts) => {
        expect(url).toBe(root);
        expect(opts.body).toBeUndefined();
        return response(200, {
            digest: original.digest,
            revision: 2,
            enabled: true,
            observed: { ...stage, percent },
            application_access: {
                checked: 1,
                issues: missing ? [{ id, name: "receiving-app", missing }] : [],
            },
            attempts: [],
            health: { blockers: [], needs_review: [], metrics: {} },
        });
    };
    return {
        h,
        id,
        update: (value: string, split: number) => {
            missing = value;
            percent = split;
        },
    };
}

it("checks prior grants even after a passing shadow result without blocking recovery", async () => {
    const { h, update } = withAppIssue();
    await button("Review candidates").click();
    await expect
        .element(page.getByText("Fix access before moving traffic"))
        .toBeVisible();
    await page.getByLabelText("Reason for change").fill("Check applications");
    await expect.element(button("Review 10%")).toBeDisabled();
    await expect.element(button("Review rollback")).toBeEnabled();
    await expect.element(page.getByLabelText("Approved prompt")).toBeVisible();
    update("", 0);
    await button("Refresh release").click();
    await expect.element(button("Review 10%")).toBeEnabled();
    await expect.element(page.getByText(/1 grant covers/)).toBeVisible();
    update("baseline", 10);
    await button("Refresh release").click();
    await expect.element(button("Review 50%")).toBeDisabled();
    update("baseline", 50);
    await button("Refresh release").click();
    await expect.element(button("Review 100%")).toBeEnabled();
    await expect
        .element(page.getByText("Check access before rollback"))
        .toBeVisible();
    expect(h.calls.every((req) => req.options.method !== "POST")).toBe(true);
});

it("opens the exact affected grant without editing permissions", async () => {
    const { h, id } = withAppIssue();
    await button("Review candidates").click();
    await button("Review access for receiving-app").click();
    expect(h.studio.detail?.params?.id).toBe(id);
    expect(h.calls.every((req) => req.options.method !== "POST")).toBe(true);
});
