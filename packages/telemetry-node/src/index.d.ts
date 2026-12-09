export interface SourcePolicy {
  tenant: string; project: string; principals: string[];
  allowed_uses: ('reference' | 'training' | 'evaluation')[];
  rights_ref: string; approved_by: string;
}
export interface CapturePolicy {
  project: string; workflow: string; evidence_kind: 'synthetic' | 'customer';
  source_kind?: 'application' | 'erp' | 'code' | 'inference'; source_ref: string;
  code_revision?: string | null; model?: string | null; release?: string | null;
  consent?: { policy: SourcePolicy; fields: ('input' | 'output' | 'calls' | 'outcomes')[];
    retention_days: number; redaction_ref: string } | null;
}
export interface SpanSelection {
  instrumentation_scope: string; span_names: string[];
  input_attribute?: string | null; output_attribute?: string | null;
}
export interface SpanContext { traceId: string; spanId: string; traceFlags: number }
/** Structural subset of an ended OpenTelemetry ReadableSpan; no raw events/resources required. */
export interface CaptureSpan {
  name: string; instrumentationScope: { name: string }; spanContext(): SpanContext;
  parentSpanContext?: SpanContext; startTime: readonly [number, number];
  endTime: readonly [number, number]; ended: boolean; status: { code: number };
  attributes?: Readonly<Record<string, unknown>>;
}
export interface ExporterOptions {
  baseUrl: string; capture: CapturePolicy; selection: SpanSelection; tokenEnv?: string;
  exportTimeoutMillis?: number; socketTimeoutMillis?: number; maxAttempts?: number;
  accessClientIdEnv?: string; accessClientSecretEnv?: string;
}
export interface TraceAccessReceipt {
  kind: 'faraday_trace_access'; version: 1; credential_id: string; policy_sha256: string;
  checked_at: string; expires_at: string; records_remaining: number;
  records_per_minute: number; minute_remaining: number; retry_after_seconds: number;
}
export interface TraceConnectionResult {
  ready: boolean;
  code: 'ready' | 'invalid_configuration' | 'redirected' | 'not_authorized' | 'not_supported' |
    'temporarily_unavailable' | 'invalid_response' | 'network_error' | 'policy_mismatch' |
    'exhausted' | 'rate_limited';
  message: string; access?: TraceAccessReceipt;
}
/** Check once from the service host. Does not capture data or reserve capacity. */
export function checkTraceConnection(options: {
  baseUrl: string; capture: CapturePolicy; tokenEnv?: string; timeoutMillis?: number;
  accessClientIdEnv?: string; accessClientSecretEnv?: string;
}): Promise<TraceConnectionResult>;
export interface ExporterStats {
  seen: number; filtered: number; invalid: number; selected: number; content_omitted: number;
  delivered: number; delivery_failed: number; retry_requests: number; timed_out: number;
  rejected_batches: number; active_batches: number; retained_records: number; retained_bytes: number;
  closed: boolean;
}
export class FaradaySpanExporter {
  constructor(options: ExporterOptions);
  export(spans: CaptureSpan[], resultCallback: (result: { code: 0 | 1; error?: Error }) => void): void;
  forceFlush(options?: { timeoutMillis?: number }): Promise<void>;
  shutdown(): Promise<void>;
  stats(): ExporterStats;
}
