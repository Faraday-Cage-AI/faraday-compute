# Use an existing Porter cluster

Build the CPU operator and push it to the project's existing registry. This uses
Porter authentication and its linked AWS account. It does not require installing
Porter's GitHub app or creating another cluster. See Porter's
[container deployment guide](https://docs.porter.run/applications/deploy/deploy-from-docker-registry).

The configuration here starts with **zero replicas and no ingress**. It is an
internal operator deployment, not a customer-ready service. GPU workers, training
jobs, inference credentials and private browser access are separate setup steps.

## Build and push

Use a clean checkout of the reviewed revision. Authenticate with the existing
Porter account, select its project and cluster, and list its linked registries:

```sh
porter auth login
porter registry list --project "$PORTER_PROJECT_ID"
docker buildx build --platform linux/amd64 --load \
  -f deploy/operator.Dockerfile -t "faraday-compute:$COMPUTE_REVISION" .
python3 scripts/operator_smoke.py "faraday-compute:$COMPUTE_REVISION"
porter registry push "faraday-compute:$COMPUTE_REVISION" \
  --project "$PORTER_PROJECT_ID" --registry "$PORTER_REGISTRY_ID" \
  --dest "faraday-compute:$COMPUTE_REVISION" --json
```

Set `COMPUTE_REVISION` to the checked-out commit, not a mutable tag. Verify the
target nodes' architecture first; the example targets x86 AWS nodes. Explicit
Buildx platform selection avoids a legacy Docker builder platform mismatch on
Apple Silicon. Record the pushed image digest and verify it with
`porter registry image list faraday-compute` before deployment.

## Stage and inspect

Use Porter's `create_app` tool with the existing project, cluster and deployment
target, the pushed `image.repository` and `image.tag`, and no source/build fields.
The app name is `faraday-compute`, with one web service named `web`:

| Setting | Value |
| --- | --- |
| Start command | Empty, preserving the image's `faraday host run` default |
| Port | 8080 |
| Instances while staging | 0 |
| CPU request / limit | 0.25 / 1 core |
| Memory request / limit | 512 / 1024 MB |
| Automatic rollback | Disabled; review recovery before upgrades |
| Porter health-check source | `none`; the overrides define exec probes |

Supply [`deploy/porter/helm-overrides.json`](../deploy/porter/helm-overrides.json)
as base64-encoded JSON in `helm_overrides`. The top-level key must match
`<app-name>-<service-name>`. Set `FARADAY_TENANT=faraday`,
`FARADAY_APPLY_ENABLED=false`, and `AWS_EC2_METADATA_DISABLED=true` as variables.
Generate a dedicated random token of at least 32 characters and supply
`FARADAY_API_TOKEN` through Porter's secret field. Supply the runtime role's
direct Postgres connection string as the `FARADAY_DATABASE_URL` secret, and run
`faraday db migrate` with the owner role before each release (see
[the operator database](database.md)). The NetworkPolicy must allow egress to the
database on TCP 5432. Keep a protected copy outside
the repository. Never put it in overrides, command arguments, URLs or receipts.

Inspect the rendered manifests before starting the service. `porter app manifests`
can include secret values: capture it privately and redact Secret data before
displaying or sharing it. Confirm:

- No Ingress, NodePort or public load balancer service; the service is ClusterIP.
- Zero replicas while staging, `Recreate` updates, uid/gid and fsGroup 10000.
- Read-only root filesystem, dropped capabilities, no privilege escalation,
  and the only writable mounts are the persistent `/data` and bounded `/tmp`.
- `/data` is a ReadWriteOnce block-backed claim. The template uses the cluster's
  default StorageClass; verify that class before admitting any customer data.
- Readiness executes `python -m faraday_compute.health_probe`; liveness adds `--live`.
  Both routes require authentication and are not anonymous Kubernetes probes.
- Pod termination grace is 360 seconds. Its exec pre-stop hook is
  `python -m faraday_compute.operator_drain`, with shell form disabled.
- NetworkPolicy denies all ingress, and all egress except cluster DNS and Postgres
  on TCP 5432 (the instance metadata address is excluded). Narrow the 5432 rule to
  your database address range where you can. Verify that the cluster enforces it.

On the initial Porter deployment, specifying an advanced health-check `command`
through the tool still rendered HTTP probes with a null path. Explicit Helm exec
probes fixed this; check the actual Deployment, not just the Porter service summary.
Porter also defaulted an empty load-balancer list to `public_lb`; the explicit
ingress overrides prevented creation of a public route. Retain these overrides.

Once the manifests are correct, change `replicaCount` to 1 in a reviewed copy and
set the service's `instances` to 1. For an existing app, use the CLI procedure below
to apply the full overrides. Verify the actual pod image, exec probes, filesystem,
security context and bound claim after rollout. Keep the whole override object on updates.

### Update an existing deployment

Export the current application into a protected directory outside source control:

```sh
umask 077
porter app yaml faraday-compute --project "$PORTER_PROJECT_ID" \
  --cluster "$PORTER_CLUSTER_ID" > "$COMPUTE_PRIVATE_DIR/porter.yaml"
porter app yaml faraday-compute --helm-overrides --project "$PORTER_PROJECT_ID" \
  --cluster "$PORTER_CLUSTER_ID" > "$COMPUTE_PRIVATE_DIR/helm-overrides.yaml"
```

Set `COMPUTE_PRIVATE_DIR` to that directory first. Keep both exports private. In the
application YAML, set the web service's `terminationGracePeriodSeconds` to 360 and
the intended image tag. Preserve its other settings; omit the top-level `env` from
this merge update to keep environment values managed in Porter. Do not use `--exact`.
In the full overrides, set the grace period, `container.lifecycle` and liveness
command to the values in the repository template. Preserve the live replica count,
network rules, storage, service account, sign-in and other overrides.

```sh
porter apply --dry-run --no-build --project "$PORTER_PROJECT_ID" \
  --cluster "$PORTER_CLUSTER_ID" -f "$COMPUTE_PRIVATE_DIR/porter.yaml" \
  --helm-overrides-file "$COMPUTE_PRIVATE_DIR/helm-overrides.yaml"
porter apply --no-build --wait --project "$PORTER_PROJECT_ID" \
  --cluster "$PORTER_CLUSTER_ID" -f "$COMPUTE_PRIVATE_DIR/porter.yaml" \
  --helm-overrides-file "$COMPUTE_PRIVATE_DIR/helm-overrides.yaml"
porter app manifests faraday-compute --project "$PORTER_PROJECT_ID" \
  --cluster "$PORTER_CLUSTER_ID" > "$COMPUTE_PRIVATE_DIR/rendered.yaml"
```

Read the saved overrides back with `porter app yaml --helm-overrides`, and inspect
the rendered Deployment **and running pod**. The required values are a 360-second
termination grace, the authenticated drain exec hook and `--live` on liveness only.
Also confirm one replica, `Recreate`, the expected image digest and unchanged private
Service, NetworkPolicy, mounted storage, identity and environment.

On 11 December 2026, `update_application` accepted a new image and full
`helm_overrides` argument but retained the previous saved overrides. Its successful
revision still had a 30-second grace and the old probe. The CLI procedure above
persisted and rendered the intended settings. A successful deploy status alone is
not proof that an override changed. See [Porter's configuration reference](https://docs.porter.run/applications/configuration-as-code/reference).

```sh
porter app run faraday-compute --existing_pod \
  --container faraday-compute-web --wait -- python -m faraday_compute.health_probe
```

The probe uses only Python's standard library and the configuration reader. It sends the
operator credential to loopback, checks the health response, rejects incomplete restores
and commits a temporary write to the mounted data directory. It ignores proxy environment
variables and rejects redirects. Failure prints only `not ready`, without response bodies
or credential-file paths. The five-second Kubernetes timeout remains unchanged.
`faraday host check` calls the same checks, but loads the CLI first; use the small module
for scheduled probes. Existing installations must update both the image and the **full**
Helm override object, retaining their private networking, storage and sign-in settings.

## Finish requests during a release

The pre-stop hook authenticates to loopback and marks this process as draining.
Readiness then fails, while liveness and authenticated reads remain available.
New writes receive 503, `Retry-After: 5` and `X-Faraday-Request-Accepted: false`,
before reserving budget or starting work. Existing requests and previously admitted
jobs retain their state. Application inference and trace credentials cannot drain
the operator. Draining is idempotent and resets only when the process restarts.

After a five-second endpoint propagation delay, Kubernetes sends SIGTERM. The
server allows up to 200 seconds for accepted HTTP requests, then closes background
workers. The pod's 360-second grace includes the hook, requests and worker cleanup;
see [Kubernetes lifecycle hooks](https://kubernetes.io/docs/concepts/containers/container-lifecycle-hooks/).
These are upper bounds, not a mandatory six-minute wait. Normal idle shutdown is
quick. Check the rendered Deployment and new pod after every override update.

CI runs `scripts/operator_shutdown_smoke.py` in the built image with external
networking disabled. A real HTTP response stays in flight for 31 seconds after
SIGTERM, completes once and survives restart with its budget hold. A separate
forced kill retains the unresolved request and hold without an automatic retry.
Unknown outcomes require reconciliation; a disconnected client does not prove
that the provider did no work.

This protects accepted work within the configured shutdown window. It does not
provide continuous availability: the single-writer `Recreate` deployment still
has a gap before its replacement is ready. Do not increase replicas to hide that
gap without shared-state and worker-coordination changes.

Inspect available pod slots as well as CPU and RAM before rollout. The first live
deployment needed another small application node even though CPU was available:
the existing nodes had reached their pod limit. An existing cluster's autoscaler
can therefore add billable instances. Resource limits are not a billing cap.

## Add company sign-in with Cloudflare Access

Run a separate `cloudflared` connector beside the operator. The operator remains a
ClusterIP service; no public Kubernetes ingress is required. Follow Cloudflare's
[Kubernetes tunnel guide](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/deployment-guides/kubernetes/)
and [self-hosted Access setup](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/).

1. Create an Access application for the entire Studio hostname, including API and
   documentation paths. Allow only approved identities through the company identity
   provider. Do not use an Everyone or Bypass policy. Use a bounded session lifetime,
   HTTP-only cookies, a binding cookie and SameSite=Lax.
2. Create a remotely managed tunnel. Store its connector token in Porter's
   `TUNNEL_TOKEN` secret for a separate `faraday-compute-access` app. Keep the token
   outside source control, logs and screenshots. Set
   `TUNNEL_MANAGEMENT_DIAGNOSTICS=false`.
3. Build [`access.Dockerfile`](../deploy/porter/access.Dockerfile) for the cluster's
   architecture and push the image through the existing registry connection. It
   pins the upstream connector by digest. Stage one web service named `proxy` on
   port 2000 with zero instances, 0.05/0.5 CPU request/limit and 64/256 MB memory.
   Use [`access-helm-overrides.json`](../deploy/porter/access-helm-overrides.json).
   The web service type supplies Kubernetes health probes; all ingress remains off.
4. Inspect rendered manifests. Keep the connector non-root, read-only, without
   added capabilities, storage or public routes. Its `/ready` endpoint on port 2000
   must appear in both actual Kubernetes probes. The operator continues to use
   authenticated exec probes.
5. In the operator's existing full override object, replace the empty ingress list
   under `networkPolicy.isolation` with this rule, preserving its other settings:

   ```json
   [{
     "from": [{"podSelector": {"matchLabels": {
       "porter.run/app-name": "faraday-compute-access",
       "porter.run/service-name": "proxy"
     }}}],
     "ports": [{"protocol": "TCP", "port": 8080}]
   }]
   ```

6. Set the connector's instances and `replicaCount` to one. Validate full override
   updates with a dry run before applying. `Recreate` avoids a second connector pod
   during upgrades on small clusters with limited pod slots; updates briefly
   interrupt access. Check node capacity and autoscaler activity after each rollout.
7. Add the tunnel's published route to
   `http://faraday-compute-web.default.svc.cluster.local:8080`. Enable **Protect with
   Access** on the route and configure the exact Access team name and application
   audience. This validates the Access JWT at the connector as well as the edge.
   See [origin parameters](https://developers.cloudflare.com/tunnel/reference/origin-parameters/).
8. Verify that an unauthenticated request to `/studio/`, `/healthz` and
   `/openapi.json` redirects to company sign-in. Then verify an approved identity
   can load Studio, connect with the operator token and read a retained record.
   Initially this uses the in-memory operator token. To enter Studio directly with
   company sign-in, also configure the four variables in the
   [Studio sign-in guide](studio.md#company-sign-in). Approve only the same explicit
   operator identities at both layers. This does not add fine-grained roles.

The gateway allows DNS, the operator on TCP 8080, Cloudflare tunnel destinations
on TCP 7844 and published Cloudflare addresses on TCP 443 for Access validation.
The connector is forced to HTTP/2 and IPv4 to match those rules. Review the
[tunnel firewall requirements](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/tunnel-with-firewall/)
and [Cloudflare IPv4 list](https://www.cloudflare.com/ips-v4/) when upgrading.
The base operator allows egress only to cluster DNS and Postgres. Optional application-level
company sign-in needs DNS and HTTPS to the team's Cloudflare signing-key endpoint.
Copy only the TCP-443 Cloudflare rule from the gateway override into the
operator's `networkPolicy.isolation.egress`; keep all other destinations denied.
These are IP-range rules, not hostname filtering. The application fixes its key
URL from server configuration and never uses a URL supplied by an incoming JWT.
Keep the whole existing operator override object when updating these rules.

**AWS networking detail:** the egress rule uses `app.kubernetes.io/instance` and
`app.kubernetes.io/name`, matching the operator Service's actual selector. AWS
requires every egress `to.podSelector` label to exist in the Service selector for
ClusterIP traffic. Matching only the pod's other labels produced a signed-in 502
with an origin connection timeout. See the
[Amazon VPC CNI considerations](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy.html#network-policy-considerations).
Inspect the Service selector if app names or chart templates change.

## Recovery still needs qualification

The default operator template installs no public ingress or browser gateway. Use
the Access setup above or an approved VPN before giving people a Studio URL; the
domain Porter displays is not proof of a working route. Provider connectivity is
separate. The default deployment has no model credentials or GPU workers.

The operator uses one replica and a single writable block volume for artifact
files; records and runner locks are in Postgres. A pod replacement can interrupt Studio until the volume attaches and the
replacement passes readiness checks. Inspect eviction, volume-attachment and readiness
events when a gateway returns 502. Zero container restarts on the replacement pod does
not establish continuous availability. Studio's bounded session/report read recovery
helps an already-loaded page; it cannot replace a gateway error page. Do not increase
replicas without a storage and worker-coordination design that supports multiple hosts.

The chart-created PVC does not establish encryption, a `Retain` reclaim policy,
independent ownership, backups, or recovery from volume loss. A cluster administrator
must verify those properties. For customer use, prefer an independently managed,
encrypted EBS claim with retention and set `pvc.existingVolume` to its name. Do not
delete the app or its data claim while relying on a chart-created volume.
Do not substitute the EFS add-on for the operator's block filesystem.

Follow the [offline backup and restore procedure](hosting.md#back-up-and-recover).
Stop every writer, take a database restore point and a verified file snapshot at
the same stop, copy the snapshot to encrypted off-host storage, and restore onto a
fresh cloud volume. Observe the schedule and failure alerts before
claiming automated recovery. A healthy replacement pod proves restart persistence,
not recovery from losing the disk. Porter's CLI may provide read-only Kubernetes
access even to a project admin; app deployment permissions do not establish direct
StorageClass/PV administration rights.
