import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    until,
} from "#lib/test/studio-harness.ts";
import {
    canServeManagedRun,
    clearManagedFilters,
    loadManagedActivity,
    loadManagedRun,
    managedActive,
    managedActivity,
    managedAllowance,
    managedAvailability,
    managedCheckedTime,
    managedComputeEstimates,
    managedEvaluationRows,
    syntheticTestRows,
    managedLeaseNotice,
    managedServing,
    managedListSummary,
    managedMethodLabel,
    managedModelChoices,
    managedMoney,
    managedPendingNotice,
    managedPerformance,
    managedPoll,
    managedRunActions,
    managedRunDetail,
    managedRunMessage,
    managedStages,
    managedStatusLabel,
    managedStatusTone,
    managedTrainingSummary,
    matchingManagedRuns,
    newManagedState,
    managedUpdatesInterrupted,
    recoverManagedRun,
    refreshManagedRuns,
    retryManagedRun,
    retryPendingManagedRun,
    sessionDuration,
    sessionTiming,
    startManagedListPolling,
    startManagedRunPolling,
    stopManagedPolling,
    stopManagedRun,
    submitManagedRun,
    trainingProfile,
    upsertManagedRun,
} from "./managed.ts";
import {
    managedRun as record,
    runId,
    sagemakerCatalog,
    servableRun,
    writesOf,
} from "./testing/fixtures.ts";

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("managed run submissions", () => {
    it("keeps a newer pending request when an old response arrives on the same connection", async () => {
        const h = connectHarness(createHarness());
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const launch = submitManagedRun(h.studio, { id: runId });
        await until(() => reply.requested);
        h.studio.managed.pending = {
            id: "b".repeat(32),
            body: "{}",
            path: "/v1/managed-runs",
            epoch: h.studio.epoch,
        };
        const newer = h.studio.managed.pending;
        reply.resolve(response(202, record("queued")));
        expect(await launch).toBeNull();
        expect(h.studio.managed.pending).toBe(newer);
        expect(h.studio.managed.items).toEqual([]);
        expect(h.calls).toHaveLength(1);
    });

    it("looks up a lost start once by the original ID without another write", async () => {
        const h = connectHarness(createHarness());
        const id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
        h.route = async (path, options) => {
            if (options.method === "POST") throw new Error("interrupted");
            expect(path).toBe("/v1/managed-runs/" + id);
            return response(200, record("queued"));
        };
        const run = await submitManagedRun(h.studio, { id });
        expect(run?.id).toBe(runId);
        expect(h.calls).toHaveLength(2);
        expect(writesOf(h.calls)).toHaveLength(1);
        expect(h.studio.managed.pending).toBeNull();
        expect(h.studio.managed.items.map((r) => r.id)).toEqual([runId]);
        expect(h.studio.detail).toBeNull();
    });

    it("serializes retries and checks, even before the first response arrives", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const post = deferred<Response>();
        h.route = async (_path, options) =>
            options.method === "POST" ? post.wait() : response(404, {});
        const first = submitManagedRun(studio, { id: runId });
        await until(() => post.requested);
        expect(managedPendingNotice(studio.managed)).toBeNull();
        await expect(retryManagedRun(studio)).rejects.toThrow();
        expect(await recoverManagedRun(studio)).toBeNull();
        expect(h.calls).toHaveLength(1);
        post.resolve(response(502, {}));
        expect(await first).toBeNull();
        expect(h.calls).toHaveLength(2);

        const read = deferred<Response>();
        h.route = () => read.wait();
        const check = recoverManagedRun(studio);
        await until(() => read.requested);
        await expect(retryManagedRun(studio)).rejects.toThrow();
        expect(await recoverManagedRun(studio)).toBeNull();
        expect(h.calls).toHaveLength(3);
        read.resolve(response(404, {}));
        await expect(check).rejects.toThrow("No run is recorded yet");

        const retryReply = deferred<Response>();
        h.route = () => retryReply.wait();
        const retry = retryManagedRun(studio);
        await until(() => retryReply.requested);
        await expect(retryManagedRun(studio)).rejects.toThrow();
        expect(await recoverManagedRun(studio)).toBeNull();
        retryReply.resolve(response(202, record("queued")));
        expect((await retry)?.id).toBe(runId);
        expect(writesOf(h.calls)).toHaveLength(2);
        expect(h.calls).toHaveLength(4);
    });

    it("ignores a lost start lookup after changing workspaces", async () => {
        const h = connectHarness(createHarness());
        const lookup = deferred<Response>();
        h.route = async (_path, options) =>
            options.method === "POST" ? response(408, {}) : lookup.wait();
        const launch = submitManagedRun(h.studio, { id: runId });
        await until(() => lookup.requested);
        h.studio.epoch++;
        h.studio.managed = newManagedState();
        lookup.resolve(response(200, record("queued")));
        expect(await launch).toBeNull();
        expect(h.studio.managed).toEqual(newManagedState());
        expect(h.studio.detail).toBeNull();
        expect(writesOf(h.calls)).toHaveLength(1);
    });

    it("leaves the form editable only after a first explicit restart refusal", async () => {
        const h = connectHarness(createHarness());
        h.route = () =>
            response(503, { status: "draining" }, false, {
                "Retry-After": "5",
                "X-Faraday-Request-Accepted": "false",
            });
        await expect(submitManagedRun(h.studio, { id: runId })).rejects.toThrow(
            "This request was not submitted. Try again in 5 seconds.",
        );
        expect(h.studio.managed.pending).toBeNull();
        expect(h.calls).toHaveLength(1);
        expect(writesOf(h.calls)).toHaveLength(1);
        expect(h.studio.writes).toBe(0);
    });

    it.each([502, 503])(
        "keeps an uncertain %i receipt locked even if a later retry is declined",
        async (status) => {
            const h = connectHarness(createHarness());
            const body = { id: runId };
            const time = Date.now();
            const clock = vi.spyOn(Date, "now").mockReturnValue(time);
            h.route = () =>
                response(status, {}, false, { "Retry-After": "60" });
            expect(await submitManagedRun(h.studio, body)).toBeNull();
            expect(h.calls).toHaveLength(1);
            await expect(
                submitManagedRun(h.studio, { id: "b".repeat(32) }),
            ).rejects.toThrow(/previous submission/);
            clock.mockReturnValue(time + 59999);
            await expect(retryManagedRun(h.studio)).rejects.toThrow(
                /Wait for Studio/,
            );
            await expect(recoverManagedRun(h.studio)).rejects.toThrow(
                /Wait for Studio/,
            );
            expect(h.calls).toHaveLength(1);
            clock.mockReturnValue(time + 60000);
            h.route = () =>
                response(503, {}, false, {
                    "Retry-After": "2",
                    "X-Faraday-Request-Accepted": "false",
                });
            expect(await retryManagedRun(h.studio)).toBeNull();
            expect(h.calls).toHaveLength(2);
            expect(writesOf(h.calls).map((call) => call.options.body)).toEqual([
                JSON.stringify(body),
                JSON.stringify(body),
            ]);
            expect(h.studio.managed.pending?.id).toBe(runId);
            clock.mockReturnValue(time + 62000);
            h.route = () => response(200, record("queued"));
            expect((await recoverManagedRun(h.studio))?.id).toBe(runId);
            expect(h.studio.managed.pending).toBeNull();
            expect(writesOf(h.calls)).toHaveLength(2);
        },
    );

    it("never checks a rejected first request or confirms an unrelated run", async () => {
        const h = connectHarness(createHarness());
        h.route = async () => response(409, { detail: "limits changed" });
        await expect(submitManagedRun(h.studio, { id: runId })).rejects.toThrow(
            "limits changed",
        );
        expect(h.calls).toHaveLength(1);
        h.route = async (_path, options) =>
            options.method === "POST"
                ? response(504, {})
                : response(200, { ...record("queued"), id: "b".repeat(32) });
        expect(await submitManagedRun(h.studio, { id: runId })).toBeNull();
        expect(h.calls).toHaveLength(3);
        expect(h.studio.managed.pending?.id).toBe(runId);
        expect(h.studio.managed.items).toEqual([]);
    });
    it("pins the same compute profile on a manual retry after a catalog refresh", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const pin = "a".repeat(64);
        const next = "b".repeat(64);
        const path = "/v1/managed-runs/drafts/reviewed";
        const body = { id: record().id };
        const catalog = (profile_sha256: string) =>
            sagemakerCatalog({ compute: { profile_sha256 } });
        studio.managed.catalog = catalog(pin);
        expect(() => trainingProfile(catalog("malformed"))).toThrow(
            /Compute settings/,
        );
        expect(() => trainingProfile(catalog(pin), {})).toThrow(
            /Compute settings/,
        );
        expect(() =>
            trainingProfile(catalog(pin), { profile_sha256: next }),
        ).toThrow(/Compute settings/);
        await expect(
            submitManagedRun(studio, body, path, next),
        ).rejects.toThrow(/Compute settings/);
        await expect(submitManagedRun(studio, body, path)).rejects.toThrow(
            /Compute settings/,
        );
        expect(writesOf(h.calls)).toHaveLength(0);
        h.route = async () => {
            throw new Error("lost reply");
        };
        const reviewed = "d".repeat(64);
        await submitManagedRun(studio, body, path, pin, reviewed);
        studio.managed.catalog = catalog(next);
        h.route = async () => response(409, { detail: "Review again" });
        await retryManagedRun(studio);
        const writes = writesOf(h.calls);
        expect(writes).toHaveLength(2);
        for (const x of writes) {
            expect(
                new Headers(x.options.headers).get("X-Faraday-Profile-SHA256"),
            ).toBe(pin);
            expect(
                new Headers(x.options.headers).get("X-Faraday-Workflow-SHA256"),
            ).toBe(reviewed);
            expect(x.path).toBe(path);
            expect(x.options.body).toBe(JSON.stringify(body));
        }
        expect(studio.managed.pending?.profile).toBe(pin);
    });
    it("test_uncertain_submission_preserves_exact_request_and_never_automatically_retries", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const writes = () => writesOf(h.calls);
        const body = {
            id: record().id,
            name: "first",
            max_training_usd: "1.000001",
        };
        h.route = async () => {
            throw new Error("lost response");
        };
        expect(await submitManagedRun(studio, body)).toBeNull();
        expect(writes()).toHaveLength(1);
        const exact = studio.managed.pending?.body;
        expect(exact).toBe(JSON.stringify(body));
        body.name = "edited";
        await expect(submitManagedRun(studio, body)).rejects.toThrow(
            /previous submission/,
        );
        expect(writes()).toHaveLength(1);

        h.route = async () => response(200, {});
        await retryManagedRun(studio);
        expect(studio.managed.pending?.body).toBe(exact);
        expect(writes()[1].options.body).toBe(exact);

        h.route = async () => response(409, { detail: "unavailable" });
        await retryManagedRun(studio);
        expect(studio.managed.pending?.body).toBe(exact);
        expect(writes()[2].options.body).toBe(exact);

        h.route = async () => response(200, record("queued"));
        await retryManagedRun(studio);
        expect(writes()[3].options.body).toBe(exact);
        expect(writes()[3].path).toBe("/v1/managed-runs");
        expect(studio.managed.pending).toBeNull();
        expect(studio.managed.items).toHaveLength(1);

        h.route = async () => response(422, { detail: "invalid budget" });
        await expect(submitManagedRun(studio, { id: "id-2" })).rejects.toThrow(
            /invalid budget/,
        );
        expect(studio.managed.pending).toBeNull();

        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const delayed = submitManagedRun(studio, { id: "id-3" });
        studio.epoch++;
        studio.managed = newManagedState();
        reply.resolve(response(200, record("queued")));
        expect(await delayed).toBeNull();
        expect(studio.managed.items).toEqual([]);
        expect(studio.managed.pending).toBeNull();
    });

    it("treats a request timeout as uncertain and keeps it pending", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        h.route = async () => response(408, { detail: "timeout" });
        expect(await submitManagedRun(studio, { id: runId })).toBeNull();
        expect(studio.managed.pending?.id).toBe(runId);
        expect(managedPendingNotice(studio.managed)).toEqual({
            title: "Check your last submission",
            message: "Studio could not confirm whether this run started.",
            hint: "Retry can start the run and reserve its budget. It keeps the same ID and settings.",
        });
        expect(managedPendingNotice(newManagedState())).toBeNull();
    });

    it("refuses a retry when nothing is pending or the connection changed", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        await expect(retryManagedRun(studio)).rejects.toThrow(
            "Check the previous submission first.",
        );
        h.route = async () => {
            throw new Error("lost");
        };
        await submitManagedRun(studio, { id: runId });
        studio.epoch++;
        await expect(retryManagedRun(studio)).rejects.toThrow(
            "Check the previous submission first.",
        );
        expect(writesOf(h.calls)).toHaveLength(1);
    });

    it("recovers a pending submission only once its run is confirmed", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        expect(await recoverManagedRun(studio)).toBeNull();
        h.route = async () => {
            throw new Error("lost");
        };
        const id = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
        await submitManagedRun(studio, { id });

        h.route = async () => response(404, { detail: "missing" });
        await expect(recoverManagedRun(studio)).rejects.toThrow(
            "No run is recorded yet. Retry the same request to keep its ID and avoid a duplicate.",
        );
        expect(h.calls.at(-1)?.path).toBe(`/v1/managed-runs/${id}`);
        h.route = async () => response(503, { detail: "down" });
        await expect(recoverManagedRun(studio)).rejects.toThrow(
            "Could not confirm this run. Keep its ID and check again.",
        );
        h.route = async () =>
            response(200, { ...record(), id: "b".repeat(32) });
        await expect(recoverManagedRun(studio)).rejects.toThrow(
            "Run identity was not confirmed.",
        );
        expect(studio.managed.pending).not.toBeNull();

        h.route = async () => response(200, record("queued"));
        const run = await recoverManagedRun(studio);
        expect(run?.id).toBe(runId);
        expect(studio.managed.pending).toBeNull();
        expect(studio.managed.items.map((r) => r.id)).toEqual([runId]);
        expect(studio.detail).toMatchObject({
            key: `managed-run:${runId}`,
            view: "managed-run",
            params: { id: runId },
        });
        expect(writesOf(h.calls)).toHaveLength(1);
    });

    it("loads the stopping run after a stop request", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        h.route = async () =>
            response(200, { ...record("training", 2), stop_requested: true });
        const run = await stopManagedRun(studio, runId);
        expect(h.calls[0].path).toBe(`/v1/managed-runs/${runId}/stop`);
        expect(h.calls[0].options.method).toBe("POST");
        expect(run && managedStatusLabel(run)).toBe("Stopping");
        expect(studio.managed.items).toHaveLength(1);
    });
});

describe("upsertManagedRun", () => {
    it("rejects incomplete responses and never replaces a newer revision", () => {
        const managed = newManagedState();
        expect(() => upsertManagedRun(managed, { id: runId })).toThrow(
            "Run response is incomplete. Check its status again.",
        );
        expect(() =>
            upsertManagedRun(managed, { ...record(), id: "RUN" }),
        ).toThrow(/incomplete/);
        expect(upsertManagedRun(managed, record("training", 3))).toBe(true);
        expect(upsertManagedRun(managed, record("queued", 2))).toBe(false);
        expect(managed.items[0].phase).toBe("training");
        expect(upsertManagedRun(managed, record("serving", 3))).toBe(true);
        expect(managed.items.map((r) => r.phase)).toEqual(["serving"]);
    });

    it("keeps the newest 100 runs, newest first", () => {
        const managed = newManagedState();
        managed.items = Array.from({ length: 100 }, (_, i) => ({
            ...record(),
            id: i.toString(16).padStart(32, "0"),
            created_at: `2026-12-08T00:00:${String(i % 60).padStart(2, "0")}Z`,
        }));
        const newest = {
            ...record(),
            id: "f".repeat(32),
            created_at: "2026-12-10T00:00:00Z",
        };
        upsertManagedRun(managed, newest);
        expect(managed.items).toHaveLength(100);
        expect(managed.items[0].id).toBe(newest.id);
    });
});

describe("managed run list", () => {
    it("test_run_filters_combine_and_clear_without_losing_current_results", () => {
        const h = createHarness();
        const { studio } = h;
        const first = record("training");
        const second = {
            ...record("stopped"),
            id: "b".repeat(32),
            request: {
                ...record().request,
                name: "support-v2",
                model: "other",
            },
        };
        const third = {
            ...record("serving"),
            id: "c".repeat(32),
            request: { ...record().request, name: "support-v3" },
        };
        const managed = studio.managed;
        managed.items = [first, second, third];
        managed.filter = "active";
        managed.model = "tiny";
        studio.filter = "support";
        expect(
            matchingManagedRuns(managed, studio.filter).map((r) => r.id),
        ).toEqual([third.id]);
        expect(managedListSummary(managed, studio.filter)).toEqual({
            text: "1 run of 3",
            filtered: true,
        });
        managed.filter = "inactive";
        expect(matchingManagedRuns(managed, studio.filter)).toHaveLength(0);
        // New rows from polling use the same filters; they never reset a selected model.
        const next = {
            ...second,
            id: "d".repeat(32),
            request: { ...second.request, model: "tiny" },
        };
        upsertManagedRun(managed, next);
        expect(matchingManagedRuns(managed, studio.filter)[0].id).toBe(next.id);
        clearManagedFilters(studio);
        expect(studio.filter).toBe("");
        expect(managed.model).toBe("");
        expect(managed.filter).toBe("all");
        expect(matchingManagedRuns(managed, studio.filter)).toHaveLength(4);
        expect(managedListSummary(managed, "")).toEqual({
            text: "4 runs",
            filtered: false,
        });
        const hostile = {
            ...first,
            request: { ...first.request, model: "<img src=x>" },
        };
        managed.items = [hostile];
        // The value is text for the select option; rendering escapes it.
        expect(managedModelChoices(managed)).toEqual(["<img src=x>"]);
        managed.items = Array(100).fill(first);
        expect(managedListSummary(managed, "").text).toMatch(
            /Latest 100 loaded/,
        );
    });

    it("searches names, models, IDs and methods, and keeps the chosen model", () => {
        const managed = newManagedState();
        const dpo = {
            ...record(),
            id: "e".repeat(32),
            request: {
                ...record().request,
                model: "zeta",
                recipe: { method: "dpo" },
            },
        };
        managed.items = [record(), dpo];
        expect(matchingManagedRuns(managed, "DPO").map((r) => r.id)).toEqual([
            dpo.id,
        ]);
        expect(matchingManagedRuns(managed, "eeee")).toHaveLength(1);
        expect(
            matchingManagedRuns(
                managed,
                " EEEEEEEE-EEEE-EEEE-EEEE-EEEEEEEEEEEE ",
            ),
        ).toEqual([dpo]);
        expect(matchingManagedRuns(managed, "ee-ee")).toHaveLength(0);
        managed.model = "alpha";
        expect(managedModelChoices(managed)).toEqual(["alpha", "tiny", "zeta"]);
    });

    it("reports availability, errors first, then compute setup", () => {
        const managed = newManagedState();
        expect(managedAvailability(managed)).toEqual({
            kind: "setup",
            status: "Compute not connected",
            reason: "Managed compute is not configured.",
        });
        managed.catalog = { models: [], available: false, reason: "Offline" };
        expect(managedAvailability(managed)).toMatchObject({
            reason: "Offline",
        });
        managed.catalog = {
            models: [],
            available: true,
            execution: "local-qualification",
        };
        expect(managedAvailability(managed)).toEqual({
            kind: "local",
            message:
                "Local CPU qualification · Synthetic data only · No external compute charge",
        });
        managed.catalog = sagemakerCatalog();
        expect(managedAvailability(managed)).toEqual({ kind: "ready" });
        managed.error = "Training runs could not be loaded.";
        expect(managedAvailability(managed)).toEqual({
            kind: "error",
            message: "Training runs could not be loaded.",
        });
    });

    it("shows when the list was last checked", () => {
        expect(managedCheckedTime(null)).toBe("");
        expect(managedCheckedTime(Date.now())).toMatch(/^Updated /);
    });
});

describe("managed run labels", () => {
    it("labels sessions and their staging with the saved-weight check", () => {
        const session = {
            ...record("staging"),
            serving_from: "b".repeat(32),
        };
        expect(managedStatusLabel(session)).toBe("Checking weights");
        expect(managedStatusLabel(record("staging"))).toBe("Preparing data");
        expect(managedStatusLabel(record("verifying"))).toBe(
            "Checking weights",
        );
        expect(managedMethodLabel(session)).toBe("Inference session");
        expect(managedMethodLabel(record())).toBe("SFT · examples");
        expect(
            managedMethodLabel({
                ...record(),
                request: { ...record().request, recipe: { method: "sft_env" } },
            }),
        ).toBe("Workflow SFT · LoRA");
        expect(managedRunMessage(session)).toBe(
            "Checking saved weights and data permissions.",
        );
        expect(managedRunMessage(record("staging"))).toBe(
            "Checking permissions and preparing the training partition.",
        );
        expect(managedRunDetail(session)).toEqual({
            key: `managed-run:${runId}`,
            title: "first-run",
            label: "tiny · Inference session",
            view: "managed-run",
            params: { id: runId },
        });
    });

    it.each([
        ["allocating", "Waiting for GPU"],
        ["loading_data", "Loading training data"],
        ["optimizing", "Training"],
        ["saving_weights", "Saving weights"],
    ])(
        "shows the worker stage for %s and clears it when training ends",
        (provider_status, label) => {
            const run = {
                ...record("training"),
                progress: { provider_status },
            };
            expect(managedStatusLabel(run)).toBe(label);
            expect(managedStatusLabel({ ...run, stop_requested: true })).toBe(
                "Stopping",
            );
            expect(managedStatusLabel({ ...run, phase: "stopped" })).toBe(
                "Stopped",
            );
        },
    );

    it("labels stopping, unknown phases and status tones", () => {
        const stopping = { ...record("training"), stop_requested: true };
        expect(managedStatusLabel(stopping)).toBe("Stopping");
        expect(managedRunMessage(stopping)).toMatch(/^Stop requested/);
        expect(
            managedStatusLabel({ ...record("stopped"), stop_requested: true }),
        ).toBe("Stopped");
        expect(managedStatusLabel(record("new_phase"))).toBe("new phase");
        expect(managedStatusLabel(record("evaluation_failed"))).toBe(
            "Below quality threshold",
        );
        expect(managedStatusTone(record("serving"))).toBe("good");
        expect(managedStatusTone(record("attention"))).toBe("bad");
        expect(managedStatusTone(record("training"))).toBe("");
        expect(managedActive(record("artifact_ready"))).toBe(false);
        expect(managedActive(record("queued"))).toBe(true);
        expect(
            managedRunMessage({
                ...record("training"),
                progress: { provider_status: "allocating" },
            }),
        ).toBe("Waiting for GPU capacity.");
        expect(managedRunMessage(record("unknown"))).toBe(
            "Check the recorded activity.",
        );
    });

    it("formats recorded amounts without claiming a missing one", () => {
        expect(managedMoney(null)).toBe("Unrecorded");
        expect(managedMoney(undefined)).toBe("Unrecorded");
        expect(managedMoney("1.236250")).toMatch(/^\$1.23625$/);
    });
});

describe("managed run progress", () => {
    it("shows only distinct, ordered synthetic test rows consistent with the score", () => {
        const positions = { incorrect: [1, 4], errors: [2] };
        const result = {
            total: 4,
            passed: 1,
            errors: 1,
            synthetic_test_rows: positions,
        };
        expect(syntheticTestRows(result)).toEqual(positions);
        for (const incorrect of [
            [0, 4],
            [1, 5],
            [1, 1],
            [1],
            [1, 2],
            [4, 1],
            [1, 3.5],
        ]) {
            expect(
                syntheticTestRows({
                    ...result,
                    synthetic_test_rows: { ...positions, incorrect },
                }),
            ).toBeUndefined();
        }
        expect(syntheticTestRows({ ...result, errors: 0 })).toBeUndefined();
    });

    it("test_rendering_escapes_names_and_does_not_claim_streaming_metrics_or_rlhf", () => {
        const r = record();
        const stages = managedStages(r);
        expect(stages.map((s) => s.value)).toEqual([
            "Awaiting result",
            "Awaiting export",
            "Awaiting result",
            "Not serving",
        ]);
        expect(JSON.stringify(stages)).not.toMatch(/%|RLHF/);
        const failed = {
            ...r,
            phase: "evaluation_failed",
            progress: {
                artifact: {},
                evaluation: {
                    score: 0,
                    min_score: 0.9,
                    passed: 0,
                    total: 4,
                    errors: 0,
                    metric: "exact_match",
                },
            },
        };
        const actions = managedRunActions(failed, newManagedState());
        expect(actions.files).toBe(true);
        expect(actions.tryModel).toBe(false);
        const rows = managedEvaluationRows(failed.progress.evaluation);
        expect(rows).toEqual([
            ["Score", "0.0%"],
            ["Required", "90.0%"],
            ["Metric", "exact match"],
            ["Cases / errors", "4 / 0"],
        ]);
    });

    it("separates missed answers from rejected replies without showing raw error strings", () => {
        const evaluation = {
            total: 10,
            passed: 4,
            errors: 5,
            failure_counts: { timeout: 2, length_limit: 3 },
        };
        const rows = managedEvaluationRows(evaluation);
        expect(rows).toContainEqual(["Hit the output limit", "3"]);
        expect(rows).toContainEqual(["Timed out", "2"]);
        expect(rows).toContainEqual(["Incorrect finished answers", "1"]);
        const invalidCounts: Record<string, number>[] = [
            { timeout: 2 },
            { private: 5 },
            { length_limit: 4.5, timeout: 0.5 },
        ];
        for (const counts of invalidCounts) {
            const invalid = { ...evaluation, failure_counts: counts };
            expect(managedEvaluationRows(invalid)).toEqual(
                managedEvaluationRows({
                    ...evaluation,
                    failure_counts: undefined,
                }),
            );
        }
    });

    it("distinguishes missing results on finished runs from stages still in progress", () => {
        for (const phase of ["stopped", "failed", "evaluation_failed"]) {
            const ended = record(phase);
            expect(managedStages(ended).map((s) => s.value)).toEqual([
                "No result",
                "No export",
                "No result",
                "Not serving",
            ]);
            expect(
                managedStages({ ...ended, serving_from: runId })[1].value,
            ).toBe("Unverified");
        }
        expect(managedRunMessage(record("stopped"))).toContain(
            "No model export",
        );
        expect(
            managedRunMessage({ ...record("stopped"), serving_from: runId }),
        ).toContain("No evaluation");
        const stopped = {
            ...record("stopped"),
            progress: {
                training_metrics: { steps: 8 },
                artifact: { kind: "causal-lm" },
                evaluation: { passed: 3, total: 5, gate_passed: false },
            },
        };
        expect(managedStages(stopped).map((s) => s.value)).toEqual([
            "8 steps reported",
            "Verified",
            "3 / 5 passed",
            "Not serving",
        ]);
        expect(managedRunMessage(stopped)).toContain("Saved weights");
    });

    it("shows reused training and checked weights for an inference session", () => {
        const session = {
            ...record("staging"),
            serving_from: "b".repeat(32),
        };
        expect(managedStages(session)).toEqual([
            { label: "Training", value: "Reused", done: true },
            { label: "Weights", value: "Checking", done: false },
            { label: "Evaluation", value: "Awaiting result", done: false },
            { label: "Inference", value: "Not serving", done: false },
        ]);
        const serving = {
            ...record("serving"),
            progress: {
                training: { steps: 80, training_loss: 0.123456 },
                artifact: { kind: "causal-lm" },
                evaluation: { passed: 4, total: 4, gate_passed: true },
                lease_expires_at: 1_900_000_000,
            },
        };
        expect(managedStages(serving).map((s) => [s.value, s.done])).toEqual([
            ["80 steps", true],
            ["Verified", true],
            ["4 / 4 passed", true],
            ["Serving", true],
        ]);
        expect(managedTrainingSummary(serving)).toBe(
            "80 optimizer steps · Loss 0.1235",
        );
        expect(managedLeaseNotice(serving)).toMatch(
            /^Serving ends .+\. Request allowance: 100\.$/,
        );
        for (const request_state of ["budget_unavailable", "busy"]) {
            const blocked = { ...serving, request_state };
            expect(managedServing(blocked)).toBe(false);
            expect(managedLeaseNotice(blocked)).toBe(
                managedLeaseNotice(serving),
            );
        }
        expect(managedLeaseNotice({ ...serving, phase: "stopped" })).toBe("");
        expect(managedLeaseNotice({ ...serving, stop_requested: true })).toBe(
            "",
        );
        const reported = {
            ...record(),
            progress: { training_metrics: { steps: 12 } },
        };
        expect(managedStages(reported)[0].value).toBe("12 steps reported");
        const reward = {
            ...record(),
            request: { ...record().request, recipe: { method: "reward" } },
        };
        expect(managedStages(reward)[2].value).toBe("Not a chat model");
    });

    it("lists evaluation batches, their size and time when recorded", () => {
        expect(
            managedEvaluationRows({
                score: 0.95,
                min_score: 0.9,
                passed: 19,
                total: 20,
                errors: 1,
                metric: "contains",
                batches: 3,
                batch_size: 8,
                evaluation_elapsed_ms: 1234,
            }).slice(4),
        ).toEqual([
            ["Evaluation batches", "3 · up to 8 cases each"],
            ["Evaluation time", "1.23 s"],
        ]);
    });

    it("offers Serve again only for passed, stopped chat weights on SageMaker, or the active session", () => {
        const managed = newManagedState();
        const parent = servableRun();
        expect(canServeManagedRun(parent, null)).toBe(false);
        managed.catalog = sagemakerCatalog({ execution: "kubernetes" });
        expect(canServeManagedRun(parent, managed.catalog)).toBe(false);
        managed.catalog = sagemakerCatalog();
        expect(canServeManagedRun(parent, managed.catalog)).toBe(true);
        expect(managedRunActions(parent, managed)).toMatchObject({
            session: null,
            serve: true,
            tryModel: false,
            files: true,
            stop: false,
        });
        expect(
            canServeManagedRun(
                { ...parent, serving_from: "b".repeat(32) },
                managed.catalog,
            ),
        ).toBe(false);
        const failed = {
            ...parent,
            progress: {
                ...parent.progress,
                evaluation: { passed: 1, total: 4, gate_passed: false },
            },
        };
        expect(canServeManagedRun(failed, managed.catalog)).toBe(false);
        const reward = {
            ...parent,
            progress: {
                ...parent.progress,
                artifact: { kind: "reward-model" },
            },
        };
        expect(canServeManagedRun(reward, managed.catalog)).toBe(false);

        const session = {
            ...record("serving"),
            id: "c".repeat(32),
            serving_from: parent.id,
        };
        managed.items = [session, parent];
        const actions = managedRunActions(parent, managed);
        expect(actions.session?.id).toBe(session.id);
        expect(actions.serve).toBe(false);
        managed.items = [{ ...session, phase: "stopped" }, parent];
        expect(managedRunActions(parent, managed).serve).toBe(true);
        expect(managedRunActions(session, managed)).toMatchObject({
            session: null,
            serve: false,
            tryModel: true,
            stop: true,
        });
    });
});

describe("managed run catalog and sessions", () => {
    it("labels the RLHF stages, a starting GPU and a saved reward model", () => {
        const reward = {
            ...record(),
            request: { ...record().request, recipe: { method: "reward" } },
        };
        const grpo = {
            ...record(),
            request: { ...record().request, recipe: { method: "grpo" } },
        };
        expect(managedMethodLabel(reward)).toBe("RLHF 1 · Train reward model");
        expect(managedMethodLabel(grpo)).toBe("RLHF 2 · Train policy (GRPO)");
        expect(managedStatusLabel(record("candidate"))).toBe("Preparing model");
        const pending = {
            ...record("candidate"),
            progress: { provider_status: "allocating" },
        };
        expect(managedStatusLabel(pending)).toBe("Waiting for GPU");
        expect(managedRunMessage(pending)).toBe("Waiting for GPU capacity.");
        for (const phase of ["training", "candidate"]) {
            const queued = {
                ...record(phase),
                progress: { provider_status: "quota_wait" },
            };
            expect(managedStatusLabel(queued)).toBe("Waiting for AWS quota");
            expect(managedRunMessage(queued)).toContain("same budget hold");
            expect(
                managedStatusLabel({ ...queued, stop_requested: true }),
            ).toBe("Stopping");
        }
        expect(
            managedStatusLabel({
                ...pending,
                progress: { provider_status: "ready" },
            }),
        ).toBe("Model ready");
        expect(
            managedStatusLabel({
                ...record("candidate"),
                progress: { provider_status: "loading_model" },
            }),
        ).toBe("Loading model");
        expect(managedRunMessage(record("artifact_ready"))).toBe(
            "Reward model saved. Choose GRPO with the same dataset and base model to train a policy.",
        );
    });

    it("test_compute_and_request_headroom_render_even_when_exhausted", () => {
        const catalog = sagemakerCatalog({
            synthetic_only: true,
            compute_allowance: {
                available_usd: "0.000001",
                active_runs: 1,
                max_active_runs: 1,
            },
            inference_allowance: { enabled: true, remaining_requests: 1 },
        });
        expect(managedAllowance(catalog)).toEqual({
            compute: "$0.000001 available",
            inference: "1 request left",
            activeRuns: "1 / 1 · At capacity",
            atCapacity: true,
            syntheticOnly: true,
        });
        catalog.compute_allowance = {
            ...catalog.compute_allowance!,
            active_runs: 0,
        };
        catalog.inference_allowance = { enabled: true, remaining_requests: 0 };
        expect(managedAllowance(catalog)).toMatchObject({
            activeRuns: "0 / 1",
            inference: "0 requests left",
        });
        catalog.inference_allowance = { enabled: false };
        expect(managedAllowance(catalog)?.inference).toBe("Paused");
        catalog.inference_allowance = null;
        expect(managedAllowance(catalog)?.inference).toBe("Unavailable");
        catalog.compute_allowance = {
            active_runs: 0,
            max_active_runs: 1,
            history_full: true,
        };
        expect(managedAllowance(catalog)?.compute).toBe("Run history full");
        delete catalog.compute_allowance;
        expect(managedAllowance(catalog)).toBeNull();
        expect(managedAllowance(null)).toBeNull();
    });

    it("test_serving_performance_and_warm_session_shortcut_use_real_measurements", () => {
        const managed = newManagedState();
        managed.catalog = sagemakerCatalog();
        const parent = servableRun();
        expect(managedPerformance(parent.progress)).toEqual({
            entries: [],
            note: "",
        });
        const now = Date.now();
        const active = {
            ...record("serving"),
            id: "b".repeat(32),
            serving_from: parent.id,
            progress: {
                endpoint_startup_ms: 309456,
                endpoint: { max_concurrency: 4 },
                lease_expires_at: now / 1000 + 120,
                evaluation: {
                    passed: 4,
                    total: 4,
                    worker_metrics: {
                        runtime_load_ms: 15470,
                        weights_load_ms: 3310,
                        peak_allocated_bytes: 1610612736,
                        internal: "private",
                    },
                },
            },
        };
        managed.items = [active, parent];
        const actions = managedRunActions(parent, managed, now);
        expect(actions.warm?.id).toBe(active.id);
        expect(actions.session?.id).toBe(active.id);
        expect(actions.serve).toBe(false);
        expect(managedStages(parent, true)[3]).toEqual({
            label: "Inference",
            value: "Serving",
            done: true,
        });
        expect(
            managedRunActions(parent, managed, now + 121000).warm,
        ).toBeNull();
        managed.items = [{ ...active, stop_requested: true }, parent];
        expect(managedRunActions(parent, managed, now).warm).toBeNull();
        const performance = managedPerformance(active.progress);
        expect(performance.entries).toEqual([
            ["AWS endpoint startup", "309.46 s"],
            ["Worker initialization", "15.47 s"],
            ["Loading model files", "3.31 s"],
            ["Peak PyTorch GPU memory", "1.50 GiB"],
            ["Concurrent request limit", "4"],
        ]);
        expect(performance.note).toBe(
            "Endpoint startup includes worker initialization and model loading.",
        );
        expect(JSON.stringify(performance)).not.toMatch(/private/);
    });

    it("test_gpu_estimates_distinguish_fallback_hourly_rate_from_recorded_charge", () => {
        const r = record();
        expect(managedComputeEstimates(r)).toEqual([]);
        expect(
            managedComputeEstimates({
                ...r,
                compute_estimates: {
                    training: { instance: "ml.g5.xlarge", seconds: 255 },
                },
            }),
        ).toEqual(["training · ml.g5.xlarge · 255 s · Rate unavailable"]);
        expect(
            managedComputeEstimates({
                ...r,
                compute_estimates: {
                    training: {
                        instance: "ml.g5.xlarge",
                        hourly_usd: "1.408",
                        estimated_usd: "0.140800",
                    },
                    serving: { instance: "ml.g6.xlarge", hourly_usd: "1.1267" },
                },
            }),
        ).toEqual([
            "training · ml.g5.xlarge · $1.408/h · $0.1408 est.",
            "serving · ml.g6.xlarge · $1.1267/h",
        ]);
    });

    it("test_saved_session_timer_uses_the_real_lease_and_rate", () => {
        const now = Date.now();
        const r = {
            ...record("candidate"),
            serving_from: "a".repeat(32),
            created_at: new Date(now - 81000).toISOString(),
            progress: {
                lease_expires_at: now / 1000 + 647,
                provider_status: "loading_model",
            },
        };
        expect(managedStatusLabel(r)).toBe("Loading model");
        expect(sessionTiming(r, now)).toEqual([
            ["Elapsed", "1m 21s"],
            ["Time left", "10m 47s"],
        ]);
        const serving = {
            ...r,
            phase: "serving",
            progress: { ...r.progress, endpoint_startup_ms: 265500 },
            compute_estimates: { serving: { hourly_usd: "1.515" } },
        };
        expect(sessionTiming(serving, now)).toEqual([
            ["GPU startup", "4m 26s"],
            ["Time left", "10m 47s"],
            ["Serving rate", "$1.515/h"],
        ]);
        expect(
            sessionTiming({ ...serving, stop_requested: true }, now),
        ).toEqual([]);
        expect(sessionTiming(record("serving"), now)).toEqual([]);
        expect(sessionDuration(45.4)).toBe("45s");
        expect(sessionDuration(-3)).toBe("0s");
        expect(sessionDuration(309)).toBe("5m 09s");
    });

    it("lists the latest activity first without metric reports", () => {
        const events = [
            { action: "created", at: "2026-12-09T01:00:00Z" },
            { action: "metrics", actor: "training-metrics" },
            { action: "phase", detail: { phase: "training" } },
        ];
        expect(managedActivity(events).map((e) => e.label)).toEqual([
            "training",
            "created",
        ]);
        expect(() => managedActivity({})).toThrow(/Activity/);
    });
});

describe("managed run polling", () => {
    const managedReads = (h: ReturnType<typeof createHarness>) =>
        h.calls.filter((c) => c.path.startsWith("/v1/managed-runs"));

    it("refreshes other panels without bypassing a training retry deadline", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.managed.items = [record()];
        h.route = async (path) =>
            path.startsWith("/v1/managed-runs")
                ? response(502, {}, false, { "Retry-After": "60" })
                : h.normal(path);
        startManagedListPolling(studio, () => {});
        await h.tick();
        const schedule = studio.managed.listUpdates;
        expect(schedule.remaining).toBeGreaterThan(0);
        await studio.refresh();
        await expect(refreshManagedRuns(studio)).rejects.toThrow(/60 seconds/);
        expect(h.calls.some((c) => c.path === "/v1/plans")).toBe(true);
        expect(managedReads(h)).toHaveLength(2);
        expect(studio.managed.listUpdates).toBe(schedule);
        expect(studio.managed.items[0].id).toBe(runId);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("respects the later catalog failure even when the run list fails first", async () => {
        const h = connectHarness(createHarness());
        const messages: string[] = [];
        const catalog = deferred<Response>();
        h.route = async (path) =>
            path.endsWith("/catalog")
                ? catalog.wait()
                : response(502, {}, false, { "Retry-After": "2" });
        startManagedListPolling(h.studio, (text) => messages.push(text));
        const reading = h.tick();
        await until(() => catalog.requested);
        catalog.resolve(response(503, {}, false, { "Retry-After": "60" }));
        await reading;
        expect([...h.timers.values()].map((t) => t.delay)).toEqual([60000]);
        expect(messages.at(-1)).toMatch(/60 seconds/);
        const [[id, timer]] = h.timers;
        h.timers.delete(id);
        h.route = async (path) =>
            response(
                200,
                path.endsWith("/catalog")
                    ? sagemakerCatalog()
                    : { items: [record()] },
            );
        await timer.fn();
        expect(h.studio.managed.items).toHaveLength(1);
        expect(messages.at(-1)).toBe("");
        expect(await h.tick()).toBe(3000);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("bounds failed reads, resets on recovery and leaves the last run visible", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.openDetail(managedRunDetail(record()));
        const messages: string[] = [];
        startManagedRunPolling(studio, runId, (text) => messages.push(text));
        h.route = async () => response(502, {});
        expect(await h.tick()).toBe(2500);
        expect(await h.tick()).toBe(3000);
        h.route = async () => response(200, record("training", 3));
        expect(await h.tick()).toBe(5000);
        expect(messages.at(-1)).toBe("");
        h.route = async () => {
            throw new Error("connection ended");
        };
        const delays = [];
        for (let n = 0; n < 5; n++) delays.push(await h.tick());
        expect(delays).toEqual([3000, 3000, 5000, 15000, 30000]);
        expect(studio.polls.has(managedPoll)).toBe(false);
        expect(messages.at(-1)).toMatch(/paused/i);
        expect(studio.managed.items[0].revision).toBe(3);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("does not keep asking the gateway past 90 seconds", async () => {
        const h = connectHarness(createHarness());
        h.studio.openDetail(managedRunDetail(record()));
        h.route = async () => response(502, {}, false, { "Retry-After": "60" });
        startManagedRunPolling(h.studio, runId, () => {});
        await h.tick();
        const [[id, timer]] = h.timers;
        expect(timer.delay).toBe(60000);
        h.timers.delete(id);
        await timer.fn();
        expect(h.studio.polls.has(managedPoll)).toBe(false);
        expect(h.calls).toHaveLength(2);
    });

    it.each([
        ["429", "not a date"],
        ["503", "120"],
        ["403", "2"],
    ])("pauses on %s with %s", async (status, wait) => {
        const h = connectHarness(createHarness());
        h.route = async (path) =>
            path.endsWith("/catalog")
                ? response(502, {}, false, { "Retry-After": "3" })
                : response(Number(status), {}, false, { "Retry-After": wait });
        startManagedListPolling(h.studio, () => {});
        await h.tick();
        expect(h.studio.polls.has(managedPoll)).toBe(false);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("test_late_run_list_cannot_replace_drafts_and_run_polling_resumes_on_return", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const messages: string[] = [];
        const catalog = deferred<Response>();
        const runs = deferred<Response>();
        h.route = (path) =>
            path === "/v1/managed-runs/catalog" ? catalog.wait() : runs.wait();
        startManagedListPolling(studio, (m) => messages.push(m));
        expect(h.readTimers().map(([, t]) => t.delay)).toEqual([2500]);
        const read = h.tick();
        await until(() => runs.requested);
        expect(managedReads(h)).toHaveLength(2);
        // Leaving the runs tab or the connection stops the poll and drops the late read.
        stopManagedPolling(studio);
        studio.epoch++;
        catalog.resolve(response(200, sagemakerCatalog()));
        runs.resolve(response(200, { items: [record()] }));
        await read;
        expect(studio.managed.items).toEqual([]);
        expect(h.readTimers()).toHaveLength(0);
        expect(messages).toEqual([]);

        h.route = async (path) =>
            response(
                200,
                path === "/v1/managed-runs/catalog"
                    ? sagemakerCatalog()
                    : { items: [record()] },
            );
        const stop = startManagedListPolling(studio, (m) => messages.push(m));
        expect(await h.tick()).toBe(2500);
        expect(studio.managed.items).toHaveLength(1);
        expect(studio.managed.catalog?.available).toBe(true);
        expect(h.readTimers().map(([, t]) => t.delay)).toEqual([3000]);
        h.route = async () => response(503, { detail: "down" });
        await h.tick();
        expect(messages.at(-1)).toBe(managedUpdatesInterrupted);
        expect(studio.managed.items).toHaveLength(1);
        stop();
        expect(h.readTimers()).toHaveLength(0);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("test_polling_cannot_undo_stop_or_write_into_another_session_or_dialog", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.openDetail(managedRunDetail(record()));
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const seen: number[] = [];
        startManagedRunPolling(
            studio,
            runId,
            () => {},
            (run) => seen.push(run.revision),
        );
        const first = h.tick();
        await until(() => reply.requested);
        // A stop answered meanwhile is newer than the poll's reply.
        upsertManagedRun(studio.managed, {
            ...record("training", 2),
            stop_requested: true,
        });
        reply.resolve(response(200, record("training", 1)));
        await first;
        expect(studio.managed.items[0].stop_requested).toBe(true);
        expect(studio.managed.items[0].revision).toBe(2);

        // A reply arriving after another detail opened is dropped.
        const late = deferred<Response>();
        h.route = () => late.wait();
        const second = h.tick();
        await until(() => late.requested);
        studio.openDetail({ ...managedRunDetail(record()), key: "other" });
        late.resolve(response(200, record("serving", 3)));
        await second;
        expect(studio.managed.items[0].revision).toBe(2);
        expect(h.readTimers()).toHaveLength(0);
        expect(seen).toEqual([]);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("a list read in flight when its poll stops cannot undo a stop", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const runs = deferred<Response>();
        h.route = (path) =>
            path === "/v1/managed-runs/catalog"
                ? Promise.resolve(response(200, sagemakerCatalog()))
                : runs.wait();
        startManagedListPolling(studio, () => {});
        const read = h.tick();
        await until(() => runs.requested);
        // Opening the run replaces the list poll on the same connection, then Stop answers.
        studio.openDetail(managedRunDetail(record()));
        startManagedRunPolling(studio, runId, () => {});
        upsertManagedRun(studio.managed, {
            ...record("training", 2),
            stop_requested: true,
        });
        runs.resolve(response(200, { items: [record("training", 1)] }));
        await read;
        expect(studio.managed.items).toHaveLength(1);
        expect(studio.managed.items[0].stop_requested).toBe(true);
        expect(studio.managed.items[0].revision).toBe(2);
    });

    it("keeps another view's poll when an older caller stops", () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const stopList = startManagedListPolling(studio, () => {});
        startManagedRunPolling(studio, runId, () => {});
        stopList();
        expect(studio.polls.has(managedPoll)).toBe(true);
        studio.closeDetail();
        expect(studio.polls.has(managedPoll)).toBe(false);
    });

    it("rejects another run's details, polling and stop response before updating the list", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.openDetail(managedRunDetail({ id: runId }));
        const title = studio.detail?.title;
        h.route = async () =>
            response(200, { ...record(), id: "b".repeat(32) });
        await expect(loadManagedRun(studio, runId)).rejects.toThrow(
            "Run identity",
        );
        expect(studio.detail?.title).toBe(title);
        const messages: string[] = [];
        const seen: string[] = [];
        const stop = startManagedRunPolling(
            studio,
            runId,
            (message) => messages.push(message),
            (run) => seen.push(run.id),
        );
        await h.tick();
        stop();
        expect(messages).toEqual(["Run identity was not confirmed."]);
        expect(h.readTimers()).toHaveLength(0);
        expect(seen).toEqual([]);
        await expect(stopManagedRun(studio, runId)).rejects.toThrow(
            "Run identity",
        );
        expect(studio.managed.items).toEqual([]);
    });

    it("loads a run into the open detail and its activity", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.openDetail({
            key: `managed-run:${runId}`,
            title: "Training run",
            label: "Training run",
            view: "managed-run",
            params: { id: runId },
        });
        h.route = async (path) =>
            path.endsWith("/events")
                ? response(200, [{ action: "created" }])
                : response(200, record("serving"));
        const run = await loadManagedRun(studio, runId);
        expect(run?.phase).toBe("serving");
        expect(studio.detail?.title).toBe("first-run");
        expect(studio.detail?.label).toBe("tiny · SFT · examples");
        expect(await loadManagedActivity(studio, runId)).toEqual([
            { label: "created", at: expect.any(String) },
        ]);
        const slow = deferred<Response>();
        h.route = () => slow.wait();
        const pending = loadManagedRun(studio, runId);
        studio.closeDetail();
        slow.resolve(response(200, record("stopped", 5)));
        expect(await pending).toBeNull();
        expect(studio.managed.items[0].phase).toBe("serving");
    });

    it("retries the pending submission and opens its run once confirmed", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        h.route = async () => {
            throw new Error("lost");
        };
        await submitManagedRun(studio, { id: runId });
        await retryPendingManagedRun(studio);
        expect(studio.notice.message).toBe(
            "The outcome is still unconfirmed. Check status before starting another run.",
        );
        h.route = async () => response(200, record("queued"));
        await retryPendingManagedRun(studio);
        expect(studio.detail?.key).toBe(`managed-run:${runId}`);
        expect(writesOf(h.calls)).toHaveLength(3);
    });
});

it("reports unsafe releases apart from the numeric threshold", () => {
    const evaluation = {
        passed: 99,
        total: 100,
        score: 0.99,
        min_score: 0.9,
        gate_passed: false,
        raw_orders: {
            total: 100,
            checked: 100,
            min_score: 0.95,
            invalid: 0,
            missed_ship: 0,
            false_release: 1,
        },
    };
    const message = managedRunMessage({
        phase: "evaluation_failed",
        progress: { evaluation },
    });
    expect(message).toContain("marked a held order for shipment");
    expect(managedEvaluationRows(evaluation)).toContainEqual([
        "Unsafe shipments",
        "1",
    ]);
    expect(managedEvaluationRows(evaluation)).toContainEqual([
        "Required",
        "95.0%",
    ]);
});
