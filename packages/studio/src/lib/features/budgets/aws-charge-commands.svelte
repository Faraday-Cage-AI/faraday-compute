<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import { useStudio } from "#lib/state/context.ts";

    let { entries, runView = false }: { entries: string[]; runView?: boolean } =
        $props();
    const studio = useStudio();
    // Copy only canonical identifiers and fixed switches. The operator
    // verifies the original receipts and handles approval privately.
    const valid = $derived(
        entries.length > 0 &&
            entries.length <= 50 &&
            new Set(entries).size === entries.length &&
            entries.every((entry) =>
                /^[0-9a-f]{32}:(training|serving)$/.test(entry),
            ),
    );
    const run = $derived(entries[0]?.split(":")[0]);
    const combined = $derived(
        runView &&
            entries.length === 2 &&
            entries[0] === run + ":training" &&
            entries[1] === run + ":serving",
    );
    const label = $derived(combined ? "combined" : entries[0]?.split(":")[1]);
    const query = $derived(
        combined || entries.length === 1
            ? `faraday managed aws-billing ${run} ${combined ? "both" : label}`
            : `faraday managed aws-billing-batch ${entries.join(" ")}`,
    );
    const review = $derived(
        `faraday managed settle-aws ${entries.join(" ")} --request request.json --response response.json`,
    );

    async function copy(command: string) {
        try {
            await copyText(
                studio,
                command,
                command === review
                    ? "Review command copied"
                    : "Billing command copied",
            );
        } catch {
            studio.notify(
                "Open the review steps and select the command to copy it.",
            );
        }
    }
</script>

{#if valid && (!runView || entries.length === 1 || combined)}
    <div class="grid w-full min-w-0 gap-2 text-xs">
        <div class="flex flex-wrap gap-2">
            <Button
                type="button"
                size="sm"
                variant="outline"
                onclick={() => copy(query)}
            >
                {runView ? `Copy ${label} command` : "Copy billing command"}
            </Button>
            <Button
                type="button"
                size="sm"
                variant="outline"
                onclick={() => copy(review)}
            >
                {runView
                    ? `Copy ${label} review command`
                    : "Copy review command"}
            </Button>
        </div>
        <details class="min-w-0" open={runView}>
            <summary class="cursor-pointer py-1 font-medium">
                {runView ? "Review steps" : "Show command and review steps"}
            </summary>
            <p class="text-muted-foreground">
                1. Run on the operator host. Save the query as <code>
                    request.json
                </code>. Running it in AWS may incur a fee.
            </p>
            <code class="my-2 block rounded bg-muted p-2 break-all select-all">
                {query}
            </code>
            <p class="text-muted-foreground">
                2. Save the payer’s reply as <code>response.json</code> on the same
                host. Preview the charges there.
            </p>
            <code class="my-2 block rounded bg-muted p-2 break-all select-all">
                {review}
            </code>
            <p class="text-muted-foreground">
                Check the payer and final amounts. Holds stay in place until you
                approve on the operator host.
            </p>
        </details>
    </div>
{/if}
