import { svelte } from "@sveltejs/vite-plugin-svelte";
import tailwindcss from "@tailwindcss/vite";
import { playwright } from "@vitest/browser-playwright";
import { fileURLToPath } from "node:url";
import { defaultClientConditions } from "vite";
import { defineConfig } from "vitest/config";

const local = (path: string) => fileURLToPath(new URL(path, import.meta.url));
const clientConditions = [...defaultClientConditions];
const runes = ({ filename }: { filename: string }) =>
    filename.split(/[/\\]/).includes("node_modules") ? undefined : true;

// Component tests compile Svelte without Kit's development server, so the $app modules
// components use are replaced by the test doubles in src/lib/test.
export default defineConfig({
    test: {
        projects: [
            {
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
