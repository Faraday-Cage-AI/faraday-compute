import { existsSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

const source = fileURLToPath(new URL("../../../", import.meta.url));

/** Local modules `file` imports, following `#lib/` and relative specifiers. */
function localImports(file: string): string[] {
    const code = readFileSync(file, "utf8");
    const found: string[] = [];
    for (const [, specifier] of code.matchAll(
        /(?:import|from)\s*(?:\(\s*)?["']([^"']+)["']/g,
    )) {
        const base = specifier.startsWith("#lib/")
            ? join(source, "lib", specifier.slice(5))
            : specifier.startsWith(".")
              ? join(dirname(file), specifier)
              : null;
        if (!base) continue;
        const candidates = [base, base.replace(/\.js$/, ".ts"), `${base}.ts`];
        const resolved = candidates.find(
            (path) => existsSync(path) && !path.endsWith("/"),
        );
        if (resolved) found.push(resolved);
    }
    return found;
}

it("chat does not load operator scripts", () => {
    const seen = new Set<string>();
    const queue = [join(source, "routes/chat/+page.svelte")];
    while (queue.length) {
        const file = queue.pop()!;
        if (seen.has(file)) continue;
        seen.add(file);
        queue.push(...localImports(file));
    }
    const modules = [...seen].map((file) => relative(source, file)).sort();
    expect(modules).toContain("lib/features/chat/chat-view.svelte");
    expect(modules).toContain("lib/api/member.ts");
    expect(
        modules.filter((path) =>
            /^(lib\/state\/|lib\/shell\/|routes\/\(app\)\/|lib\/api\/request\.ts|lib\/storage\.ts|lib\/navigation\.ts)/.test(
                path,
            ),
        ),
    ).toEqual([]);
});
