<!--
    @component
    Reads a JSONL or CSV export of up to 1 MiB in the browser and hands its text and
    format to `onRead`. Nothing is uploaded until the form is submitted.
-->
<script lang="ts">
    import * as Field from "#lib/components/ui/field/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { readSourceFile } from "./logic.ts";

    let { onRead }: { onRead: (content: string, kind: string) => void } =
        $props();

    const id = $props.id();
    let note = $state("Choose a file or paste records below.");
    let failed = $state(false);

    async function choose(event: Event & { currentTarget: HTMLInputElement }) {
        const file = event.currentTarget.files?.[0];
        if (!file) return;
        try {
            const read = await readSourceFile(file);
            onRead(read.content, read.kind);
            note = file.name;
            failed = false;
        } catch (error) {
            note = error instanceof Error ? error.message : String(error);
            failed = true;
        }
    }
</script>

<Field.Field data-invalid={failed || undefined}>
    <Field.FieldLabel for={id}>Source file</Field.FieldLabel>
    <Input
        {id}
        type="file"
        accept=".jsonl,.csv,.json,.txt"
        aria-describedby="{id}-note"
        aria-invalid={failed || undefined}
        onchange={choose}
    />
    <Field.FieldDescription
        id="{id}-note"
        role="status"
        class={failed ? "text-destructive" : undefined}
    >
        {note}
    </Field.FieldDescription>
</Field.Field>
