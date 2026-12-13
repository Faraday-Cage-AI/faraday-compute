import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { traceSdkExample } from "#lib/codegen/trace-sdk.js";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openTraceSdkGuide } from "./index.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

it("opens nothing while Studio is not connected", () => {
    const h = createHarness();
    h.studio.checkingSession = false;
    openTraceSdkGuide(h.studio);
    expect(h.studio.detail).toBeNull();
    expect(h.studio.connectDialogOpen).toBe(true);
});

it("the SDK guide follows the capture example and delivery choices and copies the code", async () => {
    const h = connectHarness(createHarness());
    render(DetailHost, { context: studioContext(h.studio) });
    const writeText = vi
        .spyOn(navigator.clipboard, "writeText")
        .mockResolvedValue(undefined);
    openTraceSdkGuide(h.studio);
    expect(h.studio.detail).toMatchObject({
        key: "trace-sdk-guide",
        view: "trace-sdk-guide",
    });

    const detail = page.getByRole("dialog", {
        name: "Connect your application",
    });
    await expect.element(detail.getByText("Python SDK")).toBeVisible();
    await expect
        .element(
            detail.getByText("Start with timing and outcome.", {
                exact: false,
            }),
        )
        .toBeVisible();
    await expect
        .element(detail.getByText("@orders.observe()", { exact: false }))
        .toBeVisible();

    const examples = detail.getByRole("group", { name: "Capture example" });
    await examples
        .getByRole("radio", { name: "Requests and tool calls" })
        .click();
    await expect
        .element(detail.getByText("@orders.tool(", { exact: false }))
        .toBeVisible();
    await expect
        .element(detail.getByText("Tool decorators attach", { exact: false }))
        .toBeVisible();

    await detail
        .getByRole("group", { name: "Trace delivery" })
        .getByRole("radio", { name: "Recover after restart" })
        .click();
    await expect
        .element(detail.getByText("outbox=TraceOutbox(", { exact: false }))
        .toBeVisible();
    // Another capture example keeps the chosen delivery.
    await examples.getByRole("radio", { name: "Later outcomes" }).click();
    await expect
        .element(detail.getByText("orders.outcome(", { exact: false }))
        .toBeVisible();
    await expect
        .element(detail.getByText("outbox=TraceOutbox(", { exact: false }))
        .toBeVisible();
    await expect
        .element(detail.getByText("Use a stable event UUID", { exact: false }))
        .toBeVisible();

    await detail.getByRole("button", { name: "Copy Python example" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Python example copied");
    expect(writeText).toHaveBeenCalledWith(
        traceSdkExample("outcomes", null, true),
    );

    await detail
        .getByRole("button", { name: "Streams, delivery and local CLI" })
        .click();
    await expect
        .element(detail.getByText("faraday trace purge", { exact: false }))
        .toBeVisible();
});
