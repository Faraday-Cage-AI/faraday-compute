<script lang="ts">
    import { onMount } from "svelte";
    import ChatView from "#lib/features/chat/chat-view.svelte";
    import {
        browserChatEnvironment,
        Chat,
    } from "#lib/features/chat/chat.svelte.ts";

    // The chat stays independent of the operator app: no Studio state is created here.
    const chat = new Chat(browserChatEnvironment());

    onMount(() => {
        void chat.open();
        return () => chat.close("");
    });
</script>

<svelte:head>
    <title>Chat · Faraday Compute</title>
</svelte:head>

<ChatView {chat} />
