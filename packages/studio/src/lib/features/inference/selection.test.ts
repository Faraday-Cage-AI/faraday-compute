import { describe, expect, it } from "vitest";
import {
    defaultInferenceModel,
    inferenceModelOptions,
    selectedInferenceEndpoint,
} from "./selection.ts";
import type { InferenceAliases, InferenceEndpoint } from "./types.ts";

const endpoint = (name: string, extra: Partial<InferenceEndpoint> = {}) =>
    ({ config: { name }, enabled: true, ...extra }) as InferenceEndpoint;

describe("defaultInferenceModel", () => {
    it("prefers an enabled endpoint with a key or AWS IAM", () => {
        expect(
            defaultInferenceModel([
                endpoint("off", {
                    enabled: false,
                    credential_configured: true,
                }),
                endpoint("nokey", { credential_configured: false }),
                endpoint("aws", {
                    credential_configured: null,
                    config: { name: "aws", aws: { region: "us-east-1" } },
                }),
            ]),
        ).toBe("aws");
        expect(defaultInferenceModel([endpoint("nokey")])).toBe("nokey");
        expect(defaultInferenceModel([])).toBe("");
    });
});

describe("selectedInferenceEndpoint", () => {
    const endpoints = [endpoint("a"), endpoint("b")];
    const aliases: InferenceAliases = {
        items: [
            { name: "prod", endpoint: "b", revision: 2, enabled: true },
            { name: "gone", endpoint: "x", revision: 1, enabled: true },
        ],
        errors: [],
        next_cursor: null,
    };
    it("resolves a model name to its target and keeps the name", () => {
        const chosen = selectedInferenceEndpoint(
            { endpoints, inferenceAliases: aliases },
            "prod",
        );
        expect(chosen?.config.name).toBe("b");
        expect(chosen?.alias?.name).toBe("prod");
        expect(
            selectedInferenceEndpoint(
                { endpoints, inferenceAliases: aliases },
                "gone",
            ),
        ).toBeUndefined();
        expect(
            selectedInferenceEndpoint(
                { endpoints, inferenceAliases: aliases },
                "a",
            )?.alias,
        ).toBeUndefined();
    });

    it("lists names before endpoints with their states", () => {
        const options = inferenceModelOptions({
            endpoints: [endpoint("a", { enabled: false })],
            inferenceAliases: {
                items: [
                    {
                        name: "n",
                        endpoint: "a",
                        revision: 1,
                        enabled: true,
                        blocker: "Paused",
                    },
                ],
                errors: [],
                next_cursor: null,
            },
        });
        expect(options.names).toEqual([
            { value: "n", label: "n · Unavailable" },
        ]);
        expect(options.endpoints).toEqual([
            { value: "a", label: "a · Disabled" },
        ]);
    });
});
