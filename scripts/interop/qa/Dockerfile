# Tools only. run-linux.py mounts the source and the scripts read-only.
FROM python:3.12-slim
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore
RUN apt-get update -qq && apt-get install -y --no-install-recommends libimage-exiftool-perl ffmpeg git zsh && rm -rf /var/lib/apt/lists/*
WORKDIR /check
COPY project/pyproject.toml /tmp/
RUN python -c 'import tomllib; p=tomllib.load(open("/tmp/pyproject.toml","rb"))["project"]; print(*p["dependencies"],*(v for e in ("dev","review","lint","vocab","dedup") for v in p["optional-dependencies"][e]),sep="\n")' > /tmp/requirements.txt && pip install --no-cache-dir -q -r /tmp/requirements.txt 'scikit-learn>=1.8' httpx piexif bandit pytest-socket
