# Pinned to the linux/amd64+linux/arm64 manifest list digest of python:3.15-slim
# published at https://hub.docker.com/_/python. Bump via Dependabot's `docker`
# ecosystem or manually when a security patch is needed.

# ---- base: system deps + unprivileged user (shared by all targets) ----
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS base

# Install system dependencies
# libimage-exiftool-perl = exiftool (cross-platform Perl wrapper)
# ffmpeg = video frame extraction & web UI video thumbnails
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libimage-exiftool-perl \
        ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Run as an unprivileged user so a container escape is not an immediate
# privilege-escalation. Pre-create and chown the cache dir before the VOLUME
# declaration so the mounted volume inherits non-root ownership at first run.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin pyimgtag \
    && mkdir -p /home/pyimgtag/.cache/pyimgtag \
    && chown -R pyimgtag:pyimgtag /home/pyimgtag/.cache

WORKDIR /app

# Copy only the files needed for installation (not tests/docs)
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/

# ---- review: web UI target (FastAPI review server) ----
FROM base AS review

# Optional PEP 440 version passed by CI/release builds (no .git in build context)
ARG PYIMGTAG_VERSION=""

# Install pyimgtag with HEIC + web UI support
RUN if [ -n "$PYIMGTAG_VERSION" ]; then \
        SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYIMGTAG="$PYIMGTAG_VERSION" pip install --no-cache-dir -e ".[heic,review]"; \
    else \
        pip install --no-cache-dir -e ".[heic,review]"; \
    fi

USER pyimgtag
WORKDIR /home/pyimgtag
VOLUME ["/home/pyimgtag/.cache/pyimgtag"]
EXPOSE 8080

ENTRYPOINT ["pyimgtag"]
# WARNING: 0.0.0.0 exposes the review server with no authentication.
# Only use behind a firewall / trusted network.
CMD ["review", "--host", "0.0.0.0", "--port", "8080"]

# ---- heic: CLI-only target (default, no web server) ----
# This stage is last so `docker build .` without --target builds the CLI image.
FROM base AS heic

# Optional PEP 440 version passed by CI/release builds (no .git in build context)
ARG PYIMGTAG_VERSION=""

# Install pyimgtag with HEIC support (pillow-heif bundles the heif library)
# No [review] extras — FastAPI server is launched separately if needed
RUN if [ -n "$PYIMGTAG_VERSION" ]; then \
        SETUPTOOLS_SCM_PRETEND_VERSION_FOR_PYIMGTAG="$PYIMGTAG_VERSION" pip install --no-cache-dir -e ".[heic]"; \
    else \
        pip install --no-cache-dir -e ".[heic]"; \
    fi

USER pyimgtag
WORKDIR /home/pyimgtag
VOLUME ["/home/pyimgtag/.cache/pyimgtag"]

ENTRYPOINT ["pyimgtag"]
CMD ["--help"]
