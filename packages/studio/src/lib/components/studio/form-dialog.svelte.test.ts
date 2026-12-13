import type { ComponentProps } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { ApiError } from "#lib/api/errors.ts";
import {
    FormState,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
import { studioContext } from "#lib/state/context.ts";
import BlocksDialog from "#lib/test/blocks-dialog.svelte";
import { createHarness, deferred } from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const fields: FieldSpec[] = [
    { name: "name", label: "Name", required: true },
    { name: "note", label: "Note" },
];

type DialogProps = ComponentProps<typeof BlocksDialog>;

async function openDialog(props: Partial<DialogProps> = {}) {
    const h = createHarness();
    const onSubmit =
        vi.fn<(values: FieldValues, form: HTMLFormElement) => unknown>();
    const screen = await render(BlocksDialog, {
        props: {
            title: "Create plan",
            description: "Plans describe a run.",
            fields,
            onSubmit,
            ...props,
        },
        context: studioContext(h.studio),
    });
    await page.getByRole("button", { name: "Open form" }).click();
    await expect
        .element(page.getByRole(props.danger ? "alertdialog" : "dialog"))
        .toBeVisible();
    return { h, onSubmit, screen };
}

const dialog = () => page.getByRole("dialog");
const state = () => page.getByTestId("dialog-state");
const submit = (name = "Save") => dialog().getByRole("button", { name });

it("shows the title, description and optional markers", async () => {
    await openDialog();

    await expect.element(dialog()).toHaveAccessibleName("Create plan");
    await expect
        .element(dialog())
        .toHaveAccessibleDescription("Plans describe a run.");
    await expect
        .element(dialog().getByRole("textbox", { name: "Note" }))
        .toHaveAccessibleDescription("Optional");
    await expect.element(submit()).toHaveAttribute("type", "submit");
    await expect
        .element(dialog().getByRole("button", { name: "Cancel" }))
        .toBeVisible();
});

it("keeps native validation, so an empty required field blocks submission", async () => {
    const { onSubmit } = await openDialog();

    await submit().click();

    expect(onSubmit).not.toHaveBeenCalled();
    await expect.element(state()).toHaveTextContent("open");
    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveFocus();
});

it("passes the parsed values and closes after a successful submit", async () => {
    const { onSubmit, h } = await openDialog();

    await dialog().getByRole("textbox", { name: "Name" }).fill("plan-a");
    await submit().click();

    await expect.element(state()).toHaveTextContent("closed");
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0]).toEqual({ name: "plan-a" });
    expect(onSubmit.mock.calls[0][1]).toBeInstanceOf(HTMLFormElement);
    expect(h.studio.openForms).toBe(0);
});

it("keeps submit disabled until canSubmit accepts the live values", async () => {
    const { onSubmit } = await openDialog({
        canSubmit: (values: FormValues) => values.name === "ready",
    });
    const name = dialog().getByRole("textbox", { name: "Name" });

    await name.fill("draft");
    await expect.element(submit()).toBeDisabled();
    await userEvent.keyboard("{Enter}");
    expect(onSubmit).not.toHaveBeenCalled();
    await expect.element(state()).toHaveTextContent("open");

    await name.fill("ready");
    await expect.element(submit()).toBeEnabled();
    await submit().click();

    await expect.element(state()).toHaveTextContent("closed");
    expect(onSubmit).toHaveBeenCalledTimes(1);
});

it("calls onClose whenever the dialog closes", async () => {
    const onClose = vi.fn();
    await openDialog({ onClose });

    await dialog().getByRole("button", { name: "Cancel" }).click();
    await expect.element(state()).toHaveTextContent("closed");
    expect(onClose).toHaveBeenCalledTimes(1);

    await page.getByRole("button", { name: "Open form" }).click();
    await userEvent.keyboard("{Escape}");
    await expect.element(state()).toHaveTextContent("closed");
    expect(onClose).toHaveBeenCalledTimes(2);
});

it("disables every button and refuses to close while the submit is pending", async () => {
    const gate = deferred<void>();
    const { onSubmit } = await openDialog();
    onSubmit.mockImplementation(() => gate.wait());

    await dialog().getByRole("textbox", { name: "Name" }).fill("plan-a");
    await submit().click();
    await expect.poll(() => gate.requested).toBe(true);

    for (const button of dialog().getByRole("button").elements())
        expect((button as HTMLButtonElement).disabled).toBe(true);
    await userEvent.keyboard("{Escape}");
    await dialog()
        .getByRole("button", { name: "Cancel" })
        .click({ force: true });
    await dialog()
        .getByRole("button", { name: "Close" })
        .click({ force: true });
    await expect.element(state()).toHaveTextContent("open");
    await expect.element(dialog()).toBeVisible();
    // A second submit while busy is ignored.
    dialog()
        .element()
        .querySelector("form")
        ?.dispatchEvent(new Event("submit", { cancelable: true }));
    expect(onSubmit).toHaveBeenCalledTimes(1);

    gate.resolve();
    await expect.element(state()).toHaveTextContent("closed");
});

it("shows a rejected submit's message and focuses the field it names", async () => {
    const { onSubmit } = await openDialog();
    onSubmit.mockRejectedValue(
        new ApiError("Name: Field required\nNote: Too long", {
            status: 422,
            fields: [
                { loc: ["body", "name"], msg: "Field required" },
                { loc: ["body", "note"], msg: "Too long" },
            ],
        }),
    );

    await dialog().getByRole("textbox", { name: "Name" }).fill("plan-a");
    await submit().click();

    const alert = dialog().getByRole("alert");
    await expect.element(alert).toHaveTextContent("Name: Field required");
    expect(alert.element().textContent?.trim()).toBe(
        "Name: Field required\nNote: Too long",
    );
    // Component tests load no stylesheet, so check the class that keeps the line breaks.
    expect(alert.element().classList).toContain("whitespace-pre-line");
    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveFocus();
    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveAttribute("aria-invalid", "true");
    await expect.element(state()).toHaveTextContent("open");
    await expect.element(submit()).not.toBeDisabled();
});

it("opens the advanced section to focus an advanced field a rejection names", async () => {
    const { onSubmit } = await openDialog({
        fields: [
            { name: "title", label: "Title", value: "a" },
            { name: "name", label: "Name", advanced: true },
        ],
        advancedLabel: "More settings",
    });
    onSubmit.mockRejectedValue(
        new ApiError("Name: Field required", {
            fields: [{ loc: ["body", "name"], msg: "Field required" }],
        }),
    );
    await expect
        .element(dialog().getByRole("button", { name: "More settings" }))
        .toHaveAttribute("aria-expanded", "false");

    await submit().click();

    await expect
        .element(dialog().getByRole("alert"))
        .toHaveTextContent("Name: Field required");
    await expect
        .element(dialog().getByRole("button", { name: "More settings" }))
        .toHaveAttribute("aria-expanded", "true");
    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveFocus();
});

it("shows invalid JSON as an error without calling onSubmit", async () => {
    const { onSubmit } = await openDialog({
        fields: [{ name: "scope", label: "Scope", type: "json", value: {} }],
    });

    await dialog().getByRole("textbox", { name: "Scope" }).fill("{nope");
    await submit().click();

    await expect
        .element(dialog().getByRole("alert"))
        .toHaveTextContent("Scope must contain valid JSON.");
    expect(onSubmit).not.toHaveBeenCalled();
});

it("counts as an open form until it closes or unmounts", async () => {
    const { h, screen } = await openDialog();
    expect(h.studio.openForms).toBe(1);

    await dialog().getByRole("button", { name: "Close" }).click();
    await expect.element(state()).toHaveTextContent("closed");
    expect(h.studio.openForms).toBe(0);

    await page.getByRole("button", { name: "Open form" }).click();
    await expect.element(dialog()).toBeVisible();
    expect(h.studio.openForms).toBe(1);
    screen.unmount();
    expect(h.studio.openForms).toBe(0);
});

it("starts each opening from the defaults with no error", async () => {
    const { onSubmit } = await openDialog({
        fields: [
            { name: "name", label: "Name", value: "default" },
            { name: "seed", label: "Seed", advanced: true },
        ],
        advancedOpen: false,
    });
    onSubmit.mockRejectedValue(new Error("Refused."));

    await dialog().getByRole("textbox", { name: "Name" }).fill("changed");
    await dialog().getByRole("button", { name: "Advanced settings" }).click();
    await submit().click();
    await expect
        .element(dialog().getByRole("alert"))
        .toHaveTextContent("Refused.");
    await dialog().getByRole("button", { name: "Cancel" }).click();
    await expect.element(state()).toHaveTextContent("closed");

    await page.getByRole("button", { name: "Open form" }).click();
    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveValue("default");
    await expect.element(dialog().getByRole("alert")).not.toBeVisible();
    expect(dialog().getByRole("alert").element().textContent?.trim()).toBe("");
    await expect
        .element(dialog().getByRole("button", { name: "Advanced settings" }))
        .toHaveAttribute("aria-expanded", "false");
});

it("opens the advanced section on each opening when advancedOpen is set", async () => {
    await openDialog({
        fields: [{ name: "seed", label: "Seed", advanced: true }],
        advancedOpen: true,
    });

    await expect
        .element(dialog().getByRole("textbox", { name: "Seed" }))
        .toBeVisible();
});

it("opens a danger form as an alert dialog that an outside click does not close", async () => {
    // The same outside click closes an ordinary form.
    const ordinary = await openDialog();
    await page.getByTestId("dialog-state").click({ force: true });
    await expect.element(state()).toHaveTextContent("closed");
    ordinary.screen.unmount();

    await openDialog({ danger: true, submitLabel: "Delete" });
    const alert = page.getByRole("alertdialog");

    await expect.element(alert).toHaveAccessibleName("Create plan");
    await expect
        .element(alert)
        .toHaveAccessibleDescription("Plans describe a run.");
    expect(page.getByRole("dialog").elements()).toHaveLength(0);
    const button = alert.getByRole("button", { name: "Delete" }).element();
    expect(button.className).toContain("text-destructive");
    expect(button.className).not.toContain("bg-primary");

    await page.getByTestId("dialog-state").click({ force: true });
    await expect.element(state()).toHaveTextContent("open");

    await alert.getByRole("button", { name: "Cancel" }).click();
    await expect.element(state()).toHaveTextContent("closed");
});

it("renders the before and after content around the fields", async () => {
    await openDialog({ extra: true });

    const text = dialog().element().textContent ?? "";
    expect(text.indexOf("Before the fields")).toBeGreaterThan(-1);
    expect(text.indexOf("Before the fields")).toBeLessThan(
        text.indexOf("Name"),
    );
    expect(text.indexOf("After the fields")).toBeGreaterThan(
        text.indexOf("Note"),
    );
});

it("opens a group's named section to focus a field a rejection names", async () => {
    const { onSubmit } = await openDialog({
        fields: [
            { name: "title", label: "Title", value: "a" },
            {
                name: "temp_0",
                label: "Temperature",
                group: "Candidate 1",
                advanced: "Request options",
            },
        ],
    });
    onSubmit.mockRejectedValue(
        new ApiError("Temperature: Too high", {
            status: 422,
            fields: [{ loc: ["body", "temp_0"], msg: "Too high" }],
        }),
    );
    const options = dialog().getByRole("button", { name: "Request options" });
    await expect.element(options).toHaveAttribute("aria-expanded", "false");

    await submit().click();

    await expect
        .element(dialog().getByRole("alert"))
        .toHaveTextContent("Temperature: Too high");
    await expect.element(options).toHaveAttribute("aria-expanded", "true");
    await expect
        .element(dialog().getByRole("textbox", { name: "Temperature" }))
        .toHaveFocus();
});

it("submits the fields an update leaves shown", async () => {
    const { onSubmit } = await openDialog({
        fields: [
            { name: "name", label: "Name", required: true },
            { name: "note", label: "Note", value: "n" },
        ],
        update: (values) => ({ note: { hidden: values.name === "hide" } }),
    });

    await dialog().getByRole("textbox", { name: "Name" }).fill("hide");
    await expect
        .element(dialog().getByRole("textbox", { name: "Note" }))
        .not.toBeInTheDocument();
    await submit().click();

    await expect.element(state()).toHaveTextContent("closed");
    expect(onSubmit.mock.calls[0][0]).toEqual({ name: "hide" });
});

it("keeps a provided state's entries across openings", async () => {
    const kept = new FormState();
    await openDialog({ state: kept });

    await dialog().getByRole("textbox", { name: "Name" }).fill("draft");
    await dialog().getByRole("button", { name: "Cancel" }).click();
    await expect.element(state()).toHaveTextContent("closed");
    await page.getByRole("button", { name: "Open form" }).click();

    await expect
        .element(dialog().getByRole("textbox", { name: "Name" }))
        .toHaveValue("draft");
    expect(kept.values).toEqual({ name: "draft", note: "" });
});

it("shows the message of an onChange that rejects and stays open", async () => {
    const onChange = vi.fn<(name: string, values: FormValues) => Promise<void>>(
        async (name) => {
            await Promise.resolve();
            throw new Error(`Could not load the ${name} catalog.`);
        },
    );
    await openDialog({
        fields: [{ name: "provider", label: "Provider", options: ["a", "b"] }],
        onChange,
    });

    await userEvent.selectOptions(
        dialog().getByRole("combobox", { name: "Provider" }),
        "b",
    );

    await expect
        .element(dialog().getByRole("alert"))
        .toHaveTextContent("Could not load the provider catalog.");
    expect(onChange).toHaveBeenCalledWith("provider", expect.anything());
    expect(onChange.mock.calls[0][1]).toEqual({ provider: "b" });
    await expect.element(state()).toHaveTextContent("open");
});

it("ignores an onChange rejection that settles after the dialog reopened", async () => {
    const gate = deferred<void>();
    let rejected = false;
    await openDialog({
        fields: [{ name: "provider", label: "Provider", options: ["a", "b"] }],
        onChange: () =>
            gate.wait().then(() => {
                rejected = true;
                throw new Error("Late.");
            }),
    });

    await userEvent.selectOptions(
        dialog().getByRole("combobox", { name: "Provider" }),
        "b",
    );
    await dialog().getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Open form" }).click();
    await expect.element(dialog()).toBeVisible();
    gate.resolve();
    await expect.poll(() => rejected).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(dialog().getByRole("alert").element().textContent?.trim()).toBe("");
});

it("gives the before and after content the live values", async () => {
    await openDialog({ live: true });

    await expect
        .element(dialog().getByTestId("before-values"))
        .toHaveTextContent("Before:");
    await dialog().getByRole("textbox", { name: "Name" }).fill("plan-a");

    await expect
        .element(dialog().getByTestId("before-values"))
        .toHaveTextContent("Before: plan-a");
    await expect
        .element(dialog().getByTestId("after-values"))
        .toHaveTextContent("After: plan-a");
});

it("follows the live values when the submit label is a function", async () => {
    await openDialog({
        submitLabel: (values) =>
            `Create ${String(values.name ?? "") || "plan"}`,
    });
    await expect.element(submit("Create plan")).toBeVisible();
    await userEvent.fill(
        dialog().getByRole("textbox", { name: "Name" }),
        "triage",
    );
    await expect.element(submit("Create triage")).toBeVisible();
});
