# darktable only. run-linux.py mounts the photos and the scripts read-only.
FROM python:3.12-slim-trixie
ENV DEBIAN_FRONTEND=noninteractive OMP_NUM_THREADS=2
RUN apt-get update -qq && apt-get install -y --no-install-recommends darktable xvfb xauth && rm -rf /var/lib/apt/lists/*
