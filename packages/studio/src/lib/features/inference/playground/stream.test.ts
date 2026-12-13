import { describe, expect, it } from "vitest";
import { readInferenceStream } from "./stream.ts";
import { chunk, eventStream, receipt } from "./testing/fixtures.ts";

describe("readInferenceStream", () => {
    it("test_fragmented_utf8_stream_requires_a_completed_receipt_and_terminal_event", async () => {
        const id = crypto.randomUUID();
        const seen: string[] = [];
        const values = [
            chunk(id, { role: "assistant", content: "" }),
            chunk(id, { content: "café ✅ <script>text</script>" }),
            chunk(id, {}, "stop", { faraday: receipt(id) }),
            { ...chunk(id), choices: [], usage: null },
            "[DONE]",
        ];
        const result = await readInferenceStream(
            eventStream(id, values, 1),
            id,
            "orders",
            (text) => seen.push(text),
            () => true,
        );
        expect(seen).toEqual(["café ✅ <script>text</script>"]);
        expect(result.message.content).toBe(seen[0]);
        expect(result.record?.status).toBe("completed");

        const cases: unknown[][] = [
            values.slice(0, -1),
            [chunk(id, { content: "partial" }), "[DONE]"],
            [chunk(id, { content: 123 })],
            [chunk(id, { tool_calls: [{}] })],
            [chunk("wrong-id", { content: "x" })],
            [{ error: { message: "secret-parser-canary" } }],
            [
                chunk(id, {}, "stop", {
                    faraday: { ...receipt(id), status: "pending" },
                }),
                "[DONE]",
            ],
        ];
        for (const invalid of cases) {
            const error = await readInferenceStream(
                eventStream(id, invalid),
                id,
                "orders",
                () => {},
                () => true,
            ).then(
                () => null,
                (e: Error) => e,
            );
            expect(error).toBeInstanceOf(Error);
            expect(error?.message).not.toContain("secret-parser-canary");
        }
        await expect(
            readInferenceStream(
                eventStream(id, values),
                id,
                "orders",
                () => {},
                () => false,
            ),
        ).rejects.toThrow(/connection changed/);
    });

    it("rejects a response that is not this request's event stream", async () => {
        const id = crypto.randomUUID();
        const other = eventStream("other-id", ["[DONE]"]);
        await expect(
            readInferenceStream(
                other,
                id,
                "orders",
                () => {},
                () => true,
            ),
        ).rejects.toThrow(/incomplete or invalid/);
        const json = new Response("{}", {
            headers: {
                "Content-Type": "application/json",
                "X-Faraday-Request-ID": id,
            },
        });
        await expect(
            readInferenceStream(
                json,
                id,
                "orders",
                () => {},
                () => true,
            ),
        ).rejects.toThrow(/incomplete or invalid/);
    });

    it("rejects invalid UTF-8 and a CRLF-delimited stream still parses", async () => {
        const id = crypto.randomUUID();
        const bad = new Response(
            new ReadableStream({
                start(c) {
                    c.enqueue(new Uint8Array([0x64, 0x61, 0xff, 0x0a]));
                    c.close();
                },
            }),
            {
                headers: {
                    "Content-Type": "text/event-stream",
                    "X-Faraday-Request-ID": id,
                },
            },
        );
        await expect(
            readInferenceStream(
                bad,
                id,
                "orders",
                () => {},
                () => true,
            ),
        ).rejects.toThrow(/incomplete or invalid/);

        const text = [
            chunk(id, { content: "hi" }),
            chunk(id, {}, "length", { faraday: receipt(id) }),
            "[DONE]",
        ]
            .map(
                (v) =>
                    `data: ${typeof v === "string" ? v : JSON.stringify(v)}\r\n\r\n`,
            )
            .join("");
        const crlf = new Response(text, {
            headers: {
                "Content-Type": "text/event-stream",
                "X-Faraday-Request-ID": id,
            },
        });
        const result = await readInferenceStream(
            crlf,
            id,
            "orders",
            () => {},
            () => true,
        );
        expect(result.message.content).toBe("hi");
    });
});
