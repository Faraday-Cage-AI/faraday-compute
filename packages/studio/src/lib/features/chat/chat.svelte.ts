import {
    MemberRequestError,
    memberClient,
    type MemberClient,
} from "#lib/api/member.ts";
import { globalTimers, type Timers } from "#lib/polling/registry.ts";
import { isCompanySession } from "#lib/session/types.ts";
import { accessEnds, usd } from "./format.ts";
import type { ChatGrant, ChatReceipt, ChatTurn } from "./types.ts";

export interface ChatEnvironment {
    client: MemberClient;
    timers: Timers;
    now(): number;
    /** A new idempotency key for one chat request. */
    uuid(): string;
}

export function browserChatEnvironment(): ChatEnvironment {
    return {
        client: memberClient(),
        timers: globalTimers,
        now: () => Date.now(),
        uuid: () => crypto.randomUUID(),
    };
}

export const chatMessages = {
    checking: "Checking access…",
    noAccess: "Use a company account with chat access.",
    unavailable:
        "Could not open chat. Check your company sign-in and model access.",
    sessionEnded: "Your session ended. Reopen Studio.",
    accessChanged: "Your access changed. Reopen Studio.",
    pageHidden: "Reopen Studio to continue.",
    blocked: "This model needs a larger allowance or a new grant.",
    waiting: "Waiting for a reply…",
    unconfirmedAccess:
        "Could not confirm access. Reopen Studio or ask your operator to check the request.",
    unknownOutcome:
        "No reply received. Check the request before sending again.",
    statusUnavailable:
        "Status unavailable. Ask your operator to check the request before retrying.",
    busy: "The model is busy or a limit was reached. Try again later.",
    tooLong: "Shorten your message and try again.",
} as const;

export const requestState = (status: string) =>
    "Request " + status + ". The reply cannot be replayed.";

// Browsers execute a longer delay immediately.
const maxTimerDelay = 2147483647;

class AccessChanged extends Error {}

function statusOf(error: unknown): number | undefined {
    return error instanceof MemberRequestError ? error.status : undefined;
}

const record = (value: unknown): Record<string, unknown> =>
    value && typeof value === "object"
        ? (value as Record<string, unknown>)
        : {};

function validGrant(value: unknown): value is ChatGrant {
    const grant = record(value);
    return (
        typeof grant.id === "string" &&
        grant.id !== "" &&
        Array.isArray(grant.contracts) &&
        grant.contracts.every(
            (contract) =>
                typeof record(contract).endpoint === "string" &&
                typeof record(record(contract).recording).mode === "string",
        )
    );
}

function replyOf(
    result: unknown,
    id: string,
): { reply: string; receipt: ChatReceipt } {
    const body = record(result);
    const receipt = record(body.faraday);
    if (receipt.id !== id) throw new Error("Unexpected receipt");
    const choices = Array.isArray(body.choices) ? body.choices : [];
    const content = record(record(choices[0]).message).content;
    if (typeof content !== "string") throw new Error("Unexpected reply");
    return { reply: content, receipt: receipt as unknown as ChatReceipt };
}

/**
 * The company member chat. Prompts and replies live only in this object; closing it
 * clears them. A chat request is sent once and never replayed.
 */
export class Chat {
    readonly #env: ChatEnvironment;
    #expiry: unknown;
    #turns = 0;

    phase = $state<"checking" | "open" | "closed">("checking");
    /** Why the chat is not open. */
    message = $state<string>(chatMessages.checking);
    email = $state("");
    grant = $state.raw<ChatGrant | null>(null);
    model = $state("");
    input = $state("");
    pending = $state(false);
    /** The request id of a send whose outcome is unknown. */
    unknown = $state<string | null>(null);
    /** Support reference retained after checking a request, even once it is no longer pending. */
    reference = $state<string | null>(null);
    checkingRequest = $state(false);
    status = $state("");
    turns = $state<ChatTurn[]>([]);

    readonly contract = $derived(
        this.grant?.contracts.find(
            (contract) => contract.endpoint === this.model,
        ),
    );
    readonly blocked = $derived.by(() => {
        const grant = this.grant;
        const contract = this.contract;
        return (
            !grant ||
            !contract ||
            grant.status !== "active" ||
            Number(grant.available_usd) <
                Number(contract.reserve_per_request_usd)
        );
    });
    readonly canSend = $derived(
        this.phase === "open" &&
            !this.pending &&
            !this.unknown &&
            !this.blocked &&
            this.input.trim() !== "",
    );
    readonly policy = $derived(
        this.contract
            ? `${usd(this.contract.reserve_per_request_usd)} reserved per request · Recording ${this.contract.recording.mode}`
            : "",
    );
    readonly destination = $derived.by(() => {
        const contract = this.contract;
        if (!contract) return "";
        const { recording } = contract;
        return [
            contract.model,
            contract.revision,
            contract.destination,
            contract.data_policy_ref,
            ...(recording.fields ?? []),
            recording.retention_days
                ? `${recording.retention_days} days retention`
                : "",
        ]
            .filter(Boolean)
            .join(" · ");
    });
    readonly expiry = $derived(
        this.grant ? accessEnds(this.grant.expires_at) : "",
    );
    readonly remaining = $derived(
        this.grant ? `${this.grant.requests_remaining} requests left` : "",
    );
    readonly allowance = $derived(
        this.grant ? `${usd(this.grant.available_usd)} available` : "",
    );

    constructor(env: ChatEnvironment) {
        this.#env = env;
    }

    get closed(): boolean {
        return this.phase === "closed";
    }

    /** Ends the chat for good, clearing prompts, replies and the grant. */
    close(message: string, reference: string | null = null): void {
        this.reference = reference;
        this.#env.timers.clearTimeout(this.#expiry);
        this.#expiry = undefined;
        this.phase = "closed";
        this.message = message;
        this.turns = [];
        this.input = "";
        this.email = "";
        this.grant = null;
        this.unknown = null;
        this.status = "";
    }

    async open(): Promise<void> {
        try {
            const session = await this.#env.client.read("/v1/session");
            if (this.closed) return;
            const remaining = isCompanySession(session)
                ? session.expires_at * 1000 - this.#env.now()
                : 0;
            if (
                !isCompanySession(session) ||
                session.role !== "member" ||
                !(remaining > 0)
            ) {
                this.close(chatMessages.noAccess);
                return;
            }
            this.#expiry = this.#env.timers.setTimeout(
                () => this.close(chatMessages.sessionEnded),
                Math.min(remaining, maxTimerDelay),
            );
            await this.#refresh();
            if (this.closed) return;
            this.email = session.email;
            this.message = "";
            this.phase = "open";
        } catch {
            if (!this.closed) this.close(chatMessages.unavailable);
        }
    }

    /** Reads the grant again. Throws when it fails or names a different grant. */
    async #refresh(): Promise<void> {
        const current = await this.#env.client.read(
            "/v1/inference/credentials/self",
        );
        if (this.closed) return;
        if (!validGrant(current)) throw new Error("Unexpected grant");
        if (this.grant && current.id !== this.grant.id)
            throw new AccessChanged("Access changed");
        this.grant = current;
        if (!current.contracts.some((c) => c.endpoint === this.model))
            this.model = current.contracts[0]?.endpoint ?? "";
    }

    async #confirm(id: string): Promise<void> {
        try {
            await this.#refresh();
        } catch {
            if (!this.closed) this.close(chatMessages.unconfirmedAccess, id);
        }
    }

    async send(): Promise<void> {
        const grant = this.grant;
        if (!this.canSend || !grant) return;
        const id = this.#env.uuid();
        const question = this.input;
        const model = this.model;
        this.pending = true;
        this.reference = null;
        this.status = chatMessages.waiting;
        try {
            const result = await this.#env.client.post(
                "/v1/chat/completions",
                { model, messages: [{ role: "user", content: question }] },
                {
                    "Content-Type": "application/json",
                    "X-Faraday-CSRF": "1",
                    "X-Faraday-Member": grant.id,
                    "X-Faraday-Queue-Seconds": "15",
                    "Idempotency-Key": id,
                },
            );
            if (this.closed) return;
            const { reply, receipt } = replyOf(result, id);
            this.turns.push({
                key: `turn-${++this.#turns}`,
                question,
                model,
                reply,
                receipt: { id: receipt.id, elapsed_ms: receipt.elapsed_ms },
            });
            this.input = "";
            this.status = "";
        } catch (error) {
            if (this.closed) return;
            const status = statusOf(error);
            if (status === 401 || status === 403) {
                this.close(chatMessages.accessChanged);
                return;
            }
            if (status === 429) this.status = chatMessages.busy;
            else if (status === 413 || status === 422)
                this.status = chatMessages.tooLong;
            else {
                this.unknown = id;
                this.reference = id;
                this.status = chatMessages.unknownOutcome;
            }
        } finally {
            this.pending = false;
        }
        if (!this.closed) await this.#confirm(id);
    }

    /** Reads the saved status of the unknown request. It never sends the message again. */
    async check(): Promise<void> {
        const id = this.unknown;
        if (!id || this.closed || this.checkingRequest) return;
        this.checkingRequest = true;
        try {
            const receipt = record(
                await this.#env.client.read(
                    `/v1/inference/requests/${encodeURIComponent(id)}`,
                ),
            );
            if (this.closed || receipt.id !== id) return;
            const status = String(receipt.status);
            this.status = requestState(status);
            if (status === "completed" || status === "failed") {
                this.unknown = null;
                this.input = "";
                await this.#confirm(id);
            }
        } catch (error) {
            if (this.closed) return;
            const status = statusOf(error);
            if (status === 401 || status === 403)
                this.close(chatMessages.accessChanged);
            else this.status = chatMessages.statusUnavailable;
        } finally {
            this.checkingRequest = false;
        }
    }

    clear(): void {
        if (this.pending) return;
        this.turns = [];
    }
}
