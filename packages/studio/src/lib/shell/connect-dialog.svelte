<script lang="ts">
    import XIcon from "@lucide/svelte/icons/x";
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import * as Field from "#lib/components/ui/field/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Spinner } from "#lib/components/ui/spinner/index.js";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    let input = $state<HTMLInputElement | null>(null);
    let busy = $state(false);
    let error = $state("");

    $effect(() => {
        if (!studio.connectDialogOpen) return;
        error = "";
        // An open form keeps an expired company session from reloading the page.
        return untrack(() => studio.trackForm());
    });

    function setOpen(open: boolean) {
        if (!busy) studio.connectDialogOpen = open;
    }

    async function submit(event: SubmitEvent) {
        event.preventDefault();
        if (busy || !input) return;
        busy = true;
        error = "";
        const token = input.value;
        // The token lives only in Studio's memory, never in the form.
        input.value = "";
        try {
            await studio.connectWithToken(token);
        } catch (failure) {
            error =
                failure instanceof Error ? failure.message : String(failure);
        } finally {
            busy = false;
        }
    }
</script>

<Dialog.Root bind:open={() => studio.connectDialogOpen, setOpen}>
    <Dialog.Content
        showCloseButton={false}
        escapeKeydownBehavior={busy ? "ignore" : "close"}
        interactOutsideBehavior={busy ? "ignore" : "close"}
        onOpenAutoFocus={(event) => {
            event.preventDefault();
            input?.focus();
        }}
    >
        <form class="flex flex-col gap-5" aria-busy={busy} onsubmit={submit}>
            <Dialog.Header>
                <Dialog.Title>Connect to this instance</Dialog.Title>
                <Dialog.Description>
                    Enter the operator token for this server. It is cleared when
                    you disconnect or reload.
                </Dialog.Description>
            </Dialog.Header>
            <Field.Group>
                <Field.Field data-invalid={error ? true : undefined}>
                    <Field.Label for="connect-token">
                        Operator token
                    </Field.Label>
                    <Input
                        bind:ref={input}
                        id="connect-token"
                        name="token"
                        type="password"
                        autocomplete="off"
                        required
                        minlength={32}
                        placeholder="FARADAY_API_TOKEN"
                        aria-invalid={error ? true : undefined}
                        aria-describedby="connect-error"
                    />
                    <p
                        id="connect-error"
                        role="alert"
                        class="text-sm text-destructive"
                    >
                        {error}
                    </p>
                </Field.Field>
            </Field.Group>
            <Dialog.Footer>
                <Button
                    variant="outline"
                    disabled={busy}
                    onclick={() => setOpen(false)}
                >
                    Cancel
                </Button>
                <Button type="submit" disabled={busy}>
                    {#if busy}
                        <Spinner data-icon="inline-start" aria-hidden="true" />
                    {/if}
                    Connect
                </Button>
            </Dialog.Footer>
        </form>
        <Button
            variant="ghost"
            size="icon-sm"
            class="absolute top-4 right-4"
            aria-label="Close"
            disabled={busy}
            onclick={() => setOpen(false)}
        >
            <XIcon />
        </Button>
    </Dialog.Content>
</Dialog.Root>
