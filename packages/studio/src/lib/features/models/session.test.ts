import { describe, expect, it } from "vitest";
import { sagemakerCatalog } from "#lib/features/training/testing/fixtures.ts";
import {
    modelEvaluationLabel,
    modelMethodLabel,
    modelSessionAction,
    modelSessionRank,
    modelSessionStatus,
    sortModelsBySession,
} from "./session.ts";
import { trainedModel } from "./testing/fixtures.ts";

const now = 1_900_000_000_000;

describe("model sessions", () => {
    it("test_models_prioritize_existing_sessions_and_require_review_for_a_cold_start", () => {
        const catalog = sagemakerCatalog();
        const a = { ...trainedModel("a"), original_startup_ms: 263991 };
        const b = {
            ...trainedModel("b"),
            serving_session: "d".repeat(32),
        };
        b.serving.session_phase = "candidate";
        const c = { ...trainedModel("c"), serving_session: "e".repeat(32) };
        Object.assign(c.serving, {
            available: true,
            state: "serving",
            requests_remaining: 21,
            expires_at: Math.floor(now / 1000) + 90,
        });
        expect(sortModelsBySession([a, b, c], now).map((m) => m.name)).toEqual([
            "owned-c",
            "owned-b",
            "owned-a",
        ]);
        expect(modelSessionStatus(c, catalog, now)).toMatchObject({
            label: "Ready",
            tone: "good",
        });
        expect(modelSessionStatus(c, catalog, now).detail).toMatch(
            /^21 left · ends /,
        );
        expect(modelSessionStatus(b, catalog, now).label).toBe("Starting GPU");
        expect(modelSessionStatus(a, catalog, now)).toEqual({
            label: "Not serving",
            tone: "",
            detail: "First startup · 264s",
        });
        const actions = [a, b, c].map(
            (m) => modelSessionAction(m, catalog, now).kind,
        );
        expect(actions).toEqual(["start", "session", "try"]);
        expect(modelSessionAction(b, catalog, now)).toEqual({
            kind: "session",
            session: "d".repeat(32),
        });

        c.serving.funded_requests = 2;
        expect(modelSessionStatus(c, catalog, now).detail).toMatch(/^2 left /);
        delete c.serving.funded_requests;
        c.serving.hourly_usd = "1.515";
        c.serving.idle_expires_at = now / 1000 + 30;
        expect(modelSessionStatus(c, catalog, now).detail).toBe(
            "21 left · $0.025/min · idle stop in 30s",
        );
        expect(modelSessionRank(c, now + 30_000)).toBe(1);
        expect(modelSessionAction(c, catalog, now + 30_000).kind).toBe(
            "session",
        );
        c.serving.expires_at = 1;
        expect(modelSessionRank(c, now)).toBe(1);
        expect(modelSessionAction(c, catalog, now).kind).toBe("session");
        expect(modelSessionStatus(c, catalog, now).label).toBe("Serving ended");
        a.access = { allowed: false };
        expect(modelSessionAction(a, catalog, now).kind).toBe("view");
        expect(modelSessionStatus(a, catalog, now)).toEqual({
            label: "Access blocked",
            tone: "bad",
            detail: "",
        });
        expect(modelSessionRank(a, now)).toBe(3);
    });

    it("retains the price and session when a budget blocks new requests", () => {
        const m = trainedModel("a");
        const id = "c".repeat(32);
        Object.assign(m.serving, {
            available: false,
            state: "budget_unavailable",
            hourly_usd: "1.515",
            session_phase: "serving",
            session_id: id,
        });
        const catalog = sagemakerCatalog();
        expect(modelSessionStatus(m, catalog, now)).toEqual({
            label: "Budget unavailable",
            tone: "warn",
            detail: "$0.025/min · Compute charges may continue",
        });
        expect(modelSessionAction(m, catalog, now)).toEqual({
            kind: "session",
            session: id,
        });
    });

    it("keeps the server order within a rank", () => {
        const items = ["a", "b", "c"].map((id) => trainedModel(id));
        expect(sortModelsBySession(items, now)).toEqual(items);
    });

    it("never marks a missing or malformed evaluation as passed or ready to start", () => {
        for (const gate of [undefined, 1, "false"]) {
            const model = trainedModel();
            // Simulate a legacy operator response outside the typed contract.
            Object.assign(model.evaluation!, { gate_passed: gate });
            expect(modelEvaluationLabel(model)).toEqual({
                label: "Not scored",
                tone: null,
            });
            expect(
                modelSessionAction(model, sagemakerCatalog(), now).kind,
            ).toBe("view");
        }
    });

    it("labels methods and evaluations as the list shows them", () => {
        expect(modelMethodLabel({ method: "sft" })).toBe("SFT · LoRA");
        expect(modelMethodLabel({ method: "sft_env" })).toBe(
            "Workflow SFT · LoRA",
        );
        expect(modelMethodLabel({ method: "grpo_env" })).toBe(
            "Harbor RL · LoRA",
        );
        expect(modelMethodLabel({ method: "custom" })).toBe("custom");
        expect(modelEvaluationLabel(trainedModel())).toEqual({
            label: "4 / 4 passed",
            tone: "good",
        });
        expect(
            modelEvaluationLabel({
                evaluation: { passed: 1, total: 4, gate_passed: false },
            }),
        ).toEqual({ label: "1 / 4 passed", tone: "bad" });
        expect(
            modelEvaluationLabel({ evaluation: null, kind: "reward-model" }),
        ).toEqual({ label: "Reward model", tone: null });
        expect(modelEvaluationLabel({ evaluation: null })).toEqual({
            label: "Not evaluated",
            tone: null,
        });
    });
});
