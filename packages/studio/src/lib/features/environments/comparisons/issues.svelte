<!--
    @component
    The diagnostics of a preview, admission or run: each issue's endpoint or budget, its
    message and the next step. Renders nothing for an empty or malformed list.
-->
<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import type { ComparisonIssue } from "./types.ts";

    interface Props {
        issues?: unknown;
        title?: string;
    }

    let { issues = [], title = "What needs attention" }: Props = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const items = $derived(
        Array.isArray(issues) ? (issues as ComparisonIssue[]) : [],
    );
</script>

{#if items.length}
    <div
        role="note"
        aria-label={title}
        class="flex max-h-72 flex-col gap-2 overflow-y-auto rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm"
    >
        <h3 class="font-medium">{title}</h3>
        {#each items as issue, index (index)}
            <div class="flex flex-col gap-0.5">
                <strong class="font-medium">
                    {#if issue.endpoint || issue.budget}
                        {issue.endpoint
                            ? modelLabel(issue.endpoint)
                            : issue.budget} ·
                    {/if}
                    {issue.message}
                </strong>
                {#if issue.next_step}
                    <p class="text-muted-foreground">{issue.next_step}</p>
                {/if}
            </div>
        {/each}
    </div>
{/if}
