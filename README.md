# Workspace

> **Early Development** - APIs, schemas, and features may change without notice. Use at your own risk.

A self-hosted productivity suite built with Django. Files, chat, email, calendar, AI assistants, and more - in a single platform you control.

From a Raspberry Pi to a Kubernetes cluster. One app, any scale.

<p align="center">
  <img src="docs/images/showcase.png" alt="Workspace: the dashboard, the photo timeline and a project board">
</p>

<p align="center">
  <a href="#files">Files</a> ·
  <a href="#photos">Photos</a> ·
  <a href="#chat">Chat</a> ·
  <a href="#calendar">Calendar</a> ·
  <a href="#mail">Mail</a> ·
  <a href="#notes">Notes</a> ·
  <a href="#projects">Projects</a> ·
  <a href="#people">People</a> ·
  <a href="#ai-assistants">AI Assistants</a> ·
  <a href="#vault-preview">Vault</a>
</p>

**[Get started](#getting-started)** · **[Deploy](#deployment)** · **[Documentation](docs/)** · **[Roadmap](IDEAS.md)**

## Features

The apps are built to work together: one sign-in, one search, one notification center, and the same files and contacts everywhere.

<p align="center">
  <img src="docs/images/home.png" width="49%" alt="Dashboard, light theme">
  <img src="docs/images/home_dark.png" width="49%" alt="Dashboard, dark theme">
</p>
<p align="center"><sub>The dashboard in light and dark: each user picks among 13 themes of each.</sub></p>

### [Files](docs/files/)
The file manager behind Notes and Photos: folders and resumable drag-and-drop uploads, viewers and editors for images, PDF, Markdown, code, video, e-books and (with a WOPI editor) office documents, and sharing with people, groups and public links that can also accept uploads. Group folders, tags, a storage analysis view, trash, WebDAV access and optional ClamAV malware scanning.

<p align="center">
  <img src="docs/images/files_1.png" width="49%" alt="Mosaic view">
  <img src="docs/images/files_3.png" width="49%" alt="Storage view">
</p>

### [Photos](docs/photos/)
A timeline of the photos and videos you already keep in Files, ordered by the day they were taken. Albums shared with your groups or through a link, a map of where each photo was taken, search by description and similar photos, slideshows, phone backup over WebDAV, and opt-in face detection and grouping.

<p align="center">
  <img src="docs/images/photos_1.png" width="49%" alt="Timeline">
  <img src="docs/images/photos_3.png" width="49%" alt="Map">
</p>
<p align="center">
  <img src="docs/images/photos_4.png" width="49%" alt="People">
  <img src="docs/images/photos_5.png" width="49%" alt="Reviewing faces">
</p>
<p align="center"><sub>Screenshot photos licensed CC BY 2.0 by their authors: see the <a href="docs/images/CREDITS.md">credits</a>.</sub></p>

### [Chat](docs/chat/)
Direct and group conversations with live delivery, threads, mentions, reactions, read receipts, attachments and voice messages. Built-in audio and video calls with screen sharing, per-conversation notification levels and group admins.

<p align="center">
  <img src="docs/images/chat_2.png" width="49%" alt="A thread">
  <img src="docs/images/chat_dark.png" width="49%" alt="Group conversation, dark theme">
</p>

### [Calendar](docs/calendar/)
Month, week, day and agenda views with recurring events, guests from your address book, RSVP and email invitations. Scheduling polls that guests can vote on without an account, two-way CalDAV sync with phones and desktop apps, read-only subscription links and external ICS feeds.

<p align="center">
  <img src="docs/images/calendar_1.png" width="49%" alt="Month view">
  <img src="docs/images/calendar_3.png" width="49%" alt="Scheduling poll">
</p>

### [Mail](docs/mail/)
An IMAP/SMTP client for Gmail, Microsoft 365 or any provider, with one inbox for every account, labels, filters and rules, recipient suggestions from People, and optional AI sorting, summaries, drafting and event extraction.

<p align="center">
  <img src="docs/images/mail_dark.png" width="49%" alt="Inbox, dark theme">
  <img src="docs/images/mail_2.png" width="49%" alt="Recipient suggestions">
</p>

### [Notes](docs/notes/)
A Markdown notebook stored in Files, with folders, group folders, tags, favorites and a daily journal. Link notes with `[[`, embed any file with `![[`, and see how everything connects in the graph view.

<p align="center">
  <img src="docs/images/notes_1.png" width="49%" alt="Editor">
  <img src="docs/images/notes_2.png" width="49%" alt="Graph view">
</p>

### [Projects](docs/projects/)
Task boards for solo or team work, as a continuous kanban board or in sprints, with a backlog, epics, a timeline and flow reports. Tasks have checklists, dependencies, estimates, attachments, linked files and comments with mentions, and every user gets a personal project out of the box.

<p align="center">
  <img src="docs/images/projects_dark.png" width="49%" alt="Board, dark theme">
  <img src="docs/images/projects_2.png" width="49%" alt="Task panel">
</p>
<p align="center">
  <img src="docs/images/projects_3.png" width="49%" alt="Timeline">
  <img src="docs/images/projects_4.png" width="49%" alt="Analytics">
</p>

### [People](docs/people/)
An address book for each user and each group, with lists, contact photos and links to workspace accounts. It syncs both ways with phones and computers over CardDAV, imports and exports vCard, and feeds Mail, Calendar and Photos.

<p align="center">
  <img src="docs/images/people_1.png" width="49%" alt="Contact card">
  <img src="docs/images/people_2.png" width="49%" alt="A contact's photos">
</p>

### [AI Assistants](docs/ai/)
Bots backed by any OpenAI-compatible provider that act with your own rights on mail, calendar, files and projects. They can search and read the web, generate images, speak, remember facts about you, send scheduled messages and pursue long-running goals on their own.

<p align="center">
  <img src="docs/images/ai_1.png" width="49%" alt="Conversation with a bot">
  <img src="docs/images/ai_2.png" width="49%" alt="Memory, goals and scheduled messages">
</p>

### [Vault](docs/vault/) (preview)
An end-to-end encrypted password manager: logins, passwords, authenticator codes and notes are encrypted in the browser, and the server stores only what it cannot read. Organize entries in several vaults, folders and tags, generate strong passwords, copy them to a clipboard that clears itself, and export everything to an encrypted archive. Modules in preview are open to staff accounts only, until `PREVIEW_VISIBILITY` says otherwise.

<p align="center">
  <img src="docs/images/vault_1.png" width="80%" alt="Unlocked vault">
</p>

### And more
- **[Dashboard](docs/dashboard/)** - Today's events, your most urgent tasks, app tiles with unread badges and recent activity from the people you work with
- **[Notifications](docs/notifications/)** - Live notification center with filters and search, per-module notification levels, Web Push (VAPID)
- **[Imports](docs/imports/)** (preview) - Bring files and contacts over from Nextcloud or any WebDAV server
- **Unified search** - A command palette (`Ctrl+K` / `Cmd+K`) searching files (content included), notes, mail, chat, calendar, projects, people and photos, with quick actions; `Alt+K` switches between apps
- **Profiles & presence** - Profile page with avatar, bio, activity heatmap and feed; online, away, busy and invisible statuses
- **Settings** - 13 light and 13 dark themes, English and French interface, per-user time zone, per-app preferences
- **API tokens** - Personal tokens with optional expiry to script against the REST API, documented in the Swagger UI
- **Single sign-on** - OpenID Connect login with an email-domain allowlist and optional group sync
- **Installable app** - Install as a PWA, and share files from other apps (Android/Windows share sheet) straight into Files
- **Operations** - Admin console with a health overview, Kubernetes health probes, Prometheus `/metrics`

## Tech Stack

| Layer               | Technology                                                          |
|---------------------|---------------------------------------------------------------------|
| **Backend**         | Django 6 and Django REST Framework                                  |
| **Frontend**        | Server-rendered templates, Alpine.js, Tailwind CSS and daisyUI; no CDN |
| **Real-time**       | Server-Sent Events, WebRTC for audio and video calls                |
| **Database**        | SQLite by default, PostgreSQL for larger instances                  |
| **Search**          | Full-text and vector search on either database                      |
| **Background work** | Celery, with Redis as broker and cache                              |
| **Storage**         | Local disk or any S3-compatible object store                        |
| **Protocols**       | WebDAV, CalDAV and CardDAV for sync, IMAP and SMTP for mail          |
| **AI**              | Any OpenAI-compatible API, local models included (Ollama, LM Studio) |
| **Media**           | ffmpeg, LibRaw, libheif; ONNX Runtime for faces and photo search    |


## Architecture

### Simple by Default

At its core, Workspace is Django and SQLite, with Redis carrying the background tasks. SQLite is the default in every environment, production included: no database server to manage, no infrastructure lock-in.

A single image runs every process: the web server, the Celery worker and the scheduler, chosen by `PROCESS_TYPE` (see [Processes](docs/deployments/README.md#processes)).

### Scales When You Need It

The same codebase switches to PostgreSQL for high-concurrency workloads, and to an S3-compatible bucket for the files. The architecture supports multiple deployment strategies:

- **Personal** - Docker Compose with SQLite on a VPS, a home server or a Raspberry Pi
- **Teams** - Docker Compose, one instance per team with isolated data
- **Enterprise** - Kubernetes with PostgreSQL, object storage, OpenID Connect single sign-on

Instead of complex multi-tenancy with `tenant_id` columns, Workspace uses **instance-per-tenant**: true data isolation, independent scaling, and simplified security.

## Getting Started

```bash
git clone https://github.com/JaaJSoft/workspace.git
cd workspace

uv sync --python 3.14                      # Install dependencies
uv run python manage.py migrate            # Run migrations
uv run python manage.py createsuperuser    # Create admin account
uv run python manage.py runserver          # Start dev server
```

Visit `http://localhost:8000`. The frontend bundles and the stylesheet are committed, so there is no npm or build step to run the app; `scripts/frontend` only rebuilds them after a frontend dependency or a template change.

In development (`DEBUG` on, the default) background tasks run inline, in the process that sends them, so no Celery worker is needed; without `REDIS_URL` the cache and sessions stay in memory.

### Prerequisites

- Python 3.14, from 3.14.1 (uv downloads it). Not 3.15 yet: some dependencies have no build for it
- [uv](https://docs.astral.sh/uv/) (recommended package manager)
- Optional: Redis (cache and sessions), ffmpeg (video thumbnails and metadata), Cairo (SVG thumbnails)

## Deployment

One image, `ghcr.io/jaajsoft/workspace`, runs the web server, the Celery worker and the scheduler, and is configured through [environment variables](#environment-variables) alone: any platform that runs containers can host it, next to a Redis. The repository has an example for Docker Compose and one for Kubernetes.

- **Tags**: `latest` is the last release, release tags (`0.45.0`, `0.45`) pin a version, and `main` follows the main branch. To build it yourself: `docker build -t workspace .`.
- **Platforms**: `linux/amd64` and `linux/arm64`, so the same tag works on an x86 server, an Apple Silicon Mac and a Raspberry Pi 4/5. The Pi needs a 64-bit OS: there is no 32-bit (`linux/arm/v7`) build.
- **Required**: `SECRET_KEY`, a long random value (`python -c "import secrets; print(secrets.token_urlsafe(50))"` prints one), and `REDIS_URL`, which both examples set. With `DEBUG` off, every process refuses to start without them.

### Kubernetes

The [manifests](docs/deployments/kubernetes/) run everything in one pod, with SQLite and the files on a persistent volume. Settings go in the ConfigMap, `configmap.yaml`, and credentials in the Secret, `secrets.yaml`: every key of either reaches the app. Set `SECRET_KEY`, your domain in `configmap.yaml` and `ingress.yaml`, and the storage class in `app.yaml`, then from `docs/deployments/kubernetes/`:

```bash
kubectl apply -f namespace.yaml
kubectl apply -f secrets.yaml -f configmap.yaml
kubectl apply -f app.yaml -f ingress.yaml       # an init container migrates the database first
kubectl -n workspace exec -it deploy/workspace -c web -- python manage.py createsuperuser
```

### Docker Compose

The [compose file](docs/deployments/docker-compose/docker-compose.yml) runs the same processes on a single machine, with SQLite and the files on one volume. Copy it to your server and put the settings in a `.env` file next to it, `SECRET_KEY` and `ALLOWED_HOSTS` at least, then:

```bash
docker compose up -d        # migrates the database before anything else starts
docker compose exec web python manage.py createsuperuser
```

See [docs/deployments/](docs/deployments/) for the details of each, PostgreSQL, S3-compatible storage and running behind a reverse proxy.

### Upgrading and Backups

Both examples migrate the database before the new version starts.

- **Kubernetes**: set the new release tag in `app.yaml` and apply it. The manifest ships with `main`, which `kubectl -n workspace rollout restart deployment workspace` pulls again; the same command applies a change of the ConfigMap or the Secret.
- **Docker Compose**: `docker compose pull && docker compose up -d`.

Back up the database, the files and `SECRET_KEY`: without the key, the stored mail and import credentials cannot be read. With SQLite and local storage, the first two are on the `workspace-data` volume. Copy the database with `db_snapshot`, which stays consistent while the app runs, then save the volume:

```bash
# In the web container, through `kubectl exec` or `docker compose exec`. Refuses to overwrite an earlier copy
python manage.py db_snapshot /app/data/backup.sqlite3
```

On PostgreSQL or object storage, use the backup tools of the database and of the store.

### Environment Variables

The same variables configure every deployment, whatever sets them: a ConfigMap and a Secret, a `.env` file, or the environment of the process.

To add AI, set `AI_API_KEY` and `AI_MODEL`. For a self-hosted LLM, point `AI_BASE_URL` to Ollama or LM Studio and still give `AI_API_KEY` a value, any one: AI stays off without it.

The most common variables are listed below. [`.env.example`](.env.example) has more, annotated: AI model tiers, web search (SearXNG), OpenID Connect, OAuth2 mail providers, Web Push (VAPID) and chat calls (STUN/TURN). The settings of one module are on its page in [`docs/`](docs/), those of the processes in [Processes](docs/deployments/README.md#processes).

| Variable               | Description                                       | Default                      |
|------------------------|---------------------------------------------------|------------------------------|
| `SECRET_KEY`           | Django secret key. Required with `DEBUG` off: the app refuses to start without one | *(a development key, with `DEBUG` on only)* |
| `DEBUG`                | Enable debug mode. Never in production: error pages show tracebacks and settings | `0` in the Docker image, `True` in a checkout |
| `ALLOWED_HOSTS`        | Comma-separated allowed hosts                     | `*` with `DEBUG` off, localhost only with `DEBUG` on |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated trusted CSRF origins              | *(none)*                     |
| `PREVIEW_VISIBILITY`   | Who reaches the modules in preview: `all`, `staff`, `admin` or `none` | `staff`      |
| `DATABASE_URL`         | Database connection string                        | `sqlite:///db.sqlite3`       |
| `DB_POOL_MAX_SIZE`     | PostgreSQL connections per process ([sizing](docs/deployments/README.md#database-connections)) | `4` |
| `SQLITE_POOL_SIZE`     | Idle SQLite connections each process keeps for its next requests ([details](docs/deployments/README.md#database-connections)) | `8` |
| `MEDIA_ROOT`           | Where user files are stored                       | the project directory        |
| `STORAGE_BACKEND`      | `local` or `s3` ([object storage](docs/deployments/README.md#object-storage-s3-compatible)) | `local` |
| `REDIS_URL`            | Redis URL for cache, sessions and background tasks. Required with `DEBUG` off | *(none, in-memory fallback)* |
| `PROCESS_TYPE`         | What the image runs: `web`, `worker` or `beat`    | `web`                        |
| `GUNICORN_WORKERS`     | Gunicorn worker count (Docker)                    | `4`                          |
| `CELERY_WORKER_CONCURRENCY` | Celery worker processes                      | *(one per CPU the container may use)* |
| `CELERY_WORKER_MAX_MEMORY_PER_CHILD` | KiB before a Celery process is replaced, `0` to disable | `524288` |
| `TRASH_RETENTION_DAYS` | Days before trashed items are permanently deleted | `30`                         |
| `METRICS_USER`         | HTTP Basic user for `/metrics`                    | *(none, endpoint closed)*    |
| `METRICS_PASSWORD`     | HTTP Basic password for `/metrics`                | *(none, endpoint closed)*    |
| `AI_API_KEY`           | OpenAI API key (or compatible provider). Any value for a local server that checks none | *(none, AI disabled)* |
| `AI_BASE_URL`          | Custom LLM API base URL (Ollama, LM Studio, etc.) | *(OpenAI default)*           |
| `AI_MODEL`             | Default LLM model                                 | `gpt-5`                      |
| `AI_MAX_TOKENS`        | Maximum tokens per AI response                    | `2048`                       |
| `AI_IMAGE_MODEL`       | Model for image generation (e.g. `dall-e-3`)      | *(none, image tools disabled)*; `dall-e-3` in both deployment examples |
| `AI_IMAGE_BASE_URL`    | Custom image generation base URL                  | *(same as AI_BASE_URL)*      |

## Documentation

Full documentation - per-module guides, deployment recipes, and how-tos - lives in [`docs/`](docs/).

## API

All endpoints are prefixed with `/api/` with no trailing slashes. Interactive documentation is available to signed-in users at:

- **Swagger UI** - `/api/schema/swagger-ui`
- **ReDoc** - `/api/schema/redoc`
- **OpenAPI Schema** - `/api/schema`

Create a token in the settings, under *API Tokens*, and send it in the `Authorization` header:

```bash
curl -H "Authorization: Token <your token>" https://workspace.example.com/api/v1/projects
```

### Health Checks

- `/health/live` - Liveness probe
- `/health/ready` - Readiness probe (checks the database and the cache)
- `/health/startup` - Startup probe

### Metrics

- `/metrics` - Prometheus exposition, behind HTTP Basic auth (`METRICS_USER` / `METRICS_PASSWORD`). Returns `401` until both are set. See [Monitoring with Prometheus](docs/guides/monitoring.md).

## Extending Workspace

Workspace is modular. Each module is a Django app listed in `INSTALLED_APPS` that registers itself at startup via `AppConfig.ready()`:

```python
from django.apps import AppConfig


class MyModuleConfig(AppConfig):
    name = "workspace.my_module"

    def ready(self):
        from workspace.core.module_registry import ModuleInfo, registry

        registry.register(ModuleInfo(
            name="My Module",
            slug="my_module",
            description="What the module is for.",
            icon="sparkles",   # a Lucide icon name
            color="indigo",    # one of MODULE_HUES
            url="/my-module",
        ))
```

The module then appears in the app switcher and on the dashboard. The same registry takes its unified search provider (`register_search_provider`) and its command palette entries (`register_commands`); the activity feed and live events (SSE) have registries of their own in `workspace.core`.

## Roadmap

The roadmap is in [IDEAS.md](IDEAS.md): what is planned, sorted by priority. Shipped work is in the [changelog](CHANGELOG.md).

## Contributing

Contributions are welcome! Fork the repository, create a feature branch, and open a Pull Request. [CONTRIBUTING.md](CONTRIBUTING.md) says how to run the tests.

By contributing, you agree to the contributor license grant in the same file.

## License

Source-available under the [Business Source License 1.1](LICENSE) (BSL 1.1).

- Free to use, modify, and self-host for personal or internal business use.
- Without a commercial license, you may not:
  - offer Workspace to third parties as a hosted or managed service;
  - distribute it, or a derivative work, to third parties for a fee;
  - provide it to third parties as part of a commercial product or service that substantially competes with it.
- This version converts to MIT License on 2029-12-19.
