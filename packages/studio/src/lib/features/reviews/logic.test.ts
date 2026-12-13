import { describe, expect, it } from "vitest";
import { filtered } from "#lib/format/index.ts";
import {
    activationBody,
    approvedCorrections,
    bundleFilename,
    capabilityFilterText,
    capabilityLabel,
    capabilityReports,
    compareCommand,
    contextBody,
    correctionFilterText,
    correctionOptions,
    correctionWorkflows,
    deactivationBody,
    eligibleReports,
    reviewBody,
} from "./logic.ts";
import { capability, correction, digest, report } from "./testing/fixtures.ts";

describe("review filters", () => {
    it("matches corrections by lesson key, workflow, ID and status", () => {
        const items = [
            correction(),
            correction({
                id: "beef000002",
                status: "approved",
                content: { lesson_key: "late-fees", workflow: "collections" },
            }),
        ];
        const match = (text: string) =>
            filtered(items, correctionFilterText, text).map((c) => c.id);

        expect(match("REFUND")).toEqual(["c0ffee0001aa"]);
        expect(match("collections")).toEqual(["beef000002"]);
        expect(match("c0ffee")).toEqual(["c0ffee0001aa"]);
        expect(match("approved")).toEqual(["beef000002"]);
        expect(match("ticket-42")).toEqual([]);
    });

    it("matches lesson sets by name, workflow and ID, not status", () => {
        const items = [
            capability(),
            capability({
                id: "dead000003",
                status: "active",
                content: { name: "late-fees", workflow: "collections" },
            }),
        ];
        const match = (text: string) =>
            filtered(items, capabilityFilterText, text).map((c) => c.id);

        expect(match("refund-rules")).toEqual(["cab0000001bb"]);
        expect(match("Collections")).toEqual(["dead000003"]);
        expect(match("dead00")).toEqual(["dead000003"]);
        expect(match("active")).toEqual([]);
    });

    it("never matches the text of missing fields", () => {
        expect(correctionFilterText({})).toBe("   ");
        expect(capabilityFilterText({})).toBe("  ");
    });
});

describe("lesson set details", () => {
    it("labels the version and names the exported bundle", () => {
        expect(capabilityLabel(capability())).toBe("Lesson set · version 2");
        expect(bundleFilename(capability())).toBe("refund-rules-v2.zip");
    });

    it("keeps reports of one lesson set and the eligible ones for activation", () => {
        const reports = [
            report(),
            report({ id: "r2", activation_eligible: false }),
            report({ id: "r3", capability_id: "other" }),
        ];

        expect(
            capabilityReports(reports, "cab0000001bb").map((r) => r.id),
        ).toEqual(["f00d000001cc", "r2"]);
        expect(
            eligibleReports(reports, "cab0000001bb").map((r) => r.id),
        ).toEqual(["f00d000001cc"]);
        expect(eligibleReports(reports, "none")).toEqual([]);
    });

    it("fills the comparison command with the lesson set ID", () => {
        expect(compareCommand("cab0000001bb")).toContain(
            "uv run faraday learn compare cab0000001bb \\\n  suite.yaml targets.json --dry-run --max-requests 200",
        );
        expect(compareCommand("cab0000001bb")).not.toContain("CAPABILITY_ID");
        expect(compareCommand()).toContain(
            "uv run faraday learn compare CAPABILITY_ID",
        );
        expect(compareCommand()).toContain("--approved-plan PLAN_DIGEST");
        expect(compareCommand()).toContain(
            "uv run faraday learn report REPORT_ID",
        );
    });
});

describe("review request bodies", () => {
    it("offers only approved corrections, grouped by workflow", () => {
        const approved = approvedCorrections([
            correction(),
            correction({ id: "a2", status: "approved" }),
            correction({
                id: "a3",
                status: "approved",
                content: { lesson_key: "late-fees", workflow: "collections" },
            }),
            correction({ id: "a4", status: "approved" }),
        ]);

        expect(approved.map((c) => c.id)).toEqual(["a2", "a3", "a4"]);
        expect(correctionWorkflows(approved)).toEqual([
            "billing",
            "collections",
        ]);
        expect(correctionOptions(approved)[0]).toEqual({
            value: "a2",
            label: "refund-policy · billing · a2",
        });
    });

    it("sends the decision with the reviewed digest and never the confirmation", () => {
        expect(
            reviewBody(
                { digest, reviewer: "Ada", note: "ok", confirmed: true },
                "approve",
            ),
        ).toEqual({ digest, reviewer: "Ada", note: "ok", decision: "approve" });
        expect(
            reviewBody({ digest, reviewer: "Ada", confirmed: true }, "reject"),
        ).toEqual({ digest, reviewer: "Ada", decision: "reject" });
    });

    it("activates with a report and withdraws the displayed digest with a reason", () => {
        expect(
            activationBody({
                digest,
                report_id: "f00d000001cc",
                reviewer: "Ada",
                confirmed: true,
            }),
        ).toEqual({ digest, report_id: "f00d000001cc", reviewer: "Ada" });
        expect(
            deactivationBody(
                { reviewer: "Ada", reason: "Superseded", confirmed: true },
                capability(),
            ),
        ).toEqual({
            reviewer: "Ada",
            reason: "Superseded",
            digest: "b".repeat(64),
        });
    });

    it("previews a scope under the lesson set's own name and workflow", () => {
        expect(
            contextBody(capability(), { scope: { site: "plant-a" } }),
        ).toEqual({
            name: "refund-rules",
            workflow: "billing",
            scope: { site: "plant-a" },
        });
    });
});
