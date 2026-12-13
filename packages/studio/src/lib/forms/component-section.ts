import {
    createRawSnippet,
    mount,
    unmount,
    type Component,
    type Snippet,
} from "svelte";
import type { FormValues } from "./values.svelte.ts";

export interface ComponentSectionOptions<Props> {
    /** The component's props, given a getter for the form's live values. */
    props?: (values: () => FormValues) => Props;
    /** Context for the mounted component, such as `studioContext(studio)`. */
    context?: Map<unknown, unknown>;
}

/**
 * A form `before`/`after` snippet that mounts `load`'s component, for content that
 * form fields cannot hold (a file picker, a preview, a summary). The component loads
 * on first render: a static import would bring Svelte's DOM runtime into the form's
 * module, which unit tests and the modules importing it run without a DOM.
 */
export function componentSection<Props extends Record<string, unknown>>(
    load: () => Promise<{ default: Component<Props> }>,
    options: ComponentSectionOptions<Props> = {},
): Snippet<[FormValues]> {
    return createRawSnippet<[FormValues]>((values) => ({
        render: () => "<div></div>",
        setup(target) {
            let instance: ReturnType<typeof mount> | undefined;
            let closed = false;
            void load().then(({ default: component }) => {
                if (closed) return;
                instance = mount(component, {
                    target,
                    context: options.context,
                    props: (options.props?.(values) ?? {}) as Props,
                });
            });
            return () => {
                closed = true;
                if (instance) void unmount(instance);
            };
        },
    }));
}
