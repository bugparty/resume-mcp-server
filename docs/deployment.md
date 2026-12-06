# Deployment

This project provides a ready-to-use Docker image with entry scripts. After container startup, it will:
- Install and prepare Python dependencies
- Start MCP HTTP service (default `0.0.0.0:8000`)

## Prerequisites

- Docker installed (recommend latest version)
- Internet access (for pulling dependencies)
- Optional: Prepare `.env` in project root (refer to `sample.env`)

## Build Image

Execute in project root:
```bash
docker build -t resume-mcp:latest .
```

For Apple/ARM compatibility, you can build amd64 image:
```bash
docker buildx build --platform linux/amd64 -t resume-mcp:latest .
```

## Run Container

Simplest run:
```bash
docker run --rm -p 8000:8000 resume-mcp:latest
```

Recommended (mount data and template directories, inject local `.env`):
```bash
docker run --rm -p 8000:8000 \
  -v "$(pwd)/data:/app/data" \
  -v "$(pwd)/templates:/app/templates" \
  --env-file ./.env \
  resume-mcp:latest
```

Startup log example:
```text
Starting MCP server (HTTP) on 0.0.0.0:8000...
```

Use `http://localhost:8000/mcp` as MCP endpoint when running locally.

## Environment Variables

- Copy `sample.env` to `.env` and fill in what you need (storage, S3 upload, embedding keys); see the comments in `sample.env`.
- Inject via `--env-file ./.env`

## Common Verification

Local health check:
```bash
curl http://localhost:8000/health
```

## Directories and Persistence

- `data/`: Resume XML files, output PDFs (e.g., `data/resumes/output/`)
- `templates/`: LaTeX template resources

## Troubleshooting

- Port in use:
  - Adjust `-p 8000:8000` mapping or release host port
- ARM/Apple Silicon:
  - Use `--platform linux/amd64` to rebuild

## Advanced Usage

Background run:
```bash
docker run -d --name resume-mcp -p 8000:8000 resume-mcp:latest
# View logs
docker logs -f resume-mcp
```

Custom external port (container still listens on 8000):
```bash
docker run --rm -p 18000:8000 resume-mcp:latest
```

## Kubernetes

`k8s/resume-mcp.yaml` runs the published image
(`ghcr.io/bugparty/resume-mcp-server:latest`, built by
`.github/workflows/docker-ghcr-main.yml`) with secrets from
`k8s/resume-mcp-secret-store.yaml`. Helper scripts:

- `k8s/refresh-secrets-and-restart.sh` re-syncs secrets and restarts the pod.
- `k8s/force-pull-latest-and-restart.sh` pulls the latest image.
- `scripts/push_env_secret_store.sh [ENV_FILE] [NAMESPACE] [SECRET]` creates or
  updates a Kubernetes Secret from a `.env` file (defaults: `.env`,
  `resume-mcp`, `resume-mcp-secrets`).

In a cluster, point `RESUME_FS_URL` / `JD_FS_URL` at S3-compatible storage so
data survives pod restarts. The vector search index (`data/vector_db`) lives on
a 1Gi PersistentVolumeClaim, so a restart does not make you run
`build_vector_index` again; the deployment uses the `Recreate` strategy so two
pods never write that index at once. Changing the embedding model or its
dimension needs `build_vector_index` with `force_rebuild`.

### Automatic updates (Keel)

Merging to `main` publishes a new `:latest`, but Kubernetes only pulls it when a
pod is recreated. [Keel](https://keel.sh) closes that gap: the annotations on the
Deployment (`keel.sh/policy: force`, `keel.sh/trigger: poll`,
`keel.sh/pollSchedule: "@every 5m"`) make it compare the digest of `:latest`
every five minutes and roll the Deployment when it changes. A rollout stops the
old pod before starting the new one (`Recreate`), so the server is down for the
length of a pod start each time.

Install Keel once per cluster, from the static manifests in the Keel repository
(the `manifests/keel` directory under `docs`; create its admin password secret
yourself first):

```bash
kubectl -n keel create secret generic keel --from-literal=BASIC_AUTH_PASSWORD='...'
kubectl apply -f docs/manifests/keel/   # run inside a checkout of keel-hq/keel
kubectl -n keel get pods -l app=keel
```

The image is public, so Keel needs no registry credentials. After
`kubectl apply -f k8s/resume-mcp.yaml`, a push to `main` reaches the cluster once
CI has published the image and the next poll fires (`kubectl -n keel logs
deploy/keel` shows the update). To stop automatic updates, delete the
`keel.sh/*` annotations (or the `keel` namespace).

Because every merge now deploys, anything that must not reach the running server
unattended (the YAML to XML migration below, a changed embedding model) needs the
Deployment pinned to an image digest first.

## Migrating YAML resumes to XML

Servers from the XML storage change on refuse to start while the resume storage
still holds `.yaml` versions, so migrate before running the new image. Nothing
is deleted: converted YAML files move to `archive/yaml-<date>/`.

Merging to `main` is already a deployment: CI publishes `:latest`, and the
manifest pulls it whenever a pod restarts (an eviction or a node drain is
enough), which against unmigrated storage leaves the service down. Before
merging, pin the running deployment to its current image digest
(`kubectl -n resume-mcp get pod -o jsonpath='{..imageID}'`, then
`kubectl -n resume-mcp set image deploy/resume-mcp-server resume-mcp-server=<that image>@sha256:...`).
That digest is also what to go back to; after a merge, `:latest` is the new code.

1. Back up the resume storage (for S3, copy the whole prefix).
2. Stop the server: `kubectl -n resume-mcp scale deploy/resume-mcp-server --replicas=0`.
3. Dry run against that storage, from a checkout of the new code (or a one-off
   pod of the new image with the same secret):
   `RESUME_FS_URL=... uv run python scripts/migrate_yaml_to_xml.py`.
   The first line of the report names the storage it read. A version is
   `blocked` if anything in it would be lost or guessed; fix its YAML and run
   again (`--only NAME` limits the run to one version).
4. Compare each version: export the old PDF with the previous release and the
   new one from a converted copy of the storage, and read them side by side.
5. Run again with `--apply`, deploy the new image, scale back to 1, then check
   `/health`, the OAuth login, `list_resume_versions`, reading a version, one
   edit and `preview_resume`.

To go back, restore the backup and run the pinned previous image.

## Authentication

The HTTP transport can require an OAuth login protected by a single password.
Set all of these, or none (the server is then open):

| Variable | Value |
|---|---|
| `MCP_AUTH_BASE_URL` | Public URL of the server, `https` except on localhost |
| `MCP_AUTH_PASSWORD` | The password typed on the login page (8+ characters) |
| `MCP_AUTH_SECRET` | Random signing secret (32+ characters): `openssl rand -hex 32` |

The server refuses to start if only some are set. In Kubernetes the manifest
sets the base URL, so add the other two to the secret before rolling out.

- `/mcp`, `/sse` and `/error-logs` require a token; `/health` stays public.
  stdio is unaffected.
- Clients that support OAuth (claude.ai, ChatGPT, Claude Code) register
  themselves and open the password page.
- Nothing is stored: logins survive restarts. A single client cannot be
  revoked; change the password (or secret) to sign everyone out.
- Five wrong passwords lock the login page for up to five minutes. Existing
  tokens keep working.

## Cloudflare tunnel

To reach a local HTTP server from ChatGPT, run a quick tunnel:

```bash
cloudflared tunnel --url http://localhost:8000
```

or a named tunnel with `./run_cf_tunnel.sh` (expects `cloudflared` on `PATH`
and a config in `.cloudflared/`).
