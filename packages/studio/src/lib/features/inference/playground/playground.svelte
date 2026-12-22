<!--
    @component
    The Inference playground: choose a model, send bounded text requests (streamed or
    not), stop a stream, review an interrupted attempt and see the endpoint's budget,
    limits and recent requests. The conversation stays in this tab.
-->
<script lang="ts">
    import { resolve } from "$app/paths";
    import ArrowUpIcon from "@lucide/svelte/icons/arrow-up";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import SparklesIcon from "@lucide/svelte/icons/sparkles";
    import { keyboardScroll } from "#lib/attachments/keyboard-scroll.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { Checkbox } from "#lib/components/ui/checkbox/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { Label } from "#lib/components/ui/label/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { displayAccount } from "#lib/features/training/customer-compute.ts";
    import { managedMoney } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { fixedDestination, servingRun } from "../model-labels.ts";
    import { budgetMoney } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { availableLabel, fundingBlock, requestLabel } from "../funding.ts";
    import BudgetCard from "../budgets/budget-card.svelte";
    import {
        openInferenceAlias,
        openInferenceQuickstart,
        openInferenceRequest,
    } from "../open.ts";
    import {
        defaultInferenceModel,
        inferenceModelOptions,
        selectedInferenceEndpoint,
    } from "../selection.ts";
    import { refreshInference, resetInferenceConversation } from "../state.ts";
    import AwsReadiness from "./aws-readiness.svelte";
    import EndpointDetails from "./endpoint-details.svelte";
    import Message from "./message.svelte";
    import {
        defaultInputLimit,
        inferenceBlocked,
        inferenceKeyField,
        interruptedOf,
        partialOf,
        samplePrompt,
        sampleReply,
        sendInference,
        showInferenceSample,
        startInferenceSetup,
        stopInference,
        supportsStreaming,
        useInferencePrompt,
    } from "./playground.ts";
    import RecentRequests from "./recent-requests.svelte";

    const studio = useStudio();

    const chat = $derived(studio.inference);
    const endpoint = $derived(selectedInferenceEndpoint(studio, chat.model));
    const config = $derived(endpoint?.config);
    const rollout = $derived(endpoint?.alias?.rollout);
    const destination = $derived(fixedDestination(rollout, config?.name));
    const session = $derived(servingRun(studio, destination));
    const monthlyBlock = $derived(endpoint && fundingBlock(endpoint));
    const blocked = $derived(inferenceBlocked(studio, endpoint));
    const streaming = $derived(supportsStreaming(endpoint));
    const keyProvider = $derived(inferenceKeyField(studio, endpoint));
    const keyNeeded = $derived(endpoint?.credential_configured === false);
    const options = $derived(inferenceModelOptions(studio));
    const partial = $derived(partialOf(chat));
    const interrupted = $derived(interruptedOf(chat));
    const consent = $derived(config?.trace?.consent);
    const days = (n: number) => `${n} ${n === 1 ? "day" : "days"}`;

    // The personal key lives only in this input until it is sent with one request.
    let key = $state("");
    let keyElement = $state<HTMLInputElement | null>(null);
    const keyInput = {
        get value() {
            return key;
        },
        set value(value: string) {
            key = value;
        },
        focus: () => keyElement?.focus(),
    };

    let scroller = $state<HTMLElement | null>(null);
    let follow = true;
    let settingsOpen = $state(false);

    $effect(() => {
        if (!chat.model && studio.endpoints.length)
            chat.model = defaultInferenceModel(studio.endpoints);
    });
    $effect(() => {
        if (!streaming && !chat.pending) chat.stream = false;
    });
    $effect(() => {
        if (!keyProvider) key = "";
    });
    $effect.pre(() => {
        void partial?.content;
        void chat.messages.length;
        if (scroller)
            follow =
                scroller.scrollHeight -
                    scroller.scrollTop -
                    scroller.clientHeight <
                48;
    });
    $effect(() => {
        void partial?.content;
        void chat.messages.length;
        void chat.pending;
        if (scroller && follow) scroller.scrollTop = scroller.scrollHeight;
    });

    function submit(event: SubmitEvent) {
        event.preventDefault();
        void sendInference(studio, keyInput);
    }

    function keydown(event: KeyboardEvent) {
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
            event.preventDefault();
            if (!blocked && !chat.pending)
                (
                    event.currentTarget as HTMLTextAreaElement
                ).form?.requestSubmit();
        }
    }

    function refreshOnReturn() {
        if (
            document.visibilityState === "visible" &&
            studio.connected &&
            endpoint &&
            !chat.pending &&
            !chat.usagePending
        )
            refreshInference(studio).catch(() => {});
    }
</script>

<svelte:document onvisibilitychange={refreshOnReturn} />

<div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
        <div
            class="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm text-muted-foreground"
        >
            {#if endpoint}
                <span>{requestLabel(endpoint)}</span>
                {#if endpoint.budget}
                    {#if availableLabel(endpoint)}
                        <span>{availableLabel(endpoint)}</span>
                    {/if}
                    <small class="text-xs">
                        {budgetMoney(
                            endpoint.budget.config.reserve_per_request_usd,
                        )}
                        held per request
                    </small>
                {/if}
            {/if}
        </div>
        <Button
            variant="outline"
            onclick={() => openInferenceQuickstart(studio)}
        >
            Use API
        </Button>
    </div>

    {#if endpoint?.alias && config}
        <p class="flex flex-wrap items-center gap-x-2 text-sm">
            <strong class="font-medium">{chat.model}</strong>
            {#if rollout && !destination}
                <span>
                    Split traffic · {rollout.percent}% candidate · Session costs
                    follow each reply
                </span>
            {:else}
                <span>→ {destination} · Version {endpoint.alias.revision}</span>
            {/if}
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                onclick={() => openInferenceAlias(studio, chat.model)}
            >
                Manage name
            </Button>
        </p>
    {/if}

    <Card.Root size="sm">
        <section aria-label="Conversation" class="flex flex-col gap-3 px-4">
            <div class="flex flex-wrap items-end gap-3">
                <div class="flex min-w-0 flex-col gap-1.5">
                    <Label for="inference-model">Model</Label>
                    <NativeSelect.Root
                        id="inference-model"
                        class="w-full max-w-full sm:w-64"
                        value={chat.model}
                        disabled={chat.pending}
                        onchange={(event: Event) =>
                            resetInferenceConversation(
                                studio,
                                (event.currentTarget as HTMLSelectElement)
                                    .value,
                            )}
                    >
                        <NativeSelect.Option
                            value=""
                            disabled={Boolean(chat.model)}
                        >
                            Choose a model
                        </NativeSelect.Option>
                        {#if options.names.length}
                            <NativeSelect.OptGroup label="Model names">
                                {#each options.names as option (option.value)}
                                    <NativeSelect.Option value={option.value}>
                                        {option.label}
                                    </NativeSelect.Option>
                                {/each}
                            </NativeSelect.OptGroup>
                        {/if}
                        <NativeSelect.OptGroup label="Endpoints">
                            {#each options.endpoints as option (option.value)}
                                <NativeSelect.Option value={option.value}>
                                    {option.label}
                                </NativeSelect.Option>
                            {/each}
                        </NativeSelect.OptGroup>
                    </NativeSelect.Root>
                </div>
                {#if streaming}
                    <div class="flex h-9 items-center gap-2">
                        <Checkbox
                            id="inference-streaming"
                            disabled={chat.pending}
                            bind:checked={
                                () => chat.stream,
                                (value) => {
                                    if (!chat.pending) chat.stream = value;
                                }
                            }
                        />
                        <Label for="inference-streaming">Stream reply</Label>
                    </div>
                {/if}
                <Button
                    variant="ghost"
                    disabled={chat.pending}
                    onclick={() => resetInferenceConversation(studio)}
                >
                    New chat
                </Button>
            </div>

            {#if session}
                {@const rate = session.compute_estimates?.serving?.hourly_usd}
                <div
                    class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground"
                >
                    <span>
                        {session.customer_compute
                            ? displayAccount(session.customer_compute)
                            : "Managed compute"}
                    </span>
                    <span class="tabular-nums">
                        {rate
                            ? managedMoney(rate) +
                              (session.customer_compute
                                  ? "/h before credits"
                                  : "/h")
                            : "Hourly rate unavailable"}
                    </span>
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() =>
                            openManagedRun(studio, session, "charges")}
                    >
                        Session costs
                    </Button>
                </div>
            {/if}

            <div
                bind:this={scroller}
                {@attach keyboardScroll}
                aria-live="polite"
                aria-busy={chat.pending}
                class="flex max-h-[60vh] min-h-40 flex-col gap-4 overflow-y-auto rounded-md outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
            >
                {#if chat.sample}
                    <p class="flex flex-wrap items-center gap-2 text-sm">
                        <Badge variant="info">Simulated</Badge>
                        Fixed text preview. No model was called.
                    </p>
                    <Message role="user" content={samplePrompt} />
                    <Message role="assistant" content={sampleReply} />
                    <div>
                        <Button
                            onclick={() => resetInferenceConversation(studio)}
                        >
                            Use an endpoint
                        </Button>
                    </div>
                {:else if chat.messages.length}
                    {#each chat.messages as message, index (index)}
                        <Message
                            role={message.role}
                            content={message.content}
                            record={message.record}
                            showSession={Boolean(endpoint?.alias)}
                        />
                    {/each}
                {:else if !chat.pending && !interrupted}
                    <div
                        class="flex flex-col items-center gap-3 py-6 text-center"
                    >
                        <span
                            class="flex size-10 items-center justify-center rounded-full bg-accent text-primary"
                        >
                            <SparklesIcon />
                        </span>
                        <h2 class="text-base font-medium">
                            {endpoint ? "Try a prompt" : "Connect a model"}
                        </h2>
                        {#if !endpoint}
                            <p class="text-sm text-muted-foreground">
                                Add a Bedrock model or an existing endpoint.
                            </p>
                        {/if}
                        <div class="flex flex-wrap justify-center gap-2">
                            {#if endpoint}
                                <Button
                                    variant="outline"
                                    onclick={() =>
                                        useInferencePrompt(studio, "work")}
                                >
                                    Summarize a work order
                                </Button>
                                <Button
                                    variant="outline"
                                    onclick={() =>
                                        useInferencePrompt(studio, "code")}
                                >
                                    Explain a function
                                </Button>
                            {:else}
                                <ActionButton
                                    action={() => startInferenceSetup(studio)}
                                >
                                    Add endpoint
                                </ActionButton>
                                <Button
                                    variant="outline"
                                    onclick={() => showInferenceSample(studio)}
                                >
                                    See a sample
                                </Button>
                            {/if}
                        </div>
                    </div>
                {/if}
                {#if interrupted}
                    <div
                        class="flex flex-col gap-3 rounded-lg border border-dashed p-3"
                    >
                        <div>
                            <Badge variant="warning">Partial reply</Badge>
                        </div>
                        <Message role="user" content={interrupted.prompt} />
                        {#if interrupted.content}
                            <Message
                                role="assistant"
                                content={interrupted.content}
                            />
                        {:else}
                            <p class="text-sm text-muted-foreground">
                                No reply text was received.
                            </p>
                        {/if}
                        <p class="text-xs text-muted-foreground">
                            This attempt did not finish in the browser. Partial
                            text is not included in your next conversation.
                        </p>
                    </div>
                {/if}
                {#if chat.pending}
                    <Message role="user" content={chat.draft} />
                    <article class="flex flex-col gap-1 text-sm">
                        <div class="text-xs font-medium text-muted-foreground">
                            Model
                        </div>
                        <p role="status" class="text-muted-foreground">
                            {partial?.content
                                ? "Receiving reply…"
                                : "Waiting for the model…"}
                        </p>
                        <div
                            data-testid="inference-stream-text"
                            class="break-words whitespace-pre-wrap"
                        >
                            {partial?.content ?? ""}
                        </div>
                    </article>
                {/if}
            </div>

            {#if chat.error}
                <Alert.Root variant="destructive">
                    <Alert.Title>Request needs attention</Alert.Title>
                    <Alert.Description>
                        <p>{chat.error}</p>
                        {#if chat.requestId}
                            <span class="font-mono text-xs break-all">
                                {chat.requestId}
                            </span>
                            <Button
                                variant="link"
                                size="sm"
                                class="h-auto px-0"
                                onclick={() =>
                                    openInferenceRequest(
                                        studio,
                                        chat.requestId,
                                    )}
                            >
                                Check request
                            </Button>
                        {/if}
                    </Alert.Description>
                </Alert.Root>
            {/if}

            {#if !chat.sample}
                <form
                    id="inference-form"
                    class="flex flex-col gap-2"
                    autocomplete="off"
                    onsubmit={submit}
                >
                    {#if keyProvider}
                        <Collapsible.Root
                            open={keyNeeded}
                            class="rounded-md border p-2"
                        >
                            <Collapsible.Trigger
                                class={cn(
                                    buttonVariants({
                                        variant: "ghost",
                                        size: "sm",
                                    }),
                                    "group/key",
                                )}
                            >
                                <ChevronRightIcon
                                    data-icon="inline-start"
                                    class="transition-transform group-data-[state=open]/key:rotate-90"
                                />
                                {keyNeeded
                                    ? `${keyProvider} key required`
                                    : `Use your own ${keyProvider} key`}
                            </Collapsible.Trigger>
                            <Collapsible.Content
                                class="flex flex-col gap-1.5 px-2 pt-2"
                            >
                                <Label for="inference-private-key">
                                    API key
                                </Label>
                                <Input
                                    id="inference-private-key"
                                    type="password"
                                    autocomplete="off"
                                    autocapitalize="none"
                                    spellcheck={false}
                                    maxlength={1024}
                                    required={keyNeeded}
                                    bind:ref={keyElement}
                                    bind:value={key}
                                />
                                <small class="text-xs text-muted-foreground">
                                    Sent through this workspace to {keyProvider}
                                    for one reply. Billed to your provider account.
                                    Faraday doesn’t save the key.
                                </small>
                            </Collapsible.Content>
                        </Collapsible.Root>
                    {/if}
                    <label for="inference-prompt" class="sr-only">
                        Message
                    </label>
                    <Textarea
                        id="inference-prompt"
                        name="prompt"
                        rows={3}
                        required
                        maxlength={config?.limits?.max_input_chars ||
                            defaultInputLimit}
                        placeholder="Write a message…"
                        disabled={chat.pending || !endpoint}
                        bind:value={chat.draft}
                        onkeydown={keydown}
                    />
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <span class="text-xs text-muted-foreground">
                            {chat.pending
                                ? "No automatic retries"
                                : "⌘ / Ctrl + Enter to send"}
                        </span>
                        {#if chat.pending && chat.stream}
                            <Button
                                type="button"
                                variant="outline"
                                disabled={chat.stopRequested}
                                onclick={() => stopInference(studio)}
                            >
                                {chat.stopRequested
                                    ? "Stopping…"
                                    : "Stop stream"}
                            </Button>
                        {:else}
                            <Button
                                type="submit"
                                disabled={chat.pending || Boolean(blocked)}
                            >
                                {chat.pending
                                    ? "Sending…"
                                    : interrupted?.reviewed
                                      ? "Send new request"
                                      : "Send"}
                                {#if !chat.pending}
                                    <ArrowUpIcon data-icon="inline-end" />
                                {/if}
                            </Button>
                        {/if}
                    </div>
                    {#if blocked}
                        <p role="status" class="text-xs text-muted-foreground">
                            {blocked}
                        </p>
                    {/if}
                    {#if chat.usageError || monthlyBlock}
                        <div class="flex flex-wrap items-center gap-4">
                            {#if monthlyBlock && studio.workspace?.workspace_role === "admin"}
                                <a
                                    class="text-sm text-primary underline"
                                    href={resolve("/(app)/budgets")}
                                >
                                    Review budgets
                                </a>
                            {/if}
                            <ActionButton
                                type="button"
                                variant="link"
                                size="sm"
                                class="h-auto px-0"
                                disabled={chat.usagePending}
                                action={() => refreshInference(studio)}
                            >
                                Refresh usage
                            </ActionButton>
                        </div>
                    {/if}
                </form>
            {/if}
            <p class="text-xs text-muted-foreground">
                Conversation is sent to the selected endpoint. {consent
                    ? `The operator also captures ${consent.fields.join(", ")} for ${days(consent.retention_days)} under its configured permission policy.`
                    : "Faraday keeps request metadata; prompts and replies stay in this tab."}
                Reload or disconnect to clear the tab. The provider’s retention rules
                still apply.
            </p>
        </section>
    </Card.Root>

    <Collapsible.Root
        bind:open={
            () => settingsOpen || !endpoint, (value) => (settingsOpen = value)
        }
        class="border-t pt-3"
    >
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/settings -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/settings:rotate-90"
            />
            Connection, budget & limits
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col gap-4 pt-3">
            <AwsReadiness {endpoint} />
            <BudgetCard {endpoint} />
            <EndpointDetails {endpoint} />
        </Collapsible.Content>
    </Collapsible.Root>

    <RecentRequests {endpoint} />

    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/help -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/help:rotate-90"
            />
            Request history & streaming
        </Collapsible.Trigger>
        <Collapsible.Content class="pt-2">
            <p class="max-w-prose text-sm">
                Latest 10 matching records from the last 50 requests. This chat
                is text-only. Native tool calls are available in workflow
                comparisons and the API. Streaming needs support from the
                selected model. Turn it off for non-streaming endpoints.
                Stopping closes this stream; provider charges may continue.
            </p>
        </Collapsible.Content>
    </Collapsible.Root>
</div>
