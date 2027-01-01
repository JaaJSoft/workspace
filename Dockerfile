# Dockerfile
# Stage 1: CSS builder (Tailwind + DaisyUI + Typography)
# Runs the frontend build project's CSS step to produce
# workspace/common/static/css/app.css. Always rebuilds in CI so a stale
# committed CSS file can never ship to prod. The JS bundles from the same
# project are committed as-is; only the purged stylesheet depends on the
# templates.
#
# Docker Hub images are pulled through mirror.gcr.io: anonymous Docker Hub pulls
# from shared CI runners hit its rate limit and fail the build.
FROM --platform=$BUILDPLATFORM mirror.gcr.io/library/node:26-bookworm-slim AS css-builder

WORKDIR /build

# Install npm deps first (cache layer that survives template edits).
# Optional dependencies stay in: Tailwind's scanner and CSS compiler ship
# their native binaries as per-platform optional packages.
COPY scripts/frontend/package.json scripts/frontend/package-lock.json ./scripts/frontend/
RUN cd scripts/frontend && npm ci --ignore-scripts

# Then copy what build:css runs (entry CSS, plugin, the pass over its output)
# and the inputs Tailwind scans (templates, JS)
COPY scripts/frontend/input.css scripts/frontend/module-hues.js scripts/frontend/strip-theme-controller.mjs ./scripts/frontend/
COPY workspace/ ./workspace/
RUN cd scripts/frontend && npm run build:css

# Stage 2: Python builder
# uv is taken as a lone binary from its own image, onto the Debian the runtime
# stage runs. Its Debian-flavoured images follow one Debian release and are no
# longer rebuilt once the next is out: their uv, and the Python it knows, stay
# where they were.
FROM ghcr.io/astral-sh/uv:latest AS uv

FROM mirror.gcr.io/library/debian:trixie-slim AS builder

COPY --from=uv /uv /bin/uv

# The runtime never writes bytecode (PYTHONDONTWRITEBYTECODE), so whatever is
# not compiled at build time is compiled again by every process at every start:
# uv compiles the standard library and the dependencies here, the runtime
# stage compiles the app.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_INSTALL_DIR=/python \
    UV_PYTHON_PREFERENCE=only-managed

# The interpreter the image runs: uv's standalone build of CPython, the one of
# a development machine, which carries its own SQLite. A distribution's Python
# runs on the distribution's SQLite, and that one stays at the version its
# release shipped with: older than the app supports (common.W003) for most of
# a Debian's life.
# Its pip goes: the image installs nothing once built, and pip's vendored
# copies of other packages trip image scanners on code nothing runs.
# So does what only a desktop or a compiler uses: Tk and the tools built on it,
# the headers, and libpython, a second copy of the interpreter for programs
# that embed one. The terminal descriptions are Debian's.
RUN uv python install 3.14 --no-bin \
    && rm -rf /python/*/lib/python3.14/site-packages/pip* /python/*/bin/pip* \
    && cd /python/cpython-3.14.*/ \
    && rm -rf include share bin/idle* lib/libpython* \
        lib/tcl* lib/tk* lib/itcl* lib/thread* lib/libtcl* lib/libtk* \
        lib/python3.14/tkinter lib/python3.14/lib-dynload/_tkinter* \
        lib/python3.14/idlelib lib/python3.14/turtle* lib/python3.14/ensurepip

WORKDIR /app

# Install Python dependencies (--no-install-project to skip building the project itself)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# The packages' own test suites, and the description of every AWS service but
# S3 and the ones botocore gets credentials from. Building each client proves
# that none it needs is gone.
RUN find .venv -type d -name tests -prune -exec rm -rf {} + \
    && find .venv/lib/python3.14/site-packages/botocore/data -mindepth 1 -maxdepth 1 -type d \
        ! -name s3 ! -name sts ! -name sso ! -name sso-oidc ! -name signin \
        -exec rm -rf {} + \
    && .venv/bin/python -c "import boto3; [boto3.client(name, region_name='us-east-1') for name in ('s3', 'sts', 'sso', 'sso-oidc', 'signin')]"

# Stage 3 (optional content): face detection weights
# Empty unless FACE_MODELS names backends, e.g.
#   docker build --build-arg FACE_MODELS=yunet_sface .
# Without it the weights download on the first analysis, into
# PHOTOS_MODEL_DIR on the data volume. Baked in, they are checked against
# the same pinned hashes and ship with the image (~40 MB for yunet_sface).
FROM builder AS face-models
ARG FACE_MODELS=""
# The certificate authorities the download verifies its server against: the
# slim base has none.
RUN if [ -n "$FACE_MODELS" ]; then \
        apt-get update && apt-get install -y --no-install-recommends ca-certificates \
        && rm -rf /var/lib/apt/lists/*; \
    fi
COPY manage.py ./
COPY workspace/ ./workspace/
# The system checks are about a running instance: with DEBUG off they want the
# Redis server a build does not have.
RUN mkdir -p /models \
    && for backend in $FACE_MODELS; do \
        SECRET_KEY=build-secret DEBUG=0 PHOTOS_MODEL_DIR=/models \
        .venv/bin/python manage.py download_face_models --skip-checks --backend "$backend" || exit 1; \
    done

# Stage 4: Runtime
# Debian alone: the interpreter comes from the builder stage.
FROM mirror.gcr.io/library/debian:trixie-slim

# OCI metadata - static labels
LABEL org.opencontainers.image.title="workspace" \
      org.opencontainers.image.description="JaaJSoft workspace project" \
      org.opencontainers.image.url="https://github.com/JaaJSoft/workspace" \
      org.opencontainers.image.source="https://github.com/JaaJSoft/workspace" \
      org.opencontainers.image.vendor="JaaJSoft" \
      org.opencontainers.image.licenses="BUSL-1.1" \
      org.opencontainers.image.base.name="docker.io/library/debian:trixie-slim"

# OCI metadata - dynamic labels (overridden at build time by CI)
ARG VERSION=dev
ARG REVISION=""
ARG CREATED=""
LABEL org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

# A checkout defaults to DEBUG on, the image never does: a container started
# without DEBUG serves no debug pages and refuses a published SECRET_KEY.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/app/.venv/bin:$PATH \
    DEBUG=0

# System deps required at runtime (cairosvg needs libcairo, video frames need ffmpeg),
# and what any Python reads from the system: the certificate authorities TLS
# verifies against, the time zones, /etc/services and /etc/protocols.
# `apt-get upgrade` pulls pending Debian security patches without waiting for the
# base image to be rebuilt with them. APT_REFRESH busts the layer cache (CI passes
# the current date): without it a cached layer replays forever and the upgrade
# never sees newly published patches.
#
# ffmpeg's display output drags in Mesa's 3D drivers and the LLVM they compile
# shaders with (190 MB). They are only loaded to open a window, which a server
# never does, so dpkg is told to leave them out. Running both tools proves that
# nothing links to them directly.
ARG APT_REFRESH=0
RUN echo "apt refresh: ${APT_REFRESH}" \
    && printf 'path-exclude=/usr/lib/*/%s\n' 'libLLVM*' 'libgallium*' 'libz3.so*' \
        > /etc/dpkg/dpkg.cfg.d/no-gpu-drivers \
    && apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    ca-certificates tzdata netbase \
    libcairo2 libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && ffmpeg -version > /dev/null && ffprobe -version > /dev/null

# The interpreter, where the venv expects it.
COPY --from=builder /python /python

# Create a non-root user
RUN useradd -m appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv

# Copy the code
COPY --chown=appuser:appuser . .

# Overlay the freshly-built Tailwind CSS on top of whatever was committed.
# The committed file is for local-dev convenience; CI always regenerates it.
COPY --from=css-builder --chown=appuser:appuser \
    /build/workspace/common/static/css/app.css \
    /app/workspace/common/static/css/app.css

# /app itself is owned by root (created by WORKDIR), so appuser cannot create
# subdirectories in it. Hand the working tree over to appuser before switching
# user, otherwise `collectstatic` fails to mkdir /app/staticfiles.
RUN chown appuser:appuser /app

# Run as non-root from this point on so collectstatic creates /app/staticfiles
# with the correct owner. FILE_UPLOAD_DIRECTORY_PERMISSIONS=0o700 means a
# directory created by root cannot be read by appuser at runtime.
USER appuser

# Where the deployments mount their data volume. A fresh Docker volume takes
# the owner of the directory it is mounted on, so it has to exist here, owned
# by appuser: Docker would otherwise create it as root, and the app could not
# write its database or its files.
RUN mkdir /app/data

# Face detection weights baked in by the face-models stage, if any. The
# directory is outside the /app/data volume, which would hide it. Without
# FACE_MODELS the variable stays empty and the weights download on first use
# to the default under MEDIA_ROOT, where they survive a redeploy.
ARG FACE_MODELS=""
COPY --from=face-models --chown=appuser:appuser /models /opt/face-models
ENV PHOTOS_MODEL_DIR=${FACE_MODELS:+/opt/face-models}

# The app's bytecode, see the builder stage.
RUN python -m compileall -q -j 0 workspace

# Collect static files in the image
ENV DJANGO_SETTINGS_MODULE=workspace.settings
RUN SECRET_KEY=build-secret python manage.py collectstatic --noinput

# What the app calls itself and names what browsers cache of it after
# (settings/env.py). CI passes the release on a tag, the release and the
# commit on any other build; left empty, the app reads the release from
# pyproject.toml. Last, so a new value rebuilds no layer above.
ARG APP_VERSION=""
ENV APP_VERSION=${APP_VERSION}

EXPOSE 8000

# The web server, a Celery worker or the scheduler, picked by PROCESS_TYPE.
# run.sh execs it, so it receives signals as PID 1.
CMD ["./run.sh"]
