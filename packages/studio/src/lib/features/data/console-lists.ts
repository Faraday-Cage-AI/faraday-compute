import type { ConsoleLists } from "./types.ts";

export function newConsoleLists(): ConsoleLists {
    return {
        data: { project: "" },
        environments: { tab: "environments", origin: "", status: "" },
        evals: { tab: "workflows" },
    };
}
