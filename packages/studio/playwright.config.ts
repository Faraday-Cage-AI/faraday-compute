import { defineConfig } from "@playwright/test";
import { randomBytes } from "node:crypto";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// Test workers load this file again, so the operator token and data directory are created
// once here and inherited through the environment.
process.env.FARADAY_E2E_TOKEN ??= randomBytes(32).toString("hex");
process.env.FARADAY_E2E_DATA_DIR ??= mkdtempSync(
    join(tmpdir(), "faraday-studio-e2e-"),
);
const port = Number(process.env.FARADAY_E2E_PORT ?? 18765);
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
    testDir: "e2e",
    testMatch: "**/*.e2e.ts",
    forbidOnly: Boolean(process.env.CI),
    reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
    use: {
        baseURL,
        channel: "chromium",
        launchOptions: { args: ["--disable-gpu"] },
        trace: "retain-on-failure",
    },
    projects: [
        { name: "desktop", use: { viewport: { width: 1440, height: 900 } } },
        {
            name: "mobile",
            use: { viewport: { width: 390, height: 844 }, hasTouch: true },
        },
    ],
    webServer: {
        // The real operator API and StudioFiles serve the production build, as in a release.
        command: `npm run build && uv run --project ../.. faraday serve --host 127.0.0.1 --port ${port}`,
        url: `${baseURL}/studio/`,
        timeout: 180_000,
        reuseExistingServer: false,
        env: {
            FARADAY_API_TOKEN: process.env.FARADAY_E2E_TOKEN,
            FARADAY_DATA_DIR: process.env.FARADAY_E2E_DATA_DIR,
            FARADAY_TENANT: "studio-e2e",
        },
    },
});
