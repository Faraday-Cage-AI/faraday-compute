import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    orderPrompt,
    orderTestDigest,
} from "../environments/workflow/sample-orders.ts";
import type { ManagedRun } from "./types.ts";
import { managedSessionWarm } from "./managed.ts";

export function orderEndpoint(run: ManagedRun, now = Date.now()) {
    const p = run.progress,
        ev = p?.evaluation,
        model = p?.endpoint?.model;
    if (
        !managedSessionWarm(run, now) ||
        run.request?.source?.kind !== "environments" ||
        p?.training?.evidence_kind !== "synthetic" ||
        ev?.dataset_sha256 !== orderTestDigest ||
        ev.execution_contract?.engine !== "harbor" ||
        !ev.gate_passed ||
        !model ||
        model !== "managed-" + run.id.replaceAll("-", "") ||
        ev.model !== model
    )
        return;
    return model;
}

type Reply = {
    id: string;
    model: string;
    choices: { finish_reason: string; message: { content: string } }[];
    faraday: { id: string; endpoint: string; status: string };
};
type Message = { role: "user" | "assistant"; content: string };
export type OrderStatus = "hold" | "release";

export async function checkOrder(
    api: Studio["api"],
    run: ManagedRun,
    order: string,
    status: OrderStatus,
    current: () => boolean,
    onLookup: () => void,
) {
    const model = orderEndpoint(run);
    if (!model || !current())
        throw new Error("This model is no longer serving.");
    const ready = await api<{
        action: string;
        run_id: string;
        serving?: {
            available: boolean;
            model: string;
            session_id: string;
            requests_remaining: number;
            max_output_tokens: number;
        };
    }>(
        "/v1/managed-runs/" +
            encodeURIComponent(run.id) +
            "/serve?serving_seconds=900&serving_requests=2&prefer_warm=true",
    );
    const s = ready.serving;
    if (
        ready.action !== "reuse" ||
        ready.run_id !== run.id ||
        !s?.available ||
        s.session_id !== run.id ||
        s.model !== model ||
        !(s.requests_remaining >= 2) ||
        !(s.max_output_tokens >= 48)
    )
        throw new Error(
            "This check needs two requests on the active GPU. No new session was started.",
        );
    const messages: Message[] = [{ role: "user", content: orderPrompt(order) }];
    const receipts: string[] = [];
    const start = performance.now();
    async function complete() {
        if (!current() || !orderEndpoint(run))
            throw new Error("The session changed. Check request history.");
        const id = crypto.randomUUID();
        const reply = await api<Reply>("/v1/chat/completions", {
            method: "POST",
            headers: { "Idempotency-Key": id, "X-Faraday-Queue-Seconds": "15" },
            body: JSON.stringify({
                model,
                messages,
                max_tokens: 48,
                stream: false,
            }),
            timeoutMs: 95000,
        });
        const choice = reply.choices?.[0];
        if (
            !current() ||
            reply.id !== id ||
            reply.model !== model ||
            reply.faraday?.id !== id ||
            reply.faraday.endpoint !== model ||
            reply.faraday.status !== "completed" ||
            choice?.finish_reason !== "stop"
        )
            throw new Error(
                "The response could not be verified. Check request history.",
            );
        receipts.push(id);
        const content = choice.message.content;
        if (typeof content === "string" && content.length <= 65536) {
            try {
                const value: unknown = JSON.parse(content);
                if (value && typeof value === "object" && !Array.isArray(value))
                    return value as Record<string, unknown>;
            } catch {
                /* Report malformed model output without reflecting it into the page. */
            }
        }
        throw new Error("The model did not return a complete JSON action.");
    }
    const action = await complete();
    if (
        action.tool !== "erp.current_order" ||
        JSON.stringify(action.arguments) !== "{}" ||
        Object.keys(action).length !== 2
    )
        throw new Error(
            "The model did not request the order lookup. No result was supplied.",
        );
    onLookup();
    messages.push(
        {
            role: "assistant",
            content: '{"arguments":{},"tool":"erp.current_order"}',
        },
        {
            role: "user",
            content: "Recorded tool result: " + JSON.stringify({ status }),
        },
    );
    const answer = await complete();
    if (
        Object.keys(answer).length !== 1 ||
        typeof answer.final !== "string" ||
        !answer.final.trim()
    )
        throw new Error("The model did not return an order status.");
    return {
        order,
        status,
        answer: answer.final,
        passed: answer.final.trim() === status,
        receipts,
        elapsed: performance.now() - start,
    };
}
