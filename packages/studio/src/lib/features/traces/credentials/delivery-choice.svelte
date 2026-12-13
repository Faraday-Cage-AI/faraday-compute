<!--
    @component
    The choice between in-memory delivery and a local outbox that resumes after a restart.
-->
<script lang="ts">
    import * as ToggleGroup from "#lib/components/ui/toggle-group/index.js";

    let { recover = $bindable(false) }: { recover?: boolean } = $props();
</script>

<section class="flex flex-col gap-3 rounded-md border p-3">
    <div class="flex flex-col gap-1">
        <span
            class="text-xs font-medium tracking-wide text-muted-foreground uppercase"
        >
            Delivery
        </span>
        <h3 class="text-sm font-medium">
            {recover
                ? "Pick up where your service stopped."
                : "Start without local storage."}
        </h3>
        <p class="text-sm text-muted-foreground">
            {recover
                ? "Save pending captures before sending. Restart with the same directory and credentials to resume."
                : "Keep a small queue in memory. Pending captures can be lost when the process exits."}
        </p>
    </div>
    <ToggleGroup.Root
        type="single"
        variant="outline"
        aria-label="Trace delivery"
        bind:value={
            () => (recover ? "recover" : "memory"),
            (value) => {
                if (value) recover = value === "recover";
            }
        }
    >
        <ToggleGroup.Item value="memory">Memory only</ToggleGroup.Item>
        <ToggleGroup.Item value="recover">
            Recover after restart
        </ToggleGroup.Item>
    </ToggleGroup.Root>
    {#if recover}
        <ul class="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            <li><strong>5 minutes</strong> local retention</li>
            <li><strong>128 records</strong> queued</li>
            <li><strong>8 MiB</strong> payload limit</li>
        </ul>
        <p class="text-xs text-muted-foreground">
            Set <code>FARADAY_TRACE_OUTBOX</code> to a stable private directory
            and <code>FARADAY_TRACE_STORAGE_REF</code> to its storage approval reference.
            The existing parent directory must be on an approved encrypted volume.
            Exclude this folder from backups. Cleanup runs while the client runs or
            when it reopens; remote withdrawal cannot erase this local copy.
        </p>
    {:else}
        <p class="text-xs text-muted-foreground">
            No local payload files. Capture does not wait for network or disk.
            Check delivery counters to spot gaps.
        </p>
    {/if}
</section>
