// @ts-check

/**
 * @typedef {object} ApiExampleRoute
 * @property {string} key
 * @property {string} label
 * @property {string} path API path of the POST operation.
 * @property {string} file Filename the request JSON is saved as.
 * @property {string} next What happens after the request succeeds.
 */

/**
 * The user's choices in the API examples panel. The IDs and observation time stay
 * fixed for the session so a copied request can be retried safely.
 *
 * @typedef {object} ApiExampleSelection
 * @property {string} route Key of the selected {@link ApiExampleRoute}.
 * @property {Record<string, string>} variants Selected OpenAPI example name per route key.
 * @property {boolean} access Include Cloudflare Access service headers in the cURL command.
 * @property {string} timingId Trace ID for the metadata-only trace example.
 * @property {string} traceId Trace ID shared by the content trace and its outcome.
 * @property {string} outcomeId Outcome ID for the outcome example.
 * @property {string} observedAt ISO 8601 observation time for the outcome example.
 */

/**
 * @typedef {object} ApiExampleIdentities
 * @property {string} timingId
 * @property {string} traceId
 * @property {string} outcomeId
 * @property {string} observedAt
 */

/**
 * @typedef {object} ApiRequestExampleInput
 * @property {string | null | undefined} tenant Workspace tenant; `null` or `undefined` when not connected.
 * @property {Record<string, any>} apiPaths OpenAPI `paths` object.
 * @property {Record<string, any>} schemas OpenAPI `components.schemas` object.
 * @property {ApiExampleSelection} selection
 */

/**
 * @typedef {object} ApiRequestExample
 * @property {ApiExampleRoute} route
 * @property {string} variant Name of the OpenAPI example used.
 * @property {any} sample The OpenAPI example object (`summary`, `description`, `value`).
 * @property {[string, any][]} variants Every OpenAPI example for the route, in document order.
 * @property {any} payload Request JSON with session IDs and the tenant applied.
 * @property {any} operation The OpenAPI POST operation.
 * @property {boolean} application Whether the route takes an application credential.
 * @property {string[]} required Required top-level fields of the request schema.
 * @property {string} curl Shell commands that check the environment and send the JSON file.
 */

/** @type {readonly ApiExampleRoute[]} */
export const apiExampleRoutes = Object.freeze(
    [
        {
            key: "trace",
            label: "Capture a trace",
            path: "/v1/traces",
            file: "trace-request.json",
            next: "A pending trace appears in Trace inbox. Review it before using it for training.",
        },
        {
            key: "outcome",
            label: "Attach an outcome",
            path: "/v1/trace-outcomes",
            file: "outcome-request.json",
            next: "Send the request + tools trace first. This outcome uses that trace’s ID and shares its expiry. A later result does not change the training answer.",
        },
        {
            key: "source",
            label: "Import data",
            path: "/v1/data/imports",
            file: "source-request.json",
            next: "The source appears in Data. Choose the input, answer and grouping fields to prepare a dataset.",
        },
        {
            key: "environment",
            label: "Import eval tasks",
            path: "/v1/environments/imports",
            file: "environment-request.json",
            next: "The environment appears with one task per split. Verify its recorded steps in Environments. Three tasks test the import flow; they do not measure model quality.",
        },
    ].map((route) => Object.freeze(route)),
);

/**
 * Returns the initial panel selection. Create the identities once per session, for
 * example with `crypto.randomUUID()` and `new Date().toISOString()`.
 *
 * @param {ApiExampleIdentities} identities
 * @returns {ApiExampleSelection}
 */
export function defaultApiExampleSelection({
    timingId,
    traceId,
    outcomeId,
    observedAt,
}) {
    return {
        route: "trace",
        variants: {},
        access: false,
        timingId,
        traceId,
        outcomeId,
        observedAt,
    };
}

/**
 * Builds the request JSON and cURL command for the selected route from the
 * instance's OpenAPI document.
 *
 * @param {ApiRequestExampleInput} input
 * @returns {ApiRequestExample | null} `null` when not connected, the schema is not loaded or the route has no example.
 */
export function apiRequestExample({ tenant, apiPaths, schemas, selection }) {
    if (tenant == null || !Object.keys(apiPaths).length) return null;
    const route = apiExampleRoutes.find((item) => item.key === selection.route);
    if (!route) return null;
    const operation = apiPaths[route.path]?.post;
    const media = operation?.requestBody?.content?.["application/json"];
    /** @type {[string, any][]} */
    const variants = Object.entries(media?.examples || {});
    const [variant, sample] =
        variants.find(([key]) => key === selection.variants[route.key]) ||
        variants[0] ||
        [];
    if (!sample?.value) return null;
    const payload = JSON.parse(JSON.stringify(sample.value));
    if (route.key === "trace")
        payload.trace_id = payload.consent
            ? selection.traceId
            : selection.timingId;
    if (route.key === "outcome") {
        payload.trace_id = selection.traceId;
        payload.outcome_id = selection.outcomeId;
        payload.observed_at = selection.observedAt;
    }
    const policy = payload.consent?.policy || payload.policy;
    if (policy) policy.tenant = tenant;
    const application = operation["x-faraday-credential"] === "application";
    const token = application ? "FARADAY_TRACE_TOKEN" : "FARADAY_API_TOKEN";
    // Only fixed routes/filenames and literal environment-variable names enter shell code.
    // Do not interpolate workspace values, payloads, tokens or the browser session.
    const setup = [
        ': "${FARADAY_API_ORIGIN:?Set an approved HTTPS API origin}"',
        `: "\${${token}:?Set the approved ${application ? "application" : "operator"} token}"`,
        ...(selection.access
            ? [
                  ': "${CF_ACCESS_CLIENT_ID:?Set the approved service token ID}"',
                  ': "${CF_ACCESS_CLIENT_SECRET:?Set the approved service token secret}"',
              ]
            : []),
    ];
    const command = [
        'curl --disable --proto "=https" --fail-with-body --silent --show-error --max-time 10',
        `  --request POST "\${FARADAY_API_ORIGIN%/}${route.path}"`,
        `  --header "Authorization: Bearer $${token}"`,
        '  --header "Content-Type: application/json"',
        '  --write-out "\\nHTTP %{http_code}\\n"',
        ...(selection.access
            ? [
                  '  --header "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID"',
                  '  --header "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET"',
              ]
            : []),
        `  --data-binary @${route.file}`,
    ].join(" \\\n");
    const schemaName = media.schema?.$ref?.split("/").pop();
    return {
        route,
        variant,
        sample,
        variants,
        payload,
        operation,
        application,
        required: schemas[schemaName]?.required || [],
        curl: `# Download ${route.file} below. Run from its folder.\n${setup.join("\n")}\n\n${command}`,
    };
}
