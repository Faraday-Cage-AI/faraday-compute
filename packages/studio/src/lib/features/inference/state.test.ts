import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import { resetInferenceConversation } from "./state.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("resetInferenceConversation", () => {
    it("starts an empty playground conversation with the model", () => {
        const { studio } = createHarness();
        const chat = studio.inference;
        Object.assign(chat, {
            view: "models",
            model: "old",
            messages: [{ role: "user", content: "hi" }],
            draft: "draft",
            error: "failed",
            requestId: "req",
            sample: true,
            partial: "par",
            interrupted: {},
            stopRequested: true,
            stream: false,
        });
        resetInferenceConversation(studio, "managed-model");
        expect(chat).toMatchObject({
            view: "playground",
            model: "managed-model",
            messages: [],
            draft: "",
            error: "",
            requestId: "",
            sample: false,
            partial: null,
            interrupted: null,
            stopRequested: false,
            stream: false,
        });
        chat.draft = "again";
        resetInferenceConversation(studio);
        expect(chat.model).toBe("managed-model");
        expect(chat.draft).toBe("");
    });

    it("leaves a conversation with a request in flight unchanged", () => {
        const { studio } = createHarness();
        studio.inference.pending = true;
        studio.inference.draft = "keep";
        resetInferenceConversation(studio, "other");
        expect(studio.inference.draft).toBe("keep");
        expect(studio.inference.model).toBe("");
    });
});
