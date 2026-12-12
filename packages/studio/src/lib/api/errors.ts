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
    notAccepted?: boolean;
}

export class ApiError extends Error {
    status?: number;
    fields: ValidationIssue[];
    requestId?: string;
    comparisonAdmission?: unknown;
    /** A read that failed in transit or with a 5xx, so retrying it is safe. */
    retryableRead: boolean;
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
