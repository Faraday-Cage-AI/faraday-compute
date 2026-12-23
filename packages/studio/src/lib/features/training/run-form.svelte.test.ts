import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    companySession,
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openManagedRunForm, runFormContext } from "./run-form.ts";
import { readyFor, savedDraft } from "./testing/draft-fixtures.ts";
import {
    budgetReview,
    retryReview,
    gpuRates,
    managedRun,
    sagemakerCatalog,
    writesOf,
} from "./testing/fixtures.ts";
import type { LearningDraft } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const pin = "d".repeat(64);
const catalog = sagemakerCatalog({
    compute: { profile_sha256: pin },
    models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
    compute_rate: {
        hourly_usd: "1.515",
        run_overhead_usd: "0.1",
        cleanup_seconds: 1800,
    },
    compute_allowance: {
        limit_usd: "20",
        reserved_usd: "2",
        remaining_usd: "18",
    } as never,
});

async function host(artifacts: unknown[] = [datasetRecord]) {
    const h = connectHarness(createHarness(), {
        artifacts: artifacts as never,
    });
    h.studio.managed.catalog = catalog;
    await render(FormHost, { context: studioContext(h.studio) });
    return h;
}

const datasetRecord = {
    kind: "datasets",
    id: "b".repeat(64),
    name: "support",
};

const form = (name = "New training run") => page.getByRole("dialog", { name });

const bodies = (h: Harness, path: string) =>
    writesOf(h.calls)
        .filter((c) => c.path === path)
        .map((c) => JSON.parse(String(c.options.body)));

it("test_preview_copies_the_same_request_and_invalidates_on_change", async () => {
    const copied: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: async (text: string) => void copied.push(text) },
    });
    let prepare: (body: { id: string }) => Response | Promise<Response> = (
        body,
    ) =>
        h.response(200, {
            request: body,
            profile_sha256: pin,
            training_file: "train.sft.jsonl",
            compute_hold_usd: "3",
            inference_hold_usd: "0.05",
            reserved: false,
        });
    const h = await host();
    h.route = async (url, options) => {
        if (
            url ===
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
        )
            return prepare(JSON.parse(String(options.body)));
        if (url === "/v1/managed-runs" && options.method === "POST")
            return h.response(201, {
                ...managedRun("queued"),
                id: JSON.parse(String(options.body)).id.replaceAll("-", ""),
            });
        return h.normal(url);
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    const id = runFormContext(h.studio.form)?.id;
    await form().getByRole("textbox", { name: "Run name" }).fill("adapter");
    await form()
        .getByRole("combobox", { name: "Dataset" })
        .selectOptions(datasetRecord.id);
    await expect
        .element(form().getByText("$1.515 / compute hour"))
        .toBeVisible();
    await expect
        .element(form().getByText(/^Required allowance: \$1\.23625 training/))
        .toBeVisible();

    const check = form().getByRole("button", {
        name: "Check run & view API request",
    });
    await check.click();
    await expect
        .element(
            form().getByText(
                "train.sft.jsonl · $3 compute · up to $0.05 in requests. Nothing reserved.",
            ),
        )
        .toBeVisible();
    const [prepared] = bodies(
        h,
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    );
    expect(prepared).toMatchObject({
        id,
        name: "adapter",
        source: { kind: "datasets", id: datasetRecord.id },
        model: "tiny",
        recipe: { method: "sft", lora_rank: 16 },
    });
    await form().getByRole("button", { name: "Copy JSON" }).click();
    await expect.poll(() => copied.length).toBe(1);
    expect(JSON.parse(copied[0])).toEqual(prepared);
    await expect
        .element(form().getByText("POST /v1/managed-runs"))
        .toBeVisible();

    // Any change clears the preview; a late reply for older values is dropped.
    await form().getByRole("spinbutton", { name: "LoRA rank" }).fill("8");
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .not.toBeInTheDocument();
    prepare = (body) =>
        h.response(200, {
            request: body,
            profile_sha256: pin,
            raw_order_review: { min_score: null },
            reserved: false,
        });
    await check.click();
    await expect.element(form().getByText(/Training is blocked/)).toBeVisible();
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .not.toBeInTheDocument();
    const late = deferred<Response>();
    prepare = () => late.wait();
    await check.click();
    await expect.poll(() => late.requested).toBe(true);
    await form().getByRole("spinbutton", { name: "LoRA rank" }).fill("4");
    late.resolve(h.response(200, { request: { id }, reserved: false }));
    await new Promise((r) => setTimeout(r, 0));
    await expect
        .element(form().getByText("Checking a run uses no GPU time."))
        .toBeVisible();
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .not.toBeInTheDocument();
    expect(copied).toHaveLength(1);
    expect(
        writesOf(h.calls).every((c) =>
            c.path.endsWith(
                "/prepare?include_blocked=true&include_capacity_retry=true",
            ),
        ),
    ).toBe(true);

    // Starting the run sends the same run ID the checks used.
    await form().getByRole("button", { name: "Start run" }).click();
    await expect.element(form()).not.toBeInTheDocument();
    expect(
        new Headers(writesOf(h.calls).at(-1)?.options.headers).get(
            "X-Faraday-Profile-SHA256",
        ),
    ).toBe(pin);
    const [started] = bodies(h, "/v1/managed-runs");
    expect(started).toMatchObject({ id, recipe: { lora_rank: 4 } });
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${id?.replaceAll("-", "")}`,
        view: "managed-run",
    });
});

it("copies and submits a one-time retry only after choosing its reviewed price", async () => {
    const h = await host();
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    h.route = async (url, options) => {
        if (url.endsWith("&include_capacity_retry=true")) {
            const request = JSON.parse(String(options.body));
            return h.response(200, {
                request,
                profile_sha256: pin,
                reserved: false,
                ...retryReview(request.serving_requests, pin),
            });
        }
        if (url === "/v1/managed-runs" && options.method === "POST")
            return h.response(202, {
                ...managedRun("queued"),
                id: JSON.parse(String(options.body)).id.replaceAll("-", ""),
            });
        return h.normal(url);
    };
    openManagedRunForm(h.studio);
    const name = form().getByRole("textbox", { name: "Run name" });
    await name.fill("adapter");
    await form()
        .getByRole("combobox", { name: "Dataset" })
        .selectOptions(datasetRecord.id);
    const check = form().getByRole("button", {
        name: "Check run & view API request",
    });
    const retry = form().getByRole("checkbox", { name: /Retry once/ });
    await check.click();
    await expect.element(retry).not.toBeChecked();
    await retry.click();
    await name.fill("new-adapter");
    await expect.element(retry).not.toBeInTheDocument();
    await check.click();
    await expect.element(retry).not.toBeChecked();
    await retry.click();
    await form().getByRole("button", { name: "Copy JSON" }).click();
    await expect.poll(() => writeText.mock.calls.length).toBe(1);
    const sent = JSON.parse(writeText.mock.calls[0][0]);
    expect(sent.capacity_retry_usd).toBe("1.250000");
    await form().getByRole("button", { name: "Start run" }).click();
    await expect.element(form()).not.toBeInTheDocument();
    expect(bodies(h, "/v1/managed-runs")).toEqual([sent]);
    expect(
        new Headers(writesOf(h.calls).at(-1)?.options.headers).get(
            "X-Faraday-Workflow-SHA256",
        ),
    ).toBe("e".repeat(64));
});

it("shows the reviewed draft and starts its run only once the draft is confirmed ready", async () => {
    const draft = savedDraft({ revision: 3 }) as unknown as LearningDraft;
    const readiness = deferred<Response>();
    const h = await host([]);
    h.route = async (url, options) => {
        if (url === `/v1/managed-runs/drafts/${draft.id}` && !options.method)
            return readiness.wait();
        if (url === `/v1/managed-runs/drafts/${draft.id}`)
            return h.response(201, managedRun("queued"));
        return h.normal(url);
    };
    expect(openManagedRunForm(h.studio, { draft })).toBe(true);
    const dialog = form("Review training run");
    const summary = dialog.getByRole("region", { name: "Reviewed draft" });
    await expect.element(summary).toHaveTextContent(/support-learning/);
    await expect.element(summary).toHaveTextContent(/Revision 3/);
    await expect.element(summary).toHaveTextContent(/support/);
    await expect.element(summary).toHaveTextContent(/tiny/);
    await expect.element(summary).toHaveTextContent(/42/);
    await expect
        .element(dialog.getByRole("textbox", { name: "Run name" }))
        .not.toBeInTheDocument();
    await expect
        .element(
            dialog.getByRole("button", {
                name: "Check run & view API request",
            }),
        )
        .not.toBeInTheDocument();
    await expect
        .element(dialog.getByText("Checking this draft…"))
        .toBeVisible();
    await expect
        .element(dialog.getByRole("button", { name: "Start run" }))
        .toBeDisabled();

    readiness.resolve(h.response(200, readyFor(draft)));
    await expect
        .element(dialog.getByRole("button", { name: "Start run" }))
        .toBeEnabled();
    await dialog.getByRole("button", { name: "Start run" }).click();
    await expect.element(dialog).not.toBeInTheDocument();
    const posts = writesOf(h.calls);
    expect(posts.map((c) => c.path)).toEqual([
        `/v1/managed-runs/drafts/${draft.id}`,
    ]);
    expect(
        new Headers(posts[0].options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe(pin);
    const body = JSON.parse(String(posts[0].options.body));
    for (const name of ["name", "source", "model"])
        expect(body).not.toHaveProperty(name);
});

it("hands off only a matching draft and invalidates both copies on edit", async () => {
    const draft = savedDraft({ revision: 3 }) as unknown as LearningDraft;
    const copied: string[] = [];
    Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: async (text: string) => void copied.push(text) },
    });
    const h = await host([]);
    const path = `/v1/managed-runs/drafts/${draft.id}`;
    const check = path + "/prepare?include_blocked=true";
    const version = "c".repeat(64);
    let revision = 2;
    h.route = async (url, options) => {
        if (url === path && !options.method)
            return h.response(200, readyFor(draft));
        if (url === path) return h.response(202, managedRun("queued"));
        if (url !== check) return h.normal(url);
        const body = JSON.parse(String(options.body));
        return h.response(200, {
            request: {
                ...body,
                name: draft.spec.name,
                source: draft.spec.source,
                model: draft.spec.model_choice,
                recipe: {
                    ...body.recipe,
                    method: draft.spec.method,
                    max_steps: draft.spec.max_steps,
                },
            },
            learning_draft: { id: draft.id, digest: draft.digest, revision },
            profile_sha256: pin,
            reserved: false,
            training_file: "train.sft.jsonl",
            compute_hold_usd: "3",
            inference_hold_usd: "0.05",
            workflow: {
                version_sha256: version,
                stages: {},
                limits_usd: {
                    training: "2",
                    evaluation_and_serving: "1",
                    requests: "0.05",
                    combined: "3.05",
                },
                serving_requests: 3,
            },
        });
    };
    expect(openManagedRunForm(h.studio, { draft })).toBe(true);
    const dialog = form("Review training run");
    const checkButton = dialog.getByRole("button", {
        name: "Check run & view API request",
    });
    const start = dialog.getByRole("button", { name: "Start run" });
    const copy = dialog.getByRole("button", { name: "Copy JSON" });
    const terminal = dialog.getByText("Run from your terminal");
    await checkButton.click();
    await expect
        .element(dialog.getByText(/draft no longer matches/))
        .toBeVisible();
    await expect.element(start).toBeDisabled();
    await expect.element(copy).not.toBeInTheDocument();
    await expect.element(terminal).not.toBeInTheDocument();
    revision = 3;
    await checkButton.click();
    await copy.click();
    await terminal.click();
    await dialog.getByRole("button", { name: "Copy API commands" }).click();
    await expect.poll(() => copied.length).toBe(2);
    const body = JSON.parse(copied[0]);
    expect(body).toEqual(bodies(h, check)[1]);
    expect(body.expected_digest).toBe(draft.digest);
    expect(body).not.toHaveProperty("source");
    expect(body.recipe).not.toHaveProperty("max_steps");
    expect(copied[1]).toContain(copied[0]);
    expect(copied[1]).toContain(path);
    expect(copied[1]).toContain(version);
    expect(copied[1]).not.toContain("X-Faraday-CSRF");
    expect(bodies(h, path)).toHaveLength(0);
    await dialog.getByRole("spinbutton", { name: "LoRA rank" }).fill("8");
    await expect.element(terminal).not.toBeInTheDocument();
    await expect.element(copy).not.toBeInTheDocument();
    await checkButton.click();
    await expect.element(copy).toBeVisible();
    await start.click();
    await expect.element(dialog).not.toBeInTheDocument();
    const sent = writesOf(h.calls).at(-1)!;
    expect(bodies(h, path)).toEqual([bodies(h, check)[2]]);
    expect(
        new Headers(sent.options.headers).get("X-Faraday-Workflow-SHA256"),
    ).toBe(version);
    expect(
        new Headers(sent.options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe(pin);
});

it("sends a person without prepared data to Data instead of opening the form", async () => {
    const h = await host([]);
    expect(openManagedRunForm(h.studio)).toBe(false);
    expect(h.studio.form).toBe(null);
    expect(h.studio.notice.message).toBe(
        "Prepare a dataset before starting training.",
    );
    await expect.poll(() => gotoCalls).toEqual(["/studio/data"]);
});

it("shows who pays before the optional run check", async () => {
    const h = await host();
    h.studio.managed.catalog = {
        ...catalog,
        customer_compute: {
            owner: "customer",
            workspace: "home",
            provider: "aws",
            reference_suffix: "4321",
        },
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await expect
        .element(
            form().getByText("AWS SageMaker · Account ending in 4321", {
                exact: true,
            }),
        )
        .toBeVisible();
    await expect
        .element(
            form().getByText(
                /Runs on your account · AWS SageMaker · Account ending in 4321/,
            ),
        )
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([true, false])(
    "checks AWS GPU prices before an advanced run (customer account %s)",
    async (customer) => {
        const h = await host();
        const account = {
            owner: "customer",
            workspace: "home",
            provider: "aws",
            reference_suffix: "4321",
        } as const;
        h.studio.managed.catalog = {
            ...catalog,
            ...(customer ? { customer_compute: account } : {}),
            compute_rate: {
                ...catalog.compute_rate!,
                instance_types: ["ml.g6.xlarge", "ml.g5.xlarge"],
                gpu_rates: gpuRates(),
            },
        };
        let price = "1.5";
        h.route = async (url, options) => {
            if (
                url !==
                "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
            )
                return h.normal(url);
            const request = JSON.parse(String(options.body));
            const { workflow } = budgetReview(
                request.serving_requests,
                request.serving_requests,
            );
            return h.response(200, {
                request,
                ...(customer ? { customer_compute: account } : {}),
                profile_sha256: pin,
                reserved: false,
                gpu_rates: gpuRates(price),
                workflow: { ...workflow, profile_sha256: pin },
            });
        };
        expect(openManagedRunForm(h.studio)).toBe(true);
        await form().getByRole("textbox", { name: "Run name" }).fill("adapter");
        await form()
            .getByRole("combobox", { name: "Dataset" })
            .selectOptions(datasetRecord.id);
        const start = form().getByRole("button", { name: "Start run" });
        const check = form().getByRole("button", {
            name: "Check run & view API request",
        });
        await expect.element(start).toBeDisabled();
        await check.click();
        await expect
            .element(form().getByText(/GPU prices changed/))
            .toBeVisible();
        await expect.element(start).toBeDisabled();
        price = "1.1";
        await check.click();
        await expect.element(start).toBeEnabled();
        await form()
            .getByText(/^GPU prices ·/)
            .click();
        await expect
            .element(form().getByText(/ml.g5.xlarge · Training \$1\.1\/h/))
            .toBeVisible();
        await form().getByRole("spinbutton", { name: "LoRA rank" }).fill("8");
        await expect.element(start).toBeDisabled();
        await expect
            .element(form().getByText(/^GPU prices ·/))
            .not.toBeInTheDocument();
        expect(bodies(h, "/v1/managed-runs")).toHaveLength(0);
    },
);

it("requires a reviewed time window for a priced Kubernetes run", async () => {
    const h = await host();
    h.studio.managed.catalog = {
        ...catalog,
        execution: "kubernetes",
        compute_rate: {
            hourly_usd: "0.6",
            run_overhead_usd: "0",
            cleanup_seconds: 0,
        },
    };
    h.route = async (url, options) => {
        if (
            url !==
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
        )
            return h.normal(url);
        const request = JSON.parse(String(options.body));
        const { workflow } = budgetReview(
            request.serving_requests,
            request.serving_requests,
        );
        return h.response(200, {
            request,
            workflow: { ...workflow, profile_sha256: pin },
            profile_sha256: pin,
            reserved: false,
        });
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await form().getByRole("textbox", { name: "Run name" }).fill("adapter");
    await form()
        .getByRole("combobox", { name: "Dataset" })
        .selectOptions(datasetRecord.id);
    const start = form().getByRole("button", { name: "Start run" });
    await expect.element(start).toBeDisabled();
    await form()
        .getByRole("button", { name: "Check run & view API request" })
        .click();
    await expect.element(start).toBeEnabled();
    await form().getByRole("spinbutton", { name: "LoRA rank" }).fill("8");
    await expect.element(start).toBeDisabled();
    expect(bodies(h, "/v1/managed-runs")).toHaveLength(0);
});

it("explains a hold above the budget before a run is submitted", async () => {
    const h = await host();
    h.studio.managed.catalog = {
        ...catalog,
        compute_allowance: {
            available_usd: "0.410000",
            active_runs: 0,
            max_active_runs: 1,
        },
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await expect
        .element(form().getByText("Compute hold $2.3725"))
        .toBeVisible();
    await expect
        .element(
            form().getByText(
                /\$1.9625 over budget. Shorter time limits won’t fit/,
            ),
        )
        .toBeVisible();
    await expect
        .element(form().getByRole("button", { name: "Start run" }))
        .toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("includes prior commitments above the compute limit before preview", async () => {
    const h = await host();
    h.studio.managed.catalog = {
        ...catalog,
        compute_allowance: {
            available_usd: "0.000000",
            limit_usd: "4.000000",
            held_usd: "4.500000",
            recorded_charges_usd: "0.500000",
            active_runs: 0,
            max_active_runs: 1,
        },
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await expect
        .element(
            form().getByText(
                /\$3.3725 over budget.*operator to review the compute limit/,
            ),
        )
        .toBeVisible();
    await expect
        .element(form().getByRole("button", { name: "Start run" }))
        .toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("reduces only the holds a person explicitly chooses to lower", async () => {
    const h = await host();
    h.studio.managed.catalog = {
        ...catalog,
        compute_allowance: {
            available_usd: "2.372500",
            active_runs: 0,
            max_active_runs: 1,
        },
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    const start = form().getByRole("button", { name: "Start run" });
    const amount = form().getByRole("textbox", {
        name: "Training compute allowance (USD)",
    });
    await expect.element(start).toBeEnabled();
    await amount.fill("1.236251");
    await expect
        .element(form().getByText(/\$0.000001 over budget/))
        .toBeVisible();
    await expect.element(start).toBeDisabled();
    await form()
        .getByRole("button", { name: "Reduce hold to $2.3725" })
        .click();
    await expect.element(amount).toHaveValue("1.236250");
    await expect.element(start).toBeEnabled();
    await amount.fill("1");
    await expect
        .element(form().getByText(/training allowance is below/))
        .toBeVisible();
    await expect.element(start).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps a blocked or pending plan read-only until a fresh check succeeds", async () => {
    const h = await host();
    const checkUrl =
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true";
    let available = false;
    h.route = async (url, opts) => {
        if (url === checkUrl)
            return h.response(200, {
                reserved: false,
                request: JSON.parse(String(opts.body)),
                profile_sha256: pin,
                training_file: "train.sft.jsonl",
                compute_hold_usd: "3",
                inference_hold_usd: "0.05",
                ...(!available
                    ? { launch_blocked: { reason: "active_runs" } }
                    : {}),
            });
        return h.normal(url);
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await form().getByRole("textbox", { name: "Run name" }).fill("read-only");
    await form()
        .getByRole("combobox", { name: "Dataset" })
        .selectOptions(datasetRecord.id);
    const check = form().getByRole("button", {
        name: "Check run & view API request",
    });
    const submit = form().getByRole("button", { name: "Start run" });
    await check.click();
    await expect
        .element(form().getByText(/All run slots are in use/))
        .toBeVisible();
    await expect.element(submit).toBeDisabled();
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .not.toBeInTheDocument();
    available = true;
    await check.click();
    await expect.element(submit).toBeEnabled();
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .toBeVisible();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([checkUrl, checkUrl]);
});

it("refreshes a released hold in the same form without changing the reviewed request", async () => {
    const h = await host();
    const balances = (low: boolean) => ({
        compute_allowance: {
            available_usd: low ? "0.41" : "4",
            active_runs: 0,
            max_active_runs: 1,
        },
        compute_holds: {
            active_usd: "0",
            finished: {
                training_usd: low ? "3.59" : "0",
                serving_usd: "0",
                total_usd: low ? "3.59" : "0",
                run_count: low ? 1 : 0,
                items: low
                    ? [{ run_id: "a".repeat(32), held_usd: "3.59" }]
                    : [],
            },
        },
    });
    h.studio.managed.catalog = { ...catalog, ...balances(true) };
    const url =
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true";
    let low = true;
    h.route = async (path, opts) => {
        if (path !== url) return h.normal(path);
        return h.response(200, {
            reserved: false,
            request: JSON.parse(String(opts.body)),
            profile_sha256: pin,
            training_file: "train.sft.jsonl",
            compute_hold_usd: "2.3725",
            inference_hold_usd: "0.05",
            allowances: balances(low),
            ...(low
                ? {
                      launch_blocked: {
                          reason: "compute",
                          available_usd: "0.41",
                          required_usd: "2.3725",
                      },
                      launch_blockers: [
                          {
                              reason: "compute",
                              available_usd: "0.410000",
                              required_usd: "2.372500",
                              shortfall_usd: "1.962500",
                              over_limit_usd: "0.000000",
                          },
                          {
                              reason: "project",
                              available_usd: "0.000000",
                              required_usd: "2.422500",
                              shortfall_usd: "2.922500",
                              over_limit_usd: "0.500000",
                          },
                          { reason: "active_runs" },
                      ],
                  }
                : {}),
        });
    };
    expect(openManagedRunForm(h.studio)).toBe(true);
    await form().getByRole("textbox", { name: "Run name" }).fill("hold-check");
    await form()
        .getByRole("combobox", { name: "Dataset" })
        .selectOptions(datasetRecord.id);
    const check = form().getByRole("button", {
        name: "Check run & view API request",
    });
    const start = form().getByRole("button", { name: "Start run" });
    await check.click();
    await expect.element(form().getByText("$0.41 available")).toBeVisible();
    for (const term of [
        "$1.9625 short",
        "$2.9225 short",
        "Monthly project budget",
        "$0.5 already over the limit",
        "These limits overlap",
        "Ask a workspace admin",
        "review compute holds",
        "All run slots are in use",
    ]) {
        await expect.element(form().getByText(term)).toBeVisible();
    }
    await expect
        .element(form().getByRole("button", { name: "Copy JSON" }))
        .not.toBeInTheDocument();
    await expect.element(start).toBeDisabled();
    const link = form().getByRole("link", {
        name: "Review compute holds in a new tab",
    });
    await expect.element(link).not.toBeInTheDocument();
    if (!h.studio.workspace) throw new Error("Workspace missing");
    h.studio.workspace = { ...h.studio.workspace, workspace_role: "admin" };
    await expect.element(link).not.toBeInTheDocument();
    h.studio.session = companySession();
    h.studio.token = "";
    await expect
        .element(link)
        .toHaveAttribute(
            "href",
            "/studio/budgets?workspace=home&review=compute",
        );
    await expect.element(link).toHaveAttribute("target", "_blank");
    await expect.element(link).toHaveAttribute("rel", "noopener noreferrer");
    await expect
        .element(form().getByText("You can edit monthly limits"))
        .toBeVisible();
    await expect.element(start).toBeDisabled();
    low = false;
    await check.click();
    await expect.element(form().getByText("$4 available")).toBeVisible();
    await expect.element(link).not.toBeInTheDocument();
    await expect
        .element(form().getByText("These limits overlap"))
        .not.toBeInTheDocument();
    await expect
        .element(form().getByText(/over budget/))
        .not.toBeInTheDocument();
    await expect.element(start).toBeEnabled();
    low = true;
    await check.click();
    await expect.element(form().getByText(/over budget/)).toBeVisible();
    await expect.element(start).toBeDisabled();
    const requests = bodies(h, url);
    expect(requests).toEqual([requests[0], requests[0], requests[0]]);
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([url, url, url]);
});

it.each(["start", "wait", "reuse", "saved"])(
    "reviews a matching model before any new hold (%s)",
    async (action) => {
        const h = await host();
        const parent = "a".repeat(32),
            session = "b".repeat(32),
            artifact = "c".repeat(64);
        const path = "/v1/managed-runs/" + parent + "/serve";
        h.route = async (url, options) => {
            if (
                url ===
                "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
            ) {
                return h.response(200, {
                    request: JSON.parse(String(options.body)),
                    profile_sha256: pin,
                    reserved: false,
                    training_file: "train.sft.jsonl",
                    compute_hold_usd: "3",
                    inference_hold_usd: "0.05",
                    launch_blocked: { reason: "active_runs" },
                    workflow: {
                        version_sha256: "d".repeat(64),
                        stages: {},
                        limits_usd: {
                            training: "2.000000",
                            evaluation_and_serving: "1.000000",
                            requests: "0.050000",
                            combined: "3.050000",
                        },
                        serving_requests: 3,
                    },
                    saved_model: {
                        action,
                        run_id: parent,
                        artifact_sha256: artifact,
                        ...(action === "start"
                            ? {
                                  serving_seconds: 720,
                                  serving_requests: 3,
                                  compute_hold_usd: "0.750000",
                              }
                            : {
                                  compute_hold_usd: "0.000000",
                                  session_id: session,
                              }),
                    },
                });
            }
            if (url.startsWith(path + "?")) {
                const params = new URL(url, "https://example.invalid")
                    .searchParams;
                expect(params.get("serving_seconds")).toBe("720");
                expect(params.get("serving_requests")).toBe("3");
                expect(params.get("prefer_warm")).toBe("true");
                expect(
                    new Headers(options.headers).get(
                        "X-Faraday-Profile-SHA256",
                    ),
                ).toBe(pin);
                return h.response(200, {
                    action: "start",
                    profile_sha256: pin,
                    run_id: parent,
                    artifact_sha256: artifact,
                    serving_seconds: 720,
                    serving_requests: 3,
                    idle_seconds: Number(params.get("idle_seconds")),
                    inference_reserve_per_request_usd: "0.01",
                    max_serving_usd: "0.750000",
                    quote_sha256: "e".repeat(64),
                });
            }
            return h.normal(url);
        };
        expect(openManagedRunForm(h.studio)).toBe(true);
        await form()
            .getByRole("textbox", { name: "Run name" })
            .fill("check-saved");
        await form()
            .getByRole("combobox", { name: "Dataset" })
            .selectOptions(datasetRecord.id);
        await form()
            .getByRole("button", { name: "Check run & view API request" })
            .click();
        const card = form().getByRole("region", { name: "Matching model" });
        await expect.element(card).toBeVisible();
        await expect
            .element(
                form().getByRole("button", { name: "Start run", exact: true }),
            )
            .toBeDisabled();
        if (action === "start") {
            await card
                .getByRole("button", { name: "Review inference" })
                .click();
            const offer = form("Start inference");
            await expect
                .element(offer.getByRole("button", { name: "Start serving" }))
                .toBeEnabled();
            await expect
                .element(offer.getByText(/\$0\.75 compute hold/))
                .toBeVisible();
        } else {
            await card
                .getByRole("button", {
                    name:
                        action === "saved" ? "View saved run" : "View session",
                })
                .click();
            expect(h.studio.form).toBeNull();
            expect(h.studio.detail?.key).toBe(
                "managed-run:" + (action === "saved" ? parent : session),
            );
        }
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
        ]);
    },
);

it.each([0, 1, 2])(
    "rechecks the proposed %i requests without starting or changing any other input",
    async (count) => {
        await page.viewport(360, 800);
        const h = await host();
        h.studio.managed.catalog = { ...catalog, save_after_evaluation: true };
        const path =
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true";
        const pending = deferred<Response>();
        const monthly = {
            reason: "workspace",
            available_usd: (3 + count / 100).toFixed(6),
            required_usd: "3.050000",
            over_limit_usd: "0.000000",
            shortfall_usd: ((5 - count) / 100).toFixed(6),
        };
        const fit = {
            serving_requests: count,
            inference_hold_usd: (count / 100).toFixed(6),
            total_hold_usd: monthly.available_usd,
        };
        const reply = (body: { serving_requests: number }, adjusted = false) =>
            h.response(200, {
                reserved: false,
                request: body,
                profile_sha256: pin,
                training_file: "train.sft.jsonl",
                compute_hold_usd: "3.000000",
                inference_hold_usd: adjusted
                    ? fit.inference_hold_usd
                    : "0.050000",
                workflow: {
                    version_sha256: (adjusted ? "c" : "e").repeat(64),
                    stages: {},
                    serving_requests: body.serving_requests,
                    limits_usd: {
                        training: "2.000000",
                        evaluation_and_serving: "1.000000",
                        requests: adjusted
                            ? fit.inference_hold_usd
                            : "0.050000",
                        combined: adjusted ? fit.total_hold_usd : "3.050000",
                    },
                },
                ...(adjusted
                    ? {}
                    : {
                          launch_blocked: monthly,
                          launch_blockers: [monthly],
                          request_fit: fit,
                      }),
            });
        h.route = async (url, opts) => {
            if (url !== path) return h.normal(url);
            const body = JSON.parse(String(opts.body));
            return body.serving_requests === 5 ? reply(body) : pending.wait();
        };
        expect(openManagedRunForm(h.studio)).toBe(true);
        await form().getByRole("textbox", { name: "Run name" }).fill("adjust");
        await form()
            .getByRole("combobox", { name: "Dataset" })
            .selectOptions(datasetRecord.id);
        const start = form().getByRole("button", { name: "Start run" });
        await form()
            .getByRole("button", { name: "Check run & view API request" })
            .click();
        await expect.element(start).toBeDisabled();
        const change = form().getByRole("button", {
            name:
                count === 0
                    ? "Recheck without serving"
                    : `Use ${count} ${count === 1 ? "request" : "requests"} and recheck`,
        });
        await expect.element(change).toBeVisible();
        await expect
            .element(form().getByText(`Inference requests · ${count} of 5`))
            .toBeVisible();
        if (!count)
            await expect
                .element(form().getByText(/Save the model and stop/))
                .toBeVisible();
        await change.click();
        await expect.poll(() => bodies(h, path).length).toBe(2);
        const [initial, second] = bodies(h, path);
        expect(initial.serving_requests).toBe(5);
        expect(second).toEqual({ ...initial, serving_requests: count });
        await expect.element(start).toBeDisabled();
        await expect.element(change).not.toBeInTheDocument();
        if (count === 1) {
            pending.resolve(reply(initial, true));
            await expect
                .element(form().getByText("Check the run again."))
                .toBeVisible();
            await expect.element(start).toBeDisabled();
        } else {
            pending.resolve(reply(second, true));
            await expect.element(start).toBeEnabled();
            await expect
                .element(form().getByRole("button", { name: "Copy JSON" }))
                .toBeVisible();
        }
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([path, path]);
    },
);
