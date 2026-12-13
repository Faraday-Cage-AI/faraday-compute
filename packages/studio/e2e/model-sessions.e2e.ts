import { trainedModel } from "../src/lib/features/models/testing/fixtures.ts";
import {
    managedRun,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("editing a serving limit refreshes the quote before blur and finds an existing GPU without a second start", async ({
    page,
}) => {
    const model = trainedModel();
    const session = "e".repeat(32);
    const offers: number[] = [];
    const writes: string[] = [];
    await page.route("**/v1/managed-runs/**", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (request.method() !== "GET") {
            writes.push(url.pathname);
            return route.abort();
        }
        if (url.pathname === "/v1/managed-runs/catalog")
            return route.fulfill({ json: sagemakerCatalog() });
        if (url.pathname === "/v1/managed-runs/" + session)
            return route.fulfill({
                json: {
                    ...managedRun("serving"),
                    id: session,
                    serving_from: model.id,
                },
            });
        if (url.pathname !== "/v1/managed-runs/" + model.id + "/serve")
            return route.continue();

        expect(url.searchParams.get("prefer_warm")).toBe("true");
        const idle = Number(url.searchParams.get("idle_seconds"));
        offers.push(idle);
        // A different operator starts a session while this form is open.
        if (idle === 60)
            return route.fulfill({
                json: {
                    run_id: model.id,
                    action: "reuse",
                    serving: { session_id: session },
                    additional_compute_hold_usd: "0",
                },
            });
        return route.fulfill({
            json: {
                action: "start",
                run_id: model.id,
                serving_seconds: 900,
                serving_requests: 5,
                idle_seconds: idle,
                max_serving_usd: "1.236250",
                inference_reserve_per_request_usd: "0.01",
                quote_sha256: "b".repeat(64),
            },
        });
    });
    await page.route("**/v1/trained-models?*", (route) =>
        route.fulfill({
            json: {
                items: [model],
                errors: [],
                next_cursor: null,
                query: "",
                checked_at: new Date().toISOString(),
            },
        }),
    );

    await openConnected(page, "/models");
    await page.getByRole("button", { name: "Start inference owned-a" }).click();
    const form = page.getByRole("dialog", { name: "Start inference" });
    const start = form.getByRole("button", { name: "Start serving" });
    const idle = form.getByLabel("Stop after inactivity (seconds)");
    await expect(start).toBeEnabled();
    await idle.fill("9");
    await expect(start).toBeDisabled();
    await expect(form.getByText(/at least 10 idle seconds/)).toBeVisible();
    await idle.fill("90");
    await expect(start).toBeEnabled();
    await expect(idle).toBeFocused();
    await idle.fill("60");
    await expect(form.getByText(/No new compute hold/)).toBeVisible();
    await expect(form.getByRole("spinbutton")).toHaveCount(0);
    expect(offers).toEqual([120, 90, 60]);

    const read = page.waitForRequest(
        (req) =>
            req.method() === "GET" &&
            new URL(req.url()).pathname === "/v1/managed-runs/" + session,
    );
    await form.getByRole("button", { name: "View session" }).click();
    await read;
    await expect(form).toBeHidden();
    expect(writes).toEqual([]);
});
