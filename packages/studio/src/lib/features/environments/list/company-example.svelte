<script lang="ts">
    import CalendarDaysIcon from "@lucide/svelte/icons/calendar-days";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { openEnvironment } from "../open.ts";

    interface Preview {
        question: string;
        points: { date: string; value: number }[];
        companies: number;
        tasks: number;
    }

    const studio = useStudio();
    const path = "/v1/environments/company-example";
    const id = $props.id();
    let example = $state<Preview | null>(null);
    let expanded = $state(false);
    const project = $derived(
        studio.managed.catalog?.project || "company-example",
    );

    async function toggle() {
        if (!example) {
            const epoch = studio.epoch;
            const result = await studio.api<Preview>(path);
            if (studio.epoch !== epoch || !studio.connected) return;
            example = result;
        }
        expanded = !expanded;
    }

    async function build() {
        const epoch = studio.epoch,
            generation = studio.viewGeneration,
            target = project;
        const current = () =>
            studio.connected &&
            studio.epoch === epoch &&
            generation === studio.viewGeneration &&
            target === project;
        const saved = await studio.post<{ id: string; spec: { name: string } }>(
            path,
            { project: target },
        );
        if (!current()) return;
        await studio.refresh();
        if (current())
            openEnvironment(studio, { id: saved.id, name: saved.spec.name });
    }
</script>

<section
    class="rounded-xl border bg-card px-5 py-4 text-sm"
    aria-label="Dated records"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex items-start gap-3">
            <CalendarDaysIcon
                class="mt-0.5 size-4 shrink-0 text-muted-foreground"
            />
            <div>
                <h2 class="font-medium">Test answers that change over time</h2>
                <p class="mt-1 text-muted-foreground">
                    Use fictional staff and orders. No upload required.
                </p>
            </div>
        </div>
        <ActionButton
            variant="outline"
            action={toggle}
            aria-controls={id}
            aria-expanded={expanded}
        >
            {expanded ? "Hide example" : "Preview example"}
        </ActionButton>
    </div>
    <div {id} hidden={!expanded}>
        {#if example}
            <div
                class="mt-4 flex flex-wrap items-center justify-between gap-4 border-t pt-4"
            >
                <div>
                    <p class="font-medium">{example.question}</p>
                    <p class="mt-1 text-muted-foreground">
                        Each answer is checked against records from that date.
                    </p>
                </div>
                <dl class="flex flex-wrap gap-7">
                    {#each example.points as point (point.date)}
                        <div>
                            <dt class="text-xs text-muted-foreground">
                                {point.date}
                            </dt>
                            <dd class="mt-1 text-xl font-semibold tabular-nums">
                                {point.value}
                            </dd>
                        </div>
                    {/each}
                </dl>
            </div>
            <div class="mt-4 flex flex-wrap items-center justify-between gap-3">
                <p class="text-muted-foreground">
                    {example.tasks} tasks across {example.companies} companies. Training
                    and tests use different companies.
                </p>
                <ActionButton action={build}>Create environment</ActionButton>
            </div>
        {/if}
    </div>
</section>
