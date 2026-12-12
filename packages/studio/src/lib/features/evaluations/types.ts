export interface EvaluationReport {
    id?: string;
    capability_id?: string;
    created_at?: string;
    /** Model endpoints compared, by name. */
    targets?: Record<string, unknown>;
    /** Where the test cases came from, such as "customer" or "synthetic". */
    evidence_kind?: string;
    /** How the models were reached: "http", or "fixture" for a simulated run. */
    transport?: string;
    gate_passed?: boolean;
    activation_eligible?: boolean;
    [key: string]: unknown;
}

export interface LoadTest {
    [key: string]: unknown;
}

export interface DecisionPolicy {
    [key: string]: unknown;
}

export interface Scorecard {
    [key: string]: unknown;
}
