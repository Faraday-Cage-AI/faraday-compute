import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openNewLearningDraft, saveCheckNote } from "./draft-form.ts";
import { manualDraftModel } from "./draft-models.ts";
import { savedDraft } from "./testing/draft-fixtures.ts";
import type { ManagedCatalog } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const catalogPath = "/v1/managed-runs/catalog";
const offline: ManagedCatalog = {
    available: false,
    models: [{ name: "base", kind: "causal-lm", methods: ["sft"] }],
};

async function host(catalog: () => Promise<Response> | Response) {
    const h = connectHarness(createHarness(), {
        artifacts: [
            {
                kind: "datasets",
                id: "da7a5e70001",
                name: "support",
                counts: { train: 12 },
                evidence_kind: "synthetic",
                files: { "train.sft.jsonl": "s" },
            },
        ],
    });
    h.studio.environments = {
        items: [
            {
                id: "e9v1r0n0001",
                name: "triage-flow",
                counts: { train: 3 },
                evidence_kind: "synthetic",
                files: { "train.grpo.jsonl": "e" },
            },
        ],
        errors: [],
    };
    h.route = async (url, options) => {
        if (url === catalogPath) return catalog();
        if (url === "/v1/data/workspace")
            return h.response(200, { ...h.studio.workspace });
        if (url === "/v1/environments")
            return h.response(200, h.studio.environments);
        if (url === "/v1/training-drafts" && options.method === "POST") {
            const body = JSON.parse(String(options.body));
            return h.response(
                201,
                savedDraft({
                    id: body.id,
                    spec: body.spec,
                    revision: 1,
                    previous_digest: null,
                    tenant: "synthetic",
                    source: body.spec.source,
                }),
            );
        }
        if (url === "/v1/training-drafts")
            return h.response(200, { items: [], errors: [], truncated: false });
        return h.normal(url);
    };
    await render(FormHost, { context: studioContext(h.studio) });
    return h;
}

const form = (name = "New learning draft") =>
    page.getByRole("dialog", { name });
const select = (name: string) => form().getByRole("combobox", { name });

function sent(h: Harness, method: string) {
    const call = h.calls.find((c) => c.options.method === method);
    return call
        ? { path: call.path, body: JSON.parse(String(call.options.body)) }
        : null;
}

it("test_draft_model_refresh_preserves_edits_and_is_safe_when_offline_or_superseded", async () => {
    let gate = deferred<Response>();
    const h = await host(() => gate.wait());
    expect(openNewLearningDraft(h.studio)).toBe(true);
    await expect.element(form().getByText("Loading models…")).toBeVisible();

    // A pending catalog response must not replace the person's newer manual choice.
    await select("Base model").selectOptions(manualDraftModel);
    const manual = form().getByRole("textbox", { name: "Model and revision" });
    await expect.element(manual).toBeRequired();
    await manual.fill("org/model@revision");
    gate.resolve(h.response(200, offline));
    await expect
        .element(form().getByText(/Registration is checked/))
        .toBeVisible();
    await expect.element(select("Base model")).toHaveValue(manualDraftModel);
    await expect.element(manual).toHaveValue("org/model@revision");
    expect(h.studio.managed.catalog).toEqual(offline);

    await select("Base model").selectOptions("base");
    await expect.element(manual).not.toBeInTheDocument();
    await expect.element(form().getByText(/Compute is offline/)).toBeVisible();
    await select("How the model learns").selectOptions("dpo");
    await expect.element(select("Base model")).toHaveValue("base");
    await expect
        .element(
            select("Base model").getByRole("option", {
                name: "base · Saved choice",
            }),
        )
        .toBeInTheDocument();
    await expect
        .element(form().getByText(/isn’t registered for this method/))
        .toBeVisible();

    // A failed refresh still permits a draft and never erases a saved selection.
    gate = deferred<Response>();
    h.route = async (url) =>
        url === catalogPath ? h.response(503, {}) : h.normal(url);
    openNewLearningDraft(h.studio, {
        previous: savedDraft({
            spec: { ...savedDraft().spec, model_choice: "base" },
        }),
    });
    await expect
        .element(form("Edit learning draft").getByText(/still save your draft/))
        .toBeVisible();
    await expect
        .element(
            form("Edit learning draft").getByRole("combobox", {
                name: "Base model",
            }),
        )
        .toHaveValue("base");

    // A late response cannot change a replaced form, another session, a closed dialog or
    // a disconnected Studio.
    const changes = [
        () => openNewLearningDraft(h.studio, { method: "dpo" }),
        () => {
            h.studio.epoch++;
        },
        () => h.studio.closeForm(),
        () => {
            h.studio.token = "";
        },
    ];
    for (const change of changes) {
        h.studio.closeForm();
        connectHarness(h);
        h.studio.managed.catalog = null;
        let pending = deferred<Response>();
        h.route = async (url) =>
            url === catalogPath ? pending.wait() : h.normal(url);
        openNewLearningDraft(h.studio);
        const first = pending;
        await expect.element(form()).toBeVisible();
        pending = deferred<Response>();
        change();
        first.resolve(h.response(200, offline));
        await new Promise((r) => setTimeout(r, 0));
        expect(h.studio.managed.catalog).toBe(null);
        pending.resolve(h.response(503, {}));
    }
    expect(h.calls.some((c) => c.options.method)).toBe(false);
});

it("saves a new draft, goes to the Drafts tab and opens the saved draft", async () => {
    const h = await host(() => h.response(200, offline));
    openNewLearningDraft(h.studio, { datasetId: "da7a5e70001" });
    await expect
        .element(form().getByRole("textbox", { name: "Draft name" }))
        .toHaveValue("support");
    await expect
        .element(select("Reviewed data"))
        .toHaveValue("datasets:da7a5e70001");
    await form().getByRole("button", { name: "Save learning draft" }).click();
    await expect.element(form()).not.toBeInTheDocument();

    const post = sent(h, "POST");
    expect(post?.path).toBe("/v1/training-drafts");
    expect(post?.body).toEqual({
        id: expect.stringMatching(/^[0-9a-f-]{36}$/),
        spec: {
            name: "support",
            method: "sft",
            max_steps: 100,
            source: { kind: "datasets", id: "da7a5e70001" },
            model_choice: null,
        },
    });
    expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(true);
    expect(gotoCalls).toEqual(["/studio/training"]);
    expect(h.studio.managed.tab).toBe("drafts");
    expect(h.studio.detail).toMatchObject({
        key: `learning-draft:${post?.body.id}`,
        title: "support",
        view: "learning-draft",
    });
    expect(h.studio.notice.message).toBe("Learning draft saved.");
});

it("offers only data that has the method's file and clears data a workflow method cannot use", async () => {
    const h = await host(() => h.response(200, offline));
    openNewLearningDraft(h.studio, { datasetId: "da7a5e70001" });
    const data = select("Reviewed data");
    await expect
        .element(form().getByPlaceholder("my-classifier"))
        .toHaveAttribute(
            "title",
            "Start with a lowercase letter. Use up to 20 lowercase letters, numbers and single hyphens between words.",
        );
    await expect.element(data).toHaveValue("datasets:da7a5e70001");
    await expect
        .element(data.getByRole("option", { name: /triage-flow/ }))
        .not.toBeInTheDocument();
    await select("How the model learns").selectOptions("sft_env");
    await expect.element(data).toHaveValue("");
    await expect
        .element(data.getByRole("option", { name: /support/ }))
        .not.toBeInTheDocument();
    await data.selectOptions("environments:e9v1r0n0001");
    await expect
        .element(form().getByText(/reviewed workflow recordings/))
        .toBeVisible();
});

it("saves an edit as a new revision of the draft it started from and keeps the form when a newer revision exists", async () => {
    const h = await host(() => h.response(200, offline));
    const previous = savedDraft({ plan_id: "p1" });
    h.route = async (url, options) => {
        if (options.method === "PATCH")
            return h.response(409, {
                detail: "This draft changed. Reopen it before saving your choices",
            });
        if (url === catalogPath) return h.response(200, offline);
        return h.normal(url);
    };
    openNewLearningDraft(h.studio, { previous });
    const edit = form("Edit learning draft");
    await expect
        .element(
            edit.getByText(/existing job plan and its approval stay unchanged/),
        )
        .toBeVisible();
    await expect.element(edit.getByText(saveCheckNote)).not.toBeInTheDocument();
    await edit.getByRole("button", { name: "Save learning draft" }).click();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent(
            "This draft changed. Reopen it before saving your choices",
        );
    await expect.element(edit.getByText(saveCheckNote)).toBeVisible();
    expect(sent(h, "PATCH")).toEqual({
        path: `/v1/training-drafts/${previous.id}`,
        body: {
            expected_digest: previous.digest,
            spec: {
                name: "support-learning",
                method: "sft",
                max_steps: 42,
                source: { kind: "datasets", id: "da7a5e70001" },
                model_choice: "tiny",
            },
        },
    });
    expect(h.calls.filter((c) => c.options.method === "PATCH")).toHaveLength(1);
});

it("opens nothing and asks to connect while disconnected", async () => {
    const h = createHarness();
    h.studio.checkingSession = false;
    expect(openNewLearningDraft(h.studio)).toBe(false);
    expect(h.studio.form).toBe(null);
    expect(h.studio.connectDialogOpen).toBe(true);
});

it("finds compatible local models for the selected source without changing explicit limits", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const artifacts = h.studio.workspace!.artifacts!;
    artifacts.push({ ...artifacts[0]!, id: "da7a5e70002", name: "other" });
    h.route = async (url, options) => {
        if (url.startsWith("/v1/improvements/draft-options?")) {
            const query = new URL(url, "http://localhost").searchParams;
            return h.response(200, {
                ...Object.fromEntries(query),
                dev_groups: 2,
                choices: [
                    {
                        model_choice: "tiny-local",
                        step_limit:
                            query.get("source_id") === "da7a5e70002" ? 100 : 4,
                        trial_limit: 2,
                    },
                ],
            });
        }
        return normal(url, options);
    };
    openNewLearningDraft(h.studio, { datasetId: "da7a5e70001" });
    await expect
        .element(form().getByText(/Choose a local model/))
        .toBeVisible();
    await select("Base model").selectOptions("tiny-local");
    await expect
        .element(form().getByText(/Up to 2 trials, 4 steps each/))
        .toBeVisible();
    await form().getByText("Advanced settings").click();
    const steps = form().getByRole("spinbutton", {
        name: "Maximum training steps",
    });
    await expect.element(steps).toHaveValue(4);
    const data = select("Reviewed data");
    await data.selectOptions("datasets:da7a5e70002");
    await expect.element(steps).toHaveValue(100);
    await data.selectOptions("datasets:da7a5e70001");
    await expect.element(steps).toHaveValue(4);
    await steps.fill("3");
    await data.selectOptions("datasets:da7a5e70002");
    await expect
        .element(form().getByText(/Up to 2 trials, 100 steps each/))
        .toBeVisible();
    await expect.element(steps).toHaveValue(3);
    await select("Base model").selectOptions("base");
    await select("Base model").selectOptions("tiny-local");
    await expect.element(steps).toHaveValue(3);
    await select("Reviewed data").selectOptions("");
    await expect
        .element(form().getByText(/Up to 2 trials/))
        .not.toBeInTheDocument();
    expect(sent(h, "POST")).toBeNull();
});

function editDraft(h: Harness) {
    const previous = savedDraft({ tenant: "synthetic" });
    const path = "/v1/training-drafts/" + previous.id;
    const next = savedDraft({
        tenant: previous.tenant,
        previous_digest: previous.digest,
        digest: "e".repeat(64),
        revision: previous.revision + 1,
    });
    openNewLearningDraft(h.studio, { previous });
    const edit = form("Edit learning draft");
    const save = () =>
        edit.getByRole("button", { name: "Save learning draft" }).click();
    const check = () =>
        edit.getByRole("button", { name: "Check saved draft" }).click();
    return { next, path, previous, edit, save, check };
}

it("keeps the form during an outage and checks again without resubmitting", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { edit, next, path, save, check } = editDraft(h);
    let reads = 0;
    h.route = async (url, options) => {
        if (url !== path) return normal(url, options);
        if (options.method === "PATCH") return h.response(200, "malformed");
        return ++reads === 1 ? h.response(503, {}) : h.response(200, next);
    };
    await save();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent("Couldn’t confirm the save");
    expect(h.studio.detail).toBeNull();
    await check();
    await expect.element(edit).not.toBeInTheDocument();
    expect(reads).toBe(2);
    expect(h.calls.filter((c) => c.options.method)).toHaveLength(1);
    expect(h.studio.detail?.title).toBe(next.spec.name);
    expect(h.studio.notice.message).toBe(
        "Learning draft verified. No training started.",
    );
});

it("keeps changes typed after the outage and binds the next explicit save to the confirmed revision", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { next, path, edit, save, check } = editDraft(h);
    let calls = 0;
    h.route = async (url, options) => {
        if (url !== path) return normal(url, options);
        if (++calls <= 2) return h.response(502, {});
        if (!options.method) return h.response(200, next);
        return h.response(200, {
            ...next,
            revision: next.revision + 1,
            previous_digest: next.digest,
            digest: "f".repeat(64),
            spec: JSON.parse(String(options.body)).spec,
        });
    };
    await save();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent("Couldn’t confirm");
    await edit
        .getByRole("textbox", { name: "Draft name" })
        .fill("edited-again");
    await check();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent("Save again to include");
    expect(h.calls.filter((c) => c.options.method)).toHaveLength(1);
    await save();
    await expect.element(edit).not.toBeInTheDocument();
    const writes = h.calls.filter((c) => c.options.method);
    expect(writes.map((c) => c.options.method)).toEqual(["PATCH", "PATCH"]);
    expect(JSON.parse(String(writes[1]?.options.body))).toMatchObject({
        expected_digest: next.digest,
        spec: { name: "edited-again" },
    });
    expect(h.studio.detail?.title).toBe("edited-again");
});

it("never treats a later revision returned by a replay as this edit", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { edit, save, next, path } = editDraft(h);
    h.route = async (url, options) =>
        url !== path
            ? normal(url, options)
            : h.response(200, {
                  ...next,
                  revision: next.revision + 1,
                  previous_digest: "f".repeat(64),
              });
    await save();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent("doesn’t match");
    await expect.element(edit.getByText(saveCheckNote)).toBeVisible();
    expect(h.studio.detail).toBeNull();
    expect(gotoCalls).toEqual([]);
    expect(h.calls.filter((c) => c.options.method)).toHaveLength(1);
});

it("offers an explicit retry if the last revision is still unchanged", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { previous, path, edit, save } = editDraft(h);
    h.route = async (url, options) => {
        if (url !== path) return normal(url, options);
        return options.method === "PATCH"
            ? h.response(504, {})
            : h.response(200, previous);
    };
    await save();
    await expect
        .element(edit.getByRole("alert"))
        .toHaveTextContent("previous revision is still saved");
    await expect
        .element(edit.getByRole("button", { name: "Save learning draft" }))
        .toBeVisible();
    expect(h.calls.filter((c) => c.options.method)).toHaveLength(1);
    expect(h.studio.detail).toBeNull();
});

it("never checks across sessions or replaces a newer form", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { path, save, next } = editDraft(h);
    const response = deferred<Response>();
    h.route = async (url, options) => {
        if (url !== path) return normal(url, options);
        return options.method === "PATCH"
            ? h.response(500, {})
            : response.wait();
    };
    await save();
    await vi.waitFor(() => expect(response.requested).toBe(true));
    h.studio.closeForm();
    openNewLearningDraft(h.studio);
    response.resolve(h.response(200, next));
    await expect.element(form()).toBeVisible();
    expect(h.studio.detail).toBeNull();
    expect(gotoCalls).toEqual([]);
    expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(false);
});

it("reports the confirmed save even if the subsequent workspace refresh fails", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    h.route = async (url, options) =>
        url === "/v1/data/workspace"
            ? h.response(503, {})
            : normal(url, options);
    openNewLearningDraft(h.studio, { datasetId: "da7a5e70001" });
    await form().getByRole("button", { name: "Save learning draft" }).click();
    await expect.element(form()).not.toBeInTheDocument();
    expect(h.studio.notice.message).toContain("Draft saved. Reopen");
    expect(h.calls.filter((c) => c.options.method)).toHaveLength(1);
    expect(gotoCalls).toEqual([]);
});

it("never reads an uncertain save from a different workspace", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const { path, save } = editDraft(h);
    const response = deferred<Response>();
    h.route = async (url, options) =>
        url === path ? response.wait() : normal(url, options);
    await save();
    await vi.waitFor(() => expect(response.requested).toBe(true));
    h.studio.workspaceId = "ws-0123456789abcdef";
    response.resolve(h.response(502, {}));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(h.calls.filter((c) => c.path.endsWith(path))).toHaveLength(1);
    expect(h.studio.detail).toBeNull();
    expect(gotoCalls).toEqual([]);
});

it("allows a new draft to be retried with the same ID after a confirmed miss", async () => {
    const h = await host(() => Response.json(offline));
    const normal = h.route;
    const ids: string[] = [];
    h.route = async (url, options) => {
        if (url === "/v1/training-drafts" && options.method === "POST") {
            ids.push(JSON.parse(String(options.body)).id);
            if (ids.length === 1) return h.response(503, {});
        }
        if (url === "/v1/training-drafts/" + ids[0]) return h.response(404, {});
        return normal(url, options);
    };
    openNewLearningDraft(h.studio, { datasetId: "da7a5e70001" });
    const save = form().getByRole("button", { name: "Save learning draft" });
    await save.click();
    await expect
        .element(form().getByRole("alert"))
        .toHaveTextContent("No saved draft found yet");
    expect(ids).toHaveLength(1);
    await save.click();
    await expect.element(form()).not.toBeInTheDocument();
    expect(ids).toEqual([ids[0], ids[0]]);
    expect(h.studio.detail?.title).toBe("support");
});
