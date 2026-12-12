/** The company identity behind the browser's cookie session, from `/v1/session`. */
export interface CompanySession {
    method: "cloudflare_access";
    email: string;
    tenant: string;
    role: "operator";
    /** Seconds since the epoch. */
    expires_at: number;
}

export function isCompanySession(value: unknown): value is CompanySession {
    const session = (value && typeof value === "object" ? value : {}) as Record<
        string,
        unknown
    >;
    return (
        session.method === "cloudflare_access" &&
        typeof session.email === "string" &&
        typeof session.tenant === "string" &&
        session.role === "operator" &&
        Number.isSafeInteger(session.expires_at)
    );
}
