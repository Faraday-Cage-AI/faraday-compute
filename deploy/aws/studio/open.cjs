// The short-lived loopback credential travels over stdin, never in a URL or argument.
const fs = require("node:fs");
const { chromium } = require(process.cwd() + "/node_modules/@playwright/test");
const { origin, key, check, draft, report } = JSON.parse(fs.readFileSync(0, "utf8"));

(async () => {
    const browser = await chromium.launch({ headless: check });
    try {
        const context = await browser.newContext({ viewport: { width: 1450, height: 930 } });
        await context.route("**/*", route =>
            new URL(route.request().url()).origin === origin ? route.continue() : route.abort(),
        );
        const page = await context.newPage();
        await page.goto(origin + "/studio/training");
        await page.getByRole("button", { name: "Connect to instance" }).click();
        const dialog = page.getByRole("dialog", { name: "Connect to this instance" });
        await dialog.getByLabel("Operator token").fill(key);
        await dialog.getByRole("button", { name: "Connect", exact: true }).click();
        await dialog.waitFor({ state: "hidden" });
        await page.getByRole("tab", { name: /^Drafts/ }).click();
        if (draft) {
            await page.getByRole("button", { name: "Resume " + draft, exact: true }).click();
            const panel = page.getByRole("region", { name: "Auto improve" });
            await panel.getByText(/billable seconds/).first().waitFor();
            await panel.scrollIntoViewIfNeeded();
        }
        if (report) {
            const tab = await context.newPage();
            await tab.setExtraHTTPHeaders({ Authorization: "Bearer " + key });
            const response = await tab.goto(origin + "/reports/benchmark");
            if (!response.ok()) throw Error("Report unavailable");
            await page.bringToFront();
        }
        console.log("AWS Studio is connected.");
        if (!check) await new Promise(resolve => browser.once("disconnected", resolve));
    } finally {
        await browser.close();
    }
})().catch(() => {
    console.error("Could not open AWS Studio. Check AWS sign-in, release and draft name.");
    process.exitCode = 1;
});
