import { expect, it } from "vitest";
import {
    criterionLabel,
    criterionValue,
    evaluationRowState,
} from "./results.ts";
import { workflowRuleState } from "./rules.ts";

it("formats criteria as rates, dollars and milliseconds, and unknown values as Unknown", () => {
    expect(criterionValue("pass_rate", "0.9")).toBe("90.0%");
    expect(criterionValue("tool:erp.lookup", 0.755)).toBe("75.5%");
    expect(criterionValue("full_cost_per_pass_usd", null)).toBe("Unknown");
    expect(criterionValue("full_cost_per_pass_usd", "0.01")).toBe("$0.01");
    expect(criterionValue("recorded_rollout_p95_ms", 120)).toBe("120 ms");
    expect(criterionValue("independent_groups", 3)).toBe("3");
    expect(criterionLabel("tool:erp.lookup")).toBe("Tool: erp.lookup");
    expect(criterionLabel("critical_tasks")).toBe("Failed critical trials");
});

it("names each row's outcome and treats unknown states as incomplete", () => {
    expect(evaluationRowState("passed")).toBe("Criteria met");
    expect(evaluationRowState("failed")).toBe("Criteria not met");
    expect(evaluationRowState("incomplete")).toBe("Incomplete");
    expect(evaluationRowState("other")).toBe("Incomplete");
});

it("says whether a rule set was used or can open a preview", () => {
    expect(workflowRuleState({ run_id: "run" }, false)).toBe("Used");
    expect(workflowRuleState({ run_id: null }, true)).toBe(
        "Test used by another run",
    );
    expect(workflowRuleState({}, false)).toBe("Ready for preview");
});
