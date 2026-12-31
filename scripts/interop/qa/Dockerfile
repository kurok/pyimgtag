FROM python:3.12-slim AS deps
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update -qq && apt-get install -y --no-install-recommends libimage-exiftool-perl ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /check
COPY project/pyproject.toml ./
RUN python -c 'import tomllib; p=tomllib.load(open("pyproject.toml","rb"))["project"]; print(*p["dependencies"],*(v for e in ("dev","review","lint","vocab") for v in p["optional-dependencies"][e]),sep="\n")' > /tmp/requirements.txt && pip install --no-cache-dir -q -r /tmp/requirements.txt 'scikit-learn>=1.8' httpx piexif bandit pytest-socket
FROM deps AS check
COPY project/ ./
ENV PYIMGTAG_NO_UPDATE_CHECK=1 PYTHONPATH=/check/src OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONUNBUFFERED=1
COPY checks.sh /checks.sh
RUN --network=none sh /checks.sh
FROM scratch AS report
COPY --from=check /results/ /
