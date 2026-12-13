<!--
    @component
    The reviewed draft a run starts from: its name, revision, data, base model, method
    and step count, which the run form does not let the person change.
-->
<script lang="ts">
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { runFormContext, runFormMethodLabel } from "./run-form.ts";

    const studio = useStudio();
    const draft = runFormContext(studio.form)?.draft ?? null;
</script>

{#if draft}
    <section
        aria-label="Reviewed draft"
        class="flex flex-col gap-2 rounded-lg border p-3"
    >
        <div class="flex items-baseline justify-between gap-2">
            <strong class="text-sm">{draft.spec.name ?? ""}</strong>
            <span class="text-xs text-muted-foreground">
                Revision {draft.revision ?? ""}
            </span>
        </div>
        <KeyValues
            entries={[
                ["Data", String(draft.source?.name ?? "")],
                ["Base model", draft.spec.model_choice ?? ""],
                ["Method", runFormMethodLabel(draft.spec.method)],
                ["Training steps", draft.spec.max_steps],
            ]}
        />
    </section>
{/if}
