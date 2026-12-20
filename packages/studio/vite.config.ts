import adapter from "@sveltejs/adapter-static";
import { sveltekit } from "@sveltejs/kit/vite";
import tailwindcss from "@tailwindcss/vite";
import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, sep } from "node:path";
import { defineConfig, type Plugin } from "vite";

const root = import.meta.dirname;
// Python packaging ships this directory; it is gitignored and rebuilt by `make studio`.
const output = join(root, "../../src/faraday_compute/studio");
const api = process.env.FARADAY_STUDIO_API ?? "http://127.0.0.1:8080";

// The version names a global in the fallback page's inline startup script, and the
// server allows that script by its hash. Identical sources must produce identical builds.
function sourceHash() {
    const files = ["package.json", "package-lock.json", "vite.config.ts"];
    for (const directory of ["src", "static"]) {
        for (const name of readdirSync(join(root, directory), {
            recursive: true,
            encoding: "utf8",
        })) {
            // Vitest puts failure images next to tests. They must not change the CSP hash.
            if (name.split(sep).includes("__screenshots__")) continue;
            const file = join(directory, name);
            if (statSync(join(root, file)).isFile())
                files.push(file.replaceAll("\\", "/"));
        }
    }
    const hash = createHash("sha256");
    for (const file of files.sort()) {
        hash.update(`${file}\0`)
            .update(readFileSync(join(root, file)))
            .update("\0");
    }
    return hash.digest("hex").slice(0, 16);
}

// SvelteKit's route announcer has a static style attribute, which the Studio CSP
// (style-src 'self') blocks. Upstream has not fixed this (sveltejs/kit#11747), so the
// attribute is removed here and layout.css styles #svelte-announcer instead.
function announcerWithoutInlineStyle(): Plugin {
    const attribute = /(<div\s+id="svelte-announcer"[^>]*?\s)style="[^"]*"/;
    return {
        name: "faraday:announcer-without-inline-style",
        enforce: "pre",
        transform(code, id) {
            if (
                !id
                    .split("?")[0]
                    .endsWith(
                        "/@sveltejs/kit/src/runtime/components/root.svelte",
                    )
            )
                return;
            if (!attribute.test(code)) {
                this.error(
                    "SvelteKit's route announcer markup changed. Check whether it still needs an inline style before removing this plugin.",
                );
            }
            // Only the attribute's own text goes, so no code moves and the source map stays valid.
            return { code: code.replace(attribute, "$1"), map: null };
        },
    };
}

// bits-ui's command components wrap items and groups in a div with a static
// style="display: contents;", which the Studio CSP (style-src 'self') blocks. The
// attribute is replaced by data-faraday-contents, which layout.css styles instead.
function bitsCommandWithoutInlineStyle(): Plugin {
    const directory = "/bits-ui/dist/bits/command/components/";
    const files = [
        "command-item.svelte",
        "command-link-item.svelte",
        "command-group-items.svelte",
    ];
    const attribute = 'style="display: contents;"';
    return {
        name: "faraday:bits-command-without-inline-style",
        enforce: "pre",
        transform(code, id) {
            const path = id.split("?")[0];
            const file = files.find((name) => path.endsWith(directory + name));
            if (!file) return;
            if (code.split(attribute).length !== 2) {
                this.error(
                    `bits-ui's ${file} no longer contains ${attribute} exactly once. Check whether it still needs an inline style before changing this plugin.`,
                );
            }
            // Only the attribute's text changes, so no line moves and the source map stays valid.
            return {
                code: code.replace(attribute, "data-faraday-contents"),
                map: null,
            };
        },
    };
}

export default defineConfig({
    worker: { format: "es" },
    plugins: [
        announcerWithoutInlineStyle(),
        bitsCommandWithoutInlineStyle(),
        tailwindcss(),
        sveltekit({
            compilerOptions: {
                // Force runes mode for the project, except for libraries. Can be removed in svelte 6.
                runes: ({ filename }) =>
                    filename.split(/[/\\]/).includes("node_modules")
                        ? undefined
                        : true,
            },
            adapter: adapter({
                pages: output,
                assets: output,
                fallback: "200.html",
                strict: true,
            }),
            paths: { base: "/studio" },
            version: { name: sourceHash(), pollInterval: 0 },
        }),
    ],
    server: {
        // `make studio-dev` runs the API on port 8080; the Vite server proxies to it.
        proxy: Object.fromEntries(
            ["/v1", "/openapi.json", "/docs"].map((path) => [path, api]),
        ),
    },
});
