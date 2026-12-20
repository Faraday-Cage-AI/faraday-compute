import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import {
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import { extractMedia } from "./media-extract.ts";
import MediaImport from "./media-import.svelte";
import UploadTrainer from "./upload-trainer.svelte";

afterEach(() => vi.unstubAllGlobals());

const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const review = () => button("Review extracted rows");
const entry = (name: string) => page.getByLabelText(name, { exact: true });
const choose = () => entry("Choose media files and optional labels CSV");
const ticket = (n: number) => new File(["Order " + n], n + ".txt");
const labels = (csv: string) => new File([csv], "labels.csv");
const panel = "Documents, images, audio or video";

it("takes local text and a CSV through Upload and train into company review without saving", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog({
        training_options: [{ method: "sft", models: ["qwen"] }],
    });
    await render(UploadTrainer, {
        props: { close: vi.fn() },
        context: studioContext(h.studio),
    });
    await page
        .getByLabelText(/CSV, TSV/)
        .upload([
            ticket(1),
            ticket(2),
            ticket(3),
            ticket(4),
            labels(
                "file,group,answer\n2.txt,b,no\n1.txt,a,yes\n1.txt,unreviewed,\nmissing.txt,d,no",
            ),
        ]);
    await expect
        .element(entry("Extracted text for 1.txt"))
        .toHaveValue("Order 1");
    await expect.element(entry("Approved answer for 1.txt")).toHaveValue("yes");
    await expect.element(entry("Approved answer for 3.txt")).toHaveValue("");
    await entry("Extracted text for 3.txt").fill("Corrected text");
    await entry("Approved answer for 3.txt").fill("yes");
    await entry("Group for 3.txt").fill("c");
    await entry("Include 4.txt").click();
    await expect.element(review()).toBeDisabled();
    await page.getByLabelText(/Skip 2 unmatched/).click();
    await review().click();
    await expect.element(page.getByText(/3 rows · Company data/)).toBeVisible();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect.element(page.getByText("Corrected text")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("requires an explicit repair for unreadable files and partial preferences", async () => {
    const load = vi.fn();
    await render(MediaImport, { props: { busy: false, pairs: true, load } });
    await page.getByText(panel).click();
    await choose().upload([
        ticket(1),
        ticket(2),
        new File([], "empty.txt"),
        labels(
            "file,group,answer,rejected\n1.txt,1,yes,no\n2.txt,2,no,yes\nempty.txt,3,no,",
        ),
    ]);
    await expect.element(page.getByText(/Enter text or exclude/)).toBeVisible();
    await entry("Extracted text for empty.txt").fill("Order 3");
    await expect.element(review()).toBeDisabled();
    await expect.element(entry("Include rejected answers")).toBeDisabled();
    await entry("Rejected answer for empty.txt").fill("yes");
    await review().click();
    expect(load).toHaveBeenCalledOnce();
    const [data, file, practice] = load.mock.calls[0];
    expect(file).toBe("media.jsonl");
    expect(practice).toBe(false);
    expect(JSON.parse(data.split("\n")[2])).toEqual({
        group: "3",
        answer: "no",
        rejected: "yes",
        prompt: "Order 3",
    });
});

it("stops a paired import when the workspace does not support company pairs", async () => {
    const load = vi.fn();
    await render(MediaImport, { props: { busy: false, pairs: false, load } });
    await page.getByText(panel).click();
    await choose().upload([
        ticket(1),
        labels("file,group,answer,rejected\n1.txt,1,a,b"),
    ]);
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/cannot train/);
    expect(load).not.toHaveBeenCalled();
});

it("cancels the active read and leaves manual edits intact when it finishes late", async () => {
    const load = vi.fn();
    await render(MediaImport, { props: { busy: false, pairs: true, load } });
    await page.getByText(panel).click();
    const pending = Promise.withResolvers<ArrayBuffer>();
    const slow = ticket(1);
    const read = vi.spyOn(slow, "arrayBuffer").mockReturnValue(pending.promise);
    const input = choose().element();
    Object.defineProperty(input, "files", {
        value: [slow, ticket(2)],
        configurable: true,
    });
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await vi.waitFor(() => expect(read).toHaveBeenCalledOnce());
    await button("Cancel extraction").click();
    await entry("Extracted text for 1.txt").fill("Manual repair");
    pending.resolve(new TextEncoder().encode("Late text").buffer);
    await pending.promise;
    await expect
        .element(entry("Extracted text for 1.txt"))
        .toHaveValue("Manual repair");
    await expect.element(entry("Extracted text for 2.txt")).toHaveValue("");
    await expect.element(review()).toBeDisabled();
    expect(load).not.toHaveBeenCalled();
});

it("lets a reviewer complete labels without a CSV and mask contacts before review", async () => {
    const load = vi.fn();
    await render(MediaImport, { props: { busy: false, pairs: true, load } });
    await page.getByText(panel).click();
    await choose().upload([
        ticket(1),
        ticket(2),
        new File(["Ask user@company.invalid"], "3.txt"),
    ]);
    for (const id of [1, 2, 3]) {
        await entry("Group for " + id + ".txt").fill("order-" + id);
        await entry("Approved answer for " + id + ".txt").fill(
            id === 3 ? "approve" : "hold",
        );
    }
    await expect.element(review()).toBeDisabled();
    await button("Mask contact details").click();
    await expect
        .element(entry("Extracted text for 3.txt"))
        .toHaveValue("Ask [email]");
    await review().click();
    expect(load).toHaveBeenCalledOnce();
    expect(load.mock.calls[0][0]).not.toContain("@");
});

it("rechecks the company policy after leaving a synthetic practice upload", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog({
        customer_sft_only: true,
        training_options: [
            { method: "sft", models: ["qwen"] },
            { method: "dpo", models: ["preference"] },
        ],
    });
    await render(UploadTrainer, {
        props: { close: vi.fn() },
        context: studioContext(h.studio),
    });
    await button("Try a messy sample").click();
    await button("Change file").click();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload([
            ticket(1),
            ticket(2),
            ticket(3),
            labels(
                "file,group,answer,rejected\n1.txt,a,yes,no\n2.txt,b,no,yes\n3.txt,c,no,yes",
            ),
        ]);
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/cannot train/);
    await expect.element(review()).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers a local comparison after masking and copies the text only on request", async () => {
    const load = vi.fn();
    await render(MediaImport, { props: { busy: false, pairs: true, load } });
    await page.getByText(panel).click();
    await choose().upload([
        new File(
            ["Please send me a price quote. user@company.invalid"],
            "document.txt",
        ),
        new File(
            ["Please send me a prize quote. user@company.invalid"],
            "call.txt",
        ),
        ticket(1),
        ticket(2),
        labels(
            "file,group,answer\ndocument.txt,a,sales\ncall.txt,a,sales\n1.txt,b,repair\n2.txt,c,sales",
        ),
    ]);
    const compare = page.getByText(/Compare with document.txt/);
    await expect.element(button("Mask contact details")).toBeVisible();
    await expect.element(compare).not.toBeInTheDocument();
    await button("Mask contact details").click();
    await expect.element(review()).toBeEnabled();
    await compare.click();
    const transcript = entry("Extracted text for call.txt");
    await expect
        .element(transcript)
        .toHaveValue("Please send me a prize quote. [email]");
    await expect
        .element(
            page.getByText("Please send me a price quote. [email]", {
                exact: true,
            }),
        )
        .toBeVisible();
    await button("Use text from document.txt for call.txt").click();
    await expect
        .element(transcript)
        .toHaveValue("Please send me a price quote. [email]");
    await expect.element(compare).not.toBeInTheDocument();
    await review().click();
    expect(load.mock.calls[0][0]).not.toMatch(
        /@|prize|document\.txt|call\.txt/,
    );
});

it("cancels OCR while the reader is still loading and releases its worker", async () => {
    const terminate = vi.fn(),
        start = vi.fn();
    vi.stubGlobal(
        "Worker",
        class {
            terminate = terminate;
            postMessage = start;
        },
    );
    const canvas = document.createElement("canvas");
    const blob = await new Promise<Blob>((resolve) =>
        canvas.toBlob((data) => resolve(data!)),
    );
    const controller = new AbortController();
    const file = new File([blob], "receipt.png", { type: "image/png" });
    const result = extractMedia(file, controller.signal);
    await vi.waitFor(() => expect(start).toHaveBeenCalledOnce());
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
    expect(terminate).toHaveBeenCalled();
});
