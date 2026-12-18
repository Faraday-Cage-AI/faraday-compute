import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    openApi,
    providerCatalog,
} from "#lib/features/developer/testing/fixtures.ts";
import { credential } from "#lib/features/traces/credentials/testing/fixtures.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import DeveloperPage from "./+page.svelte";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

function show(setup: (h: Harness) => void = () => {}) {
    const h = connectHarness(createHarness());
    const document = openApi();
    h.studio.apiPaths = document.paths;
    h.studio.schemas = document.components.schemas;
    h.route = async (path) => {
        if (path === "/v1/providers") return h.response(200, providerCatalog());
        if (path === "/v1/trace-credentials/cred-0001")
            return h.response(200, credential());
        return h.normal(path);
    };
    setup(h);
    const context = studioContext(h.studio);
    render(DeveloperPage, { context });
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const clipboard = () =>
    vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

const pre = (text: string) =>
    [...document.querySelectorAll("pre")].find((element) =>
        element.textContent?.includes(text),
    );

it("offers the page actions and the host-local commands", async () => {
    show();

    const actions = page.getByRole("group", {
        name: "Developer tools actions",
    });
    await expect
        .element(actions.getByRole("link", { name: "Try inference" }))
        .toHaveAttribute("href", "/studio/inference");
    await expect
        .element(actions.getByRole("link", { name: "API reference" }))
        .toHaveAttribute("href", "/docs");
    await expect
        .element(
            actions.getByRole("button", { name: "Connect an application" }),
        )
        .toBeVisible();
    await expect
        .element(
            actions.getByRole("button", { name: "Set up model providers" }),
        )
        .toBeVisible();

    await page.getByText("CLI commands", { exact: true }).click();
    for (const title of [
        "Start Studio",
        "Import local sources",
        "Save learning choices",
        "Check local datasets",
        "Run inference",
        "Compare model endpoints",
        "Export a lesson set",
        "Use the API",
    ])
        await expect
            .element(page.getByRole("heading", { level: 3, name: title }))
            .toBeVisible();
    expect(pre("/v1/plans")?.textContent).toBe(
        `curl -H "Authorization: Bearer $FARADAY_API_TOKEN" \\\n  ${location.origin}/v1/plans`,
    );
});

it("copies a command", async () => {
    const h = show();
    const writeText = clipboard();

    await page.getByText("CLI commands", { exact: true }).click();
    await page.getByRole("button", { name: "Copy Start Studio" }).click();

    await expect.poll(() => h.studio.notice.message).toBe("Command copied.");
    expect(writeText).toHaveBeenCalledWith(
        "uv sync --locked --dev\nuv run faraday studio",
    );
});

it("starts with the timing trace and copies or downloads its request without sending it", async () => {
    const h = show();
    const writeText = clipboard();
    const calls = h.calls.length;

    await expect
        .element(page.getByRole("heading", { level: 2, name: "API examples" }))
        .toBeVisible();
    await expect.element(page.getByText("Synthetic examples")).toBeVisible();
    const tasks = page.getByRole("group", { name: "API task" });
    await expect
        .element(tasks.getByRole("radio", { name: "Capture a trace" }))
        .toHaveAttribute("aria-checked", "true");
    await expect
        .element(
            page
                .getByRole("group", { name: "Example type" })
                .getByRole("radio", { name: "Timing only" }),
        )
        .toHaveAttribute("aria-checked", "true");
    await expect
        .element(
            page.getByText(
                "Timing metadata appears in Trace inbox. No content or later outcomes are accepted for this example.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("Scoped application token"))
        .toBeVisible();
    await expect.element(page.getByText("1 MiB")).toBeVisible();

    await page.getByRole("button", { name: "Copy JSON" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Request JSON copied. Nothing submitted.");
    const copied = JSON.parse(writeText.mock.calls[0][0]);
    expect(copied.trace_id).not.toBe("metadata-fixture");
    expect(writeText.mock.calls[0][0].endsWith("}\n")).toBe(true);

    await page.getByRole("button", { name: "Download JSON" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual(["trace-request.json"]);
    expect(JSON.parse(await h.downloads[0].blob.text())).toEqual(copied);
    expect(h.studio.notice.message).toBe(
        "Request JSON downloaded. Nothing submitted.",
    );

    await page.getByRole("button", { name: "Copy cURL" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("cURL copied. Download the matching JSON before running it.");
    const curl = writeText.mock.calls[1][0];
    expect(curl).toContain("--data-binary @trace-request.json");
    expect(curl).toContain("$FARADAY_TRACE_TOKEN");
    expect(curl).not.toContain(h.studio.token);
    expect(document.body.textContent).not.toContain(h.studio.token);
    expect(h.calls.length).toBe(calls);
});

it("switches tasks and examples, keeping IDs, and adds service headers on request", async () => {
    show();
    const writeText = clipboard();

    await page
        .getByRole("group", { name: "Example type" })
        .getByRole("radio", { name: "Request + tools" })
        .click();
    await page.getByRole("button", { name: "Copy JSON" }).click();
    const trace = JSON.parse(writeText.mock.calls[0][0]);
    expect(trace.consent.policy.tenant).toBe("synthetic");

    await page
        .getByRole("group", { name: "API task" })
        .getByRole("radio", { name: "Attach an outcome" })
        .click();
    await expect
        .element(page.getByRole("heading", { name: "outcome-request.json" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Copy JSON" }).click();
    const outcome = JSON.parse(writeText.mock.calls[1][0]);
    expect(outcome.trace_id).toBe(trace.trace_id);

    await page
        .getByRole("group", { name: "API task" })
        .getByRole("radio", { name: "Import data" })
        .click();
    await expect
        .element(page.getByText("Operator token", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("2 MiB")).toBeVisible();

    const headers = page.getByRole("button", {
        name: "Cloudflare service headers: off",
    });
    await expect.element(headers).toHaveAttribute("aria-pressed", "false");
    expect(pre("curl --disable")?.textContent).not.toContain("CF-Access");
    await headers.click();
    await expect
        .element(
            page.getByRole("button", {
                name: "Cloudflare service headers: on",
            }),
        )
        .toHaveAttribute("aria-pressed", "true");
    expect(pre("curl --disable")?.textContent).toContain(
        "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID",
    );
});

it("asks for a refresh until the OpenAPI document is loaded", async () => {
    show((h) => {
        h.studio.apiPaths = {};
    });

    await expect
        .element(
            page.getByText(
                "Refresh this workspace to load request examples from the API.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("link", { name: "Open API reference" }))
        .toHaveAttribute("href", "/docs");
});

it("lists application credentials as text and opens one", async () => {
    show((h) => {
        h.studio.traceCredentials = {
            items: [
                credential({ name: "<b>orders</b>" }),
                credential({
                    id: "cred-0002",
                    name: "content-service",
                    status: "revoked",
                    capture: {
                        ...credential().capture,
                        consent: { fields: ["input", "output"] },
                    },
                }),
            ],
            errors: [],
        };
    });

    const panel = page.getByRole("heading", {
        level: 2,
        name: "Application access",
    });
    await expect.element(panel).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "<b>orders</b>" }).first())
        .toBeVisible();
    expect(document.querySelector("main b, td b")).toBeNull();
    await expect.element(page.getByText("Metadata only")).toBeVisible();
    await expect.element(page.getByText("Requests, Replies")).toBeVisible();
    await expect.element(page.getByText("3 / 1000").first()).toBeVisible();

    await page.getByRole("button", { name: "Manage <b>orders</b>" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "order-service" }))
        .toBeVisible();
});

it("explains empty and failed credential lists", async () => {
    show((h) => {
        h.studio.traceCredentials = { items: [], errors: [{ id: "bad" }] };
    });

    await expect
        .element(
            page.getByRole("heading", {
                level: 3,
                name: "No application credentials yet",
            }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(
            "A credential policy failed integrity checks. The operator must inspect and revoke the affected credential.",
        );
});

it("opens the connection form, the provider setup and the trace guides", async () => {
    show();

    await page.getByRole("button", { name: "Connect an application" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Connect an application" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();

    await page.getByRole("button", { name: "Set up model providers" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "Set up model providers" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).click();

    await page.getByRole("button", { name: "Connect services" }).click();
    await expect
        .element(
            page.getByRole("dialog", {
                name: "Follow a request across services",
            }),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Close" }).click();

    await page.getByRole("button", { name: "Use OpenTelemetry" }).click();
    await expect
        .element(
            page.getByRole("dialog", {
                name: "Use the traces you already collect",
            }),
        )
        .toBeVisible();
});
