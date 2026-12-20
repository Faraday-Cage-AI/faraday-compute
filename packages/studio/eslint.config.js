import prettier from "eslint-config-prettier";
import path from "node:path";
import js from "@eslint/js";
import svelte from "eslint-plugin-svelte";
import { defineConfig, includeIgnoreFile } from "eslint/config";
import globals from "globals";
import ts from "typescript-eslint";

const gitignorePath = path.resolve(import.meta.dirname, ".gitignore");

// Requests go through #lib/api and storage through #lib/storage, so the same-origin,
// in-memory-token and storage rules hold for every feature.
const network = ["fetch", "XMLHttpRequest", "WebSocket", "EventSource"].map(
    (name) => ({
        name,
        message:
            "Send requests through #lib/api so they stay same-origin and session-aware.",
    }),
);
const storage = ["localStorage", "sessionStorage", "indexedDB"].map((name) => ({
    name,
    message:
        "Studio keeps the token in memory. Use #lib/storage for the allowed keys.",
}));
const properties = [
    {
        object: "document",
        property: "cookie",
        message: "Studio code writes no cookies.",
    },
    ...["window", "globalThis", "self"].flatMap((object) =>
        [...network, ...storage].map(({ name, message }) => ({
            object,
            property: name,
            message,
        })),
    ),
];
const inlineStyle =
    "Inline style attributes are blocked by Studio's CSP. Use classes, or a style: directive for computed values.";

export default defineConfig(
    includeIgnoreFile(gitignorePath),
    js.configs.recommended,
    ts.configs.recommended,
    svelte.configs.recommended,
    prettier,
    svelte.configs.prettier,
    {
        languageOptions: { globals: { ...globals.browser, ...globals.node } },
        rules: {
            // typescript-eslint strongly recommend that you do not use the no-undef lint rule on TypeScript projects.
            // see: https://typescript-eslint.io/troubleshooting/faqs/eslint/#i-get-errors-from-the-no-undef-rule-about-global-variables-not-being-defined-even-though-there-are-no-typescript-errors
            "no-undef": "off",
            "svelte/no-at-html-tags": "error",
            "no-restricted-globals": ["error", ...network, ...storage],
            "no-restricted-properties": ["error", ...properties],
            "no-restricted-syntax": [
                "error",
                {
                    selector: "SvelteAttribute[key.name='style']",
                    message: inlineStyle,
                },
                {
                    selector: "SvelteShorthandAttribute[key.name='style']",
                    message: inlineStyle,
                },
            ],
        },
    },
    {
        files: ["**/*.svelte", "**/*.svelte.ts", "**/*.svelte.js"],
        languageOptions: {
            parserOptions: {
                projectService: true,
                extraFileExtensions: [".svelte"],
                parser: ts.parser,
            },
        },
    },
    {
        files: ["src/lib/api/**"],
        rules: {
            "no-restricted-globals": ["error", ...storage],
            "no-restricted-properties": "off",
        },
    },
    {
        files: ["src/lib/storage.ts"],
        rules: {
            "no-restricted-globals": ["error", ...network],
            "no-restricted-properties": "off",
        },
    },
    {
        // Tests, end-to-end checks and tool configuration run outside the browser app.
        files: [
            "scripts/prepare-media.mjs",
            "e2e/**",
            "*.config.{js,ts}",
            "src/**/*.{test,spec}.{js,ts}",
            "src/lib/test/**",
        ],
        rules: {
            "no-restricted-globals": "off",
            "no-restricted-properties": "off",
        },
    },
);
