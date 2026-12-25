export interface ValidationIssue {
    loc: (string | number)[];
    msg: string;
    type?: string;
}

export interface ApiErrorInit {
    status?: number;
    fields?: ValidationIssue[];
    requestId?: string;
    comparisonAdmission?: unknown;
    retryableRead?: boolean;
    retryAfterMs?: number | null;
    notAccepted?: boolean;
}

export class ApiError extends Error {
    status?: number;
    fields: ValidationIssue[];
    requestId?: string;
    comparisonAdmission?: unknown;
    /** A failed read that can be retried, including a rate limit with an explicit wait. */
    retryableRead: boolean;
    /** Missing on ordinary failures. Null means the header cannot safely be timed. */
    retryAfterMs?: number | null;
    /** The server reported that it did not start this request, so nothing changed. */
    notAccepted: boolean;

    constructor(message: string, init: ApiErrorInit = {}) {
        super(message);
        this.name = "ApiError";
        this.status = init.status;
        this.fields = init.fields ?? [];
        this.requestId = init.requestId;
        this.comparisonAdmission = init.comparisonAdmission;
        this.retryableRead = init.retryableRead ?? false;
        this.retryAfterMs = init.retryAfterMs;
        this.notAccepted = init.notAccepted ?? false;
    }
}

export function transportError(read: boolean): ApiError {
    return new ApiError(
        read
            ? "Could not reach this instance. Check the connection and try again."
            : "The request did not finish. Its outcome is unknown; refresh and inspect the record before retrying.",
        { retryableRead: read },
    );
}

/** Whether an error of any kind marks a read that can safely be retried. */
export function isRetryableRead(error: unknown): boolean {
    return (
        typeof error === "object" &&
        error !== null &&
        "retryableRead" in error &&
        Boolean(error.retryableRead)
    );
}

/** Never guess at dates, conflicting headers, or an unbounded gateway wait. */
export function retryAfterMs(response: Response): number | null | undefined {
    const seconds = response.headers.get("Retry-After");
    if (seconds === null) return undefined;
    if (!/^[0-9]{1,2}$/.test(seconds) || Number(seconds) > 60) return null;
    return Number(seconds) * 1000;
}

/** Respect both the local backoff and the server minimum. Bound cumulative waits. */
export function nextReadDelay(
    error: unknown,
    backoff: number | undefined,
    waitedMs: number,
): number | undefined {
    if (!isRetryableRead(error) || backoff === undefined) return undefined;
    const minimum = error instanceof ApiError ? error.retryAfterMs : undefined;
    if (minimum === null) return undefined;
    const delay = Math.max(backoff, minimum ?? 0);
    return waitedMs + delay <= 90000 ? delay : undefined;
}
