import { checkpointLink } from "#lib/features/models/sharing.ts";
import { tick } from "svelte";
import { SvelteURLSearchParams } from "svelte/reactivity";
import { currentWorkspace, rememberWorkspace } from "#lib/storage.ts";
import { startSnapshot } from "#lib/api/snapshot.ts";
import { defaultFetch } from "#lib/api/fetch.ts";
import { api, type ApiOptions } from "#lib/api/request.ts";
import { json } from "#lib/format/index.ts";
import type { Workspace } from "#lib/features/data/types.ts";
import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import type { OpenApiDocument } from "#lib/features/developer/types.ts";
import type {
    EnvironmentReport,
    EnvironmentWorker,
    Environments,
} from "#lib/features/environments/types.ts";
import type {
    DecisionPolicy,
    EvaluationReport,
    LoadTest,
    Scorecard,
} from "#lib/features/evaluations/types.ts";
import type {
    InferenceAliases,
    InferenceEndpoint,
    InferenceRequestRecord,
} from "#lib/features/inference/types.ts";
import { refreshModelInventory } from "#lib/features/models/inventory.ts";
import type { Plan } from "#lib/features/plans/types.ts";
import type { Capability, Correction } from "#lib/features/reviews/types.ts";
import {
    refreshTraceData,
    traceRetentionRequest,
} from "#lib/features/traces/data.ts";
import {
    applyTraceRead,
    beginTraceRead,
    currentTraceRead,
    stopTraceWatch,
    tracePageChanged,
} from "#lib/features/traces/live.ts";
import {
    readTrainingOverview,
    stopManagedPolling,
} from "#lib/features/training/managed.ts";
import { readTrainingRecords } from "#lib/features/training/records.ts";
import type { TrainingDrafts } from "#lib/features/training/types.ts";
import { globalTimers, PollRegistry } from "#lib/polling/registry.ts";
import { CompanySessionMachine } from "#lib/session/company.ts";
import type { GateActionName } from "#lib/session/gate.ts";
import type { CompanySession } from "#lib/session/types.ts";
import { freshRecords } from "./records.ts";
import type {
    Detail,
    FormRequest,
    Notice,
    PageId,
    StudioEnvironment,
} from "./types.ts";

const workspaceIdPattern = /^(home|ws-[a-f0-9]{16})$/;

function saveFile(blob: Blob, filename: string): void {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    // Revoking the URL at once can cancel the download before the browser reads it.
    setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function browserEnvironment(): StudioEnvironment {
    return {
        fetch: defaultFetch,
        reload: () => location.reload(),
        assign: (url) => location.assign(url),
        replace: (url) => location.replace(url),
        online: () =>
            typeof navigator === "undefined" || navigator.onLine !== false,
        save: saveFile,
        timers: globalTimers,
    };
}

const accountPage = (page: PageId) => page === "billing" || page === "budgets";

const errorMessage = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/**
 * Studio's connection, company session and loaded records. Pages read these fields and
 * call these methods; the token stays in memory only.
 */
export class Studio {
    readonly env: StudioEnvironment;
    readonly polls: PollRegistry;
    readonly #company: CompanySessionMachine;
    readonly #initial = freshRecords();
    // Not a SvelteMap: values are read once, outside $derived, and are $state proxies
    // themselves. Pages remount after a disconnect, so nothing keeps a cleared value.
    // eslint-disable-next-line svelte/prefer-svelte-reactivity
    readonly #connectionState = new Map<string, object>();
    #viewGeneration = 0;
    #noticeTimer: unknown;

    workspaceId = $state("home");
    invitation = $state("");
    workspaceMenu = $state(false);
    // Keep the layout across navigation without persisting workspace data.
    workspaceList = $state(false);
    token = $state("");
    session = $state<CompanySession | null>(null);
    checkingSession = $state(true);
    reopeningSession = $state(false);
    sessionIssue = $state("");
    connectionIssue = $state("");
    invalidLink = $state(false);
    /** Increments whenever the connection changes, so older responses are discarded. */
    epoch = $state(0);
    page = $state<PageId>("overview");
    workspace = $state(this.#initial.workspace);
    // A signed-in account link needs only the workspace identity and permission.
    accountOnly = $state(false);
    plans = $state(this.#initial.plans);
    trainingDrafts = $state(this.#initial.trainingDrafts);
    managed = $state(this.#initial.managed);
    trainingRecords = $state(this.#initial.trainingRecords);
    modelInventory = $state(this.#initial.modelInventory);
    corrections = $state(this.#initial.corrections);
    capabilities = $state(this.#initial.capabilities);
    reports = $state(this.#initial.reports);
    loadTests = $state(this.#initial.loadTests);
    policies = $state(this.#initial.policies);
    scorecards = $state(this.#initial.scorecards);
    profiles = $state(this.#initial.profiles);
    endpoints = $state(this.#initial.endpoints);
    inferenceRequests = $state(this.#initial.inferenceRequests);
    inferenceAliases = $state(this.#initial.inferenceAliases);
    environments = $state(this.#initial.environments);
    environmentReports = $state(this.#initial.environmentReports);
    environmentWorker = $state(this.#initial.environmentWorker);
    environmentPreview = $state(this.#initial.environmentPreview);
    traces = $state(this.#initial.traces);
    traceDelivery = $state(this.#initial.traceDelivery);
    traceRetention = $state(this.#initial.traceRetention);
    traceLive = $state(this.#initial.traceLive);
    traceEnvironmentPreview = $state(this.#initial.traceEnvironmentPreview);
    traceCredentials = $state(this.#initial.traceCredentials);
    inference = $state(this.#initial.inference);
    providerConfiguration = $state(this.#initial.providerConfiguration);
    providerDraft = $state(this.#initial.providerDraft);
    schemas = $state(this.#initial.schemas);
    apiPaths = $state(this.#initial.apiPaths);
    apiExample = $state(this.#initial.apiExample);
    selected = $state(this.#initial.selected);
    consoleLists = $state(this.#initial.consoleLists);
    dataTab = $state("snapshots");
    reviewTab = $state("corrections");
    filter = $state(this.#initial.filter);
    updated = $state(this.#initial.updated);
    connectDialogOpen = $state(false);
    detail = $state<Detail | null>(null);
    /** The form in the shared form dialog. Set it with `openForm`. */
    form = $state.raw<FormRequest | null>(null);
    /** Requests other than GET and HEAD that have not settled. */
    writes = $state(0);
    /** Forms open in a dialog, registered with `trackForm`. */
    openForms = $state(0);
    notice = $state<Notice>({ message: "", error: false, visible: false });

    constructor(env: Partial<StudioEnvironment> = {}) {
        this.env = { ...browserEnvironment(), ...env };
        this.polls = new PollRegistry({ timers: this.env.timers });
        this.#company = new CompanySessionMachine(this, this.env);
    }

    canShowRecords(page: PageId): boolean {
        return !this.accountOnly || accountPage(page);
    }

    get connected(): boolean {
        return Boolean(this.token || this.session);
    }

    /** Changes whenever a page, detail view or form opens, or the connection ends. */
    get viewGeneration(): number {
        return this.#viewGeneration;
    }

    /** Invalidates views opened earlier and returns the new generation. */
    nextViewGeneration(): number {
        return ++this.#viewGeneration;
    }

    api<T = unknown>(path: string, options?: ApiOptions): Promise<T> {
        return api<T>(this, path, options);
    }

    post<T = unknown>(path: string, body?: unknown): Promise<T> {
        return this.api<T>(path, {
            method: "POST",
            body: body === undefined ? undefined : JSON.stringify(body),
        });
    }

    notify(message: string, error = false): void {
        const timers = this.env.timers;
        timers.clearTimeout(this.#noticeTimer);
        this.notice = { message, error, visible: true };
        this.#noticeTimer = timers.setTimeout(
            () => {
                this.notice.visible = false;
            },
            error ? 12000 : 6500,
        );
    }

    /**
     * State a feature keeps for this connection only, such as cached form choices. The
     * first call for `key` stores `create()`; disconnecting drops every value. Keys start
     * with the feature name, such as "training.draftModels". Call it when a component
     * starts or from an event handler, not inside `$derived`.
     */
    connectionState<T extends object>(key: string, create: () => T): T {
        const existing = this.#connectionState.get(key);
        if (existing) return existing as T;
        const value = $state(create());
        this.#connectionState.set(key, value);
        return value;
    }

    /** Downloads `blob` as `filename` and says so in the notice. */
    saveBlob(blob: Blob, filename: string): void {
        this.env.save(blob, filename);
        this.notify(`Export prepared: ${filename}`);
    }

    /** Downloads `value` as indented JSON. `newline` ends the file with a line break. */
    saveJson(value: unknown, filename: string, { newline = false } = {}): void {
        const text = json(value) + (newline ? "\n" : "");
        this.saveBlob(new Blob([text], { type: "application/json" }), filename);
    }

    start(): Promise<void> {
        const params = new SvelteURLSearchParams(
            typeof location === "undefined" ? "" : location.search,
        );
        if (this.page === "models") {
            const link = checkpointLink(params);
            if (link === false) {
                this.checkingSession = false;
                this.invalidLink = true;
                this.connectionIssue =
                    "Invalid checkpoint link. Ask the owner for a new link.";
                return Promise.resolve();
            }
            if (link) {
                this.workspaceId = link.workspace;
                return this.connectCompanySession();
            }
        }
        const invite = params.get("invite");
        if (invite && /^[a-f0-9]{32}$/.test(invite)) this.invitation = invite;
        this.workspaceId = this.invitation ? "home" : currentWorkspace();
        // Select the linked workspace before the session request. Even the first
        // data upload can determine which account pays for subsequent training.
        if (params.has("workspace")) {
            const ids = params.getAll("workspace");
            if (
                params.has("invite") ||
                ids.length !== 1 ||
                !workspaceIdPattern.test(ids[0])
            ) {
                this.checkingSession = false;
                this.invalidLink = true;
                this.connectionIssue =
                    "Invalid workspace link. Open Studio and choose a workspace.";
                return Promise.resolve();
            }
            this.workspaceId = ids[0];
        }
        return this.connectCompanySession();
    }

    get workspaceSwitchIssue(): string {
        return this.writes ||
            this.inference.pending ||
            this.openForms ||
            this.form
            ? "Finish the current request or form before switching."
            : "";
    }

    async switchWorkspace(id: string): Promise<void> {
        if (!workspaceIdPattern.test(id)) throw new Error("Unknown workspace.");
        if (this.workspaceSwitchIssue)
            throw new Error(this.workspaceSwitchIssue);
        const token = this.token;
        this.disconnect(false);
        // Tear down page components, old timers and cached form state before reconnecting.
        await tick();
        this.workspaceId = id;
        if (token) return this.connectWithToken(token);
        rememberWorkspace(id);
        return this.connectCompanySession();
    }

    connectCompanySession(): Promise<void> {
        // Retrying a malformed link must never open the last workspace.
        if (this.invalidLink) return Promise.resolve();
        return this.#company.connect();
    }

    expireSession(message?: string, recover = false): void {
        this.#company.expire(message, recover);
    }

    canReopenCompanySession(): boolean {
        return this.#company.canReopen();
    }

    disconnect(announce = true): void {
        this.nextViewGeneration();
        stopManagedPolling(this);
        this.inference.controller?.abort();
        stopTraceWatch(this);
        this.#company.stop();
        this.polls.stopAll();
        this.#company.clearSessionTimer();
        this.epoch++;
        this.workspaceMenu = false;
        this.workspaceId = "home";
        this.invitation = "";
        if (announce) rememberWorkspace("home");
        this.token = "";
        this.session = null;
        this.reopeningSession = false;
        this.sessionIssue = "";
        this.connectionIssue = "";
        this.accountOnly = false;
        Object.assign(this, freshRecords());
        this.#connectionState.clear();
        this.detail = null;
        this.form = null;
        this.connectDialogOpen = false;
        if (announce)
            this.notify("Disconnected. Token and loaded records cleared.");
    }

    /** Connects with an instance token. A rejected token is cleared and the error rethrown. */
    async connectWithToken(token: string): Promise<void> {
        this.#company.stop();
        this.#company.clearSessionTimer();
        this.epoch++;
        this.session = null;
        this.connectionIssue = "";
        this.sessionIssue = "";
        this.token = token;
        try {
            await this.refresh();
            this.connectDialogOpen = false;
            this.notify("Connected.");
        } catch (error) {
            this.token = "";
            throw error;
        }
    }

    async refreshWorkspace(): Promise<void> {
        if (!this.requireConnection()) return;
        try {
            await this.refresh();
            this.notify("Workspace refreshed.");
        } catch (error) {
            this.notify(errorMessage(error), true);
        }
    }

    signOut(): void {
        const cognito = this.session?.method === "cognito";
        rememberWorkspace("home");
        this.disconnect(false);
        this.env.assign(cognito ? "/sign-out" : "/cdn-cgi/access/logout");
    }

    /** True when connected. Otherwise starts the next step towards a connection. */
    requireConnection(): boolean {
        if (this.checkingSession) {
            this.notify(
                "Opening your workspace. Only saved state is being checked.",
            );
            return false;
        }
        if (this.connectionIssue && !this.workspace) {
            void this.connectCompanySession();
            return false;
        }
        if (this.connected) return true;
        if (this.sessionIssue) {
            this.env.reload();
            return false;
        }
        this.connectDialogOpen = true;
        return false;
    }

    async gateAction(action: GateActionName): Promise<void> {
        if (action === "open-studio") this.env.assign("/studio/");
        else if (action === "connect") this.requireConnection();
        else if (action === "connection-retry")
            await this.connectCompanySession();
        else if (action === "connection-reload") this.env.reload();
    }

    pageChanged(page: PageId): void {
        this.nextViewGeneration();
        stopManagedPolling(this);
        this.closeDetail();
        tracePageChanged(this);
        this.polls.stopScope("page");
        this.page = page;
        this.selected = null;
        this.filter = "";
        if (!this.canShowRecords(page)) {
            if (!this.checkingSession) void this.connectCompanySession();
            return;
        }
        if (page === "developer" && this.connected)
            refreshTraceData(this).catch(() =>
                this.notify(
                    "Trace refresh failed. Try refreshing again.",
                    true,
                ),
            );
    }

    openDetail(detail: Detail): void {
        this.nextViewGeneration();
        stopManagedPolling(this);
        this.polls.stopScope("detail");
        // The trace inbox does not update behind an open dialog.
        stopTraceWatch(this);
        this.detail = detail;
    }

    closeDetail(): void {
        this.nextViewGeneration();
        stopManagedPolling(this);
        this.polls.stopScope("detail");
        this.detail = null;
    }

    /**
     * Replaces the open detail's title and, when given, its label, such as once its record
     * has loaded. Does nothing when the detail with `key` is no longer open. The view stays
     * mounted and its params are unchanged.
     */
    retitleDetail(key: string, title: string, label?: string): void {
        const detail = this.detail;
        if (!detail || detail.key !== key) return;
        detail.title = title;
        if (label !== undefined) detail.label = label;
    }

    /**
     * Shows `request` in the shared form dialog, replacing any open form. When Studio is
     * not connected it opens nothing, starts the next step towards a connection and
     * returns false.
     */
    openForm(request: FormRequest): boolean {
        if (!this.requireConnection()) return false;
        this.nextViewGeneration();
        stopManagedPolling(this);
        // The trace inbox does not update behind an open dialog.
        stopTraceWatch(this);
        this.form = request;
        return true;
    }

    /** Closes the shared form dialog, or only `request` when it is still the open form. */
    closeForm(request?: FormRequest): void {
        if (request === undefined || this.form === request) this.form = null;
    }

    /** Registers an open form, which blocks a sign-in reload. Call the result when it closes. */
    trackForm(): () => void {
        this.openForms++;
        this.nextViewGeneration();
        let open = true;
        return () => {
            if (!open) return;
            open = false;
            this.openForms--;
        };
    }

    #checkWorkspace(workspace: Workspace) {
        if (
            this.workspaceId !== "home" &&
            workspace.tenant !== this.workspaceId
        )
            throw new Error("The server returned a different workspace.");
        if (this.session && workspace.tenant !== this.session.tenant)
            throw new Error("The session and workspace do not match.");
    }

    /** Defer unrelated reads on a direct company billing or budget visit. */
    async refresh(): Promise<void> {
        const epoch = this.epoch;
        if (
            !this.workspace &&
            !this.invitation &&
            accountPage(this.page) &&
            this.session?.method === "cloudflare_access"
        ) {
            const workspace = await this.api<Workspace>("/v1/data/workspace");
            if (epoch !== this.epoch) return;
            this.#checkWorkspace(workspace);
            // Navigation can finish before the access check returns.
            if (accountPage(this.page) && !this.workspace) {
                this.accountOnly = true;
                this.workspace = workspace;
                this.updated = Date.now();
                return;
            }
        }

        if (this.session?.method === "cognito" && this.workspaceId === "home")
            startSnapshot(this);
        const inference = this.inference;
        const inferenceVersion = (inference.readVersion =
            (inference.readVersion || 0) + 1);
        stopTraceWatch(this);
        const traceRead = beginTraceRead(this);
        const retention = traceRetentionRequest(this);
        const [
            workspace,
            plans,
            trainingDrafts,
            managed,
            trainingRecords,
            corrections,
            capabilities,
            reports,
            loadTests,
            policies,
            scorecards,
            profiles,
            endpoints,
            inferenceRequests,
            inferenceAliases,
            environments,
            environmentReports,
            environmentWorker,
            traces,
            traceDelivery,
            traceRetention,
            traceCredentials,
            schema,
        ] = await Promise.all([
            this.api<Workspace>("/v1/data/workspace"),
            this.api<Plan[]>("/v1/plans"),
            this.api<TrainingDrafts>("/v1/training-drafts"),
            readTrainingOverview(this),
            readTrainingRecords(this),
            this.api<Correction[]>("/v1/learning/corrections"),
            this.api<Capability[]>("/v1/learning/capabilities"),
            this.api<EvaluationReport[]>("/v1/learning/reports"),
            this.api<LoadTest[]>("/v1/learning/load-tests"),
            this.api<DecisionPolicy[]>("/v1/decisions/policies"),
            this.api<Scorecard[]>("/v1/decisions/scorecards"),
            this.api<ClusterProfile[]>("/v1/cluster/profiles"),
            this.api<InferenceEndpoint[]>("/v1/inference/endpoints"),
            this.api<InferenceRequestRecord[]>("/v1/inference/requests"),
            this.api<InferenceAliases>("/v1/inference/aliases"),
            this.api<Environments>("/v1/environments"),
            this.api<EnvironmentReport[]>("/v1/environments/reports"),
            this.api<EnvironmentWorker>("/v1/environments/worker").catch(
                () => null,
            ),
            this.api("/v1/traces"),
            this.api("/v1/inference/trace-delivery"),
            retention,
            this.api("/v1/trace-credentials"),
            Object.keys(this.schemas).length
                ? Promise.resolve(null)
                : this.api<OpenApiDocument>("/openapi.json"),
        ]).catch(async (error: unknown) => {
            const health = await retention;
            if (epoch === this.epoch) {
                if (
                    this.inference === inference &&
                    inference.readVersion === inferenceVersion
                ) {
                    inference.usagePending = false;
                    inference.usageError =
                        "Usage could not be updated. Refresh usage before sending another request.";
                }
                if (currentTraceRead(this, traceRead))
                    this.traceRetention = health;
            }
            throw error;
        });
        if (epoch !== this.epoch) return;
        this.#checkWorkspace(workspace);
        this.accountOnly = false;
        // A list poll can receive Retry-After while other panels are loading.
        if (!this.managed.listUpdates.remaining)
            Object.assign(this.managed, managed);
        applyTraceRead(this, traceRead, {
            traces,
            traceDelivery,
            traceRetention,
            traceCredentials,
        });
        Object.assign(this, {
            workspace,
            plans,
            trainingDrafts,
            trainingRecords,
            corrections,
            capabilities,
            reports,
            loadTests,
            policies,
            scorecards,
            profiles,
            environments,
            environmentReports,
            environmentWorker,
            updated: Date.now(),
        });
        // A slower workspace refresh must not replace post-request accounting with
        // the older allowance it read before a newer inference request completed.
        if (
            this.inference === inference &&
            inference.readVersion === inferenceVersion
        ) {
            Object.assign(this, {
                endpoints,
                inferenceRequests,
                inferenceAliases,
            });
            inference.usagePending = false;
            inference.usageError = "";
        }
        if (schema) {
            this.schemas = schema.components.schemas;
            this.apiPaths = schema.paths;
        }
        if (this.page === "models" && !this.modelInventory.loading)
            await refreshModelInventory(this);
    }
}

export const studio = new Studio();
