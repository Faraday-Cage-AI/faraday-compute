import { openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("read a scanned ticket and two documents locally before company review", async ({
    page,
}) => {
    await openConnected(page, "/data");
    const writes: string[] = [];
    page.on("request", (req) => {
        if (req.method() === "POST") writes.push(new URL(req.url()).pathname);
    });
    await page
        .getByRole("button", { name: "Upload and train", exact: true })
        .click();
    const png = await page.evaluate(() => {
        const canvas = document.createElement("canvas");
        canvas.width = 640;
        canvas.height = 120;
        const ctx = canvas.getContext("2d")!;
        ctx.fillStyle = "white";
        ctx.fillRect(0, 0, 640, 120);
        ctx.fillStyle = "black";
        ctx.font = "bold 44px sans-serif";
        ctx.fillText("Where is my order?", 20, 73);
        return canvas.toDataURL("image/png").split(",")[1];
    });
    await page.locator("#training-export").setInputFiles([
        {
            name: "scan.png",
            mimeType: "image/png",
            buffer: Buffer.from(png, "base64"),
        },
        {
            name: "order.txt",
            mimeType: "text/plain",
            buffer: Buffer.from("Change the color of my order."),
        },
        {
            name: "return.txt",
            mimeType: "text/plain",
            buffer: Buffer.from("Return these parts."),
        },
        {
            name: "labels.csv",
            mimeType: "text/csv",
            buffer: Buffer.from(
                "file,group,answer\nscan.png,ref-one,shipping\norder.txt,ref-two,sales\nreturn.txt,ref-three,support",
            ),
        },
    ]);
    await expect(page.getByLabel("Extracted text for scan.png")).toHaveValue(
        /where is my order/i,
        { timeout: 30000 },
    );
    await page.getByRole("button", { name: "Review extracted rows" }).click();
    await expect(page.getByText("3 ready", { exact: true })).toBeVisible();
    expect(writes).toEqual([]);
});

test("a PDF with a printed header still needs the scanned body", async ({
    page,
}) => {
    const source = await page.context().newPage();
    await source.setContent(
        "<h1>Request</h1><canvas width='680' height='100'></canvas>",
    );
    await source.evaluate(() => {
        const c = document.querySelector("canvas")!.getContext("2d")!;
        c.fillStyle = "white";
        c.fillRect(0, 0, 680, 100);
        c.fillStyle = "black";
        c.font = "bold 44px sans-serif";
        c.fillText("Please send a quote", 24, 64);
    });
    const pdf = await source.pdf({ width: "740px", height: "300px" });
    await source.close();
    await openConnected(page, "/data");
    await page
        .getByRole("button", { name: "Upload and train", exact: true })
        .click();
    await page.locator("#training-export").setInputFiles({
        name: "request.pdf",
        mimeType: "application/pdf",
        buffer: pdf,
    });
    const text = page.getByLabel("Extracted text for request.pdf");
    await expect(text).toHaveValue(/request[\s\S]*send a quote/i, {
        timeout: 30000,
    });
});
