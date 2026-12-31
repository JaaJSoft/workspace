# Deployment

This directory contains deployment configurations for Workspace.

## Deployment Modes

| Mode | Directory | Database | Best for |
|------|-----------|----------|----------|
| [Docker Compose](docker-compose/) | `docker-compose/` | SQLite | Single-node, small teams |
| [Kubernetes](kubernetes/) | `kubernetes/` | SQLite (single pod) | Cluster environments |

## Quick Start

### Docker Compose (simplest)

```bash
cd docker-compose/
docker compose up -d        # migrates the database before anything else starts
docker compose exec web python manage.py createsuperuser
```

### Kubernetes

```bash
cd kubernetes/
kubectl apply -f namespace.yaml
kubectl apply -f secrets.yaml -f configmap.yaml
kubectl apply -f app.yaml
kubectl apply -f ingress.yaml
```

## Common Notes

- **SQLite**: Both setups default to SQLite. Set `DATABASE_URL` to a PostgreSQL connection string to switch. The image brings its own SQLite with its Python, a recent one. An install outside the image on a distribution's Python runs on the distribution's SQLite instead: before 3.47 the app still works, its long listings get slower as they grow, and `python manage.py check` says so (`common.W003`).
- **Vector search** (similar faces and other "find the closest" features): indexed on SQLite out of the box through the bundled `sqlite-vec` extension. On PostgreSQL it is indexed when the server has [pgvector](https://github.com/pgvector/pgvector) - use the `pgvector/pgvector` image instead of `postgres`, and connect as a role allowed to create the extension (a superuser) the first time migrations run. A stock PostgreSQL image works too: the migrations apply, and searches scan each user's vectors instead of using an index, which stays fast for a personal library. `python manage.py check --database default` reports which one you are on (`common.W002`). After adding pgvector to an existing installation, run `python manage.py rebuild_vector_index` once.
- **DEBUG**: Off in the image, whatever the environment leaves unset. A checkout defaults to on for development; never turn it on in a deployment, where every error page would show a traceback and the settings.
- **SECRET_KEY**: Required. With `DEBUG` off, every process refuses to start when it is unset or still the placeholder these examples used to ship. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(50))"`. Changing it later signs everyone out and makes the stored mail and import credentials unreadable: their owners enter them again.
- **Static files**: Collected at image build time via `collectstatic` and served by WhiteNoise.
- **Metrics**: `/metrics` requires HTTP Basic credentials and answers `401` until `METRICS_USER` and `METRICS_PASSWORD` are both set. See [Monitoring with Prometheus](../guides/monitoring.md).
- **Vault algorithm retirement**: `manage.py migrate` refuses to run (check `vault.E001`) when the vault's algorithm manifest drops an id that stored rows still use; see [Retiring an algorithm](../vault/CRYPTO.md#retiring-an-algorithm). Under Kubernetes the migration initContainer fails and stops the rollout, and under Docker Compose the `migrate` service fails and the new version never starts. `--skip-checks` bypasses it everywhere.

## Processes

Every container runs the same image and the same command, `run.sh`. `PROCESS_TYPE` picks what it starts:

| `PROCESS_TYPE`  | Starts                          | How many per deployment |
|-----------------|---------------------------------|-------------------------|
| `web` (default) | Gunicorn, with gevent workers   | any                     |
| `worker`        | A Celery worker                 | one or more             |
| `beat`          | The Celery scheduler            | exactly one             |

A single-node deployment can do without the `beat` container: `CELERY_WORKER_BEAT=1` runs the scheduler inside the worker. There it is a process forked from the worker, sharing the app the worker loaded, and holds about 20 MB of its own, where a `beat` container loads the whole app again, about 250 MB. The Docker Compose and Kubernetes examples run it that way. Set it on one worker only, or every periodic task runs once per worker.

Tasks travel from `web` and `beat` to the workers through Redis, at `REDIS_URL`, which every process must reach. Without it, Celery falls back to a queue held in memory by each process, so nothing one of them sends ever reaches another. That only works with `DEBUG` on, where each task runs inline in the process that sends it. With `DEBUG` off, the three processes refuse to start and `manage.py check` reports `core.E001`.

### Web

| Variable                    | Default        | Effect                                                     |
|-----------------------------|----------------|------------------------------------------------------------|
| `GUNICORN_WORKERS`          | `4`            | Worker processes. Each serves many requests at once (gevent). They share the app the master loads once, about 200 MB, and each adds what its own requests hold, about 100 MB under load; one is enough for a small instance |
| `GUNICORN_BIND`             | `0.0.0.0:8000` | Listening address                                          |
| `GUNICORN_LOG_LEVEL`        | `info`         | Gunicorn log level                                         |
| `GUNICORN_ACCESS_LOGFORMAT` | Apache-like    | Access log format                                          |
| `GUNICORN_CMD_ARGS`         | *(empty)*      | Any other Gunicorn flag, e.g. `--max-requests 1000 --max-requests-jitter 100` |

### Worker

Celery reads every option of `celery worker` from an environment variable: `CELERY_WORKER_` followed by the option's long name in upper case, dashes turned into underscores. `--max-tasks-per-child 100` is `CELERY_WORKER_MAX_TASKS_PER_CHILD=100`. The exception is `--beat`, which Celery never reads from the environment: `run.sh` turns `CELERY_WORKER_BEAT` into that flag itself. The ones worth knowing:

| Variable                             | Default                       | Effect |
|--------------------------------------|-------------------------------|--------|
| `CELERY_WORKER_CONCURRENCY`          | one per CPU the container may use | Child processes. Each holds its own copy of the libraries and models its tasks load, so memory grows with this number. A CPU limit counts (Kubernetes `limits.cpu`, `docker run --cpus`), not the cores of the host |
| `CELERY_WORKER_AUTOSCALE`            | *(unset)*                     | `max,min`, e.g. `6,1`: up to *max* children under load, back down to *min* when idle, which hands an idle child's memory back. Replaces the concurrency |
| `CELERY_WORKER_MAX_MEMORY_PER_CHILD` | `524288`                      | KiB of resident memory after which a child is replaced, once its current task ends. `0` disables. The count is the child's peak, and includes the memory it shares with the worker it was forked from, about 220 MB from the start: the default leaves a child about 290 MB of its own. The photo models need more, see [Photos](../photos/README.md) |
| `CELERY_WORKER_MAX_TASKS_PER_CHILD`  | *(unset)*                     | Replace a child after that many tasks |
| `CELERY_WORKER_BEAT`                 | *(unset)*                     | `1` (or `true`, `yes`, `on`) runs the scheduler in this worker (single node, one worker only). Read by `run.sh`: a worker started with another command needs `--beat` |
| `CELERY_WORKER_LOGLEVEL`             | `info`                        | Worker log level |
| `CELERY_WORKER_WITHOUT_GOSSIP`, `CELERY_WORKER_WITHOUT_MINGLE`, `CELERY_WORKER_WITHOUT_HEARTBEAT` | *(unset)* | `1` turns off what workers broadcast to each other and to monitors such as Flower. A lone worker with no monitor needs none of it |

Keep the default `prefork` pool (`CELERY_WORKER_POOL`): several tasks rely on time limits that the `threads` and `solo` pools never enforce.

### Beat

| Variable                        | Default                                    | Effect |
|---------------------------------|--------------------------------------------|--------|
| `CELERY_BEAT_SCHEDULE_FILENAME` | `celerybeat-schedule`, in the working directory | Where the scheduler records when each periodic task last ran. On a volume it survives a restart. Also read by a worker running `CELERY_WORKER_BEAT=1` |
| `CELERY_BEAT_LOGLEVEL`          | `info`                                     | Scheduler log level |

Other `celery beat` options follow the same pattern as the worker's, with the `CELERY_BEAT_` prefix.

### Database connections

On PostgreSQL every process keeps a pool of connections ([psycopg_pool](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)), shared by everything running in it: all the requests a gevent web worker serves at once, or a Celery child and the threads it starts. A request borrows a connection at its first query and gives it back when it ends. Pools are never shared between processes: each Gunicorn worker and each Celery child has its own. These variables are ignored on SQLite, which has a pool of its own (below).

| Variable               | Default            | Effect |
|------------------------|--------------------|--------|
| `DB_POOL_MAX_SIZE`     | `DB_POOL_MIN_SIZE` | Connections one process may hold. A request that needs one while all are busy waits for the next one freed |
| `DB_POOL_MIN_SIZE`     | `4`                | Connections opened as soon as the process runs its first query, and kept open while idle |
| `DB_POOL_TIMEOUT`      | `30`               | Seconds a request waits for a free connection before failing with an error |
| `DB_POOL_MAX_IDLE`     | `600`              | Seconds an idle connection above `DB_POOL_MIN_SIZE` stays open |
| `DB_POOL_MAX_LIFETIME` | `3600`             | Seconds after which a connection is replaced, idle or not, once it is back in the pool |

`DB_POOL_MAX_SIZE` caps how many requests of one web worker run queries at the same time, however many it serves. Four is enough for a small instance; past a few dozen concurrent users, or when requests pile up waiting for a connection, raise it on the web containers (`DB_POOL_MIN_SIZE=2` and `DB_POOL_MAX_SIZE=20`, for instance). A Celery child runs one task at a time and needs at most `AI_TOOL_CONCURRENCY` + 1 connections, when an assistant runs its tool calls in parallel.

Each container may set its own values. Whatever they are, PostgreSQL must accept every connection the deployment can open at once, below its `max_connections` (`100` by default, minus the few kept for superusers):

```
DB_POOL_MAX_SIZE × GUNICORN_WORKERS × web containers
+ DB_POOL_MAX_SIZE × CELERY_WORKER_CONCURRENCY × worker containers
+ a few for migrations and maintenance commands
```

`DB_POOL_MIN_SIZE` connections stay open in every process, used or not: keep it low on workers with many children. When the total does not fit, raise `max_connections` or put a pooler such as PgBouncer between the app and the database.

On SQLite, a new connection is cheap to open, but its first statement parses the whole schema, a few milliseconds that cost more than the queries of most requests. So every process keeps the connections its requests are done with, up to `SQLITE_POOL_SIZE` of them (`8` by default), and hands them to the next requests already set up. A request that finds none idle opens one, and past the limit a connection is closed when its request ends. Each idle connection holds about 2 MB. `SQLITE_POOL_SIZE=0` closes every connection at the end of its request.

SQLite writes to a log first (`db.sqlite3-wal`) and copies it into the database once a thousand pages wait in it. On an SD card that copy takes from a few tenths of a second to several seconds. A web worker makes it in a thread of its own, so the requests it serves meanwhile do not wait for the disk. It also waits for a write of another process, a mail sync for instance, without holding its other requests. The log usually stays under ten megabytes.

### PostgreSQL backups

`pg_dump` and `pg_restore` cover the whole database. Run them from a machine that reaches the server, with the connection string the app has in `DATABASE_URL`. Restore into an empty database, owned by the role the app connects as, and stop at the first error: `pg_restore` otherwise goes on without the table it could not create.

```bash
pg_dump -Fc -f workspace.dump postgres://user:password@localhost:5432/workspace

createdb -h localhost -p 5432 -U postgres -O user workspace_restored
pg_restore --exit-on-error --no-owner -d postgres://user:password@localhost:5432/workspace_restored workspace.dump
```

Then set `DATABASE_URL` to the restored database and start the app.

The role that restores must be allowed to create the extensions the dump holds. Owning the database is enough for `unaccent`; `vector`, in a dump from a server with pgvector, takes a superuser.

**A dump taken by an older version** may stop on `function f_unaccent(text) does not exist`. Restored without `--exit-on-error`, it leaves out messages, events, mail, projects and tasks. The dump holds them all: turn it into SQL, have it look names up in the `public` schema, and restore that into an empty database.

```bash
pg_restore --no-owner -f workspace.sql workspace.dump   # not needed for a dump already in SQL
sed "1,/search_path/s/'search_path', ''/'search_path', 'public'/" workspace.sql > workspace-fixed.sql   # the first mention only
psql -v ON_ERROR_STOP=1 -d postgres://user:password@localhost:5432/workspace_restored -f workspace-fixed.sql
```

If `unaccent` was installed in a schema of its own, name it too: `'public, extensions'` in place of `'public'`.

A dump already in SQL still names the owners of the original server, unless it was taken with `--no-owner`. Create these roles first and restore as a superuser, or `psql` stops at the first `OWNER TO`. The app then connects as the role that owned the tables: another one may neither read them nor run the migrations.

Then set `DATABASE_URL` to the restored database and start the app: its migrations correct the database, and the dumps taken from there on restore as they are.

### Memory allocator

`run.sh` sets `MALLOC_MMAP_THRESHOLD_=131072` for all three processes. By default glibc keeps the large buffers a request or a task reads (a whole file, a decoded image) on its heap once they are freed. With a fixed threshold, they go back to the system. Set another value in bytes to override it.

## Object Storage (S3-compatible)

Uploaded files live under `MEDIA_ROOT` by default. Set `STORAGE_BACKEND=s3` to keep them in a bucket on any S3-compatible store instead - AWS S3, Garage, SeaweedFS, Ceph, Cloudflare R2, Backblaze B2 and the like.

A bucket does not mirror the file tree the way `MEDIA_ROOT` does. Each file's content sits under a key of its own, `blobs/<uuid>`, that says nothing about it: its name, its folder and its owner are in the database, and nowhere else. A bucket has no rename, so this is what lets a folder be renamed, moved or trashed without touching a single object. The price is that **the bucket makes no sense without the database**: back the two up together, since a bucket restored alone holds anonymous blobs.

| Variable                  | Default   | Effect |
|---------------------------|-----------|--------|
| `STORAGE_BACKEND`         | `local`   | `local` (`MEDIA_ROOT`) or `s3` |
| `S3_BUCKET`               | -         | Bucket name, required with `s3`. The bucket must exist |
| `S3_ENDPOINT_URL`         | AWS       | URL of the S3 API for any other store (e.g. `http://garage:3900`) |
| `S3_REGION`               | -         | Region, when the store wants one |
| `S3_ACCESS_KEY_ID`        | -         | Access key. Unset to use boto3's own chain (`AWS_*` variables, instance role) |
| `S3_SECRET_ACCESS_KEY`    | -         | Secret key, with the above |
| `S3_PREFIX`               | *(empty)* | Key prefix, so several instances can share one bucket |
| `S3_ADDRESSING_STYLE`     | `auto`    | `path` for most self-hosted stores |
| `S3_PRESIGN_ENDPOINT_URL` | `S3_ENDPOINT_URL` | Public URL of the store, when clients reach it under another name than the app does |
| `S3_CONDITIONAL_WRITES`   | `1`       | Writes that must not replace an existing object send `If-None-Match`. Set to `0` only for a store that rejects it |
| `S3_SIGNED_URLS`          | `0`       | `1` redirects downloads to short-lived signed URLs on the store instead of streaming them through the app (see below) |
| `S3_SIGNED_URL_TTL`       | `3600`    | Seconds a signed download URL stays valid, a week (`604800`) at most. Long enough for a video to play to its end |

The credentials need `s3:ListBucket` and `s3:ListBucketMultipartUploads` on the bucket and `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` and `s3:AbortMultipartUpload` on its objects.

Large uploads go in parts, and an interrupted one is aborted - but a worker killed in the middle of an upload cannot abort it, and most stores keep (and bill) the parts until told otherwise. A nightly task aborts the uploads left pending for more than a day - every one under `S3_PREFIX`, so with the prefix left empty that is every one in the bucket: give the instance a bucket of its own, or a prefix, when something else uploads to the same bucket. Where the store supports it, a lifecycle rule that aborts incomplete multipart uploads does the same on its side.

### Downloads served by the store

By default the app streams every download out of the bucket itself, a window at a time. With `S3_SIGNED_URLS=1` it checks access as usual, then redirects the browser to a signed URL on the store, which serves the bytes (and video seeking) directly. The store must then be reachable by the browsers, at `S3_PRESIGN_ENDPOINT_URL` if the app reaches it under another name, and the bucket needs a CORS rule letting the app's origin `GET` - the image viewer `fetch()`es the picture it edits:

```json
[{"AllowedOrigins": ["https://workspace.example.com"], "AllowedMethods": ["GET", "HEAD"], "AllowedHeaders": ["*"], "MaxAgeSeconds": 3600}]
```

A signed URL works for whoever holds it until it expires; it is only handed out after the access checks. It names one version of the file: a later version is stored under another key, and the URL stops working once the version it names is replaced or deleted - unless the bucket keeps versions: with versioning enabled, the URL keeps serving the version that passed the checks until it expires (the credentials then also need `s3:GetObjectVersion`, and a lifecycle rule should expire noncurrent versions). Revoking a share or quarantining the file does not withdraw a URL already handed out: where access must end the moment it is revoked, leave `S3_SIGNED_URLS` off.

### Moving an existing instance to a bucket

A disk and a bucket do not lay the files out the same way, so the move has two steps: every blob is copied to where the bucket keeps it, then the files are pointed at those copies. The first can run while the app serves, which keeps the stop short.

1. Keep `STORAGE_BACKEND=local` and set `S3_BUCKET` and the other `S3_*` variables.
2. `python manage.py copy_blobs --to s3` copies every blob from `MEDIA_ROOT` to the bucket - and only the blobs: the SQLite database and the model weights stay where they are. Each file goes under an opaque key, and nothing of the tree reaches the bucket. It skips a blob already there with the same size and copied after the source last changed, so it can run again to catch up, and `--dry-run` shows what it would do.
3. Stop the app.
4. `python manage.py copy_blobs --to s3 --switch` copies what changed since, then points every file at its blob in the bucket. From here on the database names keys the disk does not hold.
5. Set `STORAGE_BACKEND=s3` and start the app.
6. `python manage.py verify_file_storage` checks that every file's blob is in the bucket, and lists the blobs no file points at.

Nothing is deleted from `MEDIA_ROOT`: keep it until the bucket has served for a while.

### Moving back to a disk

The same two steps with `--to local`, the app stopped from the first one. A disk mirrors the tree, so each file is copied to its place in it (under `trash/` for a trashed one), each folder gets its directory, and `--switch` points the files there. Then set `STORAGE_BACKEND=local` and start the app.

The disk must hold nothing else under `files/` and `trash/`: the periodic sync takes whatever it finds there for a new file. `--switch` refuses to go through when it finds files there that no row names, and lists them. That is what the tree the instance left behind when it moved to the bucket holds, wherever a file was renamed or deleted since: set those aside, or start from an empty `files/` and `trash/`, and run it again. An older version of a file that still exists is simply replaced.

### What changes on object storage

- Renaming, moving, trashing or restoring a file or a folder changes rows in the database and nothing in the bucket, however much the folder holds.
- Replacing a file's content stores the new version under a new key and deletes the previous one once the change is recorded. A write never replaces an object in place.
- A worker killed between storing a blob and recording it leaves a blob no file points at. A nightly task deletes those under `blobs/` once they are a day old. `verify_file_storage` lists them at any age.
- Nothing dropped into the bucket by hand is picked up: an object there has no name and no folder to be filed under. The periodic sync is not scheduled, the sync of the files view changes nothing, and `sync_files` refuses to run.
- The data volume still holds the SQLite database, if you use it, the uploads spooled while they arrive and before they go to the bucket (`FILE_UPLOAD_TEMP_DIR`), and the face detection model weights (`PHOTOS_MODEL_DIR`). A resumable upload keeps its chunks in that spool between requests, so with several web replicas it stays on a volume they share.

## Reverse Proxy

Workspace expects to run behind a TLS-terminating reverse proxy (nginx, Caddy, Traefik, an ingress controller, etc.). The application speaks plain HTTP/1.1 on port 8000 - the proxy handles TLS, HTTP/2, HTTP/3, compression, and rate limiting as the operator sees fit.

### Required headers from the proxy

| Header              | Purpose                                                  |
|---------------------|----------------------------------------------------------|
| `X-Forwarded-Proto` | Tells Django the original request was HTTPS              |
| `X-Forwarded-For`   | Real client IP - only believed once `NUM_PROXIES` is set, see below |
| `Host`              | The public hostname (must match `ALLOWED_HOSTS`)         |

### Optional settings for proxies that rewrite Host/Port

Some proxies - notably Cloudflare, AWS ALB, GCP Load Balancer, Azure Front Door - rewrite the `Host` header and forward the original under `X-Forwarded-Host`. Enable these only when you know your proxy does that:

| Variable               | Default | Effect                                                            |
|------------------------|---------|-------------------------------------------------------------------|
| `USE_X_FORWARDED_HOST` | off     | Django trusts `X-Forwarded-Host` instead of `Host`                |
| `USE_X_FORWARDED_PORT` | off     | Django trusts `X-Forwarded-Port` instead of the connection port   |

### Per-IP rate limits behind a proxy

Some endpoints limit by client IP as well as by user. Behind a proxy every request arrives from the
proxy's address, so `X-Forwarded-For` is ignored - a caller-supplied header would buy a fresh bucket
per request - until you declare how many hops are in front:

| Variable      | Default | Effect                                                            |
|---------------|---------|--------------------------------------------------------------------|
| `NUM_PROXIES` | unset   | Hops between client and app; the peer address is used when unset  |

Leaving it unset behind a proxy is safe but blunt: every user shares one bucket, so a busy instance
answers legitimate people with `429`. Set it to the length of your chain, and make sure that chain
**overwrites** `X-Forwarded-For` rather than appending to it.

On `POST /api/v1/csp-report` that bluntness costs more than a `429`, because the endpoint is
unauthenticated and the caller is a browser reporting a Content-Security-Policy violation. Sharing
one bucket across the deployment means ordinary traffic can exhaust it, and anyone able to reach the
endpoint can exhaust it deliberately. A refused report is dropped silently at both ends - the
browser does not retry and nothing is logged - so the effect is that violation reporting stops
without any symptom to notice. Set `NUM_PROXIES` on any deployment that relies on those reports.

### Wrong passwords

Ten different wrong passwords for one account from one network, or a hundred from anywhere, and that
account's password is no longer checked for up to 15 minutes: the sign-in pages say so, and `/dav`,
`/caldav/` and `/carddav/` answer `429`. Sending the same wrong password again does not count, so a
phone left on an old password shuts nobody out. The sign-in pages and the sync addresses count
separately, and a network the account signed in from in the last 30 days is out of the wider limit.

Behind a proxy, set `NUM_PROXIES` for this too. Without it every client has the proxy's address, so
only the wider limit applies, with no exception for the owner's own network: someone who knows a
username can then keep its owner from signing in by trying passwords on it without a break. Sessions
already open are not affected, and neither is a sync client that uses an API token. With nothing
in front of the application, set it to `0`: a client that writes the header itself is then counted
by its own address.

### ⚠️ Deploying without a reverse proxy is unsafe

In production (`DEBUG=0`), Workspace sets `SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')`. **This is only safe when a reverse proxy is in front _and_ that proxy strips any incoming `X-Forwarded-Proto` header from the client.** If Gunicorn is exposed directly to the internet, a malicious client can forge `X-Forwarded-Proto: https` and bypass HTTPS-only checks (secure cookies, HSTS, redirects). Always run behind a proxy in production.
