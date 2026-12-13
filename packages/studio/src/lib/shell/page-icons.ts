import BlocksIcon from "@lucide/svelte/icons/blocks";
import BoxIcon from "@lucide/svelte/icons/box";
import ClipboardCheckIcon from "@lucide/svelte/icons/clipboard-check";
import CodeXmlIcon from "@lucide/svelte/icons/code-xml";
import DatabaseIcon from "@lucide/svelte/icons/database";
import InboxIcon from "@lucide/svelte/icons/inbox";
import LayersIcon from "@lucide/svelte/icons/layers";
import LayoutGridIcon from "@lucide/svelte/icons/layout-grid";
import ListChecksIcon from "@lucide/svelte/icons/list-checks";
import MessageSquareIcon from "@lucide/svelte/icons/message-square";
import ServerIcon from "@lucide/svelte/icons/server";
import type { PageId } from "#lib/state/types.ts";

/** The sidebar icon of each page. */
export const pageIcons: Record<PageId, typeof BoxIcon> = {
    overview: LayoutGridIcon,
    training: LayersIcon,
    models: BoxIcon,
    inference: MessageSquareIcon,
    data: DatabaseIcon,
    traces: InboxIcon,
    environments: BlocksIcon,
    evals: ClipboardCheckIcon,
    reviews: ListChecksIcon,
    deployment: ServerIcon,
    developer: CodeXmlIcon,
};
