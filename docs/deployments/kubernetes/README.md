# Kubernetes Deployment

Single-pod deployment using SQLite and plain Kubernetes manifests.

## Architecture

```
Pod workspace (×1, Recreate)
┌─────────┬─────────┬─────────┐
│   web   │ worker  │  redis  │
│ gunicorn│ celery  │  :6379  │
│  :8000  │ + beat  │         │
└────┴────┴────┴────┴─────────┘
     │         │
     ▼         ▼
  PVC /app/data (SQLite + user files)
```

All containers run in a single pod:

| Container  | Role                             | Image                             |
|------------|----------------------------------|-----------------------------------|
| **web**    | Django/Gunicorn HTTP server      | `ghcr.io/jaajsoft/workspace:main` |
| **worker** | Celery worker (background tasks) and the scheduler (`CELERY_WORKER_BEAT`) | `ghcr.io/jaajsoft/workspace:main` |
| **redis**  | Cache and Celery broker          | `redis:7-alpine`                  |

`main` is the edge build: it follows the main branch. For a deployment that only moves when you decide, replace it in `app.yaml` with a release tag.

An **initContainer** (`migrate`) runs database migrations before the pod starts.

The two Workspace containers run the same image and command; `PROCESS_TYPE` picks what each one starts. The worker and scheduler options are listed under [Processes](../README.md#processes).

## Files

| File             | Description                                                    |
|------------------|----------------------------------------------------------------|
| `namespace.yaml` | Namespace `workspace`                                          |
| `secrets.yaml`   | Sensitive config: `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `WEBPUSH_VAPID_PRIVATE_KEY`, `EMAIL_HOST_PASSWORD`, `ANYMAIL_WEBHOOK_SECRET`, `METRICS_PASSWORD`, `AI_API_KEY` |
| `configmap.yaml` | Non-sensitive config: debug, allowed hosts, workers, log level |
| `app.yaml`       | Deployment (all containers) + PVC + Service                    |
| `ingress.yaml`   | Ingress (nginx) with TLS                                       |
| `searxng.yaml`   | *(optional)* SearXNG deployment + service for AI web search    |
| `collabora.yaml` | *(optional)* Collabora CODE deployment + service + ingress for in-browser office editing |

## Prerequisites

- A Kubernetes cluster with an **nginx ingress controller**
- A TLS secret `workspace-tls` in the `workspace` namespace (or use cert-manager)
- Access to `ghcr.io/jaajsoft/workspace` images

## Deploy

```bash
# 1. Create namespace
kubectl apply -f namespace.yaml

# 2. Configure secrets and config
#    Edit secrets.yaml: set a real SECRET_KEY
#    Edit configmap.yaml: set ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS to your domain
#    Edit ingress.yaml: replace workspace.example.com with your domain
kubectl apply -f secrets.yaml
kubectl apply -f configmap.yaml

# 3. Deploy the application
kubectl apply -f app.yaml

# 4. Wait for the pod to be ready
kubectl -n workspace wait --for=condition=ready pod -l app=workspace --timeout=120s

# 5. Expose via ingress
kubectl apply -f ingress.yaml
```

## Configuration

### Secrets (`secrets.yaml`)

| Key            | Description                                                           |
|----------------|-----------------------------------------------------------------------|
| `SECRET_KEY`              | Django secret key. **Must be changed**: the app refuses to start on the placeholder. |
| `DATABASE_URL`            | Database connection string. Default: `sqlite:////app/data/db.sqlite3` |
| `REDIS_URL`               | Redis connection. Default: `redis://localhost:6379/0` (sidecar)       |
| `WEBPUSH_VAPID_PRIVATE_KEY` | VAPID private key. `manage.py generate_vapid_keys` prints raw base64url; PEM and base64url DER are also accepted |
| `EMAIL_HOST_PASSWORD`     | SMTP relay password for the instance's own mail. See [Sending email](../../guides/email.md) |
| `ANYMAIL_WEBHOOK_SECRET`  | `user:password` the mail provider sends to the bounce webhooks (`/api/v1/email/<provider>/tracking`); empty keeps them off |
| `METRICS_PASSWORD`        | HTTP Basic password for `/metrics`, plain text (`stringData` needs no base64). Endpoint returns 401 to everyone until set |
| `OAUTH_GOOGLE_CLIENT_ID` | Google OAuth2 client ID (enables Gmail login) |
| `OAUTH_GOOGLE_CLIENT_SECRET` | Google OAuth2 client secret |
| `OAUTH_MICROSOFT_CLIENT_ID` | Microsoft OAuth2 client ID (enables Outlook login) |
| `OAUTH_MICROSOFT_CLIENT_SECRET` | Microsoft OAuth2 client secret |
| `OAUTH_GENERIC_CLIENT_ID` | Custom OAuth2 provider client ID |
| `OAUTH_GENERIC_CLIENT_SECRET` | Custom OAuth2 provider client secret |
| `OAUTH_GENERIC_NAME` | Display name for the custom provider (e.g. `Yahoo`) |
| `OAUTH_GENERIC_AUTH_URL` | Authorization endpoint URL |
| `OAUTH_GENERIC_TOKEN_URL` | Token endpoint URL |
| `OAUTH_GENERIC_USERINFO_URL` | Userinfo endpoint URL, where the account's email address is read. Optional for an OpenID Connect provider: the ID token is used instead |
| `OAUTH_GENERIC_SCOPES` | Space-separated OAuth2 scopes |
| `OAUTH_GENERIC_IMAP_HOST` | IMAP server hostname |
| `OAUTH_GENERIC_SMTP_HOST` | SMTP server hostname |
| `OIDC_RP_CLIENT_ID` | OIDC client ID. Set this plus the secret and the four endpoints to enable SSO login |
| `OIDC_RP_CLIENT_SECRET` | OIDC client secret |
| `OIDC_OP_AUTHORIZATION_ENDPOINT` | Provider authorization endpoint |
| `OIDC_OP_TOKEN_ENDPOINT` | Provider token endpoint |
| `OIDC_OP_USER_ENDPOINT` | Provider userinfo endpoint |
| `OIDC_OP_JWKS_ENDPOINT` | Provider JWKS endpoint (required for RS256) |
| `OIDC_PROVIDER_NAME` | Label shown on the login button |
| `OIDC_RP_SIGN_ALGO` | ID token signing algorithm |
| `OIDC_RP_SCOPES` | Requested scopes (`profile` provides the display name) |
| `OIDC_ALLOWED_DOMAINS` | Comma-separated email-domain allowlist for sign-up |
| `OIDC_REQUIRE_EMAIL_VERIFIED` | Set to `1` to require the `email_verified` claim |
| `OIDC_USERNAME_CLAIM` | Claim used for the Django username |
| `OIDC_GROUPS_CLAIM` | Claim mirrored onto Django groups on each login (empty = no sync) |
| `OIDC_GROUPS_ALLOWED` | Comma-separated allowlist of group names to mirror |
| `AI_API_KEY`             | OpenAI API key (or compatible provider). AI disabled if empty |
| `AI_BASE_URL`            | Custom base URL for the LLM API (Ollama, LM Studio, etc.) |
| `AI_IMAGE_BASE_URL`      | Custom base URL for image generation (falls back to `AI_BASE_URL`) |

### ConfigMap (`configmap.yaml`)

| Key                    | Default                         | Description                               |
|------------------------|---------------------------------|-------------------------------------------|
| `DEBUG`                | `0`                             | Set to `1` to enable debug mode           |
| `ALLOWED_HOSTS`        | `workspace.example.com`         | Comma-separated list of allowed hostnames |
| `CSRF_TRUSTED_ORIGINS` | `https://workspace.example.com` | Comma-separated list of trusted origins   |
| `USE_X_FORWARDED_HOST` | *(empty)*                       | Set to `1` when the ingress rewrites `Host` (Cloudflare, cloud LBs) |
| `USE_X_FORWARDED_PORT` | *(empty)*                       | Set to `1` when the ingress rewrites the public port |
| `GUNICORN_WORKERS`     | `4`                             | Number of Gunicorn workers                |
| `GUNICORN_LOG_LEVEL`   | `info`                          | Gunicorn log level                        |
| `CELERY_WORKER_CONCURRENCY` | *(one per CPU of the container limit)* | Celery worker processes. Each holds its own copy of the models its tasks load, so memory grows with this number. `app.yaml` limits the worker to 2 CPUs |
| `CELERY_WORKER_MAX_MEMORY_PER_CHILD` | `524288`          | KiB. A Celery process that went past this is replaced after its current task; `0` disables. The memory it shares with the worker counts too, see [Processes](../README.md#worker) |
| `DJANGO_LOG_LEVEL`     | `INFO`                          | Django log level                          |
| `TRASH_RETENTION_DAYS` | `30`                            | Days before trashed files are purged      |
| `MEDIA_ROOT`           | `/app/data`                     | Root directory for user files and uploads |
| `FILE_UPLOAD_TEMP_DIR` | `MEDIA_ROOT/tmp/uploads`      | Where an upload is spooled while it arrives, and where resumable uploads keep their chunks. Keep it on the `MEDIA_ROOT` volume: every web replica then sees the chunks the others received, and with local storage, storing the upload is a rename instead of a full copy |
| `METRICS_USER`         | `prometheus`                    | HTTP Basic user for `/metrics` (password in `secrets.yaml`) |
| `WEBPUSH_VAPID_PUBLIC_KEY` | *(empty)*                  | VAPID public key (base64url)              |
| `WEBPUSH_VAPID_MAILTO` | *(empty)*                       | Contact email for VAPID claims (`mailto:…`) |
| `EMAIL_HOST`           | *(empty)*                       | SMTP relay for the instance's own mail; empty sends none |
| `EMAIL_PORT`           | `587`                           | Relay port (STARTTLS) |
| `EMAIL_HOST_USER`      | *(empty)*                       | Relay user (password in `secrets.yaml`) |
| `DEFAULT_FROM_EMAIL`   | `Workspace <noreply@localhost>` | Sender of the instance's mail |
| `EMAIL_BASE_URL`       | *(empty)*                       | Public origin, for links in mails |
| `AI_MODEL`             | `gpt-5`                        | Default LLM model for chat and tasks |
| `AI_MAX_TOKENS`        | `2048`                          | Maximum tokens per AI response |
| `AI_CHAT_CONTEXT_SIZE` | `30`                            | Recent messages kept in full; older ones are summarized |
| `AI_IMAGE_MODEL`       | `dall-e-3`                      | Model for image generation |
| `SEARXNG_URL`          | *(empty)*                       | SearXNG instance URL for web search (e.g. `http://searxng.workspace.svc:8080`) |
| `SEARXNG_BLOCKED_DOMAINS` | *(empty)*                    | Comma-separated list of domains the AI cannot fetch (e.g. `evil.com,spam.org`) |
| `WOPI_DISCOVERY_URL`   | *(empty)*                       | WOPI editor discovery URL (e.g. `http://collabora.workspace.svc:9980/hosting/discovery`). Empty = office files stay download-only |
| `WOPI_HOST_URL`        | *(empty)*                       | Workspace origin as reachable by the editor (e.g. `http://workspace-web.workspace.svc`) |

## Storage

A single `PersistentVolumeClaim` (`workspace-data`, 50Gi, `ReadWriteOnce`) is mounted at `/app/data` and contains:

- The SQLite database (`db.sqlite3`)
- User-uploaded files

## Upgrading

The `migrate` initContainer runs each time the pod starts, so the database is migrated before the new version serves.

- **On a release tag**: set the new tag on the `migrate`, `web` and `worker` containers of `app.yaml`, then `kubectl apply -f app.yaml`.
- **On `main`**, the tag the manifest ships with: `kubectl apply -f app.yaml` for what changed in the manifest, then `kubectl -n workspace rollout restart deployment workspace` to pull the latest build.

A change of the ConfigMap or the Secret also needs that restart: the containers read them when they start. The strategy is `Recreate`, so the app is down until the new pod is ready.

## Backups

Back up the `workspace-data` volume and the `workspace-secrets` Secret: without its `SECRET_KEY`, the stored mail and import credentials cannot be read.

Stop the app while the volume is copied. The database names files on the same volume, and a copy taken while both change can hold one without the other:

```bash
kubectl -n workspace scale deployment workspace --replicas=0
kubectl -n workspace wait --for=delete pod -l app=workspace --timeout=120s
# copy the volume: a VolumeSnapshot where the storage class supports it, or your backup tool
kubectl -n workspace scale deployment workspace --replicas=1
```

To restore, stop the app the same way, put the copy back as the `workspace-data` volume, and start it again.

The database and the files are independent: what a setting moves off the volume needs a backup of its own, and the volume still holds the other.

- `DATABASE_URL` on PostgreSQL: back up the database with its own tools (`pg_dump`).
- `STORAGE_BACKEND=s3`: back up the bucket with the tools of the store.

Take them while the app is stopped too, so that the database and the files match.

## Health Checks

The web container exposes `/health/` with three probes:

- **startupProbe**: polls every 2s, up to 30 failures (allows slow boot)
- **livenessProbe**: every 15s
- **readinessProbe**: every 5s

## Metrics

Prometheus metrics are served at `/metrics` behind HTTP Basic auth. Set `METRICS_USER` (configmap) and `METRICS_PASSWORD` (secret), then restart the pod - until both are set the endpoint answers 401 to everyone.

`ingress.yaml` also drops `/metrics` at the edge with a `deny all` snippet. That is defence in depth: scraping through the ClusterIP Service bypasses the ingress and keeps working. Remove the snippet if Prometheus lives outside the cluster.

See [Monitoring with Prometheus](../../guides/monitoring.md) for the scrape config and the list of exposed series.

## Web Search (optional)

To give the AI web search capabilities, deploy [SearXNG](https://docs.searxng.org/) using the provided manifest:

```bash
# 1. Deploy SearXNG
kubectl apply -f searxng.yaml

# 2. Enable it in the ConfigMap - set SEARXNG_URL in configmap.yaml:
#    SEARXNG_URL: "http://searxng.workspace.svc:8080"
kubectl apply -f configmap.yaml

# 3. Restart the workspace pod to pick up the change
kubectl -n workspace rollout restart deployment workspace
```

SearXNG requires no API keys - it aggregates results from public search engines.

## Office Documents (optional)

To open and edit DOCX/XLSX/PPTX in the browser, deploy [Collabora CODE](https://www.collaboraonline.com/code/) (or any other WOPI editor) using the provided manifest:

```bash
# 1. Edit collabora.yaml first:
#    - aliasgroup1: your public workspace origin (dots regex-escaped)
#    - the Ingress host and TLS secret (the browser loads the editor in an
#      iframe, so it needs its own public hostname - collabora.example.com)
kubectl apply -f collabora.yaml

# 2. Enable it in the ConfigMap - set in configmap.yaml:
#    WOPI_DISCOVERY_URL: "http://collabora.workspace.svc:9980/hosting/discovery"
#    WOPI_HOST_URL: "http://workspace-web.workspace.svc"
kubectl apply -f configmap.yaml

# 3. Restart the workspace pod to pick up the change
kubectl -n workspace rollout restart deployment workspace
```

The two URLs stay on the cluster network: the app fetches the discovery XML from the editor Service, and the editor calls the app back through the web Service - only the editor iframe itself goes through the public ingress. Editing follows file permissions (view-only shares open read-only), saves go through the normal upload pipeline, and with the editor absent or down office files simply fall back to download.

## Scaling Limitations

This setup uses **SQLite** and runs as a **single replica** (`Recreate` strategy). It is not horizontally scalable. To scale beyond one pod, switch to PostgreSQL and move the worker into a deployment of its own, and the scheduler into another with exactly one replica (`PROCESS_TYPE=beat`, without `CELERY_WORKER_BEAT` on the worker).
