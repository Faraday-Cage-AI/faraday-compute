import { expect, it } from "vitest";
import { activity, environment } from "./testing/fixtures.ts";
import type { ActivityComparison } from "./types.ts";
import {
    comparisonCosts,
    comparisonScore,
    environmentFacts,
    workflowCollectionNotice,
    workflowEmptyText,
    workflowNextStep,
    workflowTally,
} from "./workflow.ts";

it("test_next_actions_respect_permissions_incomplete_data_and_existing_runs", () => {
    const a = activity();
    expect(workflowNextStep(a).action).toEqual({
        kind: "compare",
        label: "Compare models",
    });
    a.comparisons.items.push({
        id: "run",
        state: "running",
    } as ActivityComparison);
    expect(workflowNextStep(a).action).toEqual({
        kind: "report",
        label: "Follow comparison",
        runId: "run",
    });
    a.comparisons.items[0].state = "interrupted";
    expect(workflowNextStep(a).action).toMatchObject({
        label: "Review latest comparison",
        runId: "run",
    });
    a.comparisons.errors.push({ id: "missing" });
    expect(workflowNextStep(a).action).toEqual({
        kind: "refresh",
        label: "Refresh workflow",
    });
    a.source_eligibility.usable = false;
    expect(workflowNextStep(a).action).toBeNull();
    expect(workflowNextStep(a).title).toMatch(/permissions/);
});

it("an unavailable or unreadable collection asks for a refresh before anything else", () => {
    const a = activity();
    a.plans.unavailable = true;
    expect(workflowNextStep(a).title).toBe("Some records could not be loaded");
    const b = activity();
    b.drafts.unreadable_records = 2;
    expect(workflowNextStep(b).action?.kind).toBe("refresh");
});

it("partial results, cost holds and truncated lists are described as they are", () => {
    const run: ActivityComparison = {
        id: "run",
        state: "interrupted",
        split: "dev",
        protocol: "native_tools",
        evidence_kind: "synthetic",
        models: ["<script>"],
        created_at: "today",
        summary: [
            {
                model: "<script>",
                passed: 1,
                planned_cases: 5,
                completed_cases: 2,
                coverage_gaps: 1,
            },
        ],
        request_costs: {
            held_usd: "0.10",
            recorded_charges_usd: "0",
            awaiting_charge_review: 2,
            unrecorded_accounting: 0,
        },
    };
    expect(comparisonScore(run.summary[0])).toBe(
        "1 / 5 tasks passed · 2 evaluated · 1 coverage gaps",
    );
    expect(comparisonCosts(run)).toBe(
        "Budget held: $0.10 · charges entered: $0.00 · 2 awaiting charge review. Provider bill not verified.",
    );
    run.request_costs.unrecorded_accounting = 1;
    expect(comparisonCosts(run)).toMatch(/some accounting is missing\./);

    const a = activity();
    a.drafts.truncated = true;
    expect(workflowCollectionNotice(a.drafts, "Learning drafts")).toEqual({
        hint: "Showing the latest 50 learning drafts for this data version.",
    });
    expect(workflowTally(a.drafts, "draft")).toBe("0+ drafts");
    a.plans.items.push({
        id: "p",
        name: "p",
        method: "sft_env",
        status: "submitted",
    });
    expect(workflowTally(a.plans, "job plan")).toBe("1 job plan");
    a.plans.unavailable = true;
    expect(workflowTally(a.plans, "job plan")).toBe("Unavailable");
    expect(workflowEmptyText(a.plans, "job plans")).toBe("");
    expect(workflowCollectionNotice(a.plans, "Job plans").alert).toBe(
        "Job plans could not be loaded. Refresh this workflow to try again.",
    );
    a.comparisons.errors.push({});
    expect(workflowEmptyText(a.comparisons, "comparisons")).toBe(
        "No available comparisons in this view.",
    );
    expect(workflowCollectionNotice(a.comparisons, "Comparisons").alert).toBe(
        "Some comparisons are unavailable or changed. This view is incomplete; ask the operator to inspect the saved records.",
    );
    expect(workflowEmptyText(activity().drafts, "learning drafts")).toBe(
        "No learning drafts yet.",
    );
});

it("lists the data facts of an environment", () => {
    const e = environment("env");
    expect(environmentFacts(e, String)).toEqual([
        ["Training", "2 tasks · 2 groups"],
        ["Development", "1 tasks · 1 groups"],
        ["Test", "1 tasks · 1 groups"],
        ["Tools", "No tools"],
        ["Reward", "All recorded actions completed + reviewed answer matched"],
        ["Answer metric", "exact_match"],
    ]);
});
