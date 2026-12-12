import { expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormFields from "#lib/components/studio/form-fields.svelte";
import type { FieldSpec, FieldValues } from "#lib/forms/index.ts";
import BlocksForm from "#lib/test/blocks-form.svelte";

const every: FieldSpec[] = [
    {
        name: "name",
        label: "Name",
        required: true,
        pattern: "[a-z]+",
        maxLength: 20,
        placeholder: "model-a",
        hint: "Lowercase letters.",
    },
    {
        name: "steps",
        label: "Steps",
        type: "number",
        value: 5,
        min: 1,
        max: 10,
        step: 1,
    },
    { name: "when", label: "When", type: "date" },
    {
        name: "endpoint",
        label: "Endpoint",
        type: "url",
        readonly: true,
        value: "https://example.com/v1",
    },
    {
        name: "notes",
        label: "Notes",
        type: "textarea",
        rows: 3,
        maxLength: 200,
        placeholder: "Why",
    },
    {
        name: "scope",
        label: "Scope",
        type: "json",
        value: { site: "plant-a" },
        required: true,
    },
    {
        name: "mode",
        label: "Mode",
        options: ["dry_run", "live"],
        value: "live",
    },
    {
        name: "size",
        label: "Size",
        options: [
            { value: 1, label: "Small" },
            { value: 2, label: "Large" },
        ],
        value: 2,
    },
    { name: "confirmed", label: "I understand", type: "checkbox" },
    {
        name: "kinds",
        label: "Kinds",
        type: "choices",
        options: [
            { value: "sft", label: "SFT" },
            { value: "dpo", label: "DPO" },
        ],
        value: ["dpo"],
    },
];

function control<T extends HTMLElement = HTMLInputElement>(name: string): T {
    return page.getByLabelText(name, { exact: true }).element() as T;
}

function form(): HTMLFormElement {
    const element = document.querySelector("form");
    if (!element) throw new Error("form not rendered");
    return element;
}

function submitted() {
    const seen: FieldValues[] = [];
    return { seen, onvalues: (values: FieldValues) => void seen.push(values) };
}

it("renders every field type with its label, marker, hint, attributes and value", async () => {
    await render(BlocksForm, { fields: every });

    const name = control("Name");
    expect(name.type).toBe("text");
    expect(name.required).toBe(true);
    expect(name.pattern).toBe("[a-z]+");
    expect(name.maxLength).toBe(20);
    expect(name.placeholder).toBe("model-a");
    await expect
        .element(page.getByRole("textbox", { name: "Name", exact: true }))
        .toHaveAccessibleDescription("Lowercase letters.");

    const steps = control("Steps");
    expect([steps.type, steps.value, steps.min, steps.max, steps.step]).toEqual(
        ["number", "5", "1", "10", "1"],
    );
    await expect
        .element(page.getByRole("spinbutton", { name: "Steps", exact: true }))
        .toHaveAccessibleDescription("Optional");
    expect(control("When").type).toBe("date");
    const endpoint = control("Endpoint");
    expect([endpoint.type, endpoint.readOnly, endpoint.value]).toEqual([
        "url",
        true,
        "https://example.com/v1",
    ]);

    const notes = control<HTMLTextAreaElement>("Notes");
    expect(notes.tagName).toBe("TEXTAREA");
    expect([notes.rows, notes.maxLength, notes.placeholder]).toEqual([
        3,
        200,
        "Why",
    ]);
    expect(notes.spellcheck).toBe(false);
    const scope = control<HTMLTextAreaElement>("Scope");
    expect([scope.rows, scope.required]).toEqual([4, true]);
    expect(JSON.parse(scope.value)).toEqual({ site: "plant-a" });

    const mode = control<HTMLSelectElement>("Mode");
    expect([...mode.options].map((o) => [o.value, o.text])).toEqual([
        ["dry_run", "dry run"],
        ["live", "live"],
    ]);
    expect(mode.value).toBe("live");
    const size = control<HTMLSelectElement>("Size");
    expect([...size.options].map((o) => o.text)).toEqual(["Small", "Large"]);
    expect(size.value).toBe("2");

    await expect
        .element(page.getByRole("checkbox", { name: "I understand" }))
        .not.toBeChecked();
    const kinds = page.getByRole("group", { name: "Kinds" });
    await expect.element(kinds).toBeInTheDocument();
    await expect
        .element(kinds.getByRole("checkbox", { name: "SFT" }))
        .not.toBeChecked();
    await expect
        .element(kinds.getByRole("checkbox", { name: "DPO" }))
        .toBeChecked();

    const optional = [...document.querySelectorAll("span")]
        .filter((s) => s.textContent === "Optional")
        .map((s) => s.id);
    // Required fields, checkboxes and choices carry no marker.
    expect(optional).toHaveLength(6);
});

it("reads the controls back through parseFields", async () => {
    const result = submitted();
    await render(BlocksForm, { fields: every, ...result });

    await userEvent.fill(control("Name"), "model");
    await userEvent.fill(control("Steps"), "7");
    await userEvent.fill(control("Scope"), '{"site":"plant-b"}');
    await userEvent.selectOptions(control("Mode"), "dry_run");
    await page.getByRole("checkbox", { name: "I understand" }).click();
    await page.getByRole("checkbox", { name: "SFT" }).click();
    await page.getByRole("button", { name: "Submit" }).click();

    expect(result.seen).toEqual([
        {
            name: "model",
            steps: 7,
            endpoint: "https://example.com/v1",
            scope: { site: "plant-b" },
            mode: "dry_run",
            size: "2",
            confirmed: true,
            kinds: ["sft", "dpo"],
        },
    ]);
});

it("submits unchecked checkboxes as false and empty choices as an empty list", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            {
                name: "confirmed",
                label: "I understand",
                type: "checkbox",
                value: true,
            },
            {
                name: "kinds",
                label: "Kinds",
                type: "choices",
                options: ["sft"],
                value: ["sft"],
            },
            { name: "note", label: "Note" },
        ],
        ...result,
    });

    await page.getByRole("checkbox", { name: "I understand" }).click();
    await page.getByRole("checkbox", { name: "sft" }).click();
    await page.getByRole("button", { name: "Submit" }).click();

    expect(result.seen).toEqual([{ confirmed: false, kinds: [] }]);
});

it("blocks submission while a required checkbox is unchecked", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            {
                name: "confirmed",
                label: "I understand",
                type: "checkbox",
                required: true,
            },
        ],
        ...result,
    });
    const box = page.getByRole("checkbox", { name: "I understand" });

    expect(form().checkValidity()).toBe(false);
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([]);
    await expect.element(box).toHaveFocus();

    await box.click();
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ confirmed: true }]);
});

it("renders grouped fields in one fieldset at the first member's position", async () => {
    await render(BlocksForm, {
        fields: [
            { name: "name", label: "Name", required: true },
            { name: "cpu", label: "CPU", group: "Limits" },
            { name: "region", label: "Region" },
            { name: "gpu", label: "GPU", group: "Limits" },
        ],
    });

    const limits = page.getByRole("group", { name: "Limits" }).element();
    expect(limits.tagName).toBe("FIELDSET");
    expect(limits.contains(control("CPU"))).toBe(true);
    expect(limits.contains(control("GPU"))).toBe(true);
    expect(limits.contains(control("Region"))).toBe(false);
    const order = [...form().querySelectorAll("input")].map((i) => i.name);
    expect(order).toEqual(["name", "cpu", "gpu", "region"]);
});

it("keeps advanced fields in a collapsed section that still submits", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "name", label: "Name", required: true, value: "a" },
            {
                name: "seed",
                label: "Seed",
                type: "number",
                value: 3,
                advanced: true,
            },
        ],
        advancedLabel: "Training settings",
        ...result,
    });
    const trigger = page.getByRole("button", { name: "Training settings" });

    await expect.element(trigger).toHaveAttribute("aria-expanded", "false");
    expect(control("Seed").checkVisibility()).toBe(false);
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ name: "a", seed: 3 }]);

    await trigger.click();
    await expect.element(page.getByLabelText("Seed")).toBeVisible();
    await expect
        .element(page.getByTestId("advanced"))
        .toHaveTextContent("open");
});

it("opens the advanced section when native validation finds an invalid field there", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "name", label: "Name", value: "a" },
            { name: "token", label: "Token", required: true, advanced: true },
        ],
        ...result,
    });

    await page.getByRole("button", { name: "Submit" }).click();

    expect(result.seen).toEqual([]);
    await expect
        .element(page.getByTestId("advanced"))
        .toHaveTextContent("open");
    await expect.element(page.getByLabelText("Token")).toBeVisible();
    await expect.element(page.getByLabelText("Token")).toHaveFocus();
});

it("marks the fields named invalid", async () => {
    await render(BlocksForm, {
        fields: [
            { name: "name", label: "Name" },
            { name: "region", label: "Region" },
        ],
        invalid: ["name"],
    });

    expect(control("Name").getAttribute("aria-invalid")).toBe("true");
    expect(
        control("Name")
            .closest("[data-slot=field]")
            ?.hasAttribute("data-invalid"),
    ).toBe(true);
    expect(control("Region").hasAttribute("aria-invalid")).toBe(false);
});

it("renders untrusted labels, hints and values as text", async () => {
    const markup = '<img src="x" onerror="window.pwned = true">';
    await render(FormFields, {
        fields: [
            { name: "a", label: markup, value: markup, hint: markup },
            {
                name: "b",
                label: "Choice",
                type: "choices",
                options: [{ value: markup, label: markup }],
            },
            { name: "c", label: "Pick", options: [markup], group: markup },
            { name: "d", label: "Body", type: "json", value: { html: markup } },
        ],
    });

    expect(document.querySelector("img")).toBeNull();
    expect(page.getByLabelText(markup, { exact: true }).elements().length).toBe(
        2,
    );
    expect(
        (
            page
                .getByRole("textbox", { name: markup })
                .element() as HTMLInputElement
        ).value,
    ).toBe(markup);
    expect(document.body.textContent).toContain(markup);
});
