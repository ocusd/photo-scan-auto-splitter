# Official Python 3.12.16 / Debian bookworm-slim, linux/amd64 manifest.
# Resolved from docker.io/library/python:3.12-slim-bookworm on 2026-12-18.
FROM docker.io/library/python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN python -m pip --isolated install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
    && python -m pip check \
    && mkdir /input /output /home/photosplit \
    && chown 1000:1000 /output /home/photosplit
COPY photosplit.py safe_output.py orientation.py LICENSE /app/

# No shell wrapper, GUI/display forwarding, network service, or implicit volumes.
# Rootless --userns=keep-id:uid=1000,gid=1000 maps this user to the host caller.
USER 1000:1000
ENTRYPOINT ["python", "/app/photosplit.py"]
CMD ["/input", "--out", "/output", "--format", "jpeg"]

# Explicit opt-in: --target orientation. No first-run model downloads.
FROM base AS orientation
USER 0:0
COPY requirements-orientation.txt /app/
COPY tools/fetch_orientation_model.py /app/tools/
RUN python -m pip --isolated install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-orientation.txt \
    && python -m pip check \
    && python tools/fetch_orientation_model.py --online --model-dir /app/models/rightwayup \
    && chmod 0755 /app/models /app/models/rightwayup \
    && chmod 0644 /app/models/rightwayup/*
ENV PHOTOSPLIT_MODEL_DIR=/app/models/rightwayup HF_HUB_OFFLINE=1
USER 1000:1000
CMD ["/input", "--out", "/output", "--format", "jpeg", "--rotate"]

# Last stage stays lightweight for the existing default build command.
FROM base AS lightweight
