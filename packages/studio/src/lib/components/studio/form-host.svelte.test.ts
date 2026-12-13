import { afterEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { FormState } from "#lib/forms/index.ts";
import { studioContext } from "#lib/state/context.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function request(overrides: Partial<FormRequest> = {}): FormRequest {
    return {
        title: "Create plan",
        fields: [
            { name: "name", label: "Name", required: true, value: "nightly" },
        ],
        submitLabel: "Create",
        onSubmit: vi.fn(),
        ...overrides,
    };
}

async function host() {
    const h = connectHarness(createHarness());
    await render(FormHost, { context: studioContext(h.studio) });
    return h;
}

it("shows the requested form and clears it after a successful submit", async () => {
    const h = await host();
    const onSubmit = vi.fn();
    expect(h.studio.openForm(request({ onSubmit }))).toBe(true);

    await expect
        .element(page.getByRole("dialog", { name: "Create plan" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Create" }).click();

    await expect.poll(() => h.studio.form).toBeNull();
    expect(onSubmit).toHaveBeenCalledWith(
        { name: "nightly" },
        expect.any(HTMLFormElement),
    );
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
});

it("keeps the submit button disabled while canSubmit refuses the values", async () => {
    const h = await host();
    h.studio.openForm(
        request({ canSubmit: (values) => values.name === "approved" }),
    );
    const create = page.getByRole("button", { name: "Create" });

    await expect.element(create).toBeDisabled();
    await page.getByRole("textbox", { name: "Name" }).fill("approved");
    await expect.element(create).toBeEnabled();
});

it("replaces an open form with a newer request", async () => {
    const h = await host();
    const first = request({ onClose: vi.fn() });
    h.studio.openForm(first);
    await expect
        .element(page.getByRole("dialog", { name: "Create plan" }))
        .toBeVisible();

    h.studio.openForm(
        request({ title: "Approve plan", submitLabel: "Approve", fields: [] }),
    );

    await expect
        .element(page.getByRole("dialog", { name: "Approve plan" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("dialog", { name: "Create plan" }))
        .not.toBeInTheDocument();
    await expect.poll(() => h.studio.openForms).toBe(1);
    expect(first.onClose).not.toHaveBeenCalled();
});

it("cancelling clears the form and calls its onClose", async () => {
    const h = await host();
    const onClose = vi.fn();
    h.studio.openForm(request({ onClose }));

    await page.getByRole("button", { name: "Cancel" }).click();

    await expect.poll(() => h.studio.form).toBeNull();
    expect(onClose).toHaveBeenCalledTimes(1);
    await expect.poll(() => h.studio.openForms).toBe(0);
});

it("disconnecting closes the form", async () => {
    const h = await host();
    h.studio.openForm(request());
    await expect
        .element(page.getByRole("dialog", { name: "Create plan" }))
        .toBeVisible();

    h.studio.disconnect(false);

    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
    expect(h.studio.form).toBeNull();
});

it("passes the state, update and onChange through", async () => {
    const h = await host();
    const kept = new FormState();
    const onChange = vi.fn();
    const form = () =>
        request({
            fields: [
                { name: "mode", label: "Mode", options: ["a", "b"] },
                { name: "extra", label: "Extra" },
            ],
            state: kept,
            update: (values) => ({ extra: { hidden: values.mode !== "b" } }),
            onChange,
        });
    h.studio.openForm(form());

    await expect
        .element(page.getByRole("textbox", { name: "Extra" }))
        .not.toBeInTheDocument();
    await userEvent.selectOptions(
        page.getByRole("combobox", { name: "Mode" }),
        "b",
    );
    await expect
        .element(page.getByRole("textbox", { name: "Extra" }))
        .toBeVisible();
    expect(onChange).toHaveBeenCalledWith("mode", expect.anything());
    await page.getByRole("button", { name: "Cancel" }).click();
    await expect.poll(() => h.studio.form).toBeNull();

    h.studio.openForm(form());
    await expect
        .element(page.getByRole("combobox", { name: "Mode" }))
        .toHaveValue("b");
    expect(kept.values.mode).toBe("b");
});
