# digiKam only. run-controls.py mounts the photos and the scripts read-only.
FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y --no-install-recommends digikam libqt6sql6-sqlite xvfb openbox imagemagick python3 sqlite3 && rm -rf /var/lib/apt/lists/*
