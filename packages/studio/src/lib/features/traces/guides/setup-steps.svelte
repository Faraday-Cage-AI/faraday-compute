<!--
    @component
    Numbered setup steps, each with a short title and description.
-->
<script lang="ts">
    interface Step {
        title: string;
        description: string;
    }

    let { steps }: { steps: readonly Step[] } = $props();
</script>

<ol class="grid gap-3 sm:grid-cols-3">
    {#each steps as step, index (index)}
        <li class="flex flex-col gap-1 rounded-md border p-3">
            <span
                aria-hidden="true"
                class="font-mono text-xs text-muted-foreground"
            >
                {String(index + 1).padStart(2, "0")}
            </span>
            <strong class="text-sm font-medium">{step.title}</strong>
            <p class="text-sm text-muted-foreground">{step.description}</p>
        </li>
    {/each}
</ol>
