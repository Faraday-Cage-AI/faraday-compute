import type { InferenceRequestRecord } from "../types.ts";

export interface StreamedReply {
    message: { role: "assistant"; content: string };
    record: InferenceRequestRecord | null;
}

const invalid = () =>
    new Error(
        "The reply stream was incomplete or invalid. Check the original request before trying again.",
    );

const finishReasons = ["stop", "length", "content_filter"];

/**
 * Reads a chat completion event stream for `requestId`. Calls `onText` with the reply so
 * far each time text arrives. Resolves only after a completed Faraday receipt, a finish
 * reason and the terminal `[DONE]` event; anything else rejects without echoing the
 * stream. `current` turning false (the connection changed) discards the reply. Never
 * reconnects: a new request is an explicit, separately charged action.
 */
export async function readInferenceStream(
    response: Response,
    requestId: string,
    model: string,
    onText: (text: string) => void,
    current: () => boolean,
): Promise<StreamedReply> {
    if (
        !response.headers
            .get("Content-Type")
            ?.startsWith("text/event-stream") ||
        response.headers.get("X-Faraday-Request-ID") !== requestId ||
        !response.body
    )
        throw invalid();
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let line = "";
    let data: string[] = [];
    let eventChars = 0;
    let textChars = 0;
    let skipLf = false;
    let bytes = 0;
    let text = "";
    let finish: string | null = null;
    let record: InferenceRequestRecord | null = null;
    let done = false;

    function event() {
        if (!data.length) return;
        const raw = data.join("\n");
        data = [];
        eventChars = 0;
        if (raw === "[DONE]") {
            if (!finish || !record || record.status !== "completed")
                throw invalid();
            done = true;
            return;
        }
        let value: Record<string, unknown>;
        try {
            value = JSON.parse(raw);
        } catch {
            throw invalid();
        }
        if (!value || typeof value !== "object") throw invalid();
        if (value.error)
            throw new Error(
                "The model stream did not finish. Partial text is not a completed reply; inspect the request before another attempt.",
            );
        const choices = value.choices;
        if (
            value.id !== requestId ||
            value.model !== model ||
            value.object !== "chat.completion.chunk" ||
            !Array.isArray(choices) ||
            choices.length > 1
        )
            throw invalid();
        const receipt = value.faraday as InferenceRequestRecord | undefined;
        if (receipt) {
            if (
                record ||
                receipt.id !== requestId ||
                receipt.streaming !== true
            )
                throw invalid();
            record = receipt;
        }
        if (!choices.length) {
            if (!finish || !("usage" in value)) throw invalid();
            return;
        }
        const choice = choices[0] as {
            index?: unknown;
            delta?: Record<string, unknown>;
            finish_reason?: unknown;
        } | null;
        const delta = choice?.delta;
        if (
            choice?.index !== 0 ||
            finish ||
            !delta ||
            typeof delta !== "object" ||
            (delta.role && delta.role !== "assistant") ||
            delta.tool_calls ||
            delta.function_call
        )
            throw invalid();
        if (delta.content != null) {
            if (typeof delta.content !== "string") throw invalid();
            textChars += [...delta.content].length;
            if (textChars > 128000) throw invalid();
            text += delta.content;
            if (delta.content) onText(text);
        }
        if (choice.finish_reason != null) {
            if (
                typeof choice.finish_reason !== "string" ||
                !finishReasons.includes(choice.finish_reason)
            )
                throw invalid();
            finish = choice.finish_reason;
        }
    }

    try {
        while (!done) {
            const chunk = await reader.read();
            if (!current())
                throw new Error(
                    "The connection changed. This reply was discarded.",
                );
            if (chunk.done) throw invalid();
            bytes += chunk.value.byteLength;
            if (bytes > 8 * 1024 * 1024) throw invalid();
            let decoded: string;
            try {
                decoded = decoder.decode(chunk.value, { stream: true });
            } catch {
                throw invalid();
            }
            for (const char of decoded) {
                if (done) break;
                if (skipLf && char === "\n") {
                    skipLf = false;
                    continue;
                }
                skipLf = false;
                if (char !== "\r" && char !== "\n") {
                    line += char;
                    if (line.length > 262144) throw invalid();
                    continue;
                }
                skipLf = char === "\r";
                if (!line) event();
                else if (line.startsWith("data:")) {
                    const value = line.slice(5).replace(/^ /, "");
                    eventChars += value.length + 1;
                    if (eventChars > 262144) throw invalid();
                    data.push(value);
                }
                line = "";
            }
        }
        return { message: { role: "assistant", content: text }, record };
    } finally {
        try {
            await reader.cancel();
        } catch {
            // The stream may already be closed or errored.
        }
        reader.releaseLock();
    }
}
