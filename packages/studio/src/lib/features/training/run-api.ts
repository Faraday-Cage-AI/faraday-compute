import { workspacePath } from "#lib/api/fetch.ts";
import { managedMicros } from "./managed.ts";
import type { ManagedRunBody } from "./run-request.ts";
import type { LearningDraft } from "./types.ts";

const root = "/v1/managed-runs";
const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/;
const digest = /^[a-f0-9]{64}$/;

export function runPath(draft: Pick<LearningDraft, "id"> | null) {
    return draft ? root + "/drafts/" + encodeURIComponent(draft.id) : root;
}

type Revision = Pick<LearningDraft, "id" | "digest" | "revision">;

/** Match the expanded response to both the saved choices and the editable limits. */
export function matchesDraft(
    draft: LearningDraft,
    sent: ManagedRunBody,
    link: Revision | undefined,
    expanded: Partial<ManagedRunBody>,
) {
    const spec = draft.spec;
    return (
        link?.id === draft.id &&
        link.digest === sent.expected_digest &&
        link.revision === draft.revision &&
        expanded.name === spec.name &&
        expanded.model === spec.model_choice &&
        expanded.source?.kind === spec.source?.kind &&
        expanded.source?.id === spec.source?.id &&
        expanded.recipe?.method === spec.method &&
        expanded.recipe?.max_steps === spec.max_steps &&
        managedMicros(expanded.max_training_usd ?? "") ===
            managedMicros(sent.max_training_usd) &&
        managedMicros(expanded.max_serving_usd ?? "") ===
            managedMicros(sent.max_serving_usd)
    );
}

/** Define one function. Pasting it runs no requests. Only trusted IDs enter shell syntax.
 * Keep the compact JSON literal and both the credential and body out of curl's argv. */
export function runCommands(
    workspace: string,
    draft: Revision | null,
    sent: ManagedRunBody,
    profile: string,
    workflow: string,
) {
    if (
        !uuid.test(sent.id) ||
        (draft && !uuid.test(draft.id)) ||
        !digest.test(profile) ||
        !digest.test(workflow)
    )
        throw new Error("Check the run again.");
    const path = workspacePath(workspace, runPath(draft));
    const status = workspacePath(workspace, root + "/" + sent.id);
    const readiness = draft
        ? `
        draft) set -- --url "$base${path}" ;;`
        : "";
    return `faraday_run() {
    local base
    base="\${FARADAY_URL:?Set FARADAY_URL}"
    base="\${base%/}"
    case "\${1:-}" in${readiness}
        check) set -- --url "$base${path}/prepare?include_blocked=true" --data-binary @- \\
            --header 'X-Faraday-Profile-SHA256: ${profile}' \\
            --header 'X-Faraday-Workflow-SHA256: ${workflow}' ;;
        start) set -- --url "$base${path}" --data-binary @- \\
            --header 'X-Faraday-Profile-SHA256: ${profile}' \\
            --header 'X-Faraday-Workflow-SHA256: ${workflow}' ;;
        status) set -- --url "$base${status}" ;;
        stop) set -- --url "$base${status}/stop" --request POST ;;
        *) echo 'Usage: faraday_run ${draft ? "draft|" : ""}check|start|status|stop' >&2; return 2 ;;
    esac
    curl -q --fail-with-body --silent --show-error --globoff \\
        --header 'Content-Type: application/json' --header @/dev/fd/3 \\
        "$@" 3<<FARADAY_AUTH <<'FARADAY_RUN_JSON'
Authorization: Bearer \${FARADAY_API_TOKEN:?Set FARADAY_API_TOKEN}
FARADAY_AUTH
${JSON.stringify(sent, null, 2)}
FARADAY_RUN_JSON
}`;
}
