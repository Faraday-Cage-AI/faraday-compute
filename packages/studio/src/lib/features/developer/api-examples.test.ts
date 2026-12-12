import { describe, expect, it } from "vitest";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import {
    afterSending,
    apiExample,
    apiExampleSelection,
    newApiExampleSelection,
    requestJson,
    requestLimit,
    responseCodes,
    timingOnly,
    variantLabel,
} from "./api-examples.ts";
import { openApi } from "./testing/fixtures.ts";

const source = () => {
    const document = openApi();
    return {
        workspace: { tenant: "synthetic" },
        apiPaths: document.paths,
        schemas: document.components.schemas,
    };
};

describe("apiExample", () => {
    it("is null until a workspace and the OpenAPI document are loaded", () => {
        const selection = newApiExampleSelection();
        expect(apiExample({ ...source(), workspace: null }, selection)).toBe(
            null,
        );
        expect(apiExample({ ...source(), apiPaths: {} }, selection)).toBe(null);
    });

    it("the timing trace uses the timing ID and accepts no later outcomes", () => {
        const selection = newApiExampleSelection();
        const example = apiExample(source(), selection)!;

        expect(example.route.key).toBe("trace");
        expect(example.payload.trace_id).toBe(selection.timingId);
        expect(timingOnly(example)).toBe(true);
        expect(afterSending(example)).toBe(
            "Timing metadata appears in Trace inbox. No content or later outcomes are accepted for this example.",
        );
        expect(example.application).toBe(true);
        expect(requestLimit(example)).toBe("1 MiB");
        expect(example.required).toEqual(["project", "workflow", "trace_id"]);
        expect(example.curl).toContain("FARADAY_TRACE_TOKEN");
        expect(example.curl).toContain("--data-binary @trace-request.json");
        expect(example.curl).not.toContain("synthetic");
        expect(responseCodes(example)).toBe(
            "201: saved. 401/403: check identity and permission. 413: reduce request size. 422: check the fields. 409: inspect conflicting evidence. 429: honor Retry-After.",
        );
    });

    it("the content trace and its outcome share one trace ID and a fixed observation time", () => {
        const selection = newApiExampleSelection();
        selection.variants.trace = "workflow";
        const trace = apiExample(source(), selection)!;

        expect(trace.payload.trace_id).toBe(selection.traceId);
        expect(trace.payload.consent.policy.tenant).toBe("synthetic");
        expect(timingOnly(trace)).toBe(false);
        expect(afterSending(trace)).toBe(trace.route.next);

        selection.route = "outcome";
        const outcome = apiExample(source(), selection)!;
        expect(outcome.payload).toMatchObject({
            trace_id: selection.traceId,
            outcome_id: selection.outcomeId,
            observed_at: selection.observedAt,
        });
        expect(requestLimit(outcome)).toBe("64 KiB");
        expect(responseCodes(outcome)).toContain(
            "404: send the original trace first.",
        );
        expect(apiExample(source(), selection)!.payload).toEqual(
            outcome.payload,
        );
    });

    it("operator imports name the operator token and apply the tenant to their policy", () => {
        const selection = newApiExampleSelection();
        selection.route = "source";
        const example = apiExample(source(), selection)!;

        expect(example.application).toBe(false);
        expect(example.variants.map(([key]) => key)).toEqual(["jsonl", "csv"]);
        expect(example.payload.policy.tenant).toBe("synthetic");
        expect(example.curl).toContain("$FARADAY_API_TOKEN");
        expect(example.curl).not.toContain("FARADAY_TRACE_TOKEN");
        expect(requestLimit(example)).toBe("2 MiB");
        expect(responseCodes(example)).not.toContain("409");

        selection.variants.source = "csv";
        expect(apiExample(source(), selection)!.payload.format).toBe("csv");
    });

    it("adds the Cloudflare service header variables only when chosen", () => {
        const selection = newApiExampleSelection();
        expect(apiExample(source(), selection)!.curl).not.toContain(
            "CF_ACCESS_CLIENT_ID",
        );
        selection.access = true;
        const curl = apiExample(source(), selection)!.curl;
        expect(curl).toContain(
            '--header "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID"',
        );
        expect(curl).toContain(
            '--header "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET"',
        );
    });

    it("the request file is indented JSON ending with a newline", () => {
        const example = apiExample(source(), newApiExampleSelection())!;
        expect(requestJson(example)).toBe(
            JSON.stringify(example.payload, null, 2) + "\n",
        );
    });
});

describe("variantLabel", () => {
    it("names the workflow example and uses other summaries", () => {
        expect(variantLabel("workflow", { summary: "Long summary" })).toBe(
            "Request + tools",
        );
        expect(variantLabel("timing", { summary: "Timing only" })).toBe(
            "Timing only",
        );
    });
});

describe("apiExampleSelection", () => {
    it("keeps the choices and IDs for the connection and starts over after disconnecting", () => {
        const h = connectHarness(createHarness());
        const first = apiExampleSelection(h.studio);
        first.route = "outcome";

        const again = apiExampleSelection(h.studio);
        expect(again.route).toBe("outcome");
        expect(again.traceId).toBe(first.traceId);
        expect(again.observedAt).toBe(first.observedAt);

        h.studio.disconnect(false);
        const fresh = apiExampleSelection(h.studio);
        expect(fresh.route).toBe("trace");
        expect(fresh.traceId).not.toBe(first.traceId);
        expect(fresh.timingId).not.toBe(first.timingId);
    });
});
