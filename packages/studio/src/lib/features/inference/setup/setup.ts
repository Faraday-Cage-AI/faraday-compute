import type { ApiError } from "#lib/api/errors.ts";
import { copyText } from "#lib/features/developer/clipboard.ts";
import type { ProviderCatalog } from "#lib/features/developer/types.ts";
import { confirmation, FormState } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { refreshInference, resetInferenceConversation } from "../state.ts";
import type { InferenceBudget } from "../types.ts";
import {
    draftValues,
    needsJsonEditor,
    normalizeSetup,
    setupDraftFromConfig,
    setupFieldUpdate,
    setupFields,
    setupRequest,
} from "./form.ts";
import type {
    SetupConfig,
    SetupDraft,
    SetupRecord,
    SetupSave,
    SetupState,
} from "./types.ts";

export const reviewView = "inference-setup-review";
export const recordView = "inference-setup-record";
export const historyView = "inference-setup-history";
export const planView = "inference-setup-plan";

/** The setup part of `studio.inference`, typed. */
export const setupState = (studio: Studio): SetupState =>
    studio.inference as unknown as SetupState;

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

const statusOf = (error: unknown) => (error as ApiError | null)?.status;

const plain = <T>(value: T): T => JSON.parse(JSON.stringify(value)) as T;

/** Starts a new endpoint setup, AWS first, forgetting any earlier draft or edit. */
export function startInferenceSetup(
    studio: Studio,
    draft: SetupDraft | null = null,
): Promise<boolean> {
    Object.assign(studio.inference, {
        setupDraft: draft,
        setupEditing: null,
        setupSave: null,
    });
    return openSetupForm(studio);
}

/**
 * Opens the endpoint setup form with the kept draft. Reads the provider catalog and the
 * budgets first; opens nothing when the connection or the open view changed meanwhile.
 * Submitting validates the choices on the server and opens the review. No model request
 * is sent and nothing is saved.
 */
export async function openSetupForm(studio: Studio): Promise<boolean> {
    if (!studio.requireConnection()) return false;
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const [catalog, budgets] = await Promise.all([
        studio.api<ProviderCatalog>("/v1/providers"),
        studio.api<InferenceBudget[]>("/v1/inference/budgets"),
    ]);
    if (studio.epoch !== epoch || studio.viewGeneration !== generation)
        return false;
    const chat = setupState(studio);
    studio.closeDetail();
    chat.configuration = null;
    chat.accessPlan = null;
    const fields = setupFields(catalog, budgets);
    const state = new FormState(draftValues(fields, chat.setupDraft));
    state.seed(fields);
    normalizeSetup(catalog, state.values, false);
    const remember = () => {
        if (studio.epoch === epoch) chat.setupDraft = { ...state.values };
    };
    return studio.openForm({
        title: chat.setupEditing
            ? "Edit model setup"
            : "Add an inference endpoint",
        description:
            "Review settings here, then approve on the host. No model requests are sent.",
        fields,
        state,
        submitLabel: "Review endpoint",
        update: (values) => setupFieldUpdate(catalog, values),
        onChange: (name, values) => {
            if (name === "capture_metadata" && !values.capture_metadata)
                values.capture_evaluation = false;
            normalizeSetup(catalog, values, name === "provider");
            remember();
        },
        onClose: remember,
        onSubmit: async (values) => {
            remember();
            const config = await studio.post<SetupConfig>(
                "/v1/inference/configuration",
                setupRequest(values, studio.workspace?.tenant),
            );
            if (studio.epoch !== epoch) return;
            reviewSetup(studio, config);
        },
    });
}

/**
 * Opens the review of a validated configuration. A changed configuration gets a new save
 * with a new identifier, or the edited setup's identifier and digest; an unchanged one
 * keeps its pending save, so a retry sends the same identifier and body.
 */
export function reviewSetup(
    studio: Studio,
    config: SetupConfig,
    notice = "",
): void {
    const chat = setupState(studio);
    chat.configuration = config;
    if (
        !chat.setupSave ||
        JSON.stringify(chat.setupSave.config) !== JSON.stringify(config)
    )
        chat.setupSave = {
            id: chat.setupEditing?.id || crypto.randomUUID(),
            config,
            expected_digest: chat.setupEditing?.digest,
        };
    chat.setupSave.notice = notice;
    studio.openDetail({
        key: reviewView,
        view: reviewView,
        title: "Review model setup",
        label: "Not yet confirmed saved",
    });
}

/** The review's buttons for a pending save. A conflict offers only a check. */
export function reviewActions(pending: SetupSave) {
    return {
        save: pending.conflict
            ? null
            : pending.uncertain
              ? "Retry same save"
              : "Save setup",
        check: Boolean(pending.uncertain),
        checkPrimary: Boolean(pending.conflict),
        editChoices: !pending.uncertain,
    };
}

/**
 * Saves the pending setup when the person asks. A new setup is created with its fixed
 * identifier; an edit is a PATCH pinned to the original digest. A lost response keeps the
 * same save for an explicit retry or check; it is never retried automatically.
 */
export async function saveSetup(studio: Studio): Promise<void> {
    const chat = setupState(studio);
    const pending = chat.setupSave;
    const epoch = studio.epoch;
    if (!pending || pending.saving) return;
    const editing = Boolean(pending.expected_digest);
    const path = `/v1/inference/setups${editing ? `/${pending.id}` : ""}`;
    const body = editing
        ? { config: pending.config, expected_digest: pending.expected_digest }
        : { id: pending.id, config: pending.config };
    pending.saving = true;
    try {
        const record = await studio.api<SetupRecord>(path, {
            method: editing ? "PATCH" : "POST",
            body: JSON.stringify(body),
        });
        if (studio.epoch !== epoch) return;
        chat.setupSave = null;
        showSavedSetup(studio, record);
    } catch (error) {
        if (studio.epoch !== epoch) return;
        const status = statusOf(error);
        pending.uncertain = ![400, 413, 422].includes(status ?? 0);
        pending.conflict = status === 409;
        reviewSetup(
            studio,
            pending.config,
            status === 409
                ? "This setup changed. Check the saved version before editing again."
                : pending.uncertain
                  ? "The save was not confirmed. Check the saved version, or retry this same save. No model was called."
                  : message(error),
        );
    } finally {
        pending.saving = false;
    }
}

/** Reads the pending save's record. Missing means the same save can be retried. */
export async function checkSave(studio: Studio): Promise<void> {
    const chat = setupState(studio);
    const id = chat.setupSave?.id;
    const epoch = studio.epoch;
    if (!id) return;
    try {
        const record = await studio.api<SetupRecord>(
            `/v1/inference/setups/${id}`,
        );
        if (studio.epoch !== epoch) return;
        chat.setupSave = null;
        showSavedSetup(studio, record);
    } catch (error) {
        if (studio.epoch !== epoch) return;
        if (statusOf(error) === 404 && chat.setupSave)
            reviewSetup(
                studio,
                chat.setupSave.config,
                "No saved record was found at this check. Retry the same save; it uses the same ID.",
            );
        else throw error;
    }
}

/** Reads a saved setup and shows it. */
export async function openSavedSetup(
    studio: Studio,
    id: string,
): Promise<void> {
    const epoch = studio.epoch;
    const record = await studio.api<SetupRecord>(
        `/v1/inference/setups/${encodeURIComponent(id)}`,
    );
    if (studio.epoch !== epoch) return;
    setupState(studio).setupSave = null;
    showSavedSetup(studio, record);
}

/**
 * The host commands that preview and approve this exact version. Only server-validated
 * identifiers and digests enter a shell command; anything else throws.
 */
export function setupCommands(record: Pick<SetupRecord, "id" | "digest">) {
    if (
        !/^[a-f0-9-]{36}$/.test(record.id) ||
        !/^[a-f0-9]{64}$/.test(record.digest)
    )
        throw new Error(
            "Reopen a valid saved setup before copying host commands.",
        );
    const preview = `faraday inference setup apply ${record.id} --expected-digest ${record.digest}`;
    return { preview, approve: `${preview} --approve` };
}

export type SetupStage = "registered" | "draft" | "withdrawn";

export function setupStage(record: Pick<SetupRecord, "status">): SetupStage {
    return record.status === "registered"
        ? "registered"
        : record.status === "draft"
          ? "draft"
          : "withdrawn";
}

/** What a saved setup offers: only a draft can be approved, edited or withdrawn. */
export function setupOffers(record: SetupRecord) {
    const stage = setupStage(record);
    return {
        stage,
        use: stage === "registered",
        commands: stage === "draft" ? setupCommands(record) : null,
        edit: stage === "draft",
        withdraw: stage === "draft",
    };
}

export const setupStageLabel = (stage: SetupStage) =>
    stage === "registered"
        ? "Registered"
        : stage === "draft"
          ? "Awaiting host approval"
          : "Withdrawn";

/** Shows a saved setup. A registered one also refreshes the endpoints it added. */
export function showSavedSetup(studio: Studio, record: SetupRecord): void {
    setupCommands(record);
    const chat = setupState(studio);
    chat.setupRecord = record;
    chat.configuration = record.config;
    chat.setupEditing = null;
    studio.openDetail({
        key: `${recordView}:${record.id}`,
        view: recordView,
        title: record.config.name,
        label: `Saved model setup · Version ${record.revision}`,
        params: { id: record.id },
    });
    if (
        setupStage(record) === "registered" &&
        !studio.endpoints.some((e) => e.config.name === record.config.name)
    )
        refreshInference(studio).catch(() => {});
}

/**
 * Edits a saved setup. Choices the setup form can show reopen it with every field
 * restored; an imported capture policy or another temperature opens the complete JSON,
 * so nothing is lost. Either way the new version is pinned to the original digest.
 */
export function editSetup(
    studio: Studio,
    record: SetupRecord,
): Promise<boolean> {
    const chat = setupState(studio);
    chat.setupEditing = record;
    chat.setupSave = null;
    if (needsJsonEditor(record.config)) {
        if (!studio.requireConnection()) return Promise.resolve(false);
        studio.closeDetail();
        return Promise.resolve(
            studio.openForm({
                title: "Edit saved configuration",
                description:
                    "Keep the complete imported policy. Review and save a new version; the old host command will no longer approve it.",
                fields: [
                    {
                        name: "config",
                        label: "Endpoint JSON",
                        type: "json",
                        value: plain(record.config),
                        required: true,
                        rows: 16,
                    },
                ],
                submitLabel: "Review changes",
                onSubmit: (values) =>
                    reviewSetup(studio, values.config as SetupConfig),
            }),
        );
    }
    chat.setupDraft = setupDraftFromConfig(plain(record.config));
    return openSetupForm(studio);
}

/** Returns from a review to the choices: the edited setup, or the kept draft. */
export function editChoices(studio: Studio): Promise<boolean> {
    const chat = setupState(studio);
    if (chat.setupEditing && chat.configuration)
        return editSetup(studio, {
            ...chat.setupEditing,
            config: chat.configuration,
        });
    return openSetupForm(studio);
}

/** Opens the playground with a registered setup's endpoint, after rereading endpoints. */
export async function useSetupEndpoint(studio: Studio): Promise<void> {
    const chat = setupState(studio);
    const record = chat.setupRecord;
    const epoch = studio.epoch;
    if (!record || chat.pending) return;
    await refreshInference(studio);
    if (studio.epoch !== epoch) return;
    studio.closeDetail();
    resetInferenceConversation(studio, record.config.name);
}

/** Asks for confirmation, then withdraws the shown draft. Removes no endpoint or cloud resource. */
export function withdrawSetup(studio: Studio): boolean {
    const record = setupState(studio).setupRecord;
    const epoch = studio.epoch;
    if (!record || setupStage(record) !== "draft") return false;
    if (!studio.requireConnection()) return false;
    studio.closeDetail();
    return studio.openForm({
        title: "Withdraw model setup",
        description:
            "This prevents approval of the saved version. No endpoint or cloud resource is removed.",
        fields: [confirmation("Withdraw this saved setup")],
        submitLabel: "Withdraw setup",
        danger: true,
        onSubmit: async () => {
            try {
                const result = await studio.post<SetupRecord>(
                    `/v1/inference/setups/${record.id}/withdraw`,
                    { expected_digest: record.digest },
                );
                if (studio.epoch === epoch) showSavedSetup(studio, result);
            } catch (error) {
                throw new Error(
                    `${message(error)} Reopen this setup to check its saved status before retrying.`,
                    { cause: error },
                );
            }
        },
    });
}

/** Copies the shown setup's preview or approval command. */
export function copySetupCommand(
    studio: Studio,
    which: "preview" | "approve",
): Promise<void> {
    const record = setupState(studio).setupRecord;
    if (!record) return Promise.resolve();
    return copyText(
        studio,
        setupCommands(record)[which],
        "Host command copied.",
    );
}

/** Downloads the reviewed or saved configuration as `endpoint.json`. */
export function downloadEndpoint(studio: Studio): void {
    const config = setupState(studio).configuration;
    if (config) studio.saveJson(config, "endpoint.json", { newline: true });
}

/** Proposes the AWS access policies of the shown setup. Changes nothing in AWS. */
export async function openSetupPlan(studio: Studio): Promise<void> {
    const chat = setupState(studio);
    const record = chat.setupRecord;
    const epoch = studio.epoch;
    if (!record) return;
    const plan = await studio.post("/v1/inference/access-plan", record.config);
    if (studio.epoch !== epoch) return;
    chat.accessPlan = plan;
    studio.openDetail({
        key: `${planView}:${record.id}`,
        view: planView,
        title: "Review AWS access",
        label: "No resources changed",
        params: { id: record.id },
    });
}

export function downloadSetupPlan(studio: Studio): void {
    const plan = setupState(studio).accessPlan;
    if (plan) studio.saveJson(plan, "aws-access-plan.json", { newline: true });
}

/** Opens the shown setup's history. */
export function openSetupHistory(studio: Studio): void {
    const record = setupState(studio).setupRecord;
    if (!record) return;
    studio.openDetail({
        key: `${historyView}:${record.id}`,
        view: historyView,
        title: "Setup history",
        label: record.config.name,
        params: { id: record.id },
    });
}
