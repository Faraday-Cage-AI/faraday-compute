import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { newInferenceState } from "../state.ts";
import {
    inferenceBlocked,
    inferenceEndpoint,
} from "../playground/playground.ts";
import {
    alias,
    aliasesOf,
    endpoint,
    useInferenceData,
} from "../playground/testing/fixtures.ts";
import {
    clearCatalogSearch,
    inferenceCatalogEntries,
    inferenceCatalogState,
    matchingCatalogEntries,
    openCatalogModel,
    selectInferenceView,
} from "./catalog.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function setup() {
    const h = connectHarness(createHarness());
    h.studio.page = "inference";
    const orders = endpoint("orders-v1", { model: "base-model" });
    const record = alias("orders", orders);
    useInferenceData(h, { endpoints: [orders], aliases: aliasesOf([record]) });
    return { h, orders, record };
}

/**
 * Inference reads other than trace delivery, after checking that nothing but GET and the
 * readiness check was sent.
 */
function inferenceCalls(h: Harness): string[] {
    for (const call of h.calls) {
        if (call.path.endsWith("/readiness"))
            expect(call.options.method).toBe("POST");
        else expect(call.options.method ?? "GET").toBe("GET");
        expect(call.path).not.toBe("/v1/chat/completions");
    }
    return h.calls
        .map((c) => c.path)
        .filter(
            (p) =>
                p.startsWith("/v1/inference/") &&
                p !== "/v1/inference/trace-delivery",
        );
}

describe("inference catalog", () => {
    it("test_selecting_alias_preserves_its_public_name_and_never_dispatches", async () => {
        const { h, orders, record } = setup();
        const { studio } = h;
        expect(inferenceCatalogEntries(studio).map((e) => e.name)).toEqual([
            "orders",
            "orders-v1",
        ]);
        expect(inferenceCalls(h)).toHaveLength(0);

        await openCatalogModel(studio, "orders", "code");
        expect(studio.inference.model).toBe("orders");
        expect(studio.inference.view).toBe("models");
        expect(studio.inference.stream).toBe(false);
        expect(studio.detail?.view).toBe("inference-quickstart");
        expect(inferenceCalls(h)).toHaveLength(3);

        studio.inference.draft = "Keep this unfinished prompt";
        await openCatalogModel(studio, "orders", "chat");
        expect(studio.inference.view).toBe("playground");
        expect(studio.inference.draft).toBe("Keep this unfinished prompt");

        studio.inference.pending = true;
        selectInferenceView(studio, "models");
        expect(studio.inference.pending).toBe(true);
        expect(studio.inference.view).toBe("models");
        await expect(
            openCatalogModel(studio, "orders-v1", "chat"),
        ).rejects.toThrow(/Finish the current request/);
        expect(inferenceCalls(h)).toHaveLength(6);
        expect(studio.inference.model).toBe("orders");
        studio.inference.pending = false;

        expect(matchingCatalogEntries(studio, "NO MATCH")).toEqual([]);
        expect(matchingCatalogEntries(studio, " BASE-model ")).toHaveLength(2);
        studio.inference.catalogQuery = "x";
        clearCatalogSearch(studio);
        expect(studio.inference.catalogQuery).toBe("");

        expect(
            inferenceCatalogState({
                name: "orders",
                alias: { ...record, enabled: false },
                endpoint: orders,
            }),
        ).toBe("Paused");
        expect(
            inferenceCatalogState({
                name: "orders-v1",
                endpoint: { ...orders, credential_configured: false },
            }),
        ).toBe("Needs attention");
        expect(
            inferenceCatalogState({ name: "orders-v1", endpoint: orders }),
        ).toBe("Configured");
        vi.stubGlobal("isSecureContext", true);
        const direct = endpoint(
            "direct",
            { provider: "openai", base_url: "https://api.openai.com/v1" },
            { credential_configured: false },
        );
        expect(
            inferenceCatalogState({ name: "direct", endpoint: direct }),
        ).toBe("Use your key");
        expect(
            inferenceCatalogState({
                name: "named",
                alias: alias("named", direct),
                endpoint: direct,
            }),
        ).toBe("Needs attention");
        expect(
            inferenceCatalogState({
                name: "orders-v1",
                endpoint: { ...orders, requests_remaining: 0 },
            }),
        ).toBe("Needs attention");
        expect(inferenceCatalogState({ name: "gone" })).toBe("Needs attention");
    });

    it("test_stale_selection_cannot_replace_newer_choices_or_a_disconnected_session", async () => {
        const { h, orders, record } = setup();
        const { studio } = h;
        const releases: (() => void)[] = [];
        h.route = (path) =>
            new Promise((resolve) =>
                releases.push(() =>
                    resolve(
                        h.response(
                            200,
                            path === "/v1/inference/endpoints"
                                ? [orders]
                                : path === "/v1/inference/aliases"
                                  ? aliasesOf([record])
                                  : [],
                        ),
                    ),
                ),
            );
        const first = openCatalogModel(studio, "orders", "chat");
        selectInferenceView(studio, "playground");
        await vi.waitFor(() => expect(releases.length).toBeGreaterThan(2));
        releases.splice(0).forEach((f) => f());
        await first;
        expect(studio.inference.model).toBe("");

        const second = openCatalogModel(studio, "orders", "code");
        await vi.waitFor(() => expect(releases.length).toBeGreaterThan(2));
        studio.epoch++;
        studio.token = "";
        studio.inference = newInferenceState();
        releases.splice(0).forEach((f) => f());
        await second;
        expect(studio.inference.model).toBe("");
        expect(studio.detail).toBeNull();
    });

    it("test_trying_aws_model_checks_connection_without_dispatch_or_budget_reservation", async () => {
        const { h, orders, record } = setup();
        const { studio } = h;
        const aws = endpoint("orders-v1", {
            aws: { region: "us-east-1", account_id: "123456789012" },
            limits: undefined,
        });
        let readiness: () => Response | Promise<Response> = () =>
            h.response(200, {
                ready_for_smoke_test: true,
                state: "reachable",
            });
        useInferenceData(
            h,
            {
                endpoints: [aws],
                aliases: aliasesOf([{ ...record, target: aws }]),
            },
            (path) => (path.endsWith("/readiness") ? readiness() : undefined),
        );
        void orders;

        await openCatalogModel(studio, "orders", "code");
        expect(inferenceCalls(h).some((p) => p.endsWith("/readiness"))).toBe(
            false,
        );
        h.calls.length = 0;
        await openCatalogModel(studio, "orders", "chat");
        const paths = inferenceCalls(h);
        expect(paths.filter((p) => p.endsWith("/readiness"))).toEqual([
            "/v1/inference/endpoints/orders-v1/readiness",
        ]);
        expect(
            (studio.inference.readiness["orders-v1"] as Record<string, unknown>)
                .ready_for_smoke_test,
        ).toBe(true);
        expect(studio.inference.checkingAws).toBe("");
        expect(studio.inference.messages).toHaveLength(0);
        expect(studio.inference.pending).toBe(false);
        expect(
            h.calls.some(
                (c) =>
                    c.path.includes("/budgets") ||
                    c.path === "/v1/chat/completions",
            ),
        ).toBe(false);

        // A new failed check must replace the earlier successful result and keep Send blocked.
        readiness = () =>
            h.response(200, { ready_for_smoke_test: false, state: "blocked" });
        await openCatalogModel(studio, "orders", "chat");
        expect(inferenceBlocked(studio, inferenceEndpoint(studio))).toMatch(
            /AWS connection/,
        );

        // A disconnected session must not receive the previous check's result.
        const chat = studio.inference;
        const gate = deferred<Response>();
        readiness = () => gate.wait();
        const opening = openCatalogModel(studio, "orders", "chat");
        await vi.waitFor(() => expect(gate.requested).toBe(true));
        studio.epoch++;
        studio.token = "";
        studio.inference = newInferenceState();
        gate.resolve(h.response(200, { ready_for_smoke_test: true }));
        await opening;
        expect(studio.inference.readiness).toEqual({});
        expect(studio.inference).not.toBe(chat);
    });

    it("ignores an unknown view and rejects a model that is no longer listed", async () => {
        const { h } = setup();
        selectInferenceView(h.studio, "other");
        expect(h.studio.inference.view).toBe("models");
        await expect(
            openCatalogModel(h.studio, "removed", "chat"),
        ).rejects.toThrow(
            "This model is no longer listed. Refresh the models.",
        );
    });
});
