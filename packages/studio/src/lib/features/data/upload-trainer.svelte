<script lang="ts">
    import CheckIcon from "@lucide/svelte/icons/check";
    import LoaderIcon from "@lucide/svelte/icons/loader-circle";
    import MoreExamples from "./more-examples.svelte";
    import LoRAControls from "./lora-settings.svelte";
    import {
        matchesSettings,
        validateSettings,
        type LoRASettings,
    } from "./lora-settings.ts";
    import {
        requestExamples,
        matchedOrders,
        thresholdRecipe,
        type Generated,
        type Recipe,
        type PracticeRecipe,
        type PracticeSet,
    } from "./synthetic.ts";
    import ErpReview from "./erp-review.svelte";
    import {
        projectExercises,
        type Exercise,
        type ErpDataset,
    } from "./erp-bench.ts";
    import type { ImportProgress, UploadSource } from "./erp-files.ts";
    import { importErpDataset } from "./erp-import.ts";
    import UploadStart from "./upload-start.svelte";
    import LabelReplies from "./label-replies.svelte";
    import ImportPairs from "./import-pairs.svelte";
    import RequestSetup from "./request-setup.svelte";
    import ContextOptions from "./context-options.svelte";
    import {
        startLabels,
        replyColumns,
        type Labels,
        type PairFields,
    } from "./upload-labels.ts";
    import { loadArtifact } from "./artifact.ts";
    import {
        addedExamples,
        savedIssue,
        savedUploads,
        verifySavedUpload,
    } from "./saved-uploads.ts";
    import { onDestroy, tick, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { ApiError } from "#lib/api/errors.ts";
    import CustomerBudget from "#lib/features/training/customer-budget.svelte";
    import TrainingMinimum from "#lib/features/training/training-minimum.svelte";
    import LaunchBlockers from "#lib/features/training/launch-blockers.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedMicros,
        managedMoney,
        refreshBudgetCatalog,
        refreshComputeProfile,
        submitManagedRun,
        trainingProfile,
    } from "#lib/features/training/managed.ts";
    import {
        type CustomerCompute,
        destinations,
        displayAccount,
        sameOwner,
        supportsSavedServing,
    } from "#lib/features/training/customer-compute.ts";
    import {
        acceleratorLabel,
        gpuOptions,
        quotePricesMatch,
    } from "#lib/features/training/gpu.ts";
    import {
        openManagedRun,
        openNewLearningDraft,
    } from "#lib/features/training/open.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import AttachDataset from "#lib/features/training/attach-dataset.svelte";
    import {
        draftMethodName,
        runLabel,
        type DraftTarget,
    } from "#lib/features/training/drafts.ts";
    import {
        guidedTime,
        monthlyBlocks,
        pinnedMinimum,
        stageDuration,
    } from "#lib/features/training/stage-budget.ts";
    import RequestFitAction from "#lib/features/training/request-fit.svelte";
    import {
        guidedFit,
        matchesReduction,
        type GuidedReview,
    } from "#lib/features/training/request-fit.ts";
    import AfterEvaluation from "#lib/features/training/after-evaluation.svelte";
    import InputColumns from "./input-columns.svelte";
    import UploadHealth from "./upload-health.svelte";
    import MatchContext from "./match-context.svelte";
    import {
        prepareFields,
        supportingFacts,
        includeFacts,
    } from "./preparation.ts";
    import ColumnAdvisor from "./column-advisor.svelte";
    import RowRepair from "./row-repair.svelte";
    import TrainingVariants from "./training-variants.svelte";
    import DatasetComparison from "./dataset-comparison.svelte";
    import RunPlan from "#lib/features/training/run-plan.svelte";
    import CapacityRetryChoice from "#lib/features/training/capacity-retry.svelte";
    import {
        checkedRetry,
        type CapacityRetry,
    } from "#lib/features/training/capacity-retry.ts";
    import type {
        ManagedSubmission,
        ManagedComputeRate,
        SavedModelMatch,
    } from "#lib/features/training/types.ts";
    import type { DataArtifact } from "./types.ts";
    import {
        independent,
        practiceOrders,
        parseUpload,
        cleanUpload,
        pairCoverage,
        extraColumns,
        privateHeader,
        type InputRow,
        projectRows,
        roles,
        suggest,
        type Mapping,
        type ParsedUpload,
    } from "./upload.ts";

    import EvalSummary from "./eval-summary.svelte";
    import PendingSubmission from "../training/pending-submission.svelte";
    import LocalLora from "../training/local-lora.svelte";
    import CpuTrial from "./cpu-trial.svelte";
    import BenchmarkSetupControl from "./benchmark-setup.svelte";
    import BenchmarkReady from "./benchmark-ready.svelte";
    import CleanupIssues from "./cleanup-issues.svelte";
    import { Switch } from "#lib/components/ui/switch/index.js";
    import {
        checkDataset,
        validTarget,
        type EvalCheck,
        type BenchmarkSetup,
    } from "./eval-check.ts";

    interface Quote extends GuidedReview {
        capacity_retry?: CapacityRetry;
        saved_model?: SavedModelMatch;
        next_action?: string;
        profile_sha256?: string;
        gpu_rates?: ManagedComputeRate["gpu_rates"];
        customer_compute?: CustomerCompute;
        raw_order_review?: { min_score: number | null };
        recommendation?: { method: string; adapter: string };
        request: ManagedSubmission & {
            source: { id: string; kind: string };
            model: string;
            instance_type?: string;
            recipe: LoRASettings & {
                method: string;
                order_balance?: "v1";
                max_steps: number;
                max_length?: number;
            };
            evaluation: {
                max_tokens?: number;
                min_score: number;
                metric: string;
                max_samples: number;
            };
            serving_seconds: number;
            serving_requests: number;
        };
        reserved: boolean;
        data_origin: string;
        compute_hold_usd: string;
        inference_hold_usd: string;
        idle_seconds?: number;
    }
    let {
        draftTarget,
        initialFolder,
        close,
        generate = false,
        exampleBatch,
        practiceSet,
        initialFile,
        initialOrders = false,
        initialRepair,
        initialPaste = false,
    }: {
        draftTarget?: DraftTarget;
        initialFolder?: FileSystemDirectoryEntry;
        close: () => void;
        generate?: boolean;
        exampleBatch?: Generated;
        practiceSet?: PracticeSet;
        initialFile?: File;
        initialOrders?: boolean;
        initialRepair?: number;
        initialPaste?: boolean;
    } = $props();
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    let pasting = $state(untrack(() => initialPaste));
    const catalog = $derived(studio.managed.catalog);
    const compatible = (method: string) =>
        catalog?.training_options?.find((o) => o.method === method)?.models ??
        [];
    const labels = {
        prompt: "Primary input",
        answer: "Approved answer",
        group: "Group by",
    };
    let parsed = $state.raw<ParsedUpload | null>(null);
    let labeling = $state.raw<Labels | null>(null);
    let rawRequests = $state(false);
    let choosingPairs = $state(false);
    let pairFields = $state.raw<PairFields>();
    function cancelLabels() {
        labeling = null;
        parsed = null;
        resetFields();
    }
    let assisted = $state.raw(new Set<number>());
    let mapping = $state<Mapping>({ prompt: "", answer: "", group: "" });
    let excluded = $state.raw<Set<number>>(new Set());
    let extras = $state.raw<string[]>([]);
    let suggestedExtras = $state.raw<string[]>([]);
    let withheld = $state.raw<string[]>([]);
    let checkFields = $state.raw<string[]>([]);
    let matching = $state(false);
    let joined = $state.raw<ParsedUpload | null>(null);
    const projected = $derived(joined ?? parsed);
    const inputs = $derived(joined ? [...extras, "context"] : extras);
    function resetJoin() {
        joined = null;
        matching = false;
    }
    let mask = $state(false);
    let showInput = $state(false);
    let editing = $state.raw<InputRow | null>(null);
    let setup = $state<BenchmarkSetup | null>(null);
    let edits = $state.raw<InputRow[]>([]);
    const lookup = $derived(
        rawRequests && parsed && !joined && !editing && !mask
            ? supportingFacts(parsed, mapping)
            : undefined,
    );
    let originalSample = $state.raw<{
        rights: string;
        approver: string;
        saveSample: boolean;
    }>();
    let reviewingVariants = $state(false);
    let gapSource = $state("");
    let checkGaps = $state(true);
    let erp = $state.raw<ErpDataset>();
    let exercise = $state<Exercise>("orders");
    let progress = $state.raw<ImportProgress>();
    let currentRead: AbortController | undefined;
    let replacement = $state<HTMLInputElement>();
    let fileName = $state("");
    let name = $state("");
    let origin = $state<"customer" | "synthetic">("customer");
    let sample = $state(false);
    let saveSample = $state(false);
    let approver = $state(untrack(() => studio.session?.email ?? ""));
    let rights = $state("");
    let approvalScope = $state("");
    let heading: HTMLHeadingElement;
    let reviewHeading = $state<HTMLHeadingElement>();
    let report = $state.raw<EvalCheck | null>(null);
    let reportScope = $state("");
    let approved = $state(false);
    let busy = $state(false);
    let problem = $state("");
    let selected = $state("");
    let gpu = $state("");
    const gpuChoices = $derived(gpuOptions(catalog));
    let humanReviewed = $state(false);
    let offset = $state(0);
    let dataset = $state<DataArtifact | null>(null);
    let fromSaved = $state(false);
    let quote = $state<Quote | null>(null);
    let retrySelected = $state(false);
    const retryOffer = $derived(
        quote &&
            !quote.launch_blocked &&
            !quote.customer_compute &&
            quote.data_origin === "synthetic" &&
            quote.request.recipe.method === "sft"
            ? checkedRetry(
                  quote.workflow,
                  quote.capacity_retry,
                  quote.request.serving_requests,
              )
            : undefined,
    );
    let interrupted = $state.raw<Quote | null>(null);
    const fit = $derived(guidedFit(quote, catalog?.save_after_evaluation));
    const timing = $derived(guidedTime(quote, catalog));
    const cheaperGpu = $derived.by(() => {
        const offer = pinnedMinimum(catalog);
        if (
            !offer ||
            !quote ||
            !timing ||
            timing.stage_limit_seconds ||
            quote.request.instance_type ||
            gpu ||
            monthlyBlocks(offer)?.length !== 0 ||
            !catalog?.minimum_text_compute_usd ||
            managedMicros(timing.minimum_compute_usd) !==
                managedMicros(catalog.minimum_text_compute_usd) ||
            managedMicros(offer.minimum_text_compute_usd) +
                managedMicros(timing.minimum_shortfall_usd) >
                managedMicros(timing.minimum_compute_usd)
        )
            return;
        return offer;
    });
    let balanceDataset = $state("");
    let quick = $state(false);
    let loraEdits = $state<LoRASettings>({});
    function editLoRA(values: LoRASettings) {
        loraEdits = values;
        quote = null;
        problem = "";
    }
    let requests = $state<number | undefined>();
    let stageSeconds = $state(0);
    const allowPairs = $derived(
        !catalog?.customer_sft_only || origin === "synthetic",
    );
    const paired = $derived(
        fromSaved ? !!dataset?.files?.["train.dpo.jsonl"] : !!mapping.rejected,
    );
    const coverage = $derived(
        projected &&
            allowPairs &&
            compatible("sft").length > 0 &&
            (compatible("dpo").length > 0 || compatible("reward").length > 0)
            ? pairCoverage(projected, mapping, excluded, {
                  extras: inputs,
                  mask,
              })
            : null,
    );
    let choice = $state<"dpo" | "reward" | "sft" | "">("");
    const recommended = $derived(
        !paired
            ? "sft"
            : compatible("reward").length &&
                (humanReviewed || !compatible("dpo").length)
              ? "reward"
              : "dpo",
    );
    const method = $derived(choice || recommended);
    const shorterLimits = $derived(
        [...new Set([720, 600, stageSeconds])]
            .filter(
                (seconds) =>
                    seconds >= 60 &&
                    seconds <=
                        Math.min(
                            900,
                            catalog?.time_limits?.training_seconds ?? 900,
                            catalog?.time_limits?.serving_seconds ?? 900,
                        ),
            )
            .sort((a, b) => b - a),
    );
    const showStageLimits = $derived(
        supportsSavedServing(catalog) &&
            catalog?.save_after_evaluation &&
            requests === 0 &&
            method !== "reward" &&
            shorterLimits.length > 0,
    );
    const stageLimit = $derived(
        showStageLimits && shorterLimits.includes(stageSeconds)
            ? stageSeconds
            : 0,
    );
    const automatic = $derived(!choice && !!catalog?.auto_recipe);
    const reason = $derived(
        !paired
            ? "One approved answer per input"
            : method === "sft"
              ? "Uses the approved answer from each pair"
              : method === "dpo"
                ? "Approved and rejected answers"
                : origin === "synthetic"
                  ? "Synthetic preference pairs"
                  : humanReviewed
                    ? "Human-reviewed preference pairs"
                    : "Requires human review of each pair",
    );
    const models = $derived(compatible(method));
    const methodLabel = {
        sft: "Supervised LoRA",
        dpo: "Preference LoRA · DPO",
        reward: "Reward model · RLHF step 1",
    };
    const compactModel = "qwen3-06b";
    const canUseQuick = $derived(
        method === "sft" &&
            catalog?.short_answers &&
            models.includes(compactModel) &&
            dataset &&
            (dataset.metric ?? "exact_match") === "exact_match",
    );
    const compact = $derived(!!canUseQuick && quick);
    const model = $derived(
        compact
            ? compactModel
            : selected ||
                  (method === "sft" && catalog?.session_defaults?.sft_model) ||
                  models[0] ||
                  "",
    );
    const adjustable = $derived(
        !compact && (method === "sft" || method === "dpo"),
    );
    const overrides = $derived(adjustable ? loraEdits : {});
    const settingsIssue = $derived(validateSettings(overrides));
    const review = $derived(
        projected &&
            cleanUpload(projected, mapping, excluded, { extras: inputs, mask }),
    );
    // cleanUpload constructs these JSON strings from the mapped inputs, after masking.
    // Only parse the current page. Never reach back into the unmasked source here.
    const previewColumns = $derived(
        inputs.length && !showInput ? [mapping.prompt, ...inputs] : [],
    );
    const usedColumns = $derived([
        mapping.prompt,
        ...extras,
        mapping.answer,
        ...(mapping.rejected ? [mapping.rejected] : []),
        ...(mapping.group === independent ? [] : [mapping.group]),
    ]);
    function resetFields() {
        checkFields = [];
        resetJoin();
        withheld = [];
        balanceDataset = "";
        mask = false;
        showInput = false;
        editing = null;
        extras = [];
        excluded = new Set();
        invalidate();
    }
    function editRow(n: number) {
        if (!parsed || busy) return;
        editing = parsed.inputs.find((r) => r.row === n) ?? null;
        approved = false;
    }
    function applyEdit(patch: Record<string, string>) {
        if (!parsed || !editing || busy) return;
        withheld = [];
        // A reviewer can type company information into any sample. Never
        // retain synthetic approval or send these edits as temporary practice.
        if (origin === "synthetic") {
            originalSample = { rights, approver, saveSample };
            origin = "customer";
            saveSample = false;
            rights = "";
            approver = studio.session?.email ?? "";
        }
        const row = editing.row;
        edits = [...edits, editing];
        replaceRow({ row, data: { ...editing.data, ...patch } });
        editing = null;
        invalidate();
        const issue = review?.skipped.find((r) => r.row === row);
        if (issue)
            problem =
                "Row " + row + " is still excluded. " + issue.reason + ".";
        else {
            const idx = review?.rows.findIndex((r) => r.row === row) ?? 0;
            offset = Math.floor(Math.max(0, idx) / pageSize) * pageSize;
        }
    }
    function replaceRow(next: InputRow) {
        if (!parsed) return;
        // Keep approved context through corrections and undo, but never move it across IDs.
        if (joined) {
            const previous = joined.inputs.find((r) => r.row === next.row);
            if (
                !previous?.data ||
                previous.data[mapping.group] !== next.data?.[mapping.group]
            ) {
                resetJoin();
            } else {
                const data = { ...next.data, context: previous.data.context };
                joined = {
                    ...joined,
                    inputs: joined.inputs.map((r) =>
                        r.row === next.row ? { row: next.row, data } : r,
                    ),
                };
            }
        }
        parsed = {
            ...parsed,
            inputs: parsed.inputs.map((r) => (r.row === next.row ? next : r)),
        };
    }
    function undoEdit() {
        const original = edits.at(-1);
        if (!parsed || !original || editing || busy) return;
        replaceRow(original);
        edits = edits.slice(0, -1);
        if (originalSample && !edits.length) {
            origin = "synthetic";
            ({ rights, approver, saveSample } = originalSample);
            originalSample = undefined;
        }
        invalidate();
    }
    async function useVariants(updated: DataArtifact) {
        if (
            studio.epoch !== epoch ||
            (blocked && !evalOnly) ||
            permission ||
            updated.project !== (standalone ? "workspace" : catalog?.project)
        )
            return;
        // Opening a reviewed version only checks its grader. Reuse its split
        // without implicitly approving storage of a second environment.
        setup =
            evalOnly && !updated.training_review
                ? { model: "", improve: false }
                : null;
        editLoRA({});
        dataset = updated;
        reviewingVariants = false;
        await checkAndQuote();
    }
    let generator = $state.raw<Recipe | PracticeRecipe>();
    const generated = $derived(!!generator);
    const wording = $derived(
        generator && "wording_test" in generator
            ? generator.wording_test
            : undefined,
    );
    const standalone = $derived(
        !!studio.workspace?.eval_suites &&
            studio.connected &&
            !studio.managed.error &&
            epoch === studio.epoch &&
            !catalog?.project,
    );
    const needsPairs = $derived(
        draftTarget?.method === "dpo" || draftTarget?.method === "reward",
    );
    const acceptsPairs = $derived(
        allowPairs &&
            (standalone ||
                compatible("dpo").length > 0 ||
                compatible("reward").length > 0),
    );
    const missingPairs = $derived(needsPairs && (!acceptsPairs || !paired));
    const syntheticOnly = $derived(
        !!(catalog?.synthetic_only || studio.workspace?.synthetic_only),
    );
    const permission = $derived(
        !!(parsed || dataset) && origin === "customer" && syntheticOnly,
    );
    const localLabels = $derived(
        !!catalog?.local_dataset_lora &&
            report?.cpu_trial === "labels" &&
            !paired &&
            !permission &&
            studio.workspace?.workspace_role !== "viewer",
    );
    const local = $derived(catalog?.execution === "local-qualification");
    const cluster = $derived(catalog?.execution === "kubernetes");
    const account = $derived(catalog?.customer_compute);
    const needsBudget = $derived(
        !!catalog?.inference_budget_unavailable ||
            (!!account &&
                !!catalog?.customer_budget &&
                catalog.customer_budget.status !== "ready"),
    );
    const profile = $derived(catalog?.compute?.profile_sha256);
    const invalidDestination = $derived(
        !sameOwner(catalog) ||
            (account && account.workspace !== studio.workspaceId) ||
            ((cluster || profile !== undefined) &&
                !/^[a-f0-9]{64}$/.test(profile ?? "")),
    );
    // A connected setup still belongs to the reviewed account and project.
    // Carry its profile pin on the evaluation upload even with launches off.
    const setupEvals = $derived(
        !draftTarget &&
            catalog?.customer_setup_only === true &&
            catalog.available === false &&
            !!catalog.project &&
            !!account &&
            !invalidDestination &&
            studio.connected &&
            studio.epoch === epoch &&
            !studio.managed.error,
    );
    const evalOnly = $derived(
        (standalone || setupEvals) &&
            (!sample || generated || saveSample || origin === "customer"),
    );
    const targetName = $derived.by(() => {
        if (!cluster) return "AWS";
        if (!account || invalidDestination || account.provider === "kubernetes")
            return "Kubernetes";
        const target = destinations[account.provider];
        return target.name + " " + target.service;
    });
    const uploadsDisabled = $derived(
        !!(parsed || dataset) &&
            origin === "customer" &&
            (catalog?.customer_uploads === false ||
                ((cluster || !!account) && catalog?.customer_uploads !== true)),
    );
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    // Only a fresh tabular export can start a review. Do not re-label
    // generated examples, repair edits or an already reviewed projection.
    const freshUpload = $derived(
        rawRequests &&
            !viewer &&
            epoch === studio.epoch &&
            !edits.length &&
            !editing &&
            !excluded.size &&
            !mask &&
            !joined &&
            (!extras.length || extras === suggestedExtras),
    );
    const canLabel = $derived(freshUpload && !extras.length && !needsPairs);
    const canMapPairs = $derived(
        freshUpload &&
            !!parsed &&
            parsed.columns.length >= 3 &&
            !dataset &&
            (!needsPairs || acceptsPairs),
    );
    const creatingAnswers = $derived(
        canLabel && !mapping.answer && !mapping.rejected,
    );
    const singleColumn = $derived(
        creatingAnswers && parsed?.columns.length === 1,
    );
    const allowDrafts = $derived(
        !draftTarget &&
            !viewer &&
            !syntheticOnly &&
            !uploadsDisabled &&
            !local &&
            studio.connected &&
            !studio.managed.error &&
            !invalidDestination &&
            (standalone || !!catalog?.project) &&
            (!account || !!profile),
    );
    const assistedCount = $derived(
        review?.rows.filter((r) => assisted.has(r.row)).length ?? 0,
    );
    $effect(() => {
        if (cluster) {
            gpu = "";
            if (requests === 0 && !catalog?.save_after_evaluation)
                requests = undefined;
        }
        if (
            quote &&
            (needsBudget ||
                ((cluster || account || quote.customer_compute) &&
                    (invalidDestination ||
                        !sameOwner(catalog, quote) ||
                        profile !== quote.profile_sha256)))
        ) {
            quote = null;
            problem = needsBudget
                ? ""
                : "Compute settings changed. Review the run again.";
        }
    });
    // The draft editor only collects data. Keep compute actions unavailable.
    const blocked = $derived(
        !!draftTarget ||
            !studio.connected ||
            studio.epoch !== epoch ||
            !!studio.managed.error ||
            !catalog?.available ||
            viewer ||
            invalidDestination ||
            uploadsDisabled ||
            (catalog.execution !== "aws-sagemaker" &&
                !cluster &&
                !(local && origin === "synthetic")) ||
            !catalog.project ||
            (paired && !allowPairs) ||
            !models.includes(model),
    );
    const validName = $derived(
        name.length <= 20 && /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(name),
    );
    const practice = $derived(
        sample &&
            !generated &&
            !saveSample &&
            origin === "synthetic" &&
            blocked &&
            studio.connected &&
            epoch === studio.epoch &&
            (!catalog?.project || setupEvals) &&
            !studio.managed.error,
    );
    const scope = $derived(
        evalOnly && standalone
            ? "suite/workspace"
            : practice
              ? "practice"
              : JSON.stringify([
                    studio.workspaceId,
                    setupEvals,
                    catalog?.project,
                    catalog?.execution,
                    profile,
                    account?.provider,
                    account?.workspace,
                    account?.reference_suffix,
                ]),
    );
    $effect(() => {
        if (approved && approvalScope !== scope) approved = false;
    });
    // A reviewed upload needs a permitted project and a matching training file.
    // A paused controller or an unselected GPU only matters when preparing a run.
    const saveBlocked = $derived(
        draftTarget || setupEvals
            ? !studio.connected ||
                  studio.epoch !== epoch ||
                  viewer ||
                  !!studio.managed.error ||
                  (!standalone &&
                      !practice &&
                      (invalidDestination ||
                          !catalog?.project ||
                          (origin === "customer" &&
                              catalog.customer_uploads !== true) ||
                          (paired ? !acceptsPairs : !compatible("sft").length)))
            : viewer || (blocked && !practice && !evalOnly),
    );
    const checked = $derived(
        !!dataset &&
            !!report &&
            !report.practice &&
            report.dataset_id === dataset.id,
    );
    const showDatasetMcp = $derived(
        checked &&
            !reviewingVariants &&
            !busy &&
            !permission &&
            !viewer &&
            !studio.workspace?.private_mcp_directory &&
            !studio.managed.pending &&
            !local &&
            reportScope === scope &&
            dataset?.project === catalog?.project &&
            (setupEvals || !blocked),
    );
    const canSave = $derived(
        !!review &&
            !matching &&
            validTarget(setup) &&
            !editing &&
            review.groups >= 3 &&
            !review.copies.length &&
            !missingPairs &&
            !!rights.trim() &&
            !!approver.trim() &&
            approved &&
            approvalScope === scope &&
            !permission &&
            !saveBlocked &&
            !busy,
    );
    // The upload, paste and generation controls are inline, outside FormDialog.
    // Keep their local edits until the reviewer closes the flow or saves the rows.
    $effect(() => {
        if (!dataset) return untrack(() => studio.trackForm());
    });
    const step = $derived(dataset || report?.practice ? 3 : parsed ? 2 : 1);
    const pageSize = 4;
    function invalidate() {
        report = null;
        approved = false;
        problem = "";
        offset = 0;
        humanReviewed = false;
    }
    let recheckMessage = $state("");
    const canRecheckFile = $derived(
        permission &&
            !draftTarget &&
            !viewer &&
            !dataset &&
            !invalidDestination &&
            cluster &&
            !!account &&
            catalog?.reviewed_sft_only &&
            (setupEvals ||
                (catalog.available &&
                    catalog.customer_uploads &&
                    !catalog.synthetic_only)),
    );
    async function recheckFile() {
        if (busy || !canRecheckFile || epoch !== studio.epoch) return;
        recheckMessage = "";
        busy = true;
        problem = "";
        approved = false;
        approvalScope = "";
        try {
            if ((await refreshComputeProfile(studio, "upload")) && permission) {
                recheckMessage = setupEvals
                    ? "Training is still off."
                    : "This workspace still requires synthetic examples.";
            }
        } catch {
            recheckMessage =
                "Couldn’t verify this project and compute account. Check the connection in Training.";
        } finally {
            busy = false;
        }
    }
    const demoAvailable = $derived(
        !draftTarget &&
            !generate &&
            !pasting &&
            !viewer &&
            !dataset &&
            !editing &&
            !report &&
            !progress &&
            (!parsed || permission) &&
            (standalone ||
                (!!account &&
                    !invalidDestination &&
                    !!catalog?.project &&
                    studio.connected &&
                    studio.epoch === epoch &&
                    !studio.managed.error &&
                    (setupEvals || (catalog.available && syntheticOnly)) &&
                    (compatible("sft").length > 0 ||
                        compatible("dpo").length > 0 ||
                        compatible("reward").length > 0))),
    );
    // Use only the public recipe. No uploaded fields or edited rows go into the request.
    async function demoOrders() {
        if (!demoAvailable || busy) return;
        const target = scope;
        const pairs = !standalone && !compatible("sft").length;
        const recipe: PracticeRecipe = {
            task: "order_release",
            count: 60,
            seed: 42,
            varied_wording: true,
            ...(pairs ? { pairs: true } : {}),
        };
        busy = true;
        problem = "";
        try {
            const data = await requestExamples(studio, recipe);
            if (!activeEditor || studio.epoch !== epoch) return;
            if (!demoAvailable || scope !== target) {
                problem =
                    "Compute settings changed. Check the account and try again.";
                return;
            }
            load(
                JSON.stringify(data.rows),
                "order-notes-42.json",
                true,
                recipe,
            );
            await tick();
            heading?.focus();
        } catch (err) {
            if (activeEditor && studio.epoch === epoch) problem = message(err);
        } finally {
            busy = false;
        }
    }
    async function appendExamples(n: number) {
        if (
            !generator ||
            wording ||
            !parsed ||
            busy ||
            editing ||
            n < 1 ||
            n + parsed.inputs.length > 1000
        )
            return;
        busy = true;
        problem = "";
        const previous = parsed;
        const kept = review?.rows.length ?? 0;
        try {
            const part = await requestExamples(
                studio,
                { ...generator, count: n },
                previous.inputs.length,
            );
            if (epoch !== studio.epoch || previous !== parsed) return;
            const groups = new Set(previous.inputs.map((r) => r.data?.group));
            if (part.rows.some((r) => groups.has(r.group)))
                throw new Error(
                    "This batch overlaps an existing group. Your examples are unchanged.",
                );
            parsed = {
                ...previous,
                inputs: [
                    ...previous.inputs,
                    ...part.rows.map((row) => ({
                        row: row.row,
                        data: { ...row },
                    })),
                ],
            };
            invalidate();
            offset = Math.floor(kept / pageSize) * pageSize;
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
    function load(
        content: string | ParsedUpload,
        file: string,
        practice = false,
        recipe?: Recipe | PracticeRecipe,
    ) {
        parsed = null;
        choosingPairs = false;
        pairFields = undefined;
        assisted = new Set();
        labeling = null;
        erp = undefined;
        originalSample = undefined;
        edits = [];
        generator = recipe;
        const generatedFile = !!recipe;
        setup = generatedFile ? { model: "", improve: false } : null;
        resetFields();
        sample = practice;
        saveSample = false;
        humanReviewed = false;
        loraEdits = {};
        quick = practice && file === "orders.csv";
        requests = undefined;
        stageSeconds = 0;
        selected = "";
        gpu = "";
        choice = "";
        if (recipe) {
            name =
                "varied_wording" in recipe && recipe.varied_wording
                    ? "order-notes"
                    : "synthetic-tasks";
        } else if (practice) {
            name = quick ? "order-review" : "ticket-routing";
        } else {
            name = "company-examples";
        }
        origin = practice ? "synthetic" : "customer";
        rights = generatedFile
            ? "Faraday synthetic generator " + file
            : practice
              ? "Faraday synthetic practice file"
              : "";
        approver =
            studio.session?.email ||
            (generatedFile
                ? "operator-token"
                : practice
                  ? "practice-reviewer"
                  : "");
        try {
            rawRequests = typeof content === "string" && !practice && !recipe;
            checkGaps = true;
            gapSource = "";
            const next =
                typeof content === "string"
                    ? parseUpload(
                          content,
                          file,
                          rawRequests && !needsPairs ? "guided" : "training",
                      )
                    : content;
            mapping = suggest(next.columns);
            if (rawRequests) {
                const fields = prepareFields(next);
                mapping = fields.mapping;
                extras = fields.extras;
                suggestedExtras = fields.extras;
                withheld = fields.withheld;
                checkFields = fields.incomplete;
            }
            if (practice && file === "fields.csv") {
                name = "score-checks";
                mapping.prompt = "Item";
                extras = ["Score", "Minimum"];
            }
            if (!acceptsPairs || draftTarget?.method === "sft")
                mapping.rejected = "";
            fileName = file;
            parsed = next;
            if (typeof content === "string" && !practice && !recipe) {
                const queue = startLabels(next);
                if (queue && (queue.paired || !needsPairs)) labeling = queue;
                else if (
                    !queue &&
                    (!mapping.answer ||
                        mapping.answer.trim().toLowerCase() === "status") &&
                    !mapping.rejected &&
                    replyColumns(next.columns).first
                )
                    choosingPairs = true;
            }
            pasting = false;
            if (!needsPairs && coverage?.preferAnswers) mapping.rejected = "";
        } catch (err) {
            problem = message(err);
        }
    }
    function message(err: unknown) {
        return err instanceof Error
            ? err.message
            : "Check the workspace connection and try again.";
    }
    function projectTasks(data: ErpDataset, mode: Exercise) {
        const file = mode === "orders" ? "erp-orders" : "erp-plan-audit";
        load(projectExercises(data.tasks, mode), file);
        if (!parsed) return;
        erp = data;
        exercise = mode;
        fileName =
            mode === "orders"
                ? "ERP-Bench · Read orders"
                : "ERP-Bench · Plan audit";
        name = file;
        if (data.published) {
            origin = "synthetic";
            saveSample = true;
            rights = "agentic-labs/erp-bench 1.0.0 · " + file;
        }
    }
    async function showTask(index: number) {
        const spot = review?.rows.findIndex((r) => r.row === index + 1) ?? -1;
        if (spot < 0) {
            problem = "This task is excluded. Check excluded rows.";
            return;
        }
        problem = "";
        offset = Math.floor(spot / pageSize) * pageSize;
        await tick();
        const details = heading
            ?.closest("section")
            ?.querySelector<HTMLDetailsElement>(
                '[data-erp-row="' + (index + 1) + '"]',
            );
        if (details) {
            details.open = true;
            details.querySelector("summary")?.focus();
            details.scrollIntoView({ block: "nearest" });
        }
    }
    async function pick(e: Event & { currentTarget: HTMLInputElement }) {
        const input = e.currentTarget;
        if (!input.files?.length) return;
        const source = input.webkitdirectory
            ? Array.from(input.files)
            : input.files[0];
        input.value = "";
        await readFile(source);
    }
    function cancelRead() {
        if (!currentRead) return;
        currentRead.abort();
        currentRead = undefined;
        progress = undefined;
        busy = false;
    }
    let activeEditor = true;
    onDestroy(() => {
        activeEditor = false;
        currentRead?.abort();
    });
    $effect(() => {
        if (studio.epoch !== epoch) cancelRead();
    });
    async function readFile(file: UploadSource) {
        recheckMessage = "";
        if ((busy && !progress) || studio.epoch !== epoch) return;
        cancelRead();
        const op = new AbortController();
        currentRead = op;
        const active = () =>
            currentRead === op && !op.signal.aborted && studio.epoch === epoch;
        busy = true;
        problem = "";
        try {
            if (Array.isArray(file) && !file.length)
                throw new Error("Drop one file or ERP-Bench folder at a time.");
            if (!(file instanceof File) || /\.zip$/i.test(file.name)) {
                progress = { done: 0, total: 0 };
                const data = await importErpDataset(file, {
                    signal: op.signal,
                    onProgress: (value) => {
                        if (active()) progress = value;
                    },
                });
                if (active()) projectTasks(data, "orders");
                return;
            }
            if (file.size > 1048576) throw new Error("Use a file up to 1 MiB.");
            const contents = await file.text();
            if (
                /^(instruction\.md|task\.toml|scenario_data\.json|optimal_plan\.json)$/i.test(
                    file.name,
                ) &&
                !contents.trimStart().startsWith("[")
            )
                throw new Error(
                    "This looks like one part of a Harbor task. Choose the complete ERP-Bench folder or ZIP.",
                );
            if (active()) load(contents, file.name);
        } catch (err) {
            if (active()) problem = message(err);
        } finally {
            if (currentRead === op) {
                currentRead = undefined;
                progress = undefined;
                busy = false;
            }
        }
    }
    function remove(row: number) {
        excluded = new Set([...excluded, row]);
        humanReviewed = false;
        approved = false;
        problem = "";
        if (review && offset >= review.rows.length)
            offset = Math.max(0, offset - pageSize);
    }
    async function save() {
        if (!canSave || !review || dataset || !validName) return;
        problem = "";
        busy = true;
        const project =
            evalOnly && standalone
                ? "workspace"
                : practice
                  ? "practice"
                  : catalog?.project;
        const target = scope;
        try {
            // Generated groups are already digests. Hashing them again would put the
            // same example in different splits in Studio and in an API submission.
            if (
                generated &&
                review.rows.some((r) => !/^[0-9a-f]{64}$/.test(r.group))
            )
                throw new Error(
                    "The generated group IDs changed. Regenerate the examples.",
                );
            const rows = generated
                ? review.rows
                : await projectRows(review.rows);
            const testGroup = wording ? rows.at(-1)?.group : undefined;
            if (
                wording &&
                (!generator ||
                    !testGroup ||
                    rows.length !== generator.count + wording.count ||
                    rows
                        .slice(generator.count)
                        .some((row) => row.group !== testGroup) ||
                    edits.length ||
                    excluded.size)
            ) {
                throw new Error(
                    "The test set changed. Generate a new preview.",
                );
            }
            if (
                saveBlocked ||
                permission ||
                scope !== target ||
                approvalScope !== target ||
                !project ||
                epoch !== studio.epoch ||
                !approved
            )
                return;
            const payload = {
                name: name.trim(),
                project,
                evidence_kind: origin,
                approved_by: approver.trim(),
                principals: [approver.trim()],
                rights_ref: rights.trim(),
                approved_for_training_and_evaluation: approved,
                ...(testGroup ? { test_only_group: testGroup } : {}),
                rows: assisted.size
                    ? rows.map((row) =>
                          assisted.has(row.row)
                              ? { ...row, model_assisted: true }
                              : row,
                      )
                    : rows,
            };
            if (practice) {
                const result = await checkDataset(studio, {
                    practice: payload,
                });
                if (epoch !== studio.epoch || !practice) return;
                report = result;
                await tick();
                heading?.focus();
                return;
            }
            const body = JSON.stringify(
                evalOnly
                    ? { ...payload, approve_retained_copy: true }
                    : payload,
            );
            if (new TextEncoder().encode(body).length > 2 * 1024 * 1024) {
                problem =
                    "Reviewed rows exceed 2 MiB. Exclude some rows before saving. Nothing was sent.";
                return;
            }
            const pin =
                evalOnly && standalone ? undefined : trainingProfile(catalog);
            const result = await studio.api<{
                dataset: DataArtifact;
                evaluation?: EvalCheck;
            }>(
                evalOnly ? "/v1/data/eval-suites" : "/v1/data/reviewed-uploads",
                {
                    method: "POST",
                    timeoutMs: 90000,
                    headers: pin
                        ? { "X-Faraday-Profile-SHA256": pin }
                        : undefined,
                    body,
                },
            );
            if (studio.epoch !== epoch) return;
            const d = result.dataset;
            if (
                !d?.id ||
                d.kind !== "datasets" ||
                d.evidence_kind !== origin ||
                d.project !== project ||
                !d.counts ||
                !d.counts.train ||
                !d.counts.dev ||
                !d.counts.test
            )
                throw new Error(
                    "Check Data for the saved dataset before trying again.",
                );
            if (evalOnly) setup = { model: "", improve: false };
            gapSource =
                rawRequests &&
                !paired &&
                !draftTarget &&
                checkGaps &&
                review.rows.length >= 6
                    ? d.id
                    : "";
            dataset = d;
            parsed = null;
            resetJoin();
            edits = [];
            studio.dataTab = "datasets";
            if (evalOnly && !result.evaluation)
                throw new Error("Dataset saved. Retry the evaluation check.");
            await checkAndQuote(
                evalOnly ? result.evaluation : undefined,
                target,
            );
        } catch (err) {
            problem =
                message(err) +
                (evalOnly && !dataset
                    ? " Check Data for the saved dataset before trying again."
                    : "");
        } finally {
            busy = false;
        }
    }
    let selectedDataset = $state("");
    let savedSelection = $state("");
    const saved = $derived(
        !draftTarget &&
            !generate &&
            !pasting &&
            !parsed &&
            !dataset &&
            !viewer &&
            !standalone &&
            !local &&
            !studio.managed.error &&
            studio.connected &&
            studio.epoch === epoch &&
            catalog?.project &&
            (catalog.available || setupEvals) &&
            !invalidDestination &&
            (cluster || catalog.execution === "aws-sagemaker")
            ? savedUploads(studio.workspace)
            : [],
    );
    const candidate = $derived(
        savedSelection === scope
            ? saved.find((d) => d.id === selectedDataset)
            : undefined,
    );
    const issue = $derived(
        candidate && studio.workspace && catalog
            ? savedIssue(candidate, catalog, studio.workspace)
            : "",
    );

    async function reopen() {
        const entry = candidate;
        const target = scope;
        const workspace = studio.workspace;
        if (!entry || !workspace || issue || busy || studio.managed.pending)
            return;
        problem = "";
        busy = true;
        try {
            const [manifest, original] = await Promise.all([
                loadArtifact(studio, entry),
                entry.training_variants
                    ? loadArtifact(studio, {
                          kind: "datasets",
                          id: entry.training_variants.source_dataset,
                      })
                    : undefined,
            ]);
            if (!activeEditor || epoch !== studio.epoch || !studio.connected)
                return;
            if (
                target !== scope ||
                issue ||
                !candidate ||
                candidate.id !== entry.id ||
                workspace.tenant !== studio.workspace?.tenant ||
                studio.managed.pending
            )
                throw new Error(
                    "The data or connection changed. Review the dataset again.",
                );
            rights = verifySavedUpload(
                candidate,
                manifest,
                workspace.tenant,
                original,
            );
            // Recheck the existing evaluation without retaining another copy.
            setup = null;
            origin = candidate.evidence_kind;
            fromSaved = true;
            approver = studio.session?.email || "operator-token";
            dataset = {
                ...candidate,
                follow_ups_available: manifest.follow_ups_available,
            };
            await checkAndQuote(undefined, target);
        } catch (error) {
            if (activeEditor && epoch === studio.epoch)
                problem = message(error);
        } finally {
            busy = false;
        }
    }
    async function checkAndQuote(completed?: EvalCheck, reviewedScope = scope) {
        if (!dataset || studio.epoch !== epoch || !studio.connected) return;
        const source = dataset;
        busy = true;
        problem = "";
        report = null;
        quote = null;
        try {
            await tick();
            if (!activeEditor || studio.epoch !== epoch || !studio.connected)
                return;
            heading?.focus();
            const result = await checkDataset(
                studio,
                {
                    dataset: source,
                    // Standalone saves include a retained evaluation copy. Validate its
                    // receipt even when this draft won't request a benchmark or a quote.
                    setup: draftTarget && !evalOnly ? null : setup,
                },
                completed,
            );
            if (
                !activeEditor ||
                studio.epoch !== epoch ||
                source.id !== dataset?.id
            )
                return;
            await studio.refresh();
            if (
                !activeEditor ||
                studio.epoch !== epoch ||
                source.id !== dataset?.id
            )
                return;
            report = result;
            reportScope = reviewedScope;
            if (draftTarget) {
                await tick();
                if (studio.epoch === epoch) reviewHeading?.focus();
            } else if (scope !== reviewedScope) {
                problem =
                    "Dataset saved. Compute settings changed. Check the destination and review the run again.";
            } else if (!evalOnly) await prepare();
        } catch (err) {
            if (studio.epoch === epoch) problem = message(err);
        } finally {
            busy = false;
        }
    }
    function prepare() {
        return reviewTraining(
            balanceDataset === dataset?.id && method === "sft",
        );
    }
    const recheckDisabled = $derived(
        busy ||
            blocked ||
            permission ||
            !!studio.managed.pending ||
            !checked ||
            !!settingsIssue,
    );
    function reduceRequests() {
        const seconds = timing?.stage_limit_seconds;
        if (
            recheckDisabled ||
            (!fit && !seconds) ||
            !quote ||
            quote.request.source.id !== dataset?.id ||
            quote.request.model !== model ||
            quote.request.recipe.method !== method ||
            (quote.request.instance_type ?? "") !== gpu
        )
            return;
        requests = fit?.serving_requests ?? 0;
        stageSeconds = seconds ?? 0;
        return reviewTraining(
            quote.request.recipe.order_balance === "v1",
            quote,
        );
    }
    function reviewCheaperGpu() {
        if (
            recheckDisabled ||
            !cheaperGpu ||
            !quote ||
            quote.request.source.id !== dataset?.id ||
            quote.request.model !== model ||
            quote.request.recipe.method !== method
        )
            return;
        gpu = cheaperGpu.instance_type;
        return reviewTraining(quote.request.recipe.order_balance === "v1");
    }
    async function handleRunError(err: unknown) {
        if (epoch !== studio.epoch || !activeEditor) return;
        problem = message(err);
        // A pause can race the dataset check or the quote. Only re-read the
        // current profile. Retry the quote or start only on another click.
        if (account && err instanceof ApiError && err.status === 409) {
            try {
                await refreshBudgetCatalog(studio);
                if (epoch === studio.epoch && needsBudget) problem = "";
            } catch {
                if (epoch === studio.epoch)
                    problem =
                        "Dataset saved. Refresh the connection to check the budget.";
            }
        }
    }
    async function reviewTraining(balance: boolean, reducedFrom?: Quote) {
        if (
            needsBudget ||
            settingsIssue ||
            !dataset ||
            !checked ||
            blocked ||
            permission ||
            studio.managed.pending ||
            (method === "reward" && origin === "customer" && !humanReviewed) ||
            dataset.project !== catalog?.project
        )
            return;
        busy = true;
        problem = "";
        quote = null;
        retrySelected = false;
        const id = crypto.randomUUID();
        const useQuick = compact;
        const fullTest = !!wording && method !== "reward";
        const timeLimit = stageLimit;
        const target = scope;
        try {
            const result = await studio.post<Quote>(
                "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
                {
                    id,
                    name: runLabel(dataset.name ?? ""),
                    dataset: dataset.id,
                    method: automatic ? "auto" : method,
                    ...(fullTest ? { full_test_split: true } : {}),
                    ...(timeLimit ? { stage_limit_seconds: timeLimit } : {}),
                    ...(method === "reward"
                        ? {
                              feedback_origin:
                                  origin === "synthetic"
                                      ? "synthetic"
                                      : "human",
                              feedback_ref: rights.trim(),
                          }
                        : {}),
                    model,
                    ...(gpu ? { instance_type: gpu } : {}),
                    metric: dataset.metric ?? "exact_match",
                    lora_rank: 16,
                    ...overrides,
                    ...(method !== "reward" && requests !== undefined
                        ? { serving_requests: requests }
                        : {}),
                    ...(useQuick ? { short_answers: true, max_steps: 64 } : {}),
                    ...(balance ? { order_balance: true } : {}),
                },
            );
            if (epoch !== studio.epoch) return;
            if (scope !== target)
                throw new Error(
                    "Compute settings changed. Review the run again.",
                );
            const req = result?.request;
            if (
                result?.reserved !== false ||
                result.data_origin !== origin ||
                req?.id !== id ||
                req.capacity_retry_usd !== undefined ||
                result.workflow?.limits_usd?.capacity_retry !== undefined ||
                (reducedFrom &&
                    !matchesReduction(reducedFrom, result, timeLimit)) ||
                req.source.id !== dataset.id ||
                req.source.kind !== "datasets" ||
                req.model !== model ||
                req.recipe.order_balance !== (balance ? "v1" : undefined) ||
                (balance && !result.raw_order_review) ||
                (fullTest &&
                    req.evaluation.max_samples !== dataset.counts?.test) ||
                timeLimit !== stageLimit ||
                (timeLimit &&
                    (req.training_timeout_seconds !== timeLimit ||
                        req.serving_seconds !== timeLimit)) ||
                (req.instance_type ?? "") !== gpu ||
                (method !== "reward" &&
                    requests !== undefined &&
                    req.serving_requests !== requests) ||
                useQuick !== compact ||
                !matchesSettings(overrides, req.recipe) ||
                (useQuick &&
                    (req.recipe.max_steps !== 64 ||
                        req.recipe.max_length !== 512 ||
                        req.evaluation.max_tokens !== 32 ||
                        req.evaluation.min_score !== 1)) ||
                (automatic &&
                    (result.recommendation?.method !== method ||
                        result.recommendation.adapter !== "lora")) ||
                req.recipe.method !== method ||
                req.evaluation.metric !== (dataset.metric ?? "exact_match")
            )
                throw new Error("Settings changed. Review this run again.");
            trainingProfile(catalog, result);
            if (!quotePricesMatch(catalog, result)) {
                await refreshBudgetCatalog(studio, undefined, "upload");
                throw new Error(
                    "GPU prices changed. Select Review run to see the current prices.",
                );
            }
            balanceDataset = balance ? req.source.id : "";
            quote = result;
        } catch (err) {
            await handleRunError(err);
        } finally {
            busy = false;
        }
    }
    async function start() {
        if (
            !quote ||
            needsBudget ||
            quote.launch_blocked ||
            quote.raw_order_review?.min_score === null ||
            !checked ||
            reviewingVariants ||
            quote.request.source.id !== dataset?.id ||
            busy ||
            blocked ||
            permission ||
            studio.managed.pending ||
            dataset?.project !== catalog?.project ||
            settingsIssue ||
            !matchesSettings(overrides, quote.request.recipe) ||
            quote.request.recipe.method !== method ||
            quote.request.model !== model ||
            (stageLimit &&
                (quote.request.training_timeout_seconds !== stageLimit ||
                    quote.request.serving_seconds !== stageLimit)) ||
            (quote.request.instance_type ?? "") !== gpu
        )
            return;
        busy = true;
        problem = "";
        const approved =
            retrySelected && retryOffer
                ? {
                      ...quote,
                      request: {
                          ...quote.request,
                          capacity_retry_usd: retryOffer.max_serving_usd,
                      },
                      workflow: retryOffer.workflow,
                  }
                : quote;
        try {
            trainingProfile(catalog, approved);
            if (!quotePricesMatch(catalog, approved))
                throw new Error(
                    "GPU prices changed. Select Review run to see the current prices.",
                );
            const run = await submitManagedRun(
                studio,
                approved.request,
                undefined,
                approved.profile_sha256,
                approved.workflow?.version_sha256,
            );
            if (!activeEditor || epoch !== studio.epoch || !studio.connected)
                return;
            interrupted = run ? null : approved;
            quote = null;
            if (run) {
                close();
                openManagedRun(studio, run);
            }
        } catch (err) {
            quote = null;
            await handleRunError(err);
        } finally {
            busy = false;
        }
    }
    // A quick start enters the same review, split and approval flow as the generator.
    untrack(() => {
        if (initialFolder) void readFile(initialFolder);
        else if (initialFile) void readFile(initialFile);
        else if (initialOrders) {
            load(practiceOrders(), "orders.csv", true);
            if (
                initialRepair !== undefined &&
                review?.skipped.some((r) => r.row === initialRepair)
            )
                editRow(initialRepair);
        } else if (practiceSet) {
            const { recipe, data } = practiceSet;
            load(
                JSON.stringify(data.rows),
                "practice-" + recipe.task + "-" + recipe.seed + ".json",
                true,
                recipe,
            );
            name = matchedOrders(recipe)
                ? "order-checks"
                : "practice-" + recipe.task;
        } else if (exampleBatch)
            load(
                JSON.stringify(exampleBatch.rows),
                "generated-compare-" + thresholdRecipe.seed + ".json",
                true,
                { ...thresholdRecipe },
            );
    });
    let settingsOpen = $state(false);
    let toolsOpen = $state(false);
    // Kept across quotes, so changing a setting does not fold the cost detail.
    const fillGaps = $derived(
        !evalOnly &&
            !!dataset &&
            gapSource === dataset.id &&
            report?.training_gaps === true,
    );
    // Match the limit start() submits, including storage and a selected retry.
    // Round up so the headline never understates it.
    function maximum(q: NonNullable<typeof quote>) {
        const plan =
            retrySelected && retryOffer ? retryOffer.workflow : q.workflow;
        const holds =
            Number(q.compute_hold_usd) +
            (method !== "reward" && q.request.serving_requests
                ? Number(q.inference_hold_usd)
                : 0);
        const total = Math.max(holds, Number(plan?.limits_usd.combined ?? 0));
        // A rounded-up cent can exceed the actual balance even when this quote fits.
        if (q.request.instance_type && !retrySelected)
            return managedMoney(total);
        return "$" + (Math.ceil(total * 100 - 1e-6) / 100).toFixed(2);
    }
</script>

<section
    class={[
        "@container mx-auto w-full min-w-0 bg-card py-2 sm:py-4",
        parsed && !generated ? "max-w-[80rem]" : "max-w-5xl",
    ]}
    aria-label="Upload and train"
>
    <div class="mb-5 flex items-center justify-between gap-2 border-b pb-4">
        <ol
            class="flex items-center gap-2 text-xs font-medium sm:gap-3 sm:text-sm"
            aria-label="Training steps"
        >
            {#each [generate ? "Generate" : pasting ? "Paste" : "Upload", "Clean", draftTarget ? "Evals" : localLabels || (catalog?.local_dataset_lora && !paired && standalone) ? "Compare" : practice || evalOnly || standalone ? "Evals" : "Evals & cost"] as label, i (i)}
                <li
                    class={[
                        "flex items-center gap-1.5 sm:gap-2",
                        step < i + 1 ? "text-muted-foreground" : "text-primary",
                    ]}
                    aria-current={step === i + 1 ? "step" : undefined}
                >
                    {#if i > 0}<span
                            aria-hidden="true"
                            class="mr-1 hidden h-px w-8 bg-border sm:inline-block"
                        ></span>{/if}
                    <span
                        class={[
                            "grid size-5 shrink-0 place-content-center rounded-full text-xs sm:size-6",
                            step === i + 1
                                ? "bg-primary text-primary-foreground"
                                : step > i + 1
                                  ? "bg-primary/10"
                                  : "bg-muted",
                        ]}
                    >
                        {#if step > i + 1}<CheckIcon
                                class="size-3.5"
                                strokeWidth={2.5}
                            />{:else}{i + 1}{/if}
                    </span>
                    {label}
                </li>
            {/each}
        </ol>
        <Button variant="ghost" size="sm" disabled={busy} onclick={close}>
            Close
        </Button>
    </div>
    {#if draftTarget && !checked}
        <p class="mb-2 text-sm wrap-anywhere text-muted-foreground">
            For {draftTarget.name}. Review the saved data before updating the
            draft.
        </p>
    {/if}
    <h2
        hidden={!!draftTarget && checked}
        class="studio-title scroll-mt-24 outline-none"
        tabindex="-1"
        bind:this={heading}
    >
        {report?.practice
            ? "Sample evaluation"
            : dataset
              ? reviewingVariants
                  ? "Review synthetic examples"
                  : checked
                    ? localLabels
                        ? "Train and compare"
                        : evalOnly
                          ? "Evaluation ready"
                          : local
                            ? "Review local CPU training"
                            : targetName === "AWS"
                              ? "Review training"
                              : "Review training on " + targetName
                    : "Check your evals"
              : parsed
                ? "Check your examples"
                : generate
                  ? "Generate synthetic data"
                  : pasting
                    ? "Paste your examples"
                    : (standalone || setupEvals) && !catalog?.local_dataset_lora
                      ? "Build an evaluation"
                      : "Train on your own examples"}
    </h2>
    {#if setupEvals && account && !permission && !practice}
        <p class="mt-2 text-sm text-muted-foreground">
            {displayAccount(account)} · {catalog?.project} · Training is off.
            {checked
                ? "After activation, choose Use saved data in Training."
                : "Save reviewed examples and build evals now."}
        </p>
    {/if}
    {#if !draftTarget && !standalone && !setupEvals && !local && epoch === studio.epoch && !permission && !report}
        <CustomerBudget />
    {/if}
    {#if !dataset && !draftTarget && !standalone && !local && !studio.managed.error && epoch === studio.epoch && method !== "reward" && !permission}
        <TrainingMinimum {catalog} />
    {/if}
    {#if demoAvailable}
        <div
            class="my-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/30 p-4 text-sm"
        >
            <div class="min-w-0">
                <p class="font-medium">
                    {syntheticOnly
                        ? "Only synthetic examples can be saved"
                        : "Try a synthetic dataset"}
                </p>
                <p class="mt-1 text-muted-foreground">
                    {#if canRecheckFile}
                        Your file stays on this device. {setupEvals
                            ? "Refresh after your operator enables jobs to continue with this file."
                            : "Refresh to check this workspace’s upload permissions."}
                    {:else if permission}
                        Replace this preview with 60 generated examples. Your
                        file stays on your device.
                    {:else if syntheticOnly}
                        Try 60 generated examples. Company files are preview
                        only.
                    {:else}
                        Review 60 examples before saving. No files or model
                        calls needed.
                    {/if}
                </p>
                {#if canRecheckFile && recheckMessage}
                    <p role="status" class="mt-1 font-medium">
                        {recheckMessage}
                    </p>
                {/if}
            </div>
            <div class="flex flex-wrap gap-2">
                {#if canRecheckFile}
                    <Button disabled={busy} onclick={recheckFile}>
                        Refresh profile
                    </Button>
                {/if}
                <Button variant="outline" disabled={busy} onclick={demoOrders}>
                    {busy ? "Preparing…" : "Try generated examples"}
                </Button>
            </div>
        </div>
    {/if}
    {#if report?.practice}
        <p class="mt-2 text-sm text-muted-foreground">
            Synthetic examples · Nothing saved · No GPU used
        </p>
        <EvalSummary {report} />
        <div class="flex flex-wrap items-center gap-2">
            {#if (standalone || setupEvals) && practice && !paired && studio.workspace?.workspace_role !== "viewer"}
                <Button
                    disabled={busy}
                    onclick={async () => {
                        // Approval for a temporary check never carries over to storage.
                        invalidate();
                        approvalScope = "";
                        saveSample = true;
                        await tick();
                        heading?.focus();
                    }}
                >
                    Review for training
                </Button>
            {/if}
            <Button variant="outline" onclick={invalidate}>
                Back to examples
            </Button>
        </div>
    {:else if progress}
        <div class="my-4 rounded-lg border p-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
                <p class="text-sm font-medium" role="status">
                    {progress.total
                        ? "Reading " +
                          progress.done +
                          " of " +
                          progress.total +
                          " tasks"
                        : "Scanning ERP-Bench files…"}
                </p>
                <div class="flex flex-wrap items-center gap-2">
                    <input
                        id="training-export"
                        type="file"
                        class="hidden"
                        aria-label="Replacement ZIP or data file"
                        accept=".zip,.csv,.tsv,.json,.jsonl,.ndjson"
                        bind:this={replacement}
                        onchange={pick}
                    />
                    <Button
                        variant="ghost"
                        size="sm"
                        onclick={() => replacement?.click()}
                    >
                        Choose another file
                    </Button>
                    <Button variant="outline" size="sm" onclick={cancelRead}>
                        Cancel import
                    </Button>
                </div>
            </div>
            <progress
                aria-label="ERP-Bench import"
                class="mt-3 block h-1.5 w-full accent-primary"
                max={progress.total || 1}
                value={progress.total ? progress.done : undefined}
            ></progress>
        </div>
    {:else if !parsed && !dataset}
        {#if saved.length}
            <div class="my-4 grid min-w-0 gap-2 rounded-lg border p-3 text-sm">
                <div class="flex flex-wrap items-end gap-2">
                    <label class="grid min-w-0 flex-1 basis-64 gap-1">
                        <span class="font-medium">Use saved data</span>
                        <select
                            aria-label="Saved dataset"
                            class="h-9 w-full min-w-0 rounded-md border bg-background px-2"
                            disabled={busy}
                            value={candidate?.id ?? ""}
                            onchange={(event) => {
                                selectedDataset = event.currentTarget.value;
                                savedSelection = scope;
                                problem = "";
                            }}
                        >
                            <option value="">Choose reviewed examples</option>
                            {#each saved as d (d.id)}
                                <option value={d.id}>
                                    {d.name}{d.training_variants
                                        ? " · " + addedExamples(d)
                                        : ""} · {d.id.slice(0, 8)} · {d.project}
                                </option>
                            {/each}
                        </select>
                    </label>
                    <Button
                        variant="outline"
                        disabled={!candidate ||
                            busy ||
                            !!issue ||
                            !!studio.managed.pending}
                        onclick={reopen}
                    >
                        {setupEvals
                            ? "Check saved evals"
                            : "Check evals and cost"}
                    </Button>
                </div>
                {#if issue}
                    <p role="alert">{issue}</p>
                {:else if studio.managed.pending}
                    <p role="status">
                        Check your last submission in Training first.
                    </p>
                {:else if candidate}
                    <p role="status" class="text-muted-foreground">
                        {candidate.evidence_kind === "customer"
                            ? "Company data"
                            : "Synthetic data"} · {candidate.counts?.train} train
                        · {candidate.counts?.dev} dev · {candidate.counts?.test} test.
                        {#if candidate.training_variants}
                            <span class="block font-mono text-xs">
                                Version {candidate.id.slice(0, 8)} · Original {candidate.training_variants.source_dataset.slice(
                                    0,
                                    8,
                                )}
                            </span>
                        {/if}
                        Checking starts no jobs.
                    </p>
                {/if}
            </div>
        {/if}
        <UploadStart
            canUseMediaPairs={!catalog?.customer_sft_only &&
                !!(
                    standalone ||
                    compatible("dpo").length ||
                    compatible("reward").length
                )}
            {readFile}
            initialPaste={pasting}
            {generate}
            {busy}
            {pick}
            {load}
            feedback={!!(
                standalone ||
                compatible("dpo").length ||
                compatible("reward").length
            )}
        />
    {:else if parsed && labeling && !viewer && epoch === studio.epoch && !dataset}
        {#if labeling.context && labeling.rows.length}
            <ContextOptions
                source={labeling}
                context={labeling.context}
                choose={(rows) => {
                    if (labeling)
                        labeling = {
                            rows,
                            omitted: labeling.omitted,
                            paired: false,
                        };
                }}
                mapColumns={() => (labeling = null)}
                cancel={cancelLabels}
            />
        {:else}
            <LabelReplies
                source={labeling}
                allowPairs={acceptsPairs && draftTarget?.method !== "sft"}
                requirePairs={needsPairs}
                {allowDrafts}
                {profile}
                mapColumns={(labeling.paired ? canMapPairs : canLabel)
                    ? () => {
                          choosingPairs = !!labeling?.paired;
                          labeling = null;
                      }
                    : undefined}
                finish={(data, pairs, drafted) => {
                    if (
                        !busy &&
                        epoch === studio.epoch &&
                        (!pairs || acceptsPairs)
                    ) {
                        load(data, fileName);
                        if (!data.columns.includes("group"))
                            mapping.group = independent;
                        assisted = drafted;
                    }
                }}
                cancel={cancelLabels}
            />
        {/if}
    {:else if parsed && canMapPairs && choosingPairs}
        <ImportPairs
            source={parsed}
            {mapping}
            previous={pairFields}
            disabled={busy}
            back={() => {
                choosingPairs = false;
                pairFields = undefined;
            }}
            choose={(queue, fields) => {
                if (!canMapPairs || busy) return;
                pairFields = fields;
                invalidate();
                labeling = queue;
            }}
        />
    {:else if parsed}
        <div class="mt-3 flex flex-wrap items-center gap-3 text-sm">
            <strong class="max-w-full truncate">{fileName}</strong><span>
                {parsed.inputs.length} rows · {origin === "customer"
                    ? "Company data"
                    : generated || saveSample
                      ? "Synthetic data"
                      : "Synthetic practice"}
            </span>
            {#if canMapPairs}
                <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onclick={() => {
                        invalidate();
                        choosingPairs = true;
                    }}
                >
                    Review two replies
                </Button>
            {/if}
            <Button
                variant="link"
                size="sm"
                disabled={busy}
                onclick={() => {
                    if (practiceSet) return close();
                    parsed = null;
                    resetFields();
                }}
            >
                {practiceSet
                    ? "Back to monitor"
                    : generated
                      ? "Start over"
                      : "Change file"}
            </Button>
        </div>
        {#if originalSample}
            <p class="mt-2 text-sm" role="status">
                Manual edits count as company data.
                {permission
                    ? "Undo all edits to use the original sample."
                    : "Review permissions before saving."}
            </p>
        {/if}
        {#snippet sourceControls(parsed: ParsedUpload)}
            <div
                class={generated
                    ? ""
                    : "min-w-0 border-y py-4 @min-[66rem]:col-start-2 @min-[66rem]:row-start-1 @min-[66rem]:rounded-2xl @min-[66rem]:border @min-[66rem]:bg-muted/65 @min-[66rem]:p-5"}
            >
                {#if generated}
                    <div class="my-3">
                        {#if matchedOrders(generator)}
                            <p class="mb-3 text-xs text-muted-foreground">
                                Four versions per order. Only stock and QA
                                change. Versions of the same order stay together
                                in training or evaluation.
                            </p>
                        {/if}
                        <MoreExamples
                            count={parsed.inputs.length}
                            step={matchedOrders(generator) ? 4 : 1}
                            disabled={busy || !!editing}
                            append={appendExamples}
                        />
                    </div>
                {:else}
                    {@const canReject =
                        allowPairs &&
                        (standalone ||
                            compatible("dpo").length > 0 ||
                            compatible("reward").length > 0)}
                    {#if erp}
                        {@const source = erp}
                        <ErpReview
                            tasks={source.tasks}
                            mode={exercise}
                            disabled={busy ||
                                !!editing ||
                                !!edits.length ||
                                !!excluded.size}
                            change={(mode) => projectTasks(source, mode)}
                            jump={showTask}
                        />
                    {:else}
                        <h3 class="mb-4 hidden font-medium @min-[66rem]:block">
                            Columns
                        </h3>
                        <fieldset
                            disabled={busy}
                            class={[
                                "grid min-w-0 grid-cols-2 items-end gap-x-3 gap-y-2 @min-[66rem]:!grid-cols-1 @min-[66rem]:gap-y-4 @min-[66rem]:[&_select]:bg-background",
                                canReject && !creatingAnswers
                                    ? "@min-[48rem]:grid-cols-4"
                                    : "@min-[36rem]:grid-cols-3",
                            ]}
                        >
                            <legend class="sr-only">File columns</legend>
                            {#each roles as role (role)}
                                <label class="min-w-0 text-sm font-medium">
                                    {labels[role]}
                                    <select
                                        class="mt-1 block h-10 w-full min-w-0 truncate rounded-lg border bg-muted/50 px-2 text-sm font-normal focus-visible:ring-2 focus-visible:ring-ring sm:h-9"
                                        value={mapping[role]}
                                        onchange={(e) => {
                                            mapping[role] =
                                                e.currentTarget.value;
                                            resetFields();
                                        }}
                                    >
                                        <option value="">
                                            {role === "answer" && canLabel
                                                ? "No answers yet"
                                                : "Select column"}
                                        </option>
                                        {#if role === "group"}<option
                                                value={independent}
                                            >
                                                Each question is independent
                                            </option>{/if}
                                        {#each parsed.columns as column (column)}<option
                                                value={column}
                                                disabled={privateHeader(column)}
                                            >
                                                {column}
                                            </option>{/each}
                                    </select>
                                </label>
                            {/each}
                            {#if canReject && !creatingAnswers}
                                <label class="min-w-0 text-sm font-medium">
                                    Rejected answer <span
                                        class="max-sm:sr-only"
                                    >
                                        · {needsPairs ? "required" : "optional"}
                                    </span>
                                    <select
                                        class="mt-1 block h-10 w-full min-w-0 truncate rounded-lg border bg-muted/50 px-2 text-sm font-normal focus-visible:ring-2 focus-visible:ring-ring sm:h-9"
                                        disabled={busy}
                                        value={mapping.rejected ?? ""}
                                        onchange={(e) => {
                                            mapping.rejected =
                                                e.currentTarget.value;
                                            selected = "";
                                            choice = "";
                                            resetFields();
                                        }}
                                    >
                                        <option value="">None</option>
                                        {#each parsed.columns as col (col)}<option
                                                value={col}
                                                disabled={privateHeader(col)}
                                            >
                                                {col}
                                            </option>{/each}
                                    </select>
                                </label>
                            {/if}
                        </fieldset>
                        {#if canReject}
                            {#if coverage && coverage.pairs < coverage.examples}
                                <p class="mt-1 text-xs text-muted-foreground">
                                    {coverage.examples} approved answers · {coverage.pairs}
                                    usable pairs.
                                    {#if coverage.preferAnswers}
                                        SFT keeps more of your examples. Choose
                                        the rejected answer column to use pairs
                                        instead.
                                    {:else}
                                        Choose approved answers only to keep
                                        examples without a usable pair.
                                    {/if}
                                </p>
                            {/if}
                        {:else if catalog?.customer_sft_only && origin === "customer"}
                            <p class="mt-2 text-sm text-muted-foreground">
                                This workspace permits supervised training only
                                for company data. Rejected answers stay local.
                            </p>
                        {/if}
                        {#if !sample && !permission && !uploadsDisabled && !invalidDestination && !viewer}
                            {#key parsed}
                                {#key JSON.stringify( [mapping, extras, mask, canReject, [...excluded]] )}
                                    <ColumnAdvisor
                                        {parsed}
                                        pairs={canReject}
                                        disabled={busy ||
                                            !!editing ||
                                            studio.epoch !== epoch ||
                                            !studio.connected}
                                        {excluded}
                                        {mask}
                                        apply={(next, fields) => {
                                            resetJoin();
                                            withheld = [];
                                            mapping = next;
                                            extras = fields;
                                            selected = "";
                                            choice = "";
                                            editLoRA({});
                                            invalidate();
                                        }}
                                    />
                                {/key}
                            {/key}
                        {/if}
                        {#if !creatingAnswers}
                            <InputColumns
                                available={extraColumns(parsed, mapping)}
                                selected={extras}
                                disabled={busy || !!editing}
                                change={(values) => {
                                    extras = values;
                                    withheld = [];
                                    invalidate();
                                }}
                            />
                        {/if}
                    {/if}
                {/if}
            </div>
        {/snippet}
        <div
            class={singleColumn
                ? "mx-auto mt-5 max-w-2xl"
                : !generated
                  ? "mt-5 grid min-w-0 gap-6 @min-[66rem]:grid-cols-[minmax(0,1fr)_19.5rem] @min-[66rem]:items-start @min-[66rem]:gap-8"
                  : ""}
        >
            {#if wording}
                <p class="my-3 text-sm text-muted-foreground">
                    The last {wording.count} questions are for the final test only.
                    Generate a new set to change these examples.
                </p>
            {:else if !singleColumn}
                {@render sourceControls(parsed)}
            {/if}
            <div class="min-w-0">
                {#if creatingAnswers}
                    {#key JSON.stringify( [fileName, mapping.prompt, mapping.group] )}
                        <RequestSetup
                            source={parsed}
                            {mapping}
                            disabled={busy}
                            choose={(queue) => {
                                if (!canLabel || busy) return;
                                invalidate();
                                labeling = queue;
                            }}
                        />
                    {/key}
                {:else if !review}<p class="mt-3 text-sm">
                        Use one ID per order, ticket or case. If each question
                        stands alone, select “Each question is independent”.
                    </p>
                {:else}
                    {#if rawRequests}
                        {#if !paired && !draftTarget && !evalOnly && review.rows.length >= 6}
                            <Button
                                variant="link"
                                size="sm"
                                disabled={busy}
                                aria-pressed={checkGaps}
                                onclick={() => {
                                    checkGaps = !checkGaps;
                                    invalidate();
                                }}
                            >
                                {checkGaps
                                    ? "✓ Preview synthetic examples for gaps after save"
                                    : "Preview synthetic examples for gaps after save"}
                            </Button>
                        {/if}
                        <UploadHealth
                            rows={review.rows}
                            total={parsed.inputs.length}
                            method={methodLabel[recommended]}
                            extras={inputs}
                            {withheld}
                            incomplete={checkFields.filter(
                                (k) => !inputs.includes(k),
                            )}
                            feedback={/^corrected[ ._-]?answer$/i.test(
                                mapping.answer,
                            )}
                        />
                        {#if joined}
                            <Button
                                size="sm"
                                variant="link"
                                disabled={busy}
                                onclick={() => {
                                    resetJoin();
                                    invalidate();
                                }}
                            >
                                Remove matched context
                            </Button>
                        {:else if lookup}
                            {#if matching}
                                {#key lookup}
                                    <MatchContext
                                        {lookup}
                                        finish={(result) => {
                                            matching = false;
                                            if (
                                                !result ||
                                                !parsed ||
                                                busy ||
                                                epoch !== studio.epoch
                                            )
                                                return;
                                            joined = includeFacts(
                                                parsed,
                                                mapping,
                                                result,
                                            );
                                            invalidate();
                                        }}
                                    />
                                {/key}
                            {:else}
                                <Button
                                    size="sm"
                                    variant="outline"
                                    disabled={busy || !!editing}
                                    onclick={() => {
                                        matching = true;
                                        invalidate();
                                    }}
                                >
                                    Match a second file
                                </Button>
                            {/if}
                        {/if}
                    {/if}
                    {#if review.copies.length}
                        <div
                            class="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/5 p-3 text-sm"
                            role="alert"
                        >
                            <p class="min-w-0 flex-1 basis-64 wrap-anywhere">
                                <strong>{review.copies.join(", ")}</strong> repeats
                                the approved answer on every retained row. Remove
                                it from the inputs so the model can’t copy the answer.
                            </p>
                            <Button
                                size="sm"
                                variant="outline"
                                disabled={busy || !!editing}
                                onclick={() => {
                                    if (!review) return;
                                    const copied = review.copies;
                                    if (copied.includes("context")) resetJoin();
                                    extras = extras.filter(
                                        (column) => !copied.includes(column),
                                    );
                                    invalidate();
                                }}
                            >
                                Remove copied answers
                            </Button>
                        </div>
                    {/if}
                    <div
                        class="flex flex-wrap items-baseline gap-x-4 gap-y-1 pb-1 text-sm tabular-nums"
                    >
                        {#if inputs.length}
                            <Button
                                size="sm"
                                variant="link"
                                onclick={() => (showInput = !showInput)}
                            >
                                {showInput ? "Show fields" : "Show JSON"}
                            </Button>
                        {/if}
                        <strong class="text-emerald-800 dark:text-emerald-300">
                            {review.rows.length} ready
                        </strong><span>
                            {review.groups} groups
                        </span>
                        {#if draftTarget}
                            <span>{draftMethodName(draftTarget.method)}</span>
                        {:else if (practice || blocked) && review.groups >= 3 && !review.copies.length}
                            <span>Suggested · {methodLabel[recommended]}</span>
                        {/if}
                        {#if review.skipped.length}<span class="font-medium">
                                {review.skipped.length} excluded
                            </span>{/if}
                        {#if !generated && parsed.columns.length > usedColumns.length}
                            {@const unused =
                                parsed.columns.length - usedColumns.length}
                            <span
                                class="text-xs text-muted-foreground @min-[36rem]:ml-auto"
                            >
                                {unused} unused {unused === 1
                                    ? "column stays"
                                    : "columns stay"} local
                            </span>{/if}
                    </div>
                    {#if !generated}<p
                            class="mt-1 text-xs text-muted-foreground"
                        >
                            Group IDs are hashed. Check for private details
                            before continuing.
                        </p>{/if}
                    {#if review.contacts}
                        <div
                            class="mt-2 flex flex-wrap items-center gap-2 text-sm"
                        >
                            <Button
                                variant="outline"
                                size="sm"
                                aria-pressed={mask}
                                disabled={busy || !!editing}
                                onclick={() => {
                                    mask = !mask;
                                    resetJoin();
                                    invalidate();
                                }}
                            >
                                {mask
                                    ? "Undo contact masking"
                                    : "Mask contact details"}
                            </Button>
                            <span
                                class="min-w-0 flex-1 basis-44 text-xs text-muted-foreground"
                            >
                                {mask
                                    ? review.masked +
                                      " ready with masked inputs"
                                    : "Emails or phone numbers in " +
                                      review.contacts +
                                      (review.contacts === 1
                                          ? " input row"
                                          : " input rows")}. Answers stay
                                unchanged.
                            </span>
                        </div>
                    {/if}
                    {#if review.skipped.length}
                        <CleanupIssues
                            skipped={review.skipped}
                            disabled={busy || !!editing || !!wording}
                            fix={editRow}
                            restore={(row) => {
                                excluded = new Set(
                                    [...excluded].filter((n) => n !== row),
                                );
                                invalidate();
                            }}
                        />
                    {/if}
                    {#if edits.length}
                        <Button
                            variant="link"
                            size="sm"
                            disabled={busy || !!editing}
                            onclick={undoEdit}
                        >
                            Undo edit to row {edits.at(-1)?.row}
                        </Button>
                    {/if}
                    {#if editing}
                        <RowRepair
                            row={editing}
                            columns={generated || erp
                                ? usedColumns.filter((c) => c !== mapping.group)
                                : usedColumns}
                            apply={applyEdit}
                            cancel={() => (editing = null)}
                        />
                    {/if}
                    {#if review.rows.length}
                        <div class="mt-3 overflow-auto rounded-lg border">
                            <table
                                class="w-full text-left text-sm max-sm:block"
                            >
                                <thead class="bg-muted/60 max-sm:sr-only">
                                    <tr>
                                        <th class="p-2 font-medium" scope="col">
                                            Row
                                        </th>
                                        {#if previewColumns.length}
                                            {#each previewColumns as heading (heading)}
                                                <th
                                                    class="px-2 py-2 font-medium wrap-anywhere"
                                                    scope="col"
                                                >
                                                    {heading}
                                                </th>
                                            {/each}
                                        {:else}
                                            <th>
                                                {inputs.length
                                                    ? "Model input"
                                                    : "Question"}
                                            </th>{/if}<th
                                            scope="col"
                                            class="font-medium"
                                        >
                                            Expected
                                        </th>{#if paired}<th>
                                                Rejected
                                            </th>{/if}<th>
                                            <span class="sr-only">Action</span>
                                        </th>
                                    </tr>
                                </thead>
                                <tbody class="max-sm:block">
                                    {#each review.rows.slice(offset, offset + pageSize) as r (r.row)}
                                        <tr
                                            class="border-t max-sm:grid max-sm:gap-2 max-sm:p-3"
                                        >
                                            <td
                                                class="p-2 text-muted-foreground max-sm:p-0 max-sm:text-xs"
                                            >
                                                <span class="sm:hidden">
                                                    Row
                                                </span>
                                                {r.row}
                                            </td>
                                            {#if previewColumns.length}
                                                {@const values = JSON.parse(
                                                    r.prompt,
                                                ) as Record<string, string>}
                                                {#each previewColumns as column (column)}
                                                    <td
                                                        class="max-w-60 min-w-16 px-2 py-2 wrap-anywhere tabular-nums max-sm:grid max-sm:max-w-none max-sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)] max-sm:gap-2 max-sm:p-0"
                                                    >
                                                        <span
                                                            class="text-xs text-muted-foreground sm:hidden"
                                                        >
                                                            {column}
                                                        </span>
                                                        <span
                                                            class="whitespace-pre-wrap"
                                                        >
                                                            {values[column]}
                                                        </span>
                                                    </td>
                                                {/each}
                                            {:else if erp}
                                                {@const task =
                                                    erp.tasks[r.row - 1]}
                                                <td
                                                    class="max-w-80 py-3 pr-3 wrap-anywhere max-sm:max-w-none max-sm:p-0"
                                                >
                                                    <details
                                                        data-erp-row={r.row}
                                                    >
                                                        <summary
                                                            class="cursor-pointer rounded font-medium text-primary focus-visible:ring-2"
                                                        >
                                                            Task {task.id} · {task.difficulty}
                                                            <span
                                                                class="mt-1 block text-xs font-normal text-muted-foreground"
                                                            >
                                                                {task.pattern
                                                                    .replace(
                                                                        /^\d+_/,
                                                                        "",
                                                                    )
                                                                    .replaceAll(
                                                                        "_",
                                                                        " ",
                                                                    )}
                                                            </span>
                                                        </summary>
                                                        <p
                                                            class="mt-2 whitespace-pre-wrap"
                                                        >
                                                            {r.prompt}
                                                        </p>
                                                    </details>
                                                </td>
                                            {:else}
                                                <td
                                                    class="max-w-80 py-2 pr-3 wrap-anywhere whitespace-pre-wrap max-sm:max-w-none max-sm:p-0"
                                                >
                                                    {r.prompt}
                                                </td>
                                            {/if}
                                            <td
                                                class="max-w-52 py-2 pr-3 wrap-anywhere whitespace-pre-wrap max-sm:max-w-none max-sm:rounded max-sm:bg-muted max-sm:p-2"
                                            >
                                                <span
                                                    class="mb-1 block text-xs text-muted-foreground sm:hidden"
                                                >
                                                    Expected answer
                                                </span>{r.answer}
                                            </td>{#if paired}<td
                                                    class="max-w-52 py-2 pr-3 wrap-anywhere whitespace-pre-wrap max-sm:max-w-none max-sm:p-0"
                                                >
                                                    <span
                                                        class="mb-1 block text-xs text-muted-foreground sm:hidden"
                                                    >
                                                        Rejected answer
                                                    </span>{r.rejected}
                                                </td>{/if}<td
                                                class="text-right whitespace-nowrap"
                                            >
                                                <Button
                                                    variant="ghost"
                                                    size="sm"
                                                    aria-label={"Edit row " +
                                                        r.row}
                                                    disabled={busy ||
                                                        !!editing ||
                                                        !!wording}
                                                    onclick={() =>
                                                        editRow(r.row)}
                                                >
                                                    Edit
                                                </Button>
                                                <Button
                                                    variant="ghost"
                                                    size="sm"
                                                    aria-label={"Exclude row " +
                                                        r.row}
                                                    disabled={busy ||
                                                        !!editing ||
                                                        !!wording}
                                                    onclick={() =>
                                                        remove(r.row)}
                                                >
                                                    Exclude
                                                </Button>
                                            </td>
                                        </tr>
                                    {/each}
                                </tbody>
                            </table>
                        </div>
                    {/if}
                    <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
                        {#if excluded.size}<Button
                                size="sm"
                                variant="link"
                                disabled={busy}
                                onclick={() => {
                                    excluded = new Set();
                                    invalidate();
                                }}
                            >
                                Undo exclusions
                            </Button>{/if}
                        {#if review.rows.length > pageSize}<span
                                class="ml-auto"
                            >
                                {offset + 1}–{Math.min(
                                    offset + pageSize,
                                    review.rows.length,
                                )} of {review.rows.length}
                            </span>
                            <Button
                                variant="outline"
                                size="sm"
                                disabled={!offset}
                                onclick={() => (offset -= pageSize)}
                            >
                                Previous
                            </Button><Button
                                variant="outline"
                                size="sm"
                                disabled={offset + pageSize >=
                                    review.rows.length}
                                onclick={() => (offset += pageSize)}
                            >
                                Next
                            </Button>{/if}
                    </div>
                    {#if review.groups < 3}<p class="my-3 text-sm">
                            Add at least three independent groups to separate
                            training, development and test examples.
                        </p>{/if}
                    {#if assistedCount}
                        <p class="mt-3 text-sm" role="status">
                            A model helped draft {assistedCount} of {review.rows
                                .length} replies. Check accuracy and usage rights
                            before saving. Use independent examples to measure quality.
                        </p>
                    {/if}
                    {#if !practice}
                        <fieldset
                            class="mt-4 grid min-w-0 gap-3 sm:grid-cols-3"
                            disabled={busy}
                        >
                            <label class="text-sm">
                                Dataset name<Input
                                    class="mt-1"
                                    bind:value={name}
                                    maxlength={20}
                                    oninput={() => (approved = false)}
                                />
                            </label>
                            <label class="text-sm">
                                Reviewer<Input
                                    class="mt-1"
                                    bind:value={approver}
                                    placeholder="Name or work email"
                                    maxlength={160}
                                    oninput={() => (approved = false)}
                                />
                            </label>
                            <label class="text-sm">
                                Approval reference<Input
                                    class="mt-1"
                                    bind:value={rights}
                                    maxlength={300}
                                    placeholder="Policy or ticket"
                                    oninput={() => (approved = false)}
                                />
                            </label>
                        </fieldset>
                    {/if}
                    {#if !practice && !blocked && !permission}
                        <div
                            class="mt-4 flex flex-wrap items-center gap-3 rounded-lg bg-muted/40 p-3 text-sm"
                            aria-label="Suggested training"
                        >
                            <div class="mr-auto">
                                <strong class="font-medium">
                                    Auto · {methodLabel[recommended]}
                                </strong>
                                <p class="text-xs text-muted-foreground">
                                    {reason}
                                </p>
                                {#if account || cluster}
                                    <p class="mt-1 font-medium">
                                        {account
                                            ? displayAccount(account)
                                            : targetName} · {catalog?.project}
                                    </p>
                                {/if}
                            </div>
                            {#if paired && origin === "customer" && compatible("reward").length}
                                <label class="flex items-center gap-2">
                                    <Switch
                                        disabled={busy || !!editing}
                                        checked={humanReviewed}
                                        onCheckedChange={(v) => {
                                            approved = false;
                                            humanReviewed = v;
                                        }}
                                    />
                                    A human reviewed each pair for RLHF
                                </label>
                            {/if}
                        </div>
                        <BenchmarkSetupControl
                            bind:setup
                            disabled={busy || !!editing}
                        />
                    {/if}
                    {#if missingPairs}
                        <p role="status" class="mt-4 text-sm font-medium">
                            {acceptsPairs
                                ? "Select the rejected answer column. This draft needs both answers for each example."
                                : "This workspace can't save preference pairs for this data. Choose a different dataset in Edit choices."}
                        </p>
                    {/if}
                    <label class="mt-4 flex items-start gap-2 text-sm">
                        <input
                            class="mt-0.5 size-4 shrink-0 accent-primary"
                            type="checkbox"
                            checked={approved && approvalScope === scope}
                            onchange={(e) => {
                                approved = e.currentTarget.checked;
                                approvalScope = scope;
                            }}
                            disabled={busy ||
                                !!review.copies.length ||
                                permission ||
                                saveBlocked ||
                                !!editing}
                        />
                        {#if practice}
                            I approve sending these synthetic rows to this
                            workspace for a temporary evaluation check.
                        {:else if setupEvals}
                            I reviewed these examples and approve saving the
                            dataset and a separate evaluation copy in
                            {catalog?.project} for training and evaluation.
                        {:else if evalOnly}
                            I reviewed these examples and approve saving the
                            dataset and a separate evaluation copy in this
                            workspace for training and evaluation.
                        {:else}
                            I reviewed the retained rows and approve storage in
                            this workspace, training and evaluation in {catalog?.project ??
                                "this project"}. Workspace operators can see the
                            saved examples.
                        {/if}
                    </label>
                    <div class="mt-4 flex flex-wrap items-center gap-3">
                        <Button
                            disabled={!canSave || !validName}
                            onclick={save}
                        >
                            {#if busy}<LoaderIcon
                                    class="size-4 motion-safe:animate-spin"
                                />{/if}
                            {busy
                                ? "Checking…"
                                : practice
                                  ? "Check sample evals"
                                  : setup || evalOnly
                                    ? "Save and build evals"
                                    : "Save and check evals"}
                        </Button>
                        <span class="text-sm text-muted-foreground">
                            {validName
                                ? "No model calls or GPU charges."
                                : "Start with a lowercase letter. Use up to 20 letters, digits and single hyphens."}
                        </span>
                    </div>
                {/if}
            </div>
        </div>
    {:else if dataset && (!checked || !report)}
        <p class="mt-2 text-sm text-muted-foreground">
            {dataset.name} · Dataset saved
        </p>
        {#if busy}
            <p class="mt-3 flex items-center gap-2 text-sm" role="status">
                <LoaderIcon class="size-4 motion-safe:animate-spin" />Checking
                groups and grading development examples…
            </p>
        {:else}
            <Button
                class="mt-3"
                disabled={!studio.connected || studio.epoch !== epoch}
                onclick={() => checkAndQuote()}
            >
                Retry eval check
            </Button>
            {#if setup && !evalOnly}
                <Button
                    variant="ghost"
                    disabled={!studio.connected || studio.epoch !== epoch}
                    onclick={() => {
                        setup = null;
                        void checkAndQuote();
                    }}
                >
                    Continue with eval check only
                </Button>
            {/if}
        {/if}
    {:else if interrupted && studio.managed.pending?.id === interrupted.request.id}
        <div class="mt-4 space-y-3">
            <p class="text-sm wrap-anywhere">
                {interrupted.request.model} · Approved limit
                {managedMoney(
                    interrupted.workflow?.limits_usd.combined ??
                        Number(interrupted.compute_hold_usd) +
                            Number(interrupted.inference_hold_usd),
                )}
            </p>
            <PendingSubmission
                confirmed={() => {
                    if (activeEditor) close();
                }}
            />
        </div>
    {:else if dataset && report && draftTarget}
        <h2
            class="studio-title scroll-mt-24 outline-none"
            bind:this={reviewHeading}
            tabindex="-1"
        >
            Review your draft
        </h2>
        <p class="mt-2 text-sm wrap-anywhere text-muted-foreground">
            {dataset.name} saved · {dataset.counts?.train} training examples · Draft
            unchanged
        </p>
        {#key dataset.id}
            <AttachDataset
                datasetId={dataset.id}
                target={draftTarget}
                disabled={busy || permission}
                onopen={close}
            />
        {/key}
        <EvalSummary {report} />
    {:else if dataset && report}
        <div class="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1">
            <p class="min-w-0 text-sm wrap-anywhere text-muted-foreground">
                {dataset.name} · {fromSaved
                    ? "Version " + dataset.id.slice(0, 8)
                    : "Dataset saved"}
                {#if fromSaved && dataset.name && runLabel(dataset.name) !== dataset.name}
                    · Run name <strong>{runLabel(dataset.name)}</strong>
                {/if}
            </p>
            {#if showDatasetMcp && profile}
                <McpLauncher
                    quiet
                    goal="train"
                    managedDataset={{
                        id: dataset.id,
                        profile,
                        dev: report.dev_sha256,
                    }}
                />
            {/if}
        </div>
        {#if !reviewingVariants && !permission}
            {#key dataset.id}
                <AttachDataset
                    datasetId={dataset.id}
                    disabled={busy}
                    onopen={close}
                />
            {/key}
        {/if}
        {#if evalOnly && !reviewingVariants && !permission && studio.workspace?.workspace_role !== "viewer" && studio.workspace?.artifacts?.some((a) => a.kind === "datasets" && a.id === dataset?.id)}
            {@const saved = dataset.id}
            <Button
                class="mt-3"
                variant="outline"
                disabled={busy}
                onclick={() => {
                    if (openNewLearningDraft(studio, { datasetId: saved }))
                        close();
                }}
            >
                Create training draft
            </Button>
        {/if}
        {#if localLabels && !reviewingVariants}
            <div class="my-4">
                {#key dataset.id}
                    <LocalLora
                        dataset={dataset.id}
                        dev={report.dev_sha256}
                        disabled={busy || !!studio.managed.pending}
                    />
                {/key}
            </div>
        {/if}
        <EvalSummary {report} />
        {#snippet otherComparisons(checkedReport: EvalCheck)}
            {#key checkedReport}
                <CpuTrial
                    report={checkedReport}
                    disabled={busy ||
                        reviewingVariants ||
                        permission ||
                        !!studio.managed.pending}
                    onadopt={blocked && !evalOnly ? undefined : useVariants}
                />
            {/key}
            {#if !checkedReport.environment_id && !reviewingVariants && !permission && studio.workspace?.workspace_role !== "viewer"}
                <DatasetComparison
                    dataset={checkedReport.dataset_id}
                    expectedDev={checkedReport.dev_sha256}
                    disabled={busy}
                    showCheck={false}
                />
            {/if}
        {/snippet}
        <BenchmarkReady
            {report}
            disabled={busy || reviewingVariants || permission}
        />
        {#if dataset.training_review}
            <p class="mt-1 text-xs text-muted-foreground">
                Version {dataset.training_review.version} · {dataset
                    .training_review.added} reviewed {dataset.training_review
                    .added === 1
                    ? "example"
                    : "examples"} added to training. Development and test cases unchanged.
            </p>
        {:else if dataset.training_variants}
            <p class="mt-1 text-xs text-muted-foreground">
                {#if dataset.training_variants.recipe === "follow-up-v1"}
                    {addedExamples(dataset)} in training.
                {:else}
                    {dataset.training_variants.added} synthetic training {dataset
                        .training_variants.added === 1
                        ? "example"
                        : "examples"} added.
                {/if}
                Original {dataset.training_variants.source_dataset.slice(0, 8)}.
                Development and test sets are unchanged.
            </p>
        {/if}
        {#if !reviewingVariants && !evalOnly}
            {#if paired}
                <label class="mt-2 block max-w-md text-sm">
                    Training method
                    <select
                        class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                        value={choice}
                        disabled={busy}
                        onchange={(e) => {
                            choice = e.currentTarget.value as
                                "dpo" | "reward" | "sft" | "";
                            selected = "";
                            editLoRA({});
                            void prepare();
                        }}
                    >
                        <option value="">
                            Auto · {methodLabel[recommended]}
                        </option>
                        {#if compatible("dpo").length}<option value="dpo">
                                Learn from pairs · DPO
                            </option>{/if}
                        {#if compatible("reward").length}<option value="reward">
                                Train a reward model · RLHF
                            </option>{/if}
                        {#if compatible("sft").length}<option value="sft">
                                Use approved answers only · SFT
                            </option>{/if}
                    </select>
                </label>
            {/if}
            {#if method === "reward" && origin === "customer"}
                <label class="mt-3 flex items-start gap-2 text-sm">
                    <input
                        type="checkbox"
                        class="mt-1"
                        disabled={busy}
                        checked={humanReviewed}
                        onchange={(e) => {
                            quote = null;
                            humanReviewed = e.currentTarget.checked;
                            if (!choice && !models.includes(selected))
                                selected = "";
                            if (humanReviewed || !choice) void prepare();
                        }}
                    />
                    A human reviewed each preference under the recorded approval.
                </label>
            {/if}
            {#if !quote && !invalidDestination && (account || needsBudget)}
                {#if account}<p class="mt-3 text-sm">
                        {displayAccount(account)} · {catalog?.project}
                    </p>{/if}
                {#if !permission && epoch === studio.epoch}
                    <CustomerBudget />
                {/if}
            {/if}
            {#if quote}
                <div class="mt-6">
                    {#if quote.request.instance_type && !retrySelected}
                        <p class="text-xs font-medium text-muted-foreground">
                            Maximum hold
                        </p>
                    {/if}
                    <p
                        class="text-4xl font-semibold tracking-tight tabular-nums"
                    >
                        {maximum(quote)}
                    </p>
                    <p class="mt-1 text-sm text-muted-foreground">
                        {local ? "Test budget · " : ""}{model}
                        {#if quote.request.instance_type && !retrySelected}
                            · {acceleratorLabel(quote.request.instance_type)} only
                            ({quote.request.instance_type})
                        {/if}
                    </p>
                    {#if quote.request.instance_type && !retrySelected && quote.request.training_timeout_seconds && quote.request.training_timeout_seconds === quote.request.serving_seconds && !quote.request.serving_requests && method !== "reward"}
                        <p class="mt-1 text-sm">
                            {stageDuration(
                                quote.request.training_timeout_seconds,
                            )} per stage · Save after evaluation
                        </p>
                    {/if}
                </div>
                {#if method !== "reward" && quote.raw_order_review?.min_score === null}
                    <p role="alert" class="mt-2 text-destructive">
                        Training is blocked. Ask the workspace operator to set a
                        minimum score for raw orders. No GPU reserved.
                    </p>
                {:else if method !== "reward" && quote.raw_order_review && quote.raw_order_review.min_score !== null}
                    <p class="mt-2">
                        Raw orders require {Number(
                            (quote.raw_order_review.min_score * 100).toFixed(2),
                        )}% overall and on orders, no unsafe shipments and only
                        ship or hold answers.
                    </p>
                    {#if method === "sft" && catalog?.short_answers}
                        {#if quote.request.recipe.order_balance === "v1"}
                            <p class="mt-2">
                                Training and inference include stock minus
                                reserved units and the order quantity.
                            </p>
                            <Button
                                variant="outline"
                                size="sm"
                                disabled={busy}
                                onclick={() => reviewTraining(false)}
                            >
                                Use original inputs
                            </Button>
                        {:else}
                            <Button
                                variant="outline"
                                size="sm"
                                disabled={busy}
                                onclick={() => reviewTraining(true)}
                            >
                                Include stock balance
                            </Button>
                        {/if}
                    {/if}
                    {#if quote.request.serving_requests === 0}
                        <p>After evaluation the GPU shuts down.</p>
                    {/if}
                {/if}
                {#if quote.customer_compute}
                    <p class="mt-3 text-sm">
                        {displayAccount(quote.customer_compute)} · Estimates exclude
                        credits.
                    </p>
                {/if}
                {#if retryOffer}
                    <div class="mt-3">
                        <CapacityRetryChoice
                            offer={retryOffer}
                            checked={retrySelected}
                            disabled={busy}
                            onchange={(enabled) => (retrySelected = enabled)}
                        />
                    </div>
                {/if}
                {#if quote.launch_blocked}
                    <LaunchBlockers
                        first={quote.launch_blocked}
                        checks={quote.launch_blockers}
                    />
                    {#if fit && method !== "reward" && quote.raw_order_review?.min_score !== null}
                        <div class="mt-3">
                            <RequestFitAction
                                {fit}
                                count={quote.request.serving_requests}
                                disabled={recheckDisabled}
                                recheck={reduceRequests}
                            />
                        </div>
                    {:else if timing && method !== "reward" && quote.raw_order_review?.min_score !== null}
                        <div
                            class="mt-3 grid min-w-0 justify-items-start gap-2"
                        >
                            {#if timing.stage_limit_seconds}
                                <p class="text-sm font-medium">
                                    {managedMoney(timing.total_hold_usd)} maximum
                                    · Save after evaluation
                                </p>
                                <p
                                    class="max-w-md text-xs text-muted-foreground"
                                >
                                    Keep the same examples and tests. Shorter
                                    limits can interrupt training or evaluation.
                                    Start inference separately.
                                </p>
                                <Button
                                    type="button"
                                    size="sm"
                                    variant="outline"
                                    class="h-auto max-w-full py-1.5 whitespace-normal"
                                    disabled={recheckDisabled}
                                    onclick={reduceRequests}
                                >
                                    Preview {stageDuration(
                                        timing.stage_limit_seconds,
                                    )} per stage
                                </Button>
                            {:else}
                                <p class="max-w-md text-sm" role="status">
                                    Even at 60 seconds per stage with no
                                    serving, compute needs {managedMoney(
                                        timing.minimum_compute_usd,
                                    )} including cleanup. Still {managedMoney(
                                        timing.minimum_shortfall_usd,
                                    )} short.
                                </p>
                                {#if cheaperGpu}
                                    <p
                                        class="max-w-md text-xs text-muted-foreground"
                                    >
                                        From {managedMoney(
                                            cheaperGpu.minimum_text_compute_usd,
                                        )} with {cheaperGpu.instance_type} only. If
                                        it’s unavailable, the job won’t switch GPUs.
                                    </p>
                                    <Button
                                        type="button"
                                        variant="outline"
                                        size="sm"
                                        disabled={recheckDisabled}
                                        onclick={reviewCheaperGpu}
                                    >
                                        Review {acceleratorLabel(
                                            cheaperGpu.instance_type,
                                        )} only
                                    </Button>
                                {/if}
                            {/if}
                        </div>
                    {/if}
                    <Button
                        class="mt-3"
                        variant="outline"
                        disabled={recheckDisabled}
                        onclick={prepare}
                    >
                        Recheck availability
                    </Button>
                {:else}
                    <Button
                        class="mt-4"
                        disabled={blocked ||
                            reviewingVariants ||
                            quote.raw_order_review?.min_score === null ||
                            busy ||
                            permission ||
                            !!studio.managed.pending}
                        onclick={start}
                    >
                        {busy
                            ? "Submitting…"
                            : local
                              ? "Start local CPU training"
                              : targetName === "AWS"
                                ? "Start training"
                                : "Start training on " + targetName}
                    </Button>
                {/if}
            {:else}
                <Button
                    class="mt-3"
                    disabled={blocked ||
                        needsBudget ||
                        busy ||
                        (method === "reward" &&
                            origin === "customer" &&
                            !humanReviewed) ||
                        !!studio.managed.pending ||
                        !!settingsIssue ||
                        permission}
                    onclick={prepare}
                >
                    {busy ? "Checking budget…" : "Review run"}
                </Button>
            {/if}
            <details
                class="group mt-4 border-t pt-3"
                open={settingsOpen || !!settingsIssue || !!quote?.saved_model}
                ontoggle={(e) => (settingsOpen = e.currentTarget.open)}
            >
                <summary class="cursor-pointer text-sm font-medium">
                    Settings
                </summary>
                {#if quote}
                    <div class="text-sm">
                        <div
                            class="mt-3 grid gap-3 rounded-lg border bg-muted/30 p-4 sm:grid-cols-2"
                        >
                            <div>
                                <strong>
                                    {methodLabel[method]} · {quote.request
                                        .recipe.max_steps} steps
                                </strong>
                                {#if method === "reward"}
                                    <p>
                                        Scores answer pairs. Review the separate
                                        GRPO run after the reward model is
                                        ready.
                                    </p>
                                {:else if quote.raw_order_review}
                                    <p>
                                        Every order in the held-out tests is
                                        checked.
                                    </p>
                                {:else if quote.request.serving_requests === 0}
                                    <p>
                                        Run {wording
                                            ? "all " +
                                              quote.request.evaluation
                                                  .max_samples
                                            : "the"} held-out tests and shut down
                                        the GPU. Start inference later from Models
                                        if the model passes.
                                    </p>
                                {:else}
                                    {@const tested = Math.min(
                                        dataset.counts?.test ?? 0,
                                        quote.request.evaluation.max_samples,
                                    )}
                                    <p>
                                        {dataset.metric === "json_match"
                                            ? "JSON comparison"
                                            : "Exact match"} on up to {tested} held-out
                                        {tested === 1 ? "example" : "examples"}.
                                        Inference requires at least
                                        {Math.round(
                                            quote.request.evaluation.min_score *
                                                100,
                                        )}% with no test errors.
                                    </p>
                                {/if}
                                {#if (quote.request.recipe.method === "sft" || quote.request.recipe.method === "dpo") && dataset.metric === "exact_match" && !quote.raw_order_review}
                                    <p class="mt-2">
                                        Exact match can fail a good paraphrase.
                                        Choose Compare replies blind to judge
                                        the wording on development questions.
                                    </p>
                                {/if}
                            </div>
                            <div>
                                <strong>
                                    {local
                                        ? "Test budget · no external charges"
                                        : "Budget hold"}
                                </strong>
                                <p>
                                    {managedMoney(quote.compute_hold_usd)} compute
                                    {#if method !== "reward" && quote.request.serving_requests}
                                        {@const count =
                                            quote.request.serving_requests}
                                        {` + ${managedMoney(quote.inference_hold_usd)} for ${count} ${count === 1 ? "request" : "requests"}.`}
                                    {/if}
                                </p>
                                {#if method !== "reward" && !quote.request.serving_requests}
                                    <p>
                                        No inference hold. Startup, evaluation
                                        and cleanup are included.
                                    </p>
                                {:else if method !== "reward"}
                                    <p>
                                        Stops after {quote.request
                                            .serving_seconds / 60} minutes{quote.idle_seconds
                                            ? " or " +
                                              quote.idle_seconds / 60 +
                                              " minutes idle"
                                            : ""}.
                                    </p>
                                {/if}
                            </div>
                        </div>
                        {#if quote.workflow}
                            <div class="mt-3">
                                <RunPlan
                                    customer={quote.customer_compute}
                                    rates={quote.gpu_rates}
                                    pricing={quote.training_pricing}
                                    instance={quote.request.instance_type}
                                    plan={retrySelected && retryOffer
                                        ? retryOffer.workflow
                                        : quote.workflow}
                                    match={quote.saved_model}
                                    onleave={close}
                                    action={quote.next_action}
                                    onreview={(run) => {
                                        close();
                                        openManagedRun(studio, run);
                                    }}
                                />
                            </div>
                        {/if}
                    </div>
                {/if}
                <p class="mt-3 text-sm text-muted-foreground">{reason}</p>
                {#if canUseQuick}
                    <label class="mt-4 flex items-start gap-2 text-sm">
                        <input
                            type="checkbox"
                            class="mt-1 accent-primary"
                            aria-label="Short answers"
                            checked={compact}
                            disabled={busy}
                            onchange={(event) => {
                                quick = event.currentTarget.checked;
                                editLoRA({});
                                void prepare();
                            }}
                        />
                        <span>
                            <strong>Short answers · Qwen3 0.6B</strong>
                            <span class="block text-muted-foreground">
                                For labels and short replies. Up to 512 tokens
                                per training example, 32 per reply. Every test
                                must pass.
                            </span>
                        </span>
                    </label>
                {/if}
                <label class="mt-4 block max-w-md text-sm">
                    Base model<select
                        class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                        value={model}
                        disabled={busy || compact}
                        onchange={(e) => {
                            selected = e.currentTarget.value;
                            editLoRA({});
                        }}
                    >
                        {#each models as m (m)}<option value={m}>
                                {m}
                            </option>{/each}
                    </select>
                </label>
                {#if gpuChoices.length}
                    <label class="mt-4 block max-w-md text-sm">
                        GPU<select
                            class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                            value={gpu}
                            disabled={busy}
                            onchange={(e) => {
                                gpu = e.currentTarget.value;
                                quote = null;
                                problem = "";
                            }}
                        >
                            {#each gpuChoices as item (item.value)}
                                <option value={item.value}>{item.label}</option>
                            {/each}
                        </select>
                        {#if gpu}<span
                                class="mt-1 block text-xs text-muted-foreground"
                            >
                                Only this instance will be used, even when
                                capacity is limited.
                            </span>{/if}
                    </label>
                {/if}
                {#if adjustable}
                    <LoRAControls
                        edits={loraEdits}
                        defaultSteps={method === "sft" &&
                        catalog?.session_defaults?.sft_model === model
                            ? catalog.session_defaults.sft_steps
                            : 64}
                        disabled={busy}
                        issue={settingsIssue}
                        change={editLoRA}
                    />
                {/if}
                {#if method !== "reward" && catalog?.save_after_evaluation}
                    <AfterEvaluation
                        {requests}
                        disabled={busy}
                        change={(n) => {
                            requests = n;
                            stageSeconds = 0;
                            quote = null;
                            void prepare();
                        }}
                    />
                    {#if showStageLimits}
                        <label class="mt-3 block max-w-md text-sm">
                            Time limit per stage
                            <select
                                class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                                value={String(stageLimit)}
                                disabled={busy}
                                onchange={(event) => {
                                    stageSeconds = Number(
                                        event.currentTarget.value,
                                    );
                                    quote = null;
                                    void prepare();
                                }}
                            >
                                <option value="0">Workspace default</option>
                                {#each shorterLimits as seconds (seconds)}
                                    <option value={String(seconds)}>
                                        {stageDuration(seconds)} each
                                    </option>
                                {/each}
                            </select>
                        </label>
                        <p class="mt-1 max-w-md text-xs text-muted-foreground">
                            Shorter limits reduce the hold. Training or
                            evaluation can time out before it finishes. Cleanup
                            stays covered.
                        </p>
                    {/if}
                {/if}
            </details>
        {/if}
        {#if !localLabels || !paired}
            <details
                class="mt-3 border-t pt-3"
                open={toolsOpen ||
                    reviewingVariants ||
                    evalOnly ||
                    fillGaps ||
                    (blocked && !quote)}
                ontoggle={(e) => (toolsOpen = e.currentTarget.open)}
            >
                <summary class="cursor-pointer text-sm font-medium">
                    More examples and comparisons
                </summary>
                {#if !dataset.training_review && !dataset.training_variants && !paired}
                    <TrainingVariants
                        source={dataset}
                        autoPreview={fillGaps}
                        reviewer={approver.trim()}
                        disabled={(blocked && !evalOnly) ||
                            busy ||
                            permission ||
                            !!studio.managed.pending}
                        {allowDrafts}
                        bind:reviewing={reviewingVariants}
                        useDataset={useVariants}
                    />
                {/if}
                {#if localLabels}
                    <details class="my-3 rounded-lg border bg-card px-4 py-3">
                        <summary class="cursor-pointer text-sm font-medium">
                            Compare with a CPU model or another endpoint
                        </summary>
                        {@render otherComparisons(report)}
                    </details>
                {:else}
                    {@render otherComparisons(report)}
                {/if}
            </details>
        {:else}
            {#if localLabels}
                <details class="my-3 rounded-lg border bg-card px-4 py-3">
                    <summary class="cursor-pointer text-sm font-medium">
                        Compare with a CPU model or another endpoint
                    </summary>
                    {@render otherComparisons(report)}
                </details>
            {:else}
                {@render otherComparisons(report)}
            {/if}
        {/if}
        {#if studio.managed.pending && !busy}<p class="mt-2 text-sm">
                Check your last submission in Training first.
            </p>{/if}
    {/if}
    {#if permission}
        {#if !demoAvailable}<p class="mt-3 text-sm" role="status">
                This workspace is limited to synthetic examples. Your company
                file stays in your browser.
            </p>{/if}
    {:else if draftTarget && saveBlocked && !missingPairs && parsed}
        <p class="mt-3 text-sm" role="status">
            This workspace can’t save these examples. Check upload permissions
            and the supported training methods.
        </p>
    {:else if !draftTarget && blocked && !practice && !report?.practice && !evalOnly}<p
            class="mt-5 text-xs text-muted-foreground"
            role="status"
        >
            {#if viewer}
                Ask a workspace operator to save and train.
            {:else if invalidDestination}
                Check the compute account for this workspace and refresh Studio.
            {:else if uploadsDisabled && parsed}
                Company uploads are disabled. Ask your operator to enable them
                or try a synthetic example.
            {:else if local}
                This local run needs compatible synthetic examples.
            {:else if catalog?.customer_setup_only}
                Training is off. Verify your compute account in Training.
            {:else if catalog?.project}
                {catalog.available
                    ? "Choose a supported model and training method."
                    : "Check the connection to " +
                      targetName +
                      " and refresh Studio."}
            {:else}
                Connect compute to train. You can try a sample first.
            {/if}
        </p>{/if}
    {#if problem}<p class="mt-3 text-sm text-destructive" role="alert">
            {problem}
        </p>{/if}
</section>
