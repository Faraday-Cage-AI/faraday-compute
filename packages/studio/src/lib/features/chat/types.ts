/** One model a member grant may call, from `/v1/inference/credentials/self`. */
export interface ChatContract {
    endpoint: string;
    model: string;
    revision: string;
    destination: string;
    data_policy_ref: string;
    recording: {
        mode: string;
        fields: string[];
        retention_days: number | null;
    };
    reserve_per_request_usd: string | number;
}

/** The signed-in member's own grant. */
export interface ChatGrant {
    id: string;
    name?: string;
    status: string;
    expires_at: string;
    contracts: ChatContract[];
    max_input_chars: number;
    requests_remaining: number;
    available_usd: string | number;
}

/** The `faraday` receipt of a chat completion or a request read. */
export interface ChatReceipt {
    id: string;
    status?: string;
    elapsed_ms?: number | null;
}

export interface ChatTurn {
    key: string;
    question: string;
    model: string;
    reply: string;
    /** Elapsed time and receipt id. */
    receipt: Pick<ChatReceipt, "id" | "elapsed_ms">;
}
