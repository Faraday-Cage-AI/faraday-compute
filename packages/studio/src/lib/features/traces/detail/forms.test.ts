import { expect, it } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import {
    approvedTraceExamples,
    buildTraceEnvironment,
    traceExampleGroups,
} from "./environment-plan.ts";
import {
    traceOutcomeBody,
    traceOutcomeFields,
    traceOutcomeSummary,
} from "./outcome-form.ts";
import { recordTraceBody, recordTraceFieldUpdate } from "./record-form.ts";
import { traceReviewBody, traceReviewFields } from "./review-form.ts";
import {
    approved,
    digest,
    environmentPlan,
    outcome,
    outcomesDigest,
    sent,
    trace,
} from "./testing/fixtures.ts";
import { canApproveTrace } from "./trace.ts";

const metadata = {
    workflow: "shipment-review",
    project: "workflow-review",
    source_kind: "application",
    source_ref: "req-42",
    evidence_kind: "synthetic",
};

it("records metadata only unless content capture is approved", () => {
    expect(
        recordTraceBody(
            { ...metadata, capture_content: false },
            "synthetic",
            "id-1",
        ),
    ).toEqual({ trace_id: "id-1", ...metadata });
    expect(() =>
        recordTraceBody(
            { ...metadata, capture_content: false, input: "secret" },
            "synthetic",
            "id-1",
        ),
    ).toThrow("Approve content capture or clear the content fields.");
});

it("sends content with its consent policy and permitted uses", () => {
    const body = recordTraceBody(
        {
            ...metadata,
            capture_content: true,
            input: "Is it ready?",
            output: "Yes.",
            allow_outcomes: true,
            rights_ref: "agreement-7",
            approved_by: "ada@example.com",
            redaction_ref: "redaction-1",
            retention_days: 3,
            training: true,
        },
        "synthetic",
        "id-1",
    );
    expect(body).toEqual({
        trace_id: "id-1",
        ...metadata,
        content: { input: "Is it ready?", output: "Yes." },
        consent: {
            fields: ["input", "output", "outcomes"],
            retention_days: 3,
            redaction_ref: "redaction-1",
            policy: {
                tenant: "synthetic",
                project: "workflow-review",
                principals: ["ada@example.com"],
                approved_by: "ada@example.com",
                rights_ref: "agreement-7",
                allowed_uses: ["training", "evaluation"],
            },
        },
    });
    const outcomesOnly = recordTraceBody(
        {
            ...metadata,
            capture_content: true,
            allow_outcomes: true,
            rights_ref: "r",
            approved_by: "a",
            redaction_ref: "x",
            retention_days: 7,
            training: false,
        },
        "synthetic",
        "id-2",
    );
    expect(outcomesOnly.content).toBeNull();
    expect(
        (outcomesOnly.consent as { policy: { allowed_uses: string[] } }).policy
            .allowed_uses,
    ).toEqual(["reference"]);
});

it("requires content or outcomes and every permission reference when capturing", () => {
    expect(() =>
        recordTraceBody(
            {
                ...metadata,
                capture_content: true,
                rights_ref: "r",
                approved_by: "a",
                redaction_ref: "x",
            },
            "synthetic",
            "id-1",
        ),
    ).toThrow("Select content or later outcomes");
    expect(() =>
        recordTraceBody(
            { ...metadata, capture_content: true, input: "x", rights_ref: "r" },
            "synthetic",
            "id-1",
        ),
    ).toThrow("add the permission reference, approver and redaction check");
});

it("shows and requires the permission fields only while content capture is on", () => {
    const off = recordTraceFieldUpdate({ capture_content: false });
    expect(off.input).toEqual({ hidden: true, disabled: true });
    expect(off.rights_ref).toEqual({
        hidden: true,
        disabled: true,
        required: false,
    });
    const on = recordTraceFieldUpdate({ capture_content: true });
    expect(on.calls).toEqual({ hidden: false, disabled: false });
    expect(on.retention_days.required).toBe(true);
});

it("a review names the content and outcome digests it saw", () => {
    expect(
        traceReviewBody(
            {
                expected: "Not yet.",
                group: "order-SO-1042",
                metric: "exact_match",
                review_ref: "note-1",
                confirm: true,
            },
            trace(),
            "approve",
        ),
    ).toEqual({
        expected: "Not yet.",
        group: "order-SO-1042",
        metric: "exact_match",
        review_ref: "note-1",
        digest,
        outcomes_digest: outcomesDigest,
        decision: "approve",
    });
    expect(traceReviewFields("reject").map((field) => field.name)).toEqual([
        "review_ref",
        "confirm",
    ]);
});

it("only a complete, sanitized pending capture with a request can be approved", () => {
    expect(canApproveTrace(trace())).toBe(true);
    expect(canApproveTrace(trace({ redactions: 2 }))).toBe(false);
    expect(canApproveTrace(trace({ status: "approved" }))).toBe(false);
    expect(
        canApproveTrace(trace({ comparison: { state: "evaluation" } })),
    ).toBe(false);
    const failed = trace();
    failed.body.outcome = "error";
    expect(canApproveTrace(failed)).toBe(false);
});

it("an outcome needs a timezone and a correction keeps its result name", () => {
    const record = trace();
    const values = {
        signal: "shipment-approved",
        value: "failure",
        basis: "human_feedback",
        observed_at: "2026-12-09T10:00:00+01:00",
        evidence_ref: "ticket-1",
    };
    expect(traceOutcomeBody(values, record, "out-1")).toEqual({
        ...values,
        observed_at: "2026-12-09T09:00:00.000Z",
        outcome_id: "out-1",
        project: "workflow-review",
        trace_id: record.trace_id,
    });
    expect(() =>
        traceOutcomeBody(
            { ...values, observed_at: "2026-12-09T10:00:00" },
            record,
            "out-1",
        ),
    ).toThrow("Use an ISO timestamp with a timezone");
    const previous = outcome();
    expect(traceOutcomeBody(values, record, "out-2", previous).supersedes).toBe(
        "outcome-0001",
    );
    expect(() =>
        traceOutcomeBody(
            { ...values, signal: "other" },
            record,
            "out-2",
            previous,
        ),
    ).toThrow("A correction must keep the same result name.");
    const signal = traceOutcomeFields(record, previous)[0];
    expect(signal).toMatchObject({
        value: "shipment-approved",
        readonly: true,
    });
});

it("marks replaced outcomes and evidence that arrived after approval", () => {
    const correction = outcome({
        id: "outcome-0002",
        supersedes: "outcome-0001",
    });
    const summary = traceOutcomeSummary(
        trace({
            status: "approved",
            review: { outcomes_digest: "older" },
            outcomes: { items: [outcome(), correction], digest: "newer" },
        }),
    );
    expect([...summary.replaced]).toEqual(["outcome-0001"]);
    expect(summary.changed).toBe(true);
    expect(summary.canAdd).toBe(true);
    const withdrawn = traceOutcomeSummary(trace({ status: "revoked" }));
    expect(withdrawn.available).toBe(false);
    expect(withdrawn.canAdd).toBe(false);
    const full = traceOutcomeSummary(
        trace({
            outcomes: {
                items: Array.from({ length: 16 }, (_, index) =>
                    outcome({ id: `o-${index}` }),
                ),
                digest: null,
            },
        }),
    );
    expect(full.canAdd).toBe(false);
    expect(full.full).toBe(true);
});

it("groups approved examples by workflow and permission and skips comparisons", () => {
    const items = [
        approved("a1"),
        approved("a2"),
        approved("b1", "invoice-review"),
        approved("c1", "shipment-review", {
            comparison: { state: "evaluation" },
        }),
        trace({ id: "p1" }),
    ];
    const reference = approved("r1");
    reference.body.consent = {
        fields: ["input"],
        policy: { allowed_uses: ["reference"] },
    };
    const usable = approvedTraceExamples([...items, reference]);
    expect(usable.map((record) => record.id)).toEqual(["a1", "a2", "b1"]);
    expect(
        traceExampleGroups(usable).map((group) => group.map((r) => r.id)),
    ).toEqual([["a1", "a2"], ["b1"]]);
});

it("builds a previewed environment once, only after the acknowledgment", async () => {
    const h = connectHarness(createHarness());
    h.studio.page = "environments";
    await expect(buildTraceEnvironment(h.studio, true)).rejects.toThrow(
        "Preview the current examples before building.",
    );
    const plan = environmentPlan();
    h.studio.traceEnvironmentPreview = {
        plan,
        epoch: h.studio.epoch,
        started: false,
    };
    await expect(buildTraceEnvironment(h.studio, false)).rejects.toThrow(
        "Acknowledge the environment's separate retention first.",
    );
    const gate = deferred<Response>();
    h.route = async (path, options) =>
        path === "/v1/traces/environments" && options.method === "POST"
            ? gate.wait()
            : h.normal(path);
    const building = buildTraceEnvironment(h.studio, true);
    await expect(buildTraceEnvironment(h.studio, true)).rejects.toThrow(
        "Preview the current examples before building.",
    );
    gate.resolve(h.response(200, { id: "env-built", name: "shipment" }));
    await building;
    expect(sent(h, "/v1/traces/environments")).toEqual({
        ...plan.selection,
        approved_plan: plan.digest,
        acknowledge_copy: true,
    });
    expect(h.studio.traceEnvironmentPreview).toBeNull();
    expect(h.studio.detail).toMatchObject({
        key: "environment:env-built",
        view: "environment",
    });
    expect(h.studio.notice.message).toBe(
        "Environment ready. Compare models or draft workflow training next.",
    );
});

it("a build answered after a disconnect opens nothing", async () => {
    const h = connectHarness(createHarness());
    h.studio.traceEnvironmentPreview = {
        plan: environmentPlan(),
        epoch: h.studio.epoch,
        started: false,
    };
    const gate = deferred<Response>();
    h.route = async (path) =>
        path === "/v1/traces/environments" ? gate.wait() : h.normal(path);
    const building = buildTraceEnvironment(h.studio, true);
    h.studio.disconnect(false);
    gate.resolve(h.response(200, { id: "env-built" }));
    await expect(building).rejects.toThrow("The connection changed.");
    expect(h.studio.detail).toBeNull();
    expect(h.studio.traceEnvironmentPreview).toBeNull();
    expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(false);
});
