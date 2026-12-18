<script lang="ts">
    import ArrowUpIcon from "@lucide/svelte/icons/arrow-up";
    import ChevronDownIcon from "@lucide/svelte/icons/chevron-down";
    import { tick } from "svelte";
    import { asset, resolve } from "$app/paths";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { receiptLabel } from "./format.ts";
    import { chatMessages, type Chat } from "./chat.svelte.ts";

    // A member has access to the grant only, never the operator's model catalog.
    function modelName(endpoint: string, model?: string) {
        const managed = /^managed-([a-f\d]{32})$/i;
        const id = managed.exec(endpoint)?.[1];
        if (!id) return endpoint;
        const base = model && !managed.test(model) ? model : "Managed model";
        return base + " · #" + id.slice(0, 8);
    }

    let { chat }: { chat: Chat } = $props();

    let form = $state<HTMLFormElement>();
    let textarea = $state<HTMLTextAreaElement | null>(null);

    const notice = $derived(
        chat.phase === "open"
            ? chat.blocked
                ? chatMessages.blocked
                : ""
            : chat.message,
    );

    $effect(() => {
        if (chat.phase === "open") textarea?.focus();
    });

    async function submit(event: SubmitEvent) {
        event.preventDefault();
        await chat.send();
        if (chat.phase !== "open") return;
        await tick();
        textarea?.focus();
        form?.scrollIntoView({ block: "nearest" });
    }

    function keydown(event: KeyboardEvent) {
        if (event.key !== "Enter" || event.shiftKey || event.isComposing)
            return;
        event.preventDefault();
        if (chat.canSend) form?.requestSubmit();
    }
</script>

{#snippet reference(id: string, label = "Request ID")}
    {#key id}
        <details class="text-xs text-muted-foreground">
            <summary class="cursor-pointer hover:text-foreground">
                {label}
            </summary>
            <code class="mt-1 block break-all select-all">{id}</code>
        </details>
    {/key}
{/snippet}

<svelte:window onpagehide={() => chat.close(chatMessages.pageHidden)} />

<div class="min-h-svh bg-background text-foreground">
    <header
        class="flex flex-wrap items-center justify-between gap-3 border-b bg-card px-[4%] py-4"
    >
        <div
            class="flex items-center gap-2 text-[17px] font-semibold tracking-tight"
        >
            <img
                src={asset("faraday-logo.svg")}
                width="28"
                height="28"
                alt=""
                class="size-7 shrink-0"
            />
            <span>
                Faraday
                <span class="font-normal text-muted-foreground">Compute</span>
            </span>
        </div>
        {#if chat.email}
            <span class="text-sm break-all text-muted-foreground">
                {chat.email}
            </span>
        {/if}
    </header>

    <main class="mx-auto w-[min(740px,92%)] py-[clamp(24px,7vh,78px)]">
        <div class="flex items-center justify-between gap-3">
            <h1 class="text-3xl font-semibold tracking-tight">Chat</h1>
            {#if chat.phase === "open" && chat.turns.length > 0}
                <Button
                    variant="outline"
                    size="sm"
                    disabled={chat.pending}
                    onclick={() => chat.clear()}
                >
                    Clear
                </Button>
            {/if}
        </div>

        <p
            role="status"
            class="mt-3 text-sm break-words text-muted-foreground empty:hidden"
        >
            {notice}
        </p>

        {#if chat.phase === "closed"}
            {#if chat.reference}{@render reference(chat.reference)}{/if}
            <Button href={resolve("/(app)")} variant="outline" class="mt-4">
                Reopen Studio
            </Button>
        {/if}

        {#if chat.phase === "open" && chat.grant}
            {@const grant = chat.grant}
            <section aria-label="Chat with a model">
                <div
                    class="mt-5 mb-3 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between"
                >
                    <div class="flex min-w-0 flex-col gap-1.5">
                        <Label for="chat-model">Model</Label>
                        <NativeSelect.Root
                            id="chat-model"
                            bind:value={chat.model}
                            disabled={chat.pending}
                            class="w-full max-w-full sm:w-fit"
                        >
                            {#each grant.contracts as contract (contract.endpoint)}
                                <NativeSelect.Option value={contract.endpoint}>
                                    {modelName(
                                        contract.endpoint,
                                        contract.model,
                                    )}
                                </NativeSelect.Option>
                            {/each}
                        </NativeSelect.Root>
                    </div>
                    <div
                        class="flex flex-wrap items-baseline gap-2 text-sm sm:block sm:flex-none sm:text-right"
                    >
                        <strong class="font-medium tabular-nums sm:block">
                            {chat.remaining}
                        </strong>
                        <span class="text-muted-foreground">
                            {chat.allowance}
                        </span>
                    </div>
                </div>

                <Collapsible.Root class="mb-6 text-sm text-muted-foreground">
                    <Collapsible.Trigger
                        class="group flex items-center gap-1 rounded-sm text-left outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50"
                    >
                        <ChevronDownIcon
                            aria-hidden="true"
                            class="size-4 shrink-0 -rotate-90 transition-transform group-data-[state=open]:rotate-0"
                        />
                        <span>{chat.policy}</span>
                    </Collapsible.Trigger>
                    <Collapsible.Content class="mt-2 flex flex-col gap-1 pl-5">
                        <p class="break-words">{chat.destination}</p>
                        <p>{chat.expiry}</p>
                    </Collapsible.Content>
                </Collapsible.Root>

                <div role="log" aria-label="Requests" class="mb-4">
                    {#each chat.turns as turn (turn.key)}
                        <article class="flex flex-col border-t py-4">
                            <strong
                                class="text-sm font-semibold text-muted-foreground"
                            >
                                You
                            </strong>
                            <p
                                class="mt-1 mb-3.5 break-words whitespace-pre-wrap"
                            >
                                {turn.question}
                            </p>
                            <strong
                                class="text-sm font-semibold break-words text-muted-foreground"
                            >
                                {modelName(
                                    turn.model,
                                    grant.contracts.find(
                                        (c) => c.endpoint === turn.model,
                                    )?.model,
                                )}
                            </strong>
                            <p
                                class="mt-1 mb-3.5 break-words whitespace-pre-wrap"
                            >
                                {turn.reply}
                            </p>
                            {@render reference(
                                turn.receipt.id,
                                receiptLabel(turn.receipt),
                            )}
                        </article>
                    {/each}
                </div>

                <form
                    bind:this={form}
                    onsubmit={submit}
                    class="rounded-xl border bg-card p-4 shadow-xs transition-[color,box-shadow] focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/50"
                >
                    <Textarea
                        bind:ref={textarea}
                        bind:value={chat.input}
                        rows={4}
                        aria-label="Message"
                        required
                        placeholder="Ask a question"
                        autocomplete="off"
                        spellcheck={false}
                        maxlength={grant.max_input_chars}
                        disabled={chat.pending}
                        onkeydown={keydown}
                        class="min-h-[90px] resize-y rounded-none border-0 bg-transparent p-0 text-base shadow-none focus-visible:ring-0 dark:bg-transparent"
                    />
                    <div
                        class="mt-2.5 flex items-center justify-between gap-3 text-sm text-muted-foreground"
                    >
                        <span>Only this message is sent.</span>
                        <Button type="submit" disabled={!chat.canSend}>
                            Send
                            <ArrowUpIcon aria-hidden="true" />
                        </Button>
                    </div>
                </form>

                <div class="mt-3 flex flex-col items-start gap-2">
                    <p
                        role="status"
                        class="text-sm break-words text-muted-foreground empty:hidden"
                    >
                        {chat.status}
                    </p>
                    {#if chat.reference}{@render reference(chat.reference)}{/if}
                    {#if chat.unknown}
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={chat.checkingRequest}
                            onclick={() => chat.check()}
                        >
                            Check request
                        </Button>
                    {/if}
                </div>
            </section>
        {/if}
    </main>
</div>
