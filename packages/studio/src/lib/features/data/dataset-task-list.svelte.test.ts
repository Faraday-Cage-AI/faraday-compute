import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import DatasetTaskList from "./dataset-task-list.svelte";

const rows = Array.from({ length: 13 }, (_, i) => ({
    task_id: String(Math.floor(i / 2)).padStart(64, "a"),
    repetition: (i % 2) + 1,
    before: "passed",
    after: "incorrect",
}));
it("pages through every trial and reveals exact IDs on demand", async () => {
    await render(DatasetTaskList, {
        props: { label: "Regressed", rows, repeated: true },
    });
    await page.getByText("Regressed (13)").click();
    const list = page.getByRole("list", { name: "Regressed tasks" });
    const next = page.getByRole("button", { name: "Next page (Regressed)" });
    const prev = page.getByRole("button", {
        name: "Previous page (Regressed)",
    });
    await expect.element(prev).toBeDisabled();
    await expect.element(page.getByText("1–6 of 13")).toBeVisible();
    expect(list.getByRole("listitem").elements()).toHaveLength(6);
    await expect.element(list).toHaveTextContent("Trial 2");
    const expand = list.getByRole("button", {
        name: "Show full task ID 1 (Regressed)",
    });
    await expand.click();
    await expect.element(list).toHaveTextContent(rows[0].task_id);
    await next.click();
    await expect.element(page.getByText("7–12 of 13")).toBeVisible();
    await expect.element(list).not.toHaveTextContent(rows[0].task_id);
    await next.click();
    await expect.element(page.getByText("13 of 13")).toBeVisible();
    expect(list.getByRole("listitem").elements()).toHaveLength(1);
    await expect.element(next).toBeDisabled();
    await prev.click();
    await prev.click();
    await expect.element(expand).toBeVisible();
});
it("keeps short lists on one page without trial numbers", async () => {
    await render(DatasetTaskList, {
        props: { label: "Fixed", rows: rows.slice(0, 1), repeated: false },
    });
    await page.getByText("Fixed (1)").click();
    await expect.element(page.getByRole("listitem")).toBeVisible();
    await expect.element(page.getByRole("list")).not.toHaveTextContent("Trial");
    await expect
        .element(page.getByRole("button", { name: /Next page/ }))
        .not.toBeInTheDocument();
});
