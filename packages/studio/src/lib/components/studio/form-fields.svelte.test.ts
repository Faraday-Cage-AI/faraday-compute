import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormFields from "#lib/components/studio/form-fields.svelte";
import {
    FormState,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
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

function values(): Record<string, unknown> {
    return JSON.parse(
        page.getByTestId("values").element().textContent ?? "{}",
    ) as Record<string, unknown>;
}

const query = (name: string) =>
    page.getByLabelText(name, { exact: true }).query();

it("hides fields an update hides, keeping their value for when they return", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "mode", label: "Mode", options: ["basic", "custom"] },
            { name: "token", label: "Token", required: true },
        ],
        update: (v) => ({ token: { hidden: v.mode !== "custom" } }),
        ...result,
    });

    expect(query("Token")).toBeNull();
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ mode: "basic" }]);

    await userEvent.selectOptions(control("Mode"), "custom");
    await expect.element(page.getByLabelText("Token")).toBeVisible();
    await userEvent.fill(control("Token"), "abc");
    await userEvent.selectOptions(control("Mode"), "basic");
    await expect.poll(() => query("Token")).toBeNull();
    await userEvent.selectOptions(control("Mode"), "custom");
    await expect.element(page.getByLabelText("Token")).toHaveValue("abc");

    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen.at(-1)).toEqual({ mode: "custom", token: "abc" });
});

it("toggles required and disabled from an update", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "use", label: "Use a key", type: "checkbox" },
            { name: "key", label: "Key", value: "old" },
        ],
        update: (v) => ({
            key: { required: v.use === true, disabled: v.use !== true },
        }),
        ...result,
    });
    const key = page.getByRole("textbox", { name: "Key" });

    await expect.element(key).toBeDisabled();
    expect(
        control("Key")
            .closest("[data-slot=field]")
            ?.hasAttribute("data-disabled"),
    ).toBe(true);
    await expect.element(key).toHaveAccessibleDescription("Optional");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ use: false }]);

    await page.getByRole("checkbox", { name: "Use a key" }).click();
    await expect.element(key).not.toBeDisabled();
    await expect.element(key).toHaveAccessibleDescription("");
    expect(control("Key").required).toBe(true);
    await userEvent.fill(control("Key"), "");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toHaveLength(1);
    await expect.element(key).toHaveFocus();

    await userEvent.fill(control("Key"), "k");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen.at(-1)).toEqual({ use: true, key: "k" });
});

it("narrows select options and moves a select whose value disappears to its first option", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            {
                name: "provider",
                label: "Provider",
                options: ["hosted", "local"],
            },
            {
                name: "model",
                label: "Model",
                options: ["a", "b", "c"],
                value: "b",
            },
        ],
        update: (v) => ({
            model: {
                options: v.provider === "local" ? ["c", "d"] : ["a", "b", "c"],
            },
        }),
        ...result,
    });
    const model = () => control<HTMLSelectElement>("Model");
    expect(model().value).toBe("b");

    await userEvent.selectOptions(control("Provider"), "local");

    await expect.poll(() => values().model).toBe("c");
    expect([...model().options].map((o) => o.value)).toEqual(["c", "d"]);
    expect(model().value).toBe("c");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ provider: "local", model: "c" }]);
});

it("calls onChange after a person's change and lets it write every kind of control", async () => {
    const warn = vi.spyOn(console, "warn");
    const result = submitted();
    const calls: string[] = [];
    await render(BlocksForm, {
        fields: [
            { name: "mode", label: "Mode", options: ["a", "b"] },
            { name: "on", label: "On", type: "checkbox" },
            {
                name: "kinds",
                label: "Kinds",
                type: "choices",
                options: ["x", "y"],
            },
            { name: "name", label: "Name" },
            { name: "steps", label: "Steps", type: "number" },
        ],
        onChange: (name: string, v: FormValues) => {
            calls.push(name);
            if (name === "mode") {
                v.name = "set-by-mode";
                v.steps = 3;
                v.on = true;
                v.kinds = ["y"];
            }
            if (name === "name") v.mode = "a";
        },
        ...result,
    });

    await userEvent.selectOptions(control("Mode"), "b");
    expect(calls).toEqual(["mode"]);
    await expect
        .element(page.getByLabelText("Name"))
        .toHaveValue("set-by-mode");
    await expect.element(page.getByLabelText("Steps")).toHaveValue(3);
    await expect
        .element(page.getByRole("checkbox", { name: "On" }))
        .toBeChecked();
    await expect
        .element(page.getByRole("checkbox", { name: "y" }))
        .toBeChecked();
    await expect
        .element(page.getByRole("checkbox", { name: "x" }))
        .not.toBeChecked();

    await page.getByRole("checkbox", { name: "On" }).click();
    expect(calls).toEqual(["mode", "on"]);
    await page.getByRole("checkbox", { name: "x" }).click();
    expect(calls).toEqual(["mode", "on", "kinds"]);
    expect(values().kinds).toEqual(["x", "y"]);

    await userEvent.fill(control("Name"), "typed");
    expect(calls).toEqual(["mode", "on", "kinds"]);
    await userEvent.tab();
    expect(calls).toEqual(["mode", "on", "kinds", "name"]);
    await expect.poll(() => control<HTMLSelectElement>("Mode").value).toBe("a");

    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([
        { mode: "a", on: false, kinds: ["x", "y"], name: "typed", steps: 3 },
    ]);
    expect(calls).toEqual(["mode", "on", "kinds", "name"]);
    const warnings = warn.mock.calls.map((args) => args.join(" "));
    expect(warnings.filter((w) => w.includes("ownership_invalid"))).toEqual([]);
    warn.mockRestore();
});

it("keeps a typed number as typed and submits it as a number", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [{ name: "rate", label: "Rate", type: "number", step: "0.01" }],
        ...result,
    });

    await userEvent.fill(control("Rate"), "0.50");
    await expect.poll(() => values().rate).toBe(0.5);
    expect(control("Rate").value).toBe("0.50");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ rate: 0.5 }]);
    expect(control("Rate").value).toBe("0.50");
});

it("nests a group's named section in its fieldset and keeps named sections apart", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "model_0", label: "Model 1", group: "Candidate 1" },
            {
                name: "temp_0",
                label: "Temperature 1",
                group: "Candidate 1",
                advanced: "Request options",
                required: true,
            },
            { name: "model_1", label: "Model 2", group: "Candidate 2" },
            {
                name: "temp_1",
                label: "Temperature 2",
                group: "Candidate 2",
                advanced: "Request options",
                value: "0.2",
            },
            { name: "extra", label: "Extra", advanced: "Extras" },
            {
                name: "gone",
                label: "Gone",
                group: "Candidate 3",
                hidden: true,
            },
        ],
        ...result,
    });
    const first = page.getByRole("group", { name: "Candidate 1" });
    const second = page.getByRole("group", { name: "Candidate 2" });
    const firstOptions = first.getByRole("button", { name: "Request options" });
    const secondOptions = second.getByRole("button", {
        name: "Request options",
    });

    expect(first.element().contains(control("Temperature 1"))).toBe(true);
    expect(first.element().lastElementChild?.getAttribute("data-slot")).toBe(
        "collapsible",
    );
    expect(second.element().contains(control("Temperature 2"))).toBe(true);
    await expect
        .element(firstOptions)
        .toHaveAttribute("aria-expanded", "false");
    const extras = page.getByRole("button", { name: "Extras" });
    await expect.element(extras).toHaveAttribute("aria-expanded", "false");
    expect(first.element().contains(extras.element())).toBe(false);
    expect(second.element().contains(extras.element())).toBe(false);
    expect(page.getByRole("group", { name: "Candidate 3" }).query()).toBeNull();
    expect(query("Gone")).toBeNull();

    await page.getByRole("button", { name: "Submit" }).click();

    expect(result.seen).toEqual([]);
    await expect.element(firstOptions).toHaveAttribute("aria-expanded", "true");
    await expect.element(page.getByLabelText("Temperature 1")).toHaveFocus();
    await expect
        .element(secondOptions)
        .toHaveAttribute("aria-expanded", "false");
    await expect.element(extras).toHaveAttribute("aria-expanded", "false");
    await expect
        .element(page.getByTestId("advanced"))
        .toHaveTextContent("closed");

    await userEvent.fill(control("Temperature 1"), "0.7");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ temp_0: "0.7", temp_1: "0.2" }]);
});

it("renders notes and live hints, and never submits notes", async () => {
    const result = submitted();
    await render(BlocksForm, {
        fields: [
            { name: "intro", label: "Pick a model.", type: "note", value: "x" },
            { name: "summary", label: "", type: "note", live: true },
            { name: "x", label: "X", live: true },
            { name: "y", label: "Y", value: "y", hint: "Shown", live: true },
            { name: "later", label: "Later note", type: "note", hidden: true },
        ],
        update: (v) => ({
            summary: { label: `Y is ${String(v.y)}` },
            x: { hint: v.y === "y" ? "" : `Y changed to ${String(v.y)}` },
        }),
        ...result,
    });

    await expect.element(page.getByText("Pick a model.")).toBeVisible();
    expect(page.getByText("Later note").query()).toBeNull();
    const statuses = page.getByRole("status");
    expect(statuses.elements()).toHaveLength(3);
    await expect.element(statuses.nth(0)).toHaveTextContent("Y is y");
    await expect
        .element(page.getByRole("textbox", { name: "X" }))
        .toHaveAccessibleDescription("Optional");
    await expect
        .element(page.getByRole("textbox", { name: "Y" }))
        .toHaveAccessibleDescription("Optional Shown");

    await userEvent.fill(control("Y"), "z");
    await expect.element(statuses.nth(0)).toHaveTextContent("Y is z");
    await expect
        .element(page.getByRole("textbox", { name: "X" }))
        .toHaveAccessibleDescription("Optional Y changed to z");
    await page.getByRole("button", { name: "Submit" }).click();
    expect(result.seen).toEqual([{ y: "z" }]);
    expect(values()).not.toHaveProperty("intro");
});

it("keeps a provided state's entries across mounts and seeds only new fields", async () => {
    const state = new FormState();
    const first = await render(BlocksForm, {
        fields: [{ name: "name", label: "Name", value: "default" }],
        state,
    });
    await userEvent.fill(control("Name"), "draft");
    first.unmount();

    await render(BlocksForm, {
        fields: [
            { name: "name", label: "Name", value: "default" },
            { name: "region", label: "Region", value: "eu" },
        ],
        state,
    });
    await expect.element(page.getByLabelText("Name")).toHaveValue("draft");
    await expect.element(page.getByLabelText("Region")).toHaveValue("eu");
    expect(state.values).toEqual({ name: "draft", region: "eu" });
});

it("starts from the defaults on each mount without a provided state", async () => {
    const fields: FieldSpec[] = [
        { name: "name", label: "Name", value: "default" },
    ];
    const first = await render(BlocksForm, { fields });
    await userEvent.fill(control("Name"), "draft");
    first.unmount();

    await render(BlocksForm, { fields });
    await expect.element(page.getByLabelText("Name")).toHaveValue("default");
});
