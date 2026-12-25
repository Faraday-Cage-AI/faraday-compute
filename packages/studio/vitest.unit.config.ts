import { svelte } from "@sveltejs/vite-plugin-svelte";
import tailwindcss from "@tailwindcss/vite";
import { playwright } from "@vitest/browser-playwright";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { defaultClientConditions } from "vite";
import { defineConfig } from "vitest/config";

const local = (path: string) => fileURLToPath(new URL(path, import.meta.url));
// Parallel runs in one checkout can each use their own optimizer cache, so a run that
// re-optimizes for a new icon cannot replace the dependencies another run is serving.
const cacheDir = process.env.FARADAY_VITE_CACHE_DIR;
const clientConditions = [...defaultClientConditions];
const runes = ({ filename }: { filename: string }) =>
    filename.split(/[/\\]/).includes("node_modules") ? undefined : true;

// Vite reloads the test page when it meets a dependency it has not optimized yet, which
// loads a second Svelte runtime and fails the tests in flight. Listing the UI libraries
// and every lucide icon the sources import keeps the optimized set complete, and a new
// icon changes the optimizer's config hash, so Vite rebuilds its cache before testing.
function browserDependencies(): string[] {
    const icons = new Set<string>();
    for (const entry of readdirSync(local("./src"), {
        recursive: true,
        withFileTypes: true,
    })) {
        if (!entry.isFile() || !/\.(svelte|ts|js)$/.test(entry.name)) continue;
        const source = readFileSync(join(entry.parentPath, entry.name), "utf8");
        for (const [, icon] of source.matchAll(
            /["'](@lucide\/svelte\/icons\/[\w-]+)["']/g,
        ))
            icons.add(icon);
    }
    return [
        "@noble/hashes/sha2.js",
        "bits-ui",
        "clsx",
        "tailwind-merge",
        "tailwind-variants",
        ...[...icons].sort(),
    ];
}

// Component tests compile Svelte without Kit's development server, so the $app modules
// components use are replaced by the test doubles in src/lib/test.
export default defineConfig({
    test: {
        projects: [
            {
                ...(cacheDir ? { cacheDir } : {}),
                plugins: [
                    tailwindcss(),
                    svelte({ configFile: false, compilerOptions: { runes } }),
                ],
                resolve: {
                    alias: {
                        "$app/navigation": local(
                            "./src/lib/test/app-navigation.ts",
                        ),
                        "$app/state": local("./src/lib/test/app-state.ts"),
                        "$app/paths": local(
                            "./node_modules/@sveltejs/kit/src/runtime/app/paths/client.js",
                        ),
                    },
                },
                define: {
                    __SVELTEKIT_PAYLOAD__: "undefined",
                    __SVELTEKIT_PATHS_BASE__: JSON.stringify("/studio"),
                    __SVELTEKIT_PATHS_ASSETS__: JSON.stringify(""),
                    __SVELTEKIT_APP_DIR__: JSON.stringify("_app"),
                    __SVELTEKIT_HASH_ROUTING__: "false",
                },
                optimizeDeps: { include: browserDependencies() },
                test: {
                    name: "client",
                    expect: { requireAssertions: true },
                    include: ["src/**/*.svelte.{test,spec}.{js,ts}"],
                    browser: {
                        enabled: true,
                        provider: playwright({
                            launchOptions: {
                                channel: "chromium",
                                args: ["--disable-gpu"],
                            },
                        }),
                        instances: [{ browser: "chromium", headless: true }],
                    },
                },
            },
            {
                // Studio only runs in the browser (ssr = false), so .svelte.ts modules are
                // compiled for Svelte's client runtime here too. A server build would turn
                // $state into plain fields and hide how the app's proxies behave.
                plugins: [
                    svelte({
                        configFile: false,
                        compilerOptions: { runes },
                        dynamicCompileOptions: () => ({ generate: "client" }),
                    }),
                ],
                resolve: { conditions: clientConditions },
                ssr: { resolve: { conditions: clientConditions } },
                test: {
                    name: "server",
                    expect: { requireAssertions: true },
                    environment: "node",
                    include: ["src/**/*.{test,spec}.{js,ts}"],
                    exclude: ["src/**/*.svelte.{test,spec}.{js,ts}"],
                },
            },
        ],
    },
});
