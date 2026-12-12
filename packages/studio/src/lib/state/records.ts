import type { ConsoleLists, Workspace } from "#lib/features/data/types.ts";
import { newConsoleLists } from "#lib/features/data/console-lists.ts";
import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import type {
    ApiExample,
    ApiPaths,
    ApiSchemas,
    ProviderConfiguration,
    ProviderDraft,
} from "#lib/features/developer/types.ts";
import type {
    EnvironmentPreview,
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
import { newInferenceState } from "#lib/features/inference/state.ts";
import type {
    InferenceAliases,
    InferenceEndpoint,
    InferenceRequestRecord,
    InferenceState,
} from "#lib/features/inference/types.ts";
import { newModelInventory } from "#lib/features/models/inventory.ts";
import type { ModelInventory } from "#lib/features/models/types.ts";
import type { Plan } from "#lib/features/plans/types.ts";
import type { Capability, Correction } from "#lib/features/reviews/types.ts";
import { newTraceLiveState } from "#lib/features/traces/live.ts";
import type {
    TraceCredentials,
    TraceDelivery,
    TraceEnvironmentPreview,
    TraceLiveState,
    TracePage,
    TraceRetention,
} from "#lib/features/traces/types.ts";
import { newManagedState } from "#lib/features/training/managed.ts";
import { newTrainingRecords } from "#lib/features/training/records.ts";
import type {
    ManagedState,
    TrainingDrafts,
    TrainingRecords,
} from "#lib/features/training/types.ts";
import type { Selected } from "./types.ts";

/** Everything loaded from or entered for one connection. Disconnecting resets all of it. */
export interface StudioRecords {
    workspace: Workspace | null;
    consoleLists: ConsoleLists;
    filter: string;
    plans: Plan[];
    trainingDrafts: TrainingDrafts;
    managed: ManagedState;
    trainingRecords: TrainingRecords;
    modelInventory: ModelInventory;
    corrections: Correction[];
    capabilities: Capability[];
    reports: EvaluationReport[];
    loadTests: LoadTest[];
    policies: DecisionPolicy[];
    scorecards: Scorecard[];
    profiles: ClusterProfile[];
    endpoints: InferenceEndpoint[];
    inferenceRequests: InferenceRequestRecord[];
    inferenceAliases: InferenceAliases;
    environments: Environments;
    environmentReports: EnvironmentReport[];
    environmentWorker: EnvironmentWorker | null;
    environmentPreview: EnvironmentPreview | null;
    traces: TracePage;
    traceDelivery: TraceDelivery | null;
    traceRetention: TraceRetention | null;
    traceLive: TraceLiveState;
    traceEnvironmentPreview: TraceEnvironmentPreview | null;
    traceCredentials: TraceCredentials;
    inference: InferenceState;
    providerConfiguration: ProviderConfiguration | null;
    providerDraft: ProviderDraft | null;
    selected: Selected;
    updated: number | null;
    schemas: ApiSchemas;
    apiPaths: ApiPaths;
    apiExample: ApiExample | null;
}

export function freshRecords(): StudioRecords {
    return {
        workspace: null,
        consoleLists: newConsoleLists(),
        filter: "",
        plans: [],
        trainingDrafts: { items: [], errors: [], truncated: false },
        managed: newManagedState(),
        trainingRecords: newTrainingRecords(),
        modelInventory: newModelInventory(),
        corrections: [],
        capabilities: [],
        reports: [],
        loadTests: [],
        policies: [],
        scorecards: [],
        profiles: [],
        endpoints: [],
        inferenceRequests: [],
        inferenceAliases: { items: [], errors: [], next_cursor: null },
        environments: { items: [], errors: [] },
        environmentReports: [],
        environmentWorker: null,
        environmentPreview: null,
        traces: { items: [], next_cursor: null },
        traceDelivery: null,
        traceRetention: null,
        traceLive: newTraceLiveState(),
        traceEnvironmentPreview: null,
        traceCredentials: { items: [], errors: [] },
        inference: newInferenceState(),
        providerConfiguration: null,
        providerDraft: null,
        selected: null,
        updated: null,
        schemas: {},
        apiPaths: {},
        apiExample: null,
    };
}
