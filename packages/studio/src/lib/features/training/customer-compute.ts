import { validProject } from "../data/saved-uploads.ts";
import type { ManagedCatalog } from "./types.ts";

export const destinations = {
    aws: {
        name: "AWS",
        service: "SageMaker",
        scope: "Account",
        setup: "Use your SageMaker profile with an automatically renewed workload role and a private S3 bucket in the same account.",
    },
    azure: {
        name: "Azure",
        service: "AKS",
        scope: "Subscription",
        setup: "Use an existing AKS cluster. Set AZURE_SUBSCRIPTION_ID in each shell you use. Both GPU pools need nodes for the account check.",
    },
    gcp: {
        name: "Google Cloud",
        service: "GKE",
        scope: "Project",
        setup: "Use an existing GKE cluster. Set GOOGLE_CLOUD_PROJECT in each shell you use. Both GPU pools need nodes for the project check.",
    },
    kubernetes: {
        name: "Kubernetes",
        service: "Private cluster",
        scope: "Namespace",
        setup: "Use an existing private GPU cluster. The operator checks its workspace namespace and shared volume.",
    },
} as const;

export type CloudName = keyof typeof destinations;
export interface CustomerCompute {
    owner: "customer";
    workspace: string;
    provider: CloudName;
    reference_suffix: string;
}

export function validAccount(info: CustomerCompute) {
    return (
        info?.owner === "customer" &&
        Object.hasOwn(destinations, info.provider) &&
        /^(home|ws-[a-f0-9]{16})$/.test(info.workspace) &&
        /^[a-z0-9-]{4}$/.test(info.reference_suffix)
    );
}
export function validPlacement(info: CustomerCompute, execution?: string) {
    return (
        validAccount(info) &&
        execution === (info.provider === "aws" ? "aws-sagemaker" : "kubernetes")
    );
}
export function sameOwner(
    catalog: ManagedCatalog | null,
    quote?: { customer_compute?: CustomerCompute },
) {
    const a = catalog?.customer_compute,
        b = quote?.customer_compute;
    if (a === undefined) return b === undefined;
    return (
        validPlacement(a, catalog?.execution) &&
        !!catalog?.compute?.profile_sha256 &&
        (!quote ||
            (!!b &&
                validPlacement(b, catalog.execution) &&
                a.provider === b.provider &&
                a.workspace === b.workspace &&
                a.reference_suffix === b.reference_suffix))
    );
}
export function supportsSavedServing(catalog: ManagedCatalog | null) {
    if (!catalog?.available || !sameOwner(catalog)) return false;
    if (catalog.execution === "aws-sagemaker")
        return catalog.compute?.serve_saved !== false;
    return (
        catalog.execution === "kubernetes" &&
        !!catalog.customer_compute &&
        catalog.compute?.serve_saved === true
    );
}

export function sameServingOwner(
    catalog: ManagedCatalog | null,
    quote: {
        customer_compute?: CustomerCompute;
        profile_sha256?: string;
        execution?: string;
    },
) {
    if (!sameOwner(catalog, quote)) return false;
    if (
        (catalog?.customer_compute || catalog?.execution === "kubernetes") &&
        !/^[0-9a-f]{64}$/.test(quote.profile_sha256 ?? "")
    )
        return false;
    return (
        (quote.execution === undefined ||
            quote.execution === catalog?.execution) &&
        (quote.profile_sha256 === undefined ||
            quote.profile_sha256 === catalog?.compute?.profile_sha256)
    );
}

export function displayAccount(info: CustomerCompute) {
    const item = destinations[info.provider];
    return item
        ? item.name +
              " " +
              item.service +
              " · " +
              item.scope +
              " ending in " +
              info.reference_suffix
        : "Check your compute connection";
}
export function connectCommand(
    provider: CloudName,
    workspace: string,
    tenant: string,
    mode: "create" | "local" | "connect" = "connect",
    project = "",
    policy: "synthetic" | "sft" | "dpo" = "synthetic",
) {
    if (
        (policy === "dpo" && provider !== "aws") ||
        !Object.hasOwn(destinations, provider) ||
        !/^(home|ws-[a-f0-9]{16})$/.test(workspace) ||
        !/^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(tenant) ||
        tenant.length > 20 ||
        (project !== "" && !validProject(project)) ||
        (workspace !== "home" && workspace !== tenant)
    )
        return "";
    const account =
        provider === "azure"
            ? ' --account "$AZURE_SUBSCRIPTION_ID"'
            : provider === "gcp"
              ? ' --account "$GOOGLE_CLOUD_PROJECT"'
              : "";
    return (
        (mode === "create"
            ? "faraday managed init-profile --provider "
            : "faraday managed connect ./profile.json --provider ") +
        provider +
        account +
        " --workspace " +
        workspace +
        " --tenant " +
        tenant +
        (project ? " --project " + project : "") +
        (policy === "dpo"
            ? " --reviewed-dpo"
            : policy === "sft"
              ? " --reviewed-sft"
              : "") +
        (mode === "create"
            ? ""
            : mode === "local"
              ? " --check-local"
              : " --out ./customer.json")
    );
}

// Deliberately invalid until the operator supplies its reviewed images, model, rates and limit.
export function profileTemplate(
    provider: CloudName,
    tenant: string,
    project = "",
) {
    if (project && !validProject(project))
        throw new Error("Choose an existing project.");
    const backend =
        provider === "aws"
            ? {
                  backend: "aws-sagemaker",
                  aws: {
                      region: "REPLACE_REGION",
                      account_id: "REPLACE_ACCOUNT_ID",
                      workload_role_arn: "REPLACE_WORKLOAD_ROLE_ARN",
                      execution_role_arn: "REPLACE_EXECUTION_ROLE_ARN",
                      cleanup_role_arn: "REPLACE_CLEANUP_ROLE_ARN",
                      bucket: "REPLACE_PRIVATE_BUCKET",
                      prefix: "faraday",
                      serving_image: "REPLACE_SERVING_IMAGE_WITH_DIGEST",
                      instance_types: ["REPLACE_APPROVED_INSTANCE_TYPE"],
                      synthetic_only: true,
                  },
              }
            : {
                  backend: "kubernetes",
                  context: "REPLACE_CONTEXT",
                  namespace: "REPLACE_TENANT_NAMESPACE",
                  volume_claim: "REPLACE_SHARED_CLAIM",
                  controller_namespace: "REPLACE_OPERATOR_NAMESPACE",
                  controller_selector: { app: "REPLACE_OPERATOR_LABEL" },
                  training_pool: "training",
                  inference_pool: "inference",
                  network_policy_verified: false,
                  kubernetes_customer_uploads: false,
              };
    return (
        JSON.stringify(
            {
                name: "REPLACE_NEW_PROFILE_NAME",
                tenant,
                project: project || "REPLACE_PROJECT",
                compute: {
                    ...backend,
                    worker_image: "REPLACE_TRAINING_IMAGE_WITH_DIGEST",
                    shared_root: "REPLACE_ABSOLUTE_ARTIFACT_MOUNT",
                    gpu_count: 1,
                    full_hourly_usd: "REPLACE_HOURLY_RATE",
                    price_ref: "REPLACE_RATE_SOURCE",
                },
                models: [
                    {
                        name: "REPLACE_MODEL_NAME",
                        sha256: "REPLACE_MODEL_SHA256",
                        license_ref: "REPLACE_LICENSE",
                        methods: ["sft"],
                    },
                ],
                inference_budget: "REPLACE_BUDGET_NAME",
                max_reserved_usd: "REPLACE_SPEND_LIMIT",
                max_active_runs: 1,
                approval_ref: "REPLACE_APPROVAL_REFERENCE",
            },
            null,
            2,
        ) + "\n"
    );
}
