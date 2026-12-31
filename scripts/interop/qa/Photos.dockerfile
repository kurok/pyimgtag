FROM python:3.12-slim-trixie AS check
ENV DEBIAN_FRONTEND=noninteractive PYIMGTAG_NO_UPDATE_CHECK=1 PYTHONPATH=/check/src OMP_NUM_THREADS=2
RUN apt-get update -qq && apt-get install -y --no-install-recommends darktable xvfb xauth && rm -rf /var/lib/apt/lists/*
COPY project/src/ /check/src/
COPY darktable.sh read-darktable.py /
COPY --from=photos / /results/photos/
RUN --network=none sh /darktable.sh > /results/darktable.log 2>&1 && echo PASS > /results/darktable.status || echo FAIL > /results/darktable.status
FROM scratch
COPY --from=check /results/darktable.* /
