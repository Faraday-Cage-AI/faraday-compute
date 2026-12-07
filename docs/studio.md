# Faraday Studio

Studio is the operator console bundled with the Python package. It uses the same plan, data and
review stores as the CLI. No frontend build service, external fonts or analytics are required.

```bash
export FARADAY_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export FARADAY_TENANT=demo
uv run faraday studio
```

Open `http://127.0.0.1:8080/studio/` and connect with the instance token. The token stays in tab memory,
never in a URL or browser storage. Disconnect clears the token and loaded records. Reload requires
reconnection. Use a private TLS gateway for remote access. This remains a trusted-operator interface,
not a shared SaaS service or an SSO implementation.

## Interface

- **Overview:** actual dataset, plan and review counts, recent plans and pending corrections.
- **Data:** import approved JSONL/CSV, project columns, select source snapshots, map fields, configure
  group splits, verify hashes and download manifests, lineage and training/evaluation files.
- **Training:** create bounded SFT/DPO plans and inspect their saved state.
- **Evaluations:** create evaluation plans, collect results, inspect saved paired model comparisons
  and check release eligibility. Simulated reports are identified explicitly.
- **Models:** create serving plans and inspect the intended model endpoint.
- **Reviews:** record corrections, compare original/corrected answers, approve or reject the exact
  digest, build lesson-set versions, preview scope, export bundles, activate qualified versions and
  withdraw active guidance with a reason.
- **Deployment:** inspect instance configuration and all saved plans. Open a plan for live status,
  audit events, manifest export, approval, submission and namespace deletion.
- **Developer tools:** local connector, dataset-check, comparison, runtime and API commands.

Search names and IDs with the header search or Cmd/Ctrl+K. Tables have filters; the sidebar collapses
on narrow screens. The logo and favicon use the existing Faraday website's `logo-mark-blue.svg` asset.

## Existing functionality coverage

| Existing operation | Studio control | Boundary |
| --- | --- | --- |
| ERP import, dataset build, integrity verification, artifact export | Data forms and artifact detail | Browser imports up to 1 MiB; full request up to 2 MiB |
| Multiple source selection, field projection, split fractions/seed | Import and build forms | Server enforces project, evidence and permission compatibility |
| Create model/training/evaluation plans | Dedicated page forms generated from the API schema | Creating a plan does not start a workload |
| Read plans, manifests and audit events | Plan detail; full or foundation YAML download | Foundation export omits Job, Deployment and Service |
| Approve exact plan digest | Separate review dialog and acknowledgment | Server retains digest/context checks |
| Submit workload | Separate dialog naming plan, namespace and cluster | Disabled when cluster writes are disabled; existing preflight still applies |
| Observe live state and collect evaluation results | Explicit buttons in plan detail | Reads the configured cluster; errors remain visible |
| Release eligibility | Evaluation or Deployment form | Reports eligibility; never changes production traffic |
| Namespace deletion | Destructive action requiring typed namespace | Deletes associated PVCs/Secrets; completion requires live observation |
| Correction capture and review | Reviews forms and answer comparison | Reviewer identity is an operator declaration |
| Lesson-set build, preview and active context | Version detail and scope form | Missing scope does not match; preview never activates |
| Activation/withdrawal | Separate review forms | Existing customer/HTTP/evaluation gates remain authoritative |
| Lesson-set export | Authenticated ZIP download | Includes runtime, license, provenance, SFT/DPO/regressions and checksums |
| Saved comparison reports | Evaluations and version detail | Lists up to 200; per-case details and JSON export available |
| Local Git/doc sources, large exports, local validators and offline demos | Exact commands in Developer tools | Remain host-local CLI operations; browser never supplies server paths |
| Running a multi-endpoint comparison | CLI command from a lesson-set detail | Endpoint and credential configuration remain on the host; refresh to see results |

The UI covers the existing operator API. Host-local filesystem tools and endpoint execution retain
CLI entry points. This does not add a training queue, a cost model, managed endpoint credentials,
canary routing, SSO or a qualified customer-VPC installer.

## Data workflow

1. Open **Data → Load sample**, or **Import source** for an approved ERP export.
2. Supply a record ID field, project, origin and data-use declaration. Optional included columns
   project records before they enter the snapshot. Permission metadata is not authentication or
   proof of legal rights.
3. **Build dataset:** choose one or more compatible source snapshots, map input/expected/entity
   fields, and optionally map rejected answers for DPO. Choose **JSON structure** for object/array
   expected answers; **Exact text** expects nonempty text.
4. Review train/dev/test counts, entity/prompt overlap and lineage. Download the exact files needed
   for training and independent evaluation.
5. Create a plan using real pinned images and customer-cluster volumes. Move data into the configured
   PVCs separately. Studio does not claim that a local artifact is already mounted in Kubernetes.

Default artifact directory: `FARADAY_DATA_DIR/FARADAY_TENANT/sources` (usually `.faraday/demo/sources`).
An explicit CLI `--store` overrides it. Standalone demos retain their requested output directory.

## API additions

All operational routes require bearer authentication and return `Cache-Control: no-store`.

| Route | Purpose |
| --- | --- |
| `GET /v1/data/workspace` | Verified metadata, corruption notices, configuration flags |
| `POST /v1/data/imports` | Approved JSONL/CSV content, without server paths |
| `POST /v1/data/datasets` | Dataset mapping and split validation |
| `POST /v1/data/demo` | Synthetic sample in the instance store |
| `GET /v1/data/artifacts/{kind}/{id}` | Integrity verification and manifest |
| `GET /v1/data/artifacts/{kind}/{id}/files/{filename}` | Declared artifact download |
| `GET /v1/plans/{id}/manifests?foundation_only=false` | YAML export of saved manifests |
| `GET /v1/learning/reports` | Latest 200 saved comparisons |
| `POST /v1/learning/capabilities/{id}/preview` | Scoped draft/historical preview |
| `GET /v1/learning/capabilities/{id}/export` | ZIP export with audited provenance |

Static assets and OpenAPI documentation are public but contain no operator token. Studio's CSP uses
only self-hosted scripts/styles and rejects framing. The workspace lists up to 200 artifacts and
reports corruption and truncation; plan and learning lists are bounded at 200 by the existing API.
