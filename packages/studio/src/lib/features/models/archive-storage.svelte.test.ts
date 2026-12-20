import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import ArchiveStorage from "./archive-storage.svelte";
import { gib } from "./storage.ts";
import { trainedModel } from "./testing/fixtures.ts";

function archive(id: string, bytes: number, project = "sales", rate?: string) {
    return {
        ...trainedModel(id),
        storage: { project, archive_bytes: bytes, usd_per_gib_month: rate },
    };
}

it("totals only visible, authorized receipts and lets the operator try a rate", async () => {
    const a = archive("a", gib),
        b = archive("b", gib / 2),
        c = archive("c", gib, "support");
    const hidden = {
        ...archive("d", gib, "secret"),
        access: { allowed: false },
    };
    render(ArchiveStorage, {
        props: {
            models: [a, b, c, a, hidden, trainedModel("f"), archive("e", -4)],
            partial: true,
        },
    });
    await page.getByText("Archive storage").click();
    await expect
        .element(page.getByText("2.5 GiB · 3 of 7 shown"))
        .toBeVisible();
    await expect
        .element(page.getByText(/Only the loaded results/))
        .toBeVisible();
    await expect.element(page.getByText("secret")).not.toBeInTheDocument();
    await expect.element(page.getByText(/per month/)).not.toBeInTheDocument();
    const rate = page.getByLabelText("USD per GiB-month");
    await rate.fill("0.02");
    await expect.element(page.getByText("$0.05 per month")).toBeVisible();
    await expect.element(page.getByText("1.5 GiB · $0.03/mo")).toBeVisible();
    await expect.element(page.getByText("512 MiB · $0.01/mo")).toBeVisible();
    await rate.fill("1e9");
    await expect.element(page.getByRole("alert")).toBeVisible();
    await expect.element(page.getByText(/per month/)).not.toBeInTheDocument();
});

it("shows a consistent configured rate and avoids rounding a small archive to zero", async () => {
    render(ArchiveStorage, {
        props: { models: [archive("a", 2000, "project", "0.023")] },
    });
    await page.getByText("Archive storage").click();
    await expect.element(page.getByText("<$0.0001 per month")).toBeVisible();
    await page.getByLabelText("USD per GiB-month").fill("0");
    await expect.element(page.getByText("$0.00 per month")).toBeVisible();
});

it("keeps the summary hidden when no approved archive is measured", async () => {
    render(ArchiveStorage, { props: { models: [trainedModel()] } });
    await expect
        .element(page.getByText("Archive storage"))
        .not.toBeInTheDocument();
});
