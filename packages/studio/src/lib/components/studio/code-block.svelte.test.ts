import "../../../routes/layout.css";
import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import CodeBlock from "#lib/components/studio/code-block.svelte";

const lines = Array.from({ length: 60 }, (_, index) => `line ${index}`).join(
    "\n",
);

it("shows the code as text, escaping markup", async () => {
    const code = '<script>alert(1)</script>\n<img src="x" alt="">';
    const screen = await render(CodeBlock, { code });

    expect(screen.container.querySelector("pre")?.textContent).toBe(code);
    expect(screen.container.querySelector("script, img")).toBeNull();
});

it("joins the tab order only while its text overflows", async () => {
    const screen = await render(CodeBlock, {
        code: "short",
        class: "max-h-24",
    });
    const pre = screen.container.querySelector("pre");
    if (!pre) throw new Error("The code block did not render.");
    expect(pre.hasAttribute("tabindex")).toBe(false);

    await screen.rerender({ code: lines, class: "max-h-24" });
    await expect.poll(() => pre.getAttribute("tabindex")).toBe("0");

    await screen.rerender({ code: "short", class: "max-h-24" });
    await expect.poll(() => pre.hasAttribute("tabindex")).toBe(false);

    await screen.rerender({ code: "x".repeat(2000), class: "max-h-24" });
    await expect.poll(() => pre.getAttribute("tabindex")).toBe("0");
});
