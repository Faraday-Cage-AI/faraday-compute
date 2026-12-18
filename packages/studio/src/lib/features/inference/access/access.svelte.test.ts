import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openInferenceApplications } from "../open.ts";
import {
    exampleOrigin,
    grantPreview,
    issueInferenceAccess,
    newInferenceApplication,
    openInferenceApplication,
} from "./access.ts";
import { endpoint, grant, issued, secret } from "./testing/fixtures.ts";
import type { InferenceGrant } from "./types.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

const requestId = "0e52fef2-66e4-473a-a9b9-120d76f1ce86";

function show({
    records = [] as InferenceGrant[],
    errors = [] as { id: string }[],
    member = grant({ member_email: "person@example.com" }),
} = {}) {
    const h = connectHarness(createHarness());
    h.studio.endpoints = [endpoint()];
    vi.spyOn(crypto, "randomUUID").mockReturnValue(requestId);
    let current = [...records];
    h.route = async (path, options) => {
        const body = options.body ? JSON.parse(String(options.body)) : null;
        if (path === "/v1/inference/credentials/members")
            return h.response(201, { ...member, name: body.name });
        if (path === "/v1/inference/credentials" && options.method === "POST")
            return h.response(201, issued({ name: body.name }));
        if (path === "/v1/inference/credentials")
            return h.response(200, { items: current, errors });
        const revoke = path.match(
            /^\/v1\/inference\/credentials\/(.+)\/revoke$/,
        );
        if (revoke) {
            current = current.map((r) =>
                r.id === revoke[1] ? { ...r, status: "revoked" } : r,
            );
            return h.response(200, { id: revoke[1], status: "revoked" });
        }
        const one = path.match(/^\/v1\/inference\/credentials\/(.+)$/);
        if (one) {
            const found =
                current.find((r) => r.id === one[1]) ??
                (one[1] === member.id ? member : undefined);
            return found
                ? h.response(200, found)
                : h.response(404, { detail: "Credential not found" });
        }
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const posts = (h: Harness) =>
    h.calls.filter((call) => call.options.method === "POST");

const clipboard = () => {
    let copied = "";
    vi.spyOn(navigator.clipboard, "writeText").mockImplementation(
        async (value: string) => {
            copied = value;
        },
    );
    return () => copied;
};

async function fillGrant(
    form: ReturnType<typeof page.getByRole>,
    name: string,
) {
    await form.getByRole("textbox", { name: /name$/ }).fill(name);
    await form.getByRole("checkbox", { name: "orders · factory" }).click();
    await form
        .getByRole("textbox", { name: "Allowance (USD)" })
        .fill("0.025000");
    await form
        .getByRole("textbox", { name: "Data and spending approval" })
        .fill("Approved fixture");
}

it("test_grant_preview_pins_the_chosen_model_and_budget_without_issuing_access", async () => {
    const h = show();
    newInferenceApplication(h.studio);
    const form = page.getByRole("dialog", { name: "Connect an application" });
    await expect
        .element(form.getByRole("button", { name: "Review access" }))
        .toBeVisible();
    await fillGrant(form, "orders-service");
    await form.getByRole("button", { name: "Review access" }).click();

    const review = page.getByRole("dialog", {
        name: "Review application access",
    });
    await expect.element(review).toBeVisible();
    expect(posts(h)).toHaveLength(0);
    const selected = h.studio.selected as unknown as {
        body: Record<string, unknown>;
    };
    expect(selected.body.max_usd).toBe("0.025000");
    expect(selected.body.request_id).toBe(requestId);
    expect(selected.body.models).toEqual([
        {
            endpoint: "orders",
            digest: "a".repeat(64),
            budget_digest: "b".repeat(64),
        },
    ]);
    await expect
        .element(review.getByText("https://model.example/v1"))
        .toBeVisible();
    await expect
        .element(
            review.getByText("Off. Request accounting still records metadata."),
        )
        .toBeVisible();
    await expect
        .element(review.getByText("$0.01 reserved per request from shared."))
        .toBeVisible();
    await expect
        .element(review.getByRole("button", { name: "Create credential" }))
        .toBeVisible();

    const values = { project: "factory", models: [] };
    expect(() => grantPreview([endpoint()], values, requestId)).toThrow(
        /Choose between/,
    );
    expect(() =>
        grantPreview(
            [endpoint()],
            { project: "other", models: ["orders"] },
            requestId,
        ),
    ).toThrow(/belongs to this project/);
});

it("test_teammate_access_reviews_destination_and_never_displays_a_bearer_token", async () => {
    const h = show();
    h.studio.session = h.session;
    openInferenceApplications(h.studio);
    const list = page.getByRole("dialog", { name: "Model access" });
    await list.getByRole("button", { name: "Add teammate" }).click();

    const form = page.getByRole("dialog", { name: "Add teammate" });
    const email = form.getByRole("textbox", { name: "Company sign-in email" });
    await expect.element(email).toHaveAttribute("required");
    await email.fill("person@example.com");
    await fillGrant(form, "orders-chat");
    await form.getByRole("button", { name: "Review access" }).click();

    const review = page.getByRole("dialog", { name: "Review teammate access" });
    await expect.element(review).toBeVisible();
    expect(posts(h)).toHaveLength(0);
    await expect.element(review.getByText("person@example.com")).toBeVisible();
    await expect
        .element(review.getByText("https://model.example/v1"))
        .toBeVisible();
    await review.getByRole("button", { name: "Grant chat access" }).click();

    const member = page.getByRole("dialog", { name: "person@example.com" });
    await expect
        .element(member.getByText(`${location.origin}/studio/`))
        .toBeVisible();
    expect(posts(h).map((call) => call.path)).toEqual([
        "/v1/inference/credentials/members",
    ]);
    expect(JSON.parse(String(posts(h)[0].options.body))).toMatchObject({
        member_email: "person@example.com",
        request_id: requestId,
    });
    await expect.element(member.getByText("Chat access")).toBeVisible();
    expect(
        document.querySelector("[role=dialog] input[type=password]"),
    ).toBeNull();
    expect(document.body.textContent).not.toContain("FARADAY_INFERENCE_TOKEN");
    expect(document.body.textContent).not.toContain("Bearer");
});

it("test_issued_secret_is_not_saved_in_state_or_generated_commands", async () => {
    const h = show();
    vi.spyOn(exampleOrigin, "current").mockReturnValue(
        "https://studio.example",
    );
    const copied = clipboard();
    h.studio.selected = grantPreview(
        [endpoint()],
        { name: "orders-service", project: "factory", models: ["orders"] },
        requestId,
    );
    await issueInferenceAccess(h.studio);
    expect(posts(h)).toHaveLength(1);

    const detail = page.getByRole("dialog", {
        name: "Save your application credential",
    });
    const field = detail.getByLabelText("Inference credential", {
        exact: true,
    });
    await expect.element(field).toHaveAttribute("type", "password");
    await expect.element(field).toHaveValue(secret);
    for (const value of [
        h.studio.selected,
        h.studio.detail,
        h.studio.inference,
        h.studio.endpoints,
    ])
        expect(JSON.stringify(value)).not.toContain(secret);
    expect(location.href).not.toContain(secret);
    expect([...h.storage.values()].join()).not.toContain(secret);

    await issueInferenceAccess(h.studio);
    expect(posts(h)).toHaveLength(1);

    const headers = detail.getByRole("button", {
        name: "Company access headers: off",
    });
    await headers.click();
    await expect
        .element(
            detail.getByRole("button", { name: "Company access headers: on" }),
        )
        .toHaveAttribute("aria-pressed", "true");
    await expect.element(field).toHaveValue(secret);

    await detail.getByRole("button", { name: "Copy access check" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Example copied. It contains no credential secret.");
    expect(copied()).toMatch(/CF_ACCESS_CLIENT_SECRET/);
    expect(copied()).not.toContain(secret);

    await detail.getByRole("button", { name: "Copy credential" }).click();
    await expect.poll(copied).toBe(secret);
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Credential copied. Store it in your service's secret manager.");

    await detail
        .getByRole("button", { name: "Download Python example" })
        .click();
    expect(h.downloads[0].filename).toBe("faraday_inference.py");
    expect(await h.downloads[0].blob.text()).not.toContain(secret);

    const shown = h.studio.detail!;
    h.studio.closeDetail();
    await expect.element(detail).not.toBeInTheDocument();
    h.studio.openDetail({ ...shown });
    await expect
        .element(
            page.getByText(
                "The secret is no longer available. Create a replacement.",
            ),
        )
        .toBeVisible();
});

it("lists access with allowances, and says so when there is none", async () => {
    const h = show({
        records: [
            grant(),
            grant({
                id: "member-id",
                name: "orders-chat",
                member_email: "person@example.com",
            }),
        ],
        errors: [{ id: "0123456789abcdef" }],
    });
    openInferenceApplications(h.studio);
    const list = page.getByRole("dialog", { name: "Model access" });
    await expect
        .element(list.getByText("Application access"))
        .not.toBeInTheDocument();
    await expect
        .element(list.getByRole("button", { name: "orders-service" }))
        .toBeVisible();
    await expect.element(list.getByText("3 / 20").first()).toBeVisible();
    await expect
        .element(list.getByText("$0.93 available").first())
        .toBeVisible();
    await expect.element(list.getByText("person@example.com")).toBeVisible();
    await expect
        .element(
            list.getByText(
                "A policy or accounting check failed for 0123456789.",
            ),
        )
        .toBeVisible();
    await expect
        .element(list.getByRole("button", { name: "Add teammate" }))
        .not.toBeInTheDocument();
});

it("says when no access has been granted", async () => {
    const h = show();
    openInferenceApplications(h.studio);
    const list = page.getByRole("dialog", { name: "Model access" });
    await expect
        .element(list.getByRole("heading", { name: "No access granted" }))
        .toBeVisible();
    await expect
        .element(list.getByText("Choose who can use a model and set a limit."))
        .toBeVisible();
});

it("shows an application's use and setup, and revokes it after asking", async () => {
    const h = show({ records: [grant()] });
    openInferenceApplication(h.studio, grant());
    const detail = page.getByRole("dialog", { name: "orders-service" });
    await expect.element(detail.getByText("$0.02 / $0.05")).toBeVisible();
    await expect.element(detail.getByText("Approved fixture")).toBeVisible();
    await expect
        .element(
            detail.getByRole("heading", { name: "Use it from your service" }),
        )
        .toBeVisible();
    expect(document.body.textContent).toContain(
        "/v1/inference/credentials/self",
    );

    await detail.getByRole("button", { name: "Revoke access" }).click();
    const confirm = page.getByRole("alertdialog", { name: "Revoke access" });
    await expect
        .element(
            confirm.getByText(
                "New requests will be denied. Already admitted requests can finish; their holds and recorded charges remain.",
            ),
        )
        .toBeVisible();
    await confirm.getByRole("button", { name: "Revoke access" }).click();
    await expect
        .poll(() => posts(h).map((call) => call.path))
        .toEqual([`/v1/inference/credentials/${grant().id}/revoke`]);
    await expect
        .element(page.getByRole("dialog", { name: "Model access" }))
        .toBeVisible();
    await expect.element(page.getByText("No current access")).toBeVisible();
    await page.getByRole("button", { name: /Expired & revoked/ }).click();
    await expect
        .element(page.getByText("revoked", { exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "orders-service" }).click();
    await expect
        .element(page.getByRole("button", { name: "Create replacement" }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("heading", { name: "Use it from your service" }),
        )
        .not.toBeInTheDocument();
});

it("prefills a replacement from the credential", async () => {
    const h = show({ records: [grant()] });
    openInferenceApplication(h.studio, grant());
    await page
        .getByRole("dialog", { name: "orders-service" })
        .getByRole("button", { name: "Create replacement" })
        .click();
    const form = page.getByRole("dialog", { name: "Connect an application" });
    await expect
        .element(form.getByRole("textbox", { name: "Application name" }))
        .toHaveValue("orders-service");
    await expect
        .element(form.getByRole("checkbox", { name: "orders · factory" }))
        .toBeChecked();
    await expect
        .element(form.getByRole("textbox", { name: "Allowance (USD)" }))
        .toHaveValue("1.00");
});

it("asks for an endpoint and budget before granting access", async () => {
    const h = show();
    h.studio.endpoints = [];
    newInferenceApplication(h.studio);
    const detail = page.getByRole("dialog", { name: "Prepare a model first" });
    await expect
        .element(detail.getByRole("button", { name: "Add endpoint" }))
        .toBeVisible();
    await detail.getByRole("button", { name: "Manage budgets" }).click();
    await expect.poll(() => h.studio.detail?.view).toBe("inference-budgets");
});

it("opens historical access in bounded pages and resolves endpoint names", async () => {
    const id = "5".repeat(32),
        name = "managed-" + id;
    const archived = Array.from({ length: 12 }, (_, n) =>
        grant({
            name: "Former team " + n,
            id: "old-" + n,
            status: "expired",
            models: [{ endpoint: name }],
        }),
    );
    const h = show({ records: [...archived, grant()] });
    h.studio.managed.items = [
        {
            id,
            request: {
                name: "Dispatch",
                model: "Qwen",
                recipe: { method: "sft" },
            },
        },
    ];
    openInferenceApplications(h.studio);
    await expect
        .element(page.getByRole("button", { name: "orders-service" }))
        .toBeVisible();
    await page.getByRole("button", { name: /Expired & revoked/ }).click();
    expect(
        page.getByRole("button", { name: /Former team/ }).elements(),
    ).toHaveLength(8);
    expect(document.body.innerText).toContain("Dispatch");
    expect(document.body.innerText).not.toContain(name);
    await page.getByRole("button", { name: "Next" }).click();
    await page.getByRole("button", { name: "Former team 11" }).click();
    await expect
        .element(page.getByRole("button", { name: "Create replacement" }))
        .toBeVisible();
    expect(
        h.calls.some(({ path }) => path === "/v1/inference/credentials/old-11"),
    ).toBe(true);
});
