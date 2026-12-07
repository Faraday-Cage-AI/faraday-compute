# Faraday Studio

Studio is a lightweight developer console bundled with the Python package. It needs no Node build
or frontend service. Start the authenticated operator server:

```bash
export FARADAY_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
export FARADAY_TENANT=demo
uv run faraday studio
```

Open `http://127.0.0.1:8080/studio/` and connect with the instance's token. Keep the token out of
URLs, screenshots and source control. The UI stores it only in memory, clears the input after
connection, and clears the token on disconnect/reload. The static interface is public like `/docs`;
every operational data API and artifact download requires authentication. Use a private TLS gateway
for remote access. This is a trusted-operator console, not an SSO or shared SaaS implementation.

## A first useful workflow

1. Choose **Try synthetic example** to create a real local snapshot and dataset with a synthetic label.
2. Open **Company data**. Inspect source versions, lineage, evidence labels and dataset splits.
3. Choose **Import source** for approved ERP JSONL/CSV. Select a file or paste records, declare the
   project and data-use approval, then create a snapshot. Browser imports are limited to 1 MiB;
   the CLI supports larger bounded sources, committed Git and document folders.
4. Choose **Prepare dataset** and map question, reviewed answer, entity group and optional rejected
   answer fields. Use JSON structure matching for JSON targets, exact text for text labels.
5. Inspect training/dev/test counts and zero-overlap checks, then download the files and manifest.
6. Open **Developer tools** for commands and the API reference. Set up a fair model comparison before
   starting training. **Models** and **Evaluations** display actual saved plans; plan count is not a
   successful run count. **Private deployment** displays configuration and its verification limits.

Default CLI and API artifact directory: `FARADAY_DATA_DIR/FARADAY_TENANT/sources` (normally
`.faraday/demo/sources`). An explicit CLI `--store` overrides it. A standalone `faraday data demo`
keeps its store in its requested output directory so demonstrations remain self-contained.

Imports never accept a server filesystem path from the browser. The operator submits approved
content, which is validated in a temporary directory and saved in the configured artifact store.
Permission fields preserve declarations; they do not authenticate a named reviewer or enforce
application-level RBAC. The browser imports whole provided records: select approved columns before
upload, or use CLI field projection. Keep customer data out of screenshots and public repositories.

## API entry points

| Route | Purpose |
| --- | --- |
| `GET /v1/data/workspace` | Verified artifact metadata, corruption signals and deployment configuration |
| `POST /v1/data/imports` | Approved JSONL/CSV content; request cap 2 MiB, content cap 1 MiB |
| `POST /v1/data/datasets` | Explicit field mapping and entity-group split |
| `POST /v1/data/demo` | Generate a synthetic source and dataset in this instance |
| `GET /v1/data/artifacts/{kind}/{id}` | Verify and inspect a manifest |
| `GET /v1/data/artifacts/{kind}/{id}/files/{filename}` | Authenticated download of a declared artifact file |

`kind` is `snapshots` or `datasets`. The workspace shows up to 200 artifacts and flags truncation;
it does not silently certify corrupted data. Content responses are non-cacheable. Static assets use
a self-hosted content-security policy; no external frontend scripts, fonts or analytics are required.

The current console does not submit paid training jobs, change production routing or claim that
a VPC is ready from configuration alone. Its first workflow is data preparation. The next milestones
are real-model quality/cost comparisons and qualified private deployment.
