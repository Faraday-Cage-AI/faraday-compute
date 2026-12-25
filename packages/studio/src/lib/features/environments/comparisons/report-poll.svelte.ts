import { nextReadDelay } from "#lib/api/errors.ts";
import { refreshEnvironmentWorker } from "#lib/features/environments/list/worker.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    environmentLiveStatus,
    environmentRunActive,
    reportPaused,
    reportRetrying,
    stopUnknown,
} from "./messages.ts";
import type { ComparisonReport } from "./types.ts";

export const reportPollKey = "environments.report";
/** Milliseconds between reads while a run is queued, running or stopping. */
export const reportPollDelay = 1000;
/** Waits before each retry of an interrupted read; after the last one updates pause. */
export const reportRetryDelays = [2000, 5000, 15000, 30000] as const;

export const reportPath = (id: string) =>
    `/v1/environments/reports/${encodeURIComponent(id)}`;

// The view whose poll holds `reportPollKey`, so a closed view cannot stop a newer one's.
const owners = new WeakMap<Studio, ReportView>();

/** Puts `report` among the loaded comparison reports, replacing an older copy. */
export function upsertEnvironmentReport(
    studio: Studio,
    report: ComparisonReport,
): void {
    const index = studio.environmentReports.findIndex(
        (item) => item.id === report.id,
    );
    if (index < 0) studio.environmentReports.unshift(report);
    else studio.environmentReports[index] = report;
}

/**
 * One open comparison report: the saved run, its live status line and the stop request.
 * While the run is active it is read again every second. An interrupted read is retried
 * on `reportRetryDelays` and keeps the last saved result; a success resets the count.
 * Every result is dropped once the view closed, another detail opened or the connection
 * changed, and a read that started before a stop request never replaces its response.
 */
export class ReportView {
    report = $state.raw<ComparisonReport | null>(null);
    /** The live line: progress, or why updates are interrupted or paused. */
    status = $state("");
    /** Whether `status` reports an interrupted or paused update. */
    warning = $state(false);
    stopping = $state(false);
    /** Why the first read failed. */
    error = $state("");

    readonly id: string;
    readonly #studio: Studio;
    readonly #key: string;
    readonly #epoch: number;
    #version = 0;
    #readFailures = 0;
    #waitedMs = 0;
    #polling = false;
    #closed = false;

    constructor(studio: Studio, id: string, key = `environment-report:${id}`) {
        this.#studio = studio;
        this.id = id;
        this.#key = key;
        this.#epoch = studio.epoch;
    }

    get readFailures(): number {
        return this.#readFailures;
    }

    get active(): boolean {
        return environmentRunActive(this.report);
    }

    /** Whether this view is still the open report, in the same connection. */
    current(): boolean {
        const studio = this.#studio;
        return (
            !this.#closed &&
            this.#epoch === studio.epoch &&
            studio.connected &&
            studio.detail?.key === this.#key
        );
    }

    /** Reads the report and follows it while it is active. */
    async open(): Promise<void> {
        try {
            const report = await this.#studio.api<ComparisonReport>(
                reportPath(this.id),
            );
            if (!this.current()) return;
            this.error = "";
            this.#update(report);
            if (this.active) this.#schedule(reportPollDelay);
        } catch (error) {
            if (this.current())
                this.error =
                    error instanceof Error ? error.message : String(error);
        }
    }

    /** One read of the saved report. Does nothing while another read is in flight. */
    async poll(): Promise<void> {
        if (!this.current() || this.#polling) return;
        this.#polling = true;
        const version = this.#version;
        try {
            const report = await this.#studio.api<ComparisonReport>(
                reportPath(this.id),
            );
            if (!this.current()) return;
            this.#readFailures = 0;
            this.#waitedMs = 0;
            // A stop response takes precedence over an older in-flight read.
            if (version === this.#version) this.#update(report);
            if (this.active) this.#schedule(reportPollDelay);
        } catch (error) {
            if (!this.current()) return;
            this.warning = true;
            const delay = nextReadDelay(
                error,
                reportRetryDelays[this.#readFailures++],
                this.#waitedMs,
            );
            if (delay !== undefined) {
                this.#waitedMs += delay;
                this.status = reportRetrying(delay / 1000);
                this.#schedule(delay);
            } else {
                this.status = reportPaused;
            }
        } finally {
            this.#polling = false;
        }
    }

    /** Asks the run to stop after its current request. Rejects when the outcome is unknown. */
    async stop(): Promise<void> {
        const report = this.report;
        if (
            !this.current() ||
            this.stopping ||
            report?.execution?.state === "stopping" ||
            !environmentRunActive(report)
        )
            return;
        this.stopping = true;
        this.#version++;
        const studio = this.#studio;
        try {
            const next = await studio.post<ComparisonReport>(
                `${reportPath(this.id)}/stop`,
            );
            if (!this.current()) return;
            this.stopping = false;
            this.#update(next);
            if (
                environmentRunActive(next) &&
                !this.#polling &&
                !(
                    owners.get(studio) === this &&
                    studio.polls.has(reportPollKey)
                )
            )
                this.#schedule(reportPollDelay);
        } catch (error) {
            if (this.current()) {
                this.stopping = false;
                this.status = stopUnknown;
            }
            throw error;
        }
    }

    /** Stops following the report. Later reads and responses are dropped. */
    dispose(): void {
        this.#closed = true;
        if (owners.get(this.#studio) === this) {
            owners.delete(this.#studio);
            this.#studio.polls.stop(reportPollKey);
        }
    }

    #schedule(delay: number): void {
        if (!this.current()) return;
        owners.set(this.#studio, this);
        this.#studio.polls.start(reportPollKey, {
            scope: "detail",
            delay,
            run: async (tick) => {
                if (tick.active) await this.poll();
                return null;
            },
        });
    }

    #update(report: ComparisonReport): void {
        if (!this.current()) return;
        const wasActive = environmentRunActive(this.report);
        this.report = report;
        this.status = environmentLiveStatus(report);
        this.warning = false;
        upsertEnvironmentReport(this.#studio, report);
        if (!environmentRunActive(report) && wasActive)
            void refreshEnvironmentWorker(this.#studio);
    }
}
