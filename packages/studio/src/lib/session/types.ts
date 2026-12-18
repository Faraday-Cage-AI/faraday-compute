/** The company identity behind the browser's cookie session, from `/v1/session`. */
export interface CompanySession {
    method: "cloudflare_access" | "cognito";
    email: string;
    tenant: string;
    /** A member may only use the chat page; Studio sends them there. */
    role: "operator" | "member" | "chooser";
    /** Seconds since the epoch. */
    expires_at: number;
}

export function isCompanySession(value: unknown): value is CompanySession {
    const session = (value && typeof value === "object" ? value : {}) as Record<
        string,
        unknown
    >;
    return (
        (session.method === "cloudflare_access" ||
            session.method === "cognito") &&
        typeof session.email === "string" &&
        typeof session.tenant === "string" &&
        (session.role === "operator" ||
            session.role === "member" ||
            session.role === "chooser") &&
        Number.isSafeInteger(session.expires_at)
    );
}
