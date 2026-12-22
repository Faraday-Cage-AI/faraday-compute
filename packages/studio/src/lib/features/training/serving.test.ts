import { afterEach, describe, expect, it, vi } from "vitest";
import type { FormValues } from "#lib/forms/index.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { managedRunActions, retryManagedRun } from "./managed.ts";
import {
    openSavedServing,
    servingQuoteCost,
    servingQuoteDelay,
    servingQuoteFacts,
} from "./serving.ts";
import {
    managedRun as record,
    runTimer,
    sagemakerCatalog,
    servableRun,
    settle,
    writesOf,
} from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const parentId = record().id;
const path = `/v1/managed-runs/${parentId}/serve`;
const form = {} as HTMLFormElement;

const quote = (overrides: Record<string, unknown> = {}) => ({
    run_id: parentId,
    action: "start" as const,
    idle_seconds: 120,
    serving_seconds: 900,
    serving_requests: 5,
    max_serving_usd: "1.236250",
    inference_reserve_per_request_usd: "0.01",
    quote_sha256: "b".repeat(64),
    ...overrides,
});

function open(h: Harness): { request: FormRequest; values: FormValues } {
    expect(openSavedServing(h.studio, { id: parentId })).toBe(true);
    const request = h.studio.form as FormRequest;
    return { request, values: request.state?.values as FormValues };
}

const costText = (request: FormRequest, values: FormValues) =>
    request.update?.(values).serving_cost?.label;

describe("openSavedServing", () => {
    it.each([
        [684, 423000, 684],
        [684, 684000, 900],
        [59, 21000, 900],
        [1200, 32000, 900],
    ])(
        "checks the suggested %s seconds against a prior startup of %s ms",
        async (suggestion, startup, expected) => {
            const h = connectHarness(createHarness());
            h.studio.managed.catalog = sagemakerCatalog({
                serving_preview_seconds: suggestion,
                time_limits: { serving_seconds: 900 },
            });
            h.route = async () =>
                response(200, quote({ serving_seconds: expected }));
            expect(
                openSavedServing(h.studio, {
                    id: parentId,
                    original_startup_ms: startup,
                }),
            ).toBe(true);
            await settle();
            const request = h.studio.form as FormRequest;
            expect(request.state?.values.serving_seconds).toBe(expected);
            expect(
                h.calls.some((r) =>
                    r.path.includes("serving_seconds=" + expected + "&"),
                ),
            ).toBe(true);
            expect(writesOf(h.calls)).toHaveLength(0);
        },
    );

    it("requires the same full cluster profile even with an identical masked payer", async () => {
        const h = connectHarness(createHarness());
        const customer_compute = {
            provider: "azure",
            owner: "customer",
            workspace: "home",
            reference_suffix: "4444",
        } as const;
        h.studio.managed.catalog = sagemakerCatalog({
            customer_compute,
            execution: "kubernetes",
            compute: { profile_sha256: "1".repeat(64), serve_saved: true },
        });
        h.route = async () =>
            response(
                200,
                quote({
                    execution: "kubernetes",
                    customer_compute,
                    profile_sha256: "2".repeat(64),
                }),
            );
        const { request, values } = open(h);
        await settle();
        expect(costText(request, values)).toContain("Compute account changed");
        expect(request.canSubmit?.(values)).toBe(false);
        expect(writesOf(h.calls)).toHaveLength(0);
    });
    it.each(["missing", "artifact", "profile"])(
        "checks the original selection on the first AWS estimate (%s)",
        async (reason) => {
            const h = connectHarness(createHarness());
            const pin = "1".repeat(64);
            const owner = {
                owner: "customer",
                provider: "aws",
                workspace: "home",
                reference_suffix: "4444",
            } as const;
            h.studio.managed.catalog = sagemakerCatalog({
                customer_compute: owner,
                compute: { profile_sha256: pin, serve_saved: true },
            });
            const pending = deferred<Response>();
            h.route = () => pending.wait();
            expect(
                openSavedServing(h.studio, {
                    id: parentId,
                    artifact_sha256: "a".repeat(64),
                }),
            ).toBe(true);
            const request = h.studio.form as FormRequest;
            const values = request.state!.values as FormValues;
            const current = reason === "profile" ? "2".repeat(64) : pin;
            h.studio.managed.catalog.compute!.profile_sha256 = current;
            pending.resolve(
                response(
                    200,
                    quote({
                        customer_compute: owner,
                        execution: "aws-sagemaker",
                        profile_sha256:
                            reason === "missing" ? undefined : current,
                        artifact_sha256: (reason === "artifact"
                            ? "b"
                            : "a"
                        ).repeat(64),
                    }),
                ),
            );
            await settle();
            const check = h.calls.find((c) => c.path.startsWith(path + "?"))!;
            expect(
                new Headers(check.options.headers).get(
                    "X-Faraday-Profile-SHA256",
                ),
            ).toBe(pin);
            expect(costText(request, values)).toContain(
                reason === "artifact"
                    ? "Saved weights changed"
                    : reason === "missing"
                      ? "Update the Studio operator"
                      : "Compute account changed",
            );
            expect(request.canSubmit?.(values)).toBe(false);
            expect(writesOf(h.calls)).toHaveLength(0);
        },
    );

    it("binds a scheduled first request and L4 placement to the review", async () => {
        const h = connectHarness(createHarness());
        h.studio.managed.catalog = sagemakerCatalog();
        h.route = async () => response(200, quote());
        const { request, values } = open(h);
        await settle();
        const at = Math.floor(Date.now() / 1000) + 600;
        values.ready_at = String(at);
        values.l4_only = true;
        await request.onChange?.("ready_at", values);
        expect(request.canSubmit?.(values)).toBe(false);
        h.route = async () =>
            response(
                200,
                quote({ ready_at: at, prewarm_at: at - 260, l4_only: true }),
            );
        await runTimer(h.timers, servingQuoteDelay);
        await settle();
        expect(h.calls.at(-1)?.path).toContain(`&ready_at=${at}&l4_only=true`);
        expect(request.canSubmit?.(values)).toBe(true);
        expect(request.canSubmit?.({ ...values, l4_only: false })).toBe(false);
        expect(request.update?.(values).serving_facts?.label).toContain(
            "First request target",
        );
        h.route = async () => {
            throw new Error("interrupted");
        };
        await request.onSubmit(values, form);
        const body = JSON.parse(String(writesOf(h.calls)[0].options.body));
        expect(body).toMatchObject({
            ready_at: at,
            l4_only: true,
            idle_seconds: 120,
        });
        expect(body).not.toHaveProperty("prewarm_at");
    });
    it.each([1, 10])(
        "uses the hard deadline alone for a %i second session",
        async (seconds) => {
            const h = connectHarness(createHarness());
            h.studio.managed.catalog = sagemakerCatalog({
                time_limits: { serving_seconds: seconds },
            });
            h.route = async () =>
                response(
                    200,
                    quote({
                        serving_seconds: seconds,
                        idle_seconds: undefined,
                    }),
                );
            const { request, values } = open(h);
            await settle();
            expect(request.update?.(values).idle_seconds?.hidden).toBe(true);
            expect(h.calls.at(-1)?.path).toContain("&idle_seconds=0&");
            expect(request.canSubmit?.(values)).toBe(true);
            values.ready_at = String(Math.floor(Date.now() / 1000) + 600);
            await request.onChange?.("ready_at", values);
            expect(request.canSubmit?.(values)).toBe(false);
            expect(costText(request, values)).toContain("longer session");
            values.ready_at = "0";
            await request.onChange?.("ready_at", values);
            await runTimer(h.timers, servingQuoteDelay);
            await settle();
            h.route = async () => {
                throw new Error("interrupted");
            };
            const submitted = { ...values };
            delete submitted.idle_seconds;
            await request.onSubmit(submitted, form);
            expect(
                JSON.parse(String(writesOf(h.calls)[0].options.body)),
            ).toMatchObject({ serving_seconds: seconds, idle_seconds: 0 });
        },
    );

    it("uses the workspace idle limit and caps the session at the remaining allowance", () => {
        const h = connectHarness(createHarness());
        h.studio.managed.catalog = sagemakerCatalog({
            session_defaults: {
                sft_model: "large",
                sft_steps: 210,
                metric: "json_match",
                serving_requests: 32,
                idle_seconds: 300,
            },
            inference_allowance: { remaining_requests: 21 },
        });
        const { values } = open(h);
        expect(values).toMatchObject({
            serving_requests: 21,
            idle_seconds: 300,
            serving_seconds: 900,
        });
    });
    it("test_serve_again_uses_only_the_latest_quote_and_preserves_interrupted_submission", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.managed.catalog = sagemakerCatalog();
        const parent = servableRun();
        expect(managedRunActions(parent, studio.managed).serve).toBe(true);
        const first = deferred<Response>();
        h.route = () => first.wait();
        const { request, values } = open(h);
        expect(
            typeof request.submitLabel === "function" &&
                request.submitLabel(values),
        ).toBe("Start serving");
        expect(values.idle_seconds).toBe(120);
        expect(request.canSubmit?.(values)).toBe(false);
        values.serving_requests = 3;
        await request.onChange?.("serving_requests", values);
        await expect(
            request.onSubmit(
                { serving_seconds: 900, serving_requests: 3 },
                form,
            ),
        ).rejects.toThrow(/current cost/);
        h.route = async () =>
            response(
                200,
                quote({ serving_requests: 3, quote_sha256: "c".repeat(64) }),
            );
        await runTimer(h.timers, servingQuoteDelay);
        first.resolve(response(200, quote()));
        await settle();
        expect(request.canSubmit?.(values)).toBe(true);
        expect(costText(request, values)).toBe(
            "$1.23625 compute hold · $0.03 request hold · No training charge",
        );
        expect(writesOf(h.calls)).toHaveLength(0);
        const reads = h.calls.filter((call) => call.path.startsWith(path));
        expect(reads.map((call) => call.path)).toEqual([
            `${path}?serving_seconds=900&serving_requests=5&idle_seconds=120&prefer_warm=true&include_blocked=true`,
            `${path}?serving_seconds=900&serving_requests=3&idle_seconds=120&prefer_warm=true&include_blocked=true`,
        ]);

        await expect(
            request.onSubmit(
                { serving_seconds: 900, serving_requests: 3, idle_seconds: 30 },
                form,
            ),
        ).rejects.toThrow(/current cost/);
        expect(writesOf(h.calls)).toHaveLength(0);
        h.route = async () => {
            throw new Error("interrupted");
        };
        await request.onSubmit(
            { serving_seconds: 900, serving_requests: 3, idle_seconds: 120 },
            form,
        );
        const writes = writesOf(h.calls);
        const body = JSON.parse(String(writes[0].options.body));
        expect(body.quote_sha256).toBe("c".repeat(64));
        expect(body.serving_requests).toBe(3);
        expect(body.idle_seconds).toBe(120);
        expect(body.max_serving_usd).toBe("1.236250");
        expect(writes[0].path).toBe(path);
        expect(studio.notice.message).toBe(
            "Check the submission in Training before trying again.",
        );
        expect(() => openSavedServing(studio, { id: parentId })).toThrow(
            /previous submission/,
        );
        await retryManagedRun(studio);
        const [sent, retried] = writesOf(h.calls);
        expect(retried.path).toBe(sent.path);
        expect(retried.options.body).toBe(sent.options.body);
    });

    it("opens the new session and marks the model inventory stale", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.managed.catalog = sagemakerCatalog({
            time_limits: { serving_seconds: 600 },
        });
        studio.modelInventory.loaded = true;
        h.route = async (requested, options) => {
            if (options.method !== "POST")
                return response(200, quote({ serving_seconds: 600 }));
            const { id } = JSON.parse(String(options.body));
            return response(200, {
                ...record("staging"),
                id: id.replaceAll("-", ""),
                serving_from: parentId,
            });
        };
        const { request, values } = open(h);
        expect(values.serving_seconds).toBe(600);
        expect(values.serving_requests).toBe(5);
        await settle();
        expect(request.canSubmit?.(values)).toBe(true);
        await request.onSubmit(
            { serving_seconds: 600, serving_requests: 5, idle_seconds: 120 },
            form,
        );
        expect(studio.managed.pending).toBeNull();
        expect(studio.modelInventory.loaded).toBe(false);
        expect(studio.detail?.label).toBe("tiny · Inference session");
        expect(studio.detail?.view).toBe("managed-run");
        expect(studio.managed.items[0].serving_from).toBe(parentId);
    });

    it("test_start_inference_shows_saved_model_facts_and_warns_about_a_short_limit", async () => {
        const h = connectHarness(createHarness());
        h.route = async () =>
            response(
                200,
                quote({ original_startup_ms: 309000, max_concurrency: 3 }),
            );
        const { request, values } = open(h);
        expect(request.title).toBe("Start inference");
        expect(request.description).toBe(
            "Reuse one GPU across batches. It stops at the first limit.",
        );
        expect(request.fields.map((f) => f.label).slice(0, 2)).toEqual([
            "Time limit, including startup (seconds)",
            "Requests after evaluation",
        ]);
        expect(request.update?.(values).serving_facts?.hidden).toBe(true);
        await settle();
        const facts = request.update?.(values).serving_facts;
        expect(facts?.hidden).toBe(false);
        expect(facts?.label).toBe(
            "Training: Weights saved · Parallel requests: Up to 3 · First startup: 5m 09s",
        );
        expect(costText(request, values)).toBe(
            "$1.23625 compute hold · $0.05 request hold · No training charge",
        );
        expect(
            servingQuoteCost(quote({ original_startup_ms: 900000 }), 900, 5),
        ).toMatch(/^This limit may expire before the model is ready\. /);
        expect(servingQuoteFacts(quote())).toBe(
            "Training: Weights saved · Parallel requests: Unknown",
        );
    });

    it("asks for valid limits and ignores an estimate it cannot verify", async () => {
        const h = connectHarness(createHarness());
        h.route = async () => response(200, quote({ run_id: "b".repeat(32) }));
        const { request, values } = open(h);
        await settle();
        expect(costText(request, values)).toBe(
            "Unable to verify this estimate. Reopen the model.",
        );
        expect(request.canSubmit?.(values)).toBe(false);

        const reads = h.calls.length;
        values.serving_seconds = null;
        await request.onChange?.("serving_seconds", values);
        expect(costText(request, values)).toBe(
            "Enter the limits to see the cost.",
        );
        values.serving_seconds = 0.5;
        await request.onChange?.("serving_seconds", values);
        expect(
            h.readTimers().some(([, t]) => t.delay === servingQuoteDelay),
        ).toBe(false);
        expect(h.calls).toHaveLength(reads);
    });

    it.each(["reuse", "wait"])(
        "opens the current session for %s without a write",
        async (action) => {
            const h = connectHarness(createHarness());
            const id = "d".repeat(32);
            h.route = async () =>
                response(200, {
                    run_id: parentId,
                    action,
                    serving: { session_id: id },
                    additional_compute_hold_usd: "0",
                });
            const { request, values } = open(h);
            await settle();
            expect(request.canSubmit?.(values)).toBe(true);
            expect(
                typeof request.submitLabel === "function" &&
                    request.submitLabel(values),
            ).toBe("View session");
            expect(costText(request, values)).toContain("No new compute hold");
            const fields = request.update?.(values);
            expect(fields?.serving_seconds?.hidden).toBe(true);
            expect(fields?.serving_requests?.hidden).toBe(true);
            expect(fields?.idle_seconds?.hidden).toBe(true);
            await request.onSubmit({}, form);
            expect(h.studio.detail?.key).toBe(`managed-run:${id}`);
            expect(h.studio.form).toBeNull();
            expect(writesOf(h.calls)).toHaveLength(0);
        },
    );

    it.each([
        ["busy", "GPU busy"],
        ["paused", "Endpoint paused"],
        ["request_limit", "No requests left"],
        ["budget_unavailable", "Check the inference budget"],
    ])(
        "shows a billed %s session without offering a second GPU",
        async (state, label) => {
            const h = connectHarness(createHarness());
            const id = "d".repeat(32);
            h.route = async () =>
                response(200, {
                    run_id: parentId,
                    action: "inspect",
                    serving: {
                        session_id: id,
                        session_phase: "serving",
                        state,
                        available: false,
                    },
                    additional_compute_hold_usd: "0",
                });
            const { request, values } = open(h);
            await settle();
            expect(costText(request, values)).toContain(label);
            expect(costText(request, values)).toContain("charges may continue");
            expect(request.canSubmit?.(values)).toBe(true);
            expect(
                typeof request.submitLabel === "function" &&
                    request.submitLabel(values),
            ).toBe("View session");
            await request.onSubmit({}, form);
            expect(h.studio.detail?.key).toBe(`managed-run:${id}`);
            expect(writesOf(h.calls)).toHaveLength(0);
        },
    );

    it("invalidates idle changes and rejects stale, ambiguous and paid reuse offers", async () => {
        const h = connectHarness(createHarness());
        h.route = async () => response(200, quote());
        const { request, values } = open(h);
        await settle();
        const reads = h.calls.length;
        for (const idle of [0, 1, 9, 301, 900, 91.5, null]) {
            values.idle_seconds = idle;
            await request.onChange?.("idle_seconds", values);
            expect(request.canSubmit?.(values)).toBe(false);
            expect(costText(request, values)).toContain("at least 10");
        }
        expect(h.calls).toHaveLength(reads);
        values.idle_seconds = 30;
        for (const bad of [
            quote(),
            quote({ action: undefined, idle_seconds: 30 }),
            {
                action: "wait",
                run_id: parentId,
                serving: { session_id: "bad" },
                additional_compute_hold_usd: "0",
            },
            {
                action: "reuse",
                run_id: parentId,
                serving: { session_id: "d".repeat(32) },
                additional_compute_hold_usd: "1",
            },
        ]) {
            h.route = async () => response(200, bad);
            await request.onChange?.("idle_seconds", values);
            await runTimer(h.timers, servingQuoteDelay);
            expect(request.canSubmit?.(values)).toBe(false);
        }
        values.idle_seconds = 120;
        h.route = async () => response(200, quote({ idle_seconds: undefined }));
        await request.onChange?.("idle_seconds", values);
        await runTimer(h.timers, servingQuoteDelay);
        expect(request.canSubmit?.(values)).toBe(false);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("disables submitting again while the limits differ from the estimate", async () => {
        const h = connectHarness(createHarness());
        h.route = async () => response(200, quote());
        const { request, values } = open(h);
        await settle();
        expect(request.canSubmit?.(values)).toBe(true);
        values.serving_seconds = 901;
        expect(request.canSubmit?.(values)).toBe(false);
        values.serving_seconds = 900;
        expect(request.canSubmit?.(values)).toBe(true);
        await request.onChange?.("serving_requests", values);
        expect(request.canSubmit?.(values)).toBe(false);
        expect(costText(request, values)).toBe("Checking limits and budget…");
    });

    it("cancels a pending estimate when the form closes or the connection changes", async () => {
        const h = connectHarness(createHarness());
        h.route = async () => response(200, quote());
        const { request, values } = open(h);
        await settle();
        await request.onChange?.("serving_requests", values);
        request.onClose?.();
        expect(
            h.readTimers().some(([, t]) => t.delay === servingQuoteDelay),
        ).toBe(false);

        const second = open(h);
        await settle();
        await second.request.onChange?.("serving_requests", second.values);
        const reads = h.calls.length;
        h.studio.disconnect(false);
        connectHarness(h);
        await runTimer(h.timers, servingQuoteDelay);
        expect(h.calls).toHaveLength(reads);
    });

    it("refuses an invalid run ID and opens nothing while disconnected", () => {
        const h = createHarness();
        expect(() => openSavedServing(h.studio, { id: "run" })).toThrow(
            "Reopen the saved model.",
        );
        h.studio.checkingSession = false;
        expect(openSavedServing(h.studio, { id: parentId })).toBe(false);
        expect(h.studio.form).toBeNull();
        expect(h.calls).toHaveLength(0);
    });
});

it("rejects different saved weights after handing off a matching training plan", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog();
    h.route = async () =>
        response(200, quote({ artifact_sha256: "1".repeat(64) }));
    expect(
        openSavedServing(
            h.studio,
            { id: parentId },
            {
                action: "start",
                run_id: parentId,
                artifact_sha256: "0".repeat(64),
                serving_requests: 5,
                serving_seconds: 900,
                compute_hold_usd: "1.236250",
            },
        ),
    ).toBe(true);
    await settle();
    const request = h.studio.form as FormRequest;
    const values = request.state?.values as FormValues;
    expect(costText(request, values)).toContain("Saved weights changed");
    expect(request.canSubmit?.(values)).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});
