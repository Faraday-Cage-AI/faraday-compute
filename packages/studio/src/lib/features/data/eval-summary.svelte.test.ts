import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import EvalSummary from "./eval-summary.svelte";

it("warns about a single development example without inferring repeated answers", async () => {
    const counts = { train: 6, dev: 1, test: 1 };
    render(EvalSummary, {
        report: {
            practice: false,
            dataset_id: "a".repeat(64),
            dev_sha256: "b".repeat(64),
            evidence_kind: "customer",
            counts,
            group_counts: counts,
            metric: "exact_match",
            split: "dev",
            model_requests: 0,
            engine: "recorded",
            harbor: null,
            controls: {
                checked: 1,
                correct_accepted: 1,
                wrong_rejected: 1,
                constant_hits: 1,
                new_wording: 0,
                distinct_train_answers: 3,
                distinct_dev_answers: 1,
            },
        },
    });
    const checks = page.getByRole("region", { name: "Evaluation checks" });
    await expect
        .element(checks)
        .toHaveTextContent("One development example can only score 0% or 100%");
    await expect
        .element(checks)
        .toHaveTextContent("The development example repeats training wording.");
    await expect
        .element(checks)
        .not.toHaveTextContent("Every development answer is identical");
    await expect.element(checks).not.toHaveTextContent("All 1 development");
});
