// A plain stand-in for $app/state. Tests set the route before rendering.
export const page = {
    url: new URL("http://127.0.0.1/studio/"),
    route: { id: "/" as string | null },
    params: {},
    status: 200,
    error: null,
    data: {},
    form: null,
    state: {},
};

export function setRoute(id: string) {
    page.route.id = id;
    page.url = new URL(`/studio${id === "/" ? "/" : id}`, page.url);
}
