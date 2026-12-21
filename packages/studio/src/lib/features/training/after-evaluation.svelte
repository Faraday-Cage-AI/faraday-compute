<script lang="ts">
    let {
        requests,
        disabled,
        change,
    }: {
        requests: number | undefined;
        disabled: boolean;
        change: (n: number | undefined) => void;
    } = $props();
</script>

<label class="mt-3 block max-w-md text-sm">
    After evaluation
    <select
        class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
        value={String(requests ?? "default")}
        {disabled}
        onchange={(event) => {
            const value = event.currentTarget.value;
            change(value === "default" ? undefined : Number(value));
        }}
    >
        <option value="default">Keep available until idle</option>
        {#if requests && requests !== 4}
            <option value={String(requests)}>
                Try up to {requests}
                {requests === 1 ? "request" : "requests"}, then stop
            </option>
        {/if}
        <option value="4">Try up to 4 requests, then stop</option>
        <option value="0">Save and stop the GPU</option>
    </select>
</label>
