<!--
    @component
    How to compare model endpoints with the CLI, for one lesson set when its ID is given.
    Execution and credentials stay on the operator host.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openProviderSetup } from "#lib/features/developer/provider-setup.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { compareCommand } from "./logic.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const command = $derived(compareCommand(detail.params?.capability));
</script>

<div class="flex flex-col gap-4">
    <p class="text-sm text-muted-foreground">
        Choose the models, then preview a comparison against your independent
        test set. Each model is tested with and without the reviewed lessons.
    </p>
    <div>
        <ActionButton
            requiresConnection={false}
            action={() => openProviderSetup(studio)}
        >
            Set up model providers
        </ActionButton>
    </div>
    <CodeBlock code={command} />
    <p class="text-sm text-muted-foreground">
        The preview makes no model requests. It shows destinations, credential
        checks and the request count. Execution stays in the CLI, with an
        explicit approval of that preview. Refresh Evaluations after the command
        finishes to review the saved report.
    </p>
    <div>
        <Button
            variant="link"
            class="px-0"
            href="https://github.com/Faraday-Cage-AI/faraday-compute/blob/main/docs/provider-comparisons.md"
            target="_blank"
            rel="noreferrer"
        >
            Provider setup guide <span aria-hidden="true">↗</span>
        </Button>
    </div>
</div>
