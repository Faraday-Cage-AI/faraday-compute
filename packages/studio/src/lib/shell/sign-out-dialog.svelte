<script lang="ts">
    import * as AlertDialog from "#lib/components/ui/alert-dialog/index.js";
    import { signOutIdentity } from "#lib/session/gate.ts";
    import { useStudio } from "#lib/state/context.ts";

    let { open = $bindable(false) }: { open?: boolean } = $props();

    const studio = useStudio();
    const identity = $derived(signOutIdentity(studio));
</script>

<AlertDialog.Root bind:open>
    <AlertDialog.Content>
        <AlertDialog.Header>
            <AlertDialog.Title>Sign out of company access?</AlertDialog.Title>
            {#if identity}
                <p class="text-sm text-muted-foreground">{identity}</p>
            {/if}
            <AlertDialog.Description>
                {#if studio.session?.method === "cognito"}
                    This clears the workspace from this tab and signs you out of
                    AWS Studio.
                {:else}
                    This clears the workspace from this tab and ends your
                    Cloudflare Access sessions, including other apps protected by
                    the same company.
                {/if}
            </AlertDialog.Description>
        </AlertDialog.Header>
        <AlertDialog.Footer>
            <AlertDialog.Cancel>Stay signed in</AlertDialog.Cancel>
            <AlertDialog.Action
                onclick={() => {
                    open = false;
                    studio.signOut();
                }}
            >
                Sign out
            </AlertDialog.Action>
        </AlertDialog.Footer>
    </AlertDialog.Content>
</AlertDialog.Root>
