import { expect, it } from "vitest";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { showEnvironmentPreview } from "./actions.ts";
import {
    recheckPreview,
    submitComparison,
    type SubmissionStatus,
} from "./run.ts";
import { plan } from "./testing/fixtures.ts";

const runs = (h: Harness) =>
    h.calls.filter((c) => c.path === "/v1/environments/env/runs");

it("test_submission_recovery_never_blindly_retries_or_reuses_approval", async () => {
    let workspaceReads = 0;
    for (const mode of ["rejected", "unknown", "existing", "accepted"]) {
        const h = connectHarness(createHarness());
        showEnvironmentPreview(h.studio, "env", plan());
        const preview = h.studio.environmentPreview;
        if (!preview) throw new Error("No preview");
        const runId = preview.runId;
        h.route = async (path) => {
            if (path === "/v1/environments/env/runs") {
                if (mode === "accepted") return h.response(201, { id: runId });
                if (mode === "unknown")
                    return h.response(500, { detail: "Request failed" });
                return h.response(409, {
                    detail: "Request failed",
                    comparison_admission: {
                        state: mode,
                        run_id: runId,
                        issues: [
                            {
                                code: "queue_full",
                                message: "Queue full",
                                next_step: "Refresh the preview",
                            },
                        ],
                    },
                });
            }
            if (path === "/v1/data/workspace") {
                workspaceReads++;
                return h.response(500, { detail: "Could not refresh" });
            }
            return h.normal(path);
        };
        const shown: SubmissionStatus[] = [];
        const headers = { "Idempotency-Key": runId };
        await expect(
            submitComparison(h.studio, preview, headers, (s) => shown.push(s)),
        ).rejects.toThrow();
        expect(runs(h)).toHaveLength(1);
        const [sent] = runs(h);
        expect(sent.options.headers["Idempotency-Key"]).toBe(runId);
        expect(JSON.parse(String(sent.options.body))).toMatchObject({
            approved: true,
            approved_plan: "approved",
            models: ["baseline"],
        });
        expect(shown[0]).toEqual({ kind: "submitting" });
        const last = shown.at(-1);
        if (mode === "rejected") {
            expect(preview.started).toBe(false);
            expect(preview.needsReview).toBe(true);
            expect(last).toMatchObject({ kind: "rejected" });
            expect(h.studio.detail?.label).toBe("Not submitted");
        } else {
            expect(preview.started).toBe(true);
            expect(last?.kind).toBe(mode === "unknown" ? "unknown" : "saved");
            expect(h.studio.detail?.label).toBe(
                mode === "unknown" ? "Status unconfirmed" : "Comparison saved",
            );
        }
        // No outcome lets the same approval be sent again.
        await expect(
            submitComparison(h.studio, preview, headers, () => {}),
        ).rejects.toThrow(/Refresh the preview/);
        expect(runs(h)).toHaveLength(1);
    }
    expect(workspaceReads).toBe(1);
});

it("opens the saved report once the run is accepted", async () => {
    const h = connectHarness(createHarness());
    showEnvironmentPreview(h.studio, "env", plan());
    const preview = h.studio.environmentPreview;
    if (!preview) throw new Error("No preview");
    h.route = async (path) =>
        path === "/v1/environments/env/runs"
            ? h.response(201, { id: preview.runId })
            : h.normal(path);
    await submitComparison(h.studio, preview, {}, () => {});
    expect(h.studio.detail).toMatchObject({
        key: `environment-report:${preview.runId}`,
        view: "environment-report",
    });
});

it("drops an outcome once another view replaced the preview", async () => {
    const h = connectHarness(createHarness());
    showEnvironmentPreview(h.studio, "env", plan());
    const preview = h.studio.environmentPreview;
    if (!preview) throw new Error("No preview");
    let release = () => {};
    h.route = (path) =>
        path === "/v1/environments/env/runs"
            ? new Promise((resolve) => {
                  release = () => resolve(h.response(500, { detail: "Lost" }));
              })
            : h.normal(path);
    const shown: SubmissionStatus[] = [];
    const sent = submitComparison(h.studio, preview, {}, (s) => shown.push(s));
    await new Promise((resolve) => setTimeout(resolve, 0));
    h.studio.closeDetail();
    release();
    await expect(sent).rejects.toThrow("Lost");
    expect(shown).toEqual([{ kind: "submitting" }]);
});

it("refreshes a preview with the same choices and a new run ID", async () => {
    const h = connectHarness(createHarness());
    showEnvironmentPreview(h.studio, "env", plan());
    const preview = h.studio.environmentPreview;
    if (!preview) throw new Error("No preview");
    h.route = async (path, options) =>
        path === "/v1/environments/env/benchmark-plan"
            ? h.response(200, plan({ spec: JSON.parse(String(options.body)) }))
            : h.normal(path);
    await recheckPreview(h.studio, preview);
    expect(h.studio.environmentPreview?.runId).not.toBe(preview.runId);
    expect(h.studio.environmentPreview?.plan.spec).toEqual(preview.plan.spec);

    const started = h.studio.environmentPreview;
    if (!started) throw new Error("No preview");
    started.started = true;
    await recheckPreview(h.studio, started);
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
});
