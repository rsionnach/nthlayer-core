# nthlayer-core container image [opensrm-415r]. Packaging only: the image runs
# the same `nthlayer-core serve` as a pip install does.
#
# Build from this repo's root:   docker build -t nthlayer-core .
#
# The builder stage turns this checkout into a wheel and nothing else. The
# runtime stage pip-installs that wheel, so nthlayer-common comes from PyPI
# within the range pyproject.toml declares: the ../nthlayer-common path source
# that uv.lock records for local development is outside the build context.
FROM python:3.11-slim AS builder

ENV UV_NO_CACHE=1

RUN pip install --no-cache-dir uv==0.9.21

WORKDIR /build
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN uv build --wheel

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY --from=builder /build/dist/*.whl /tmp/
RUN pip install /tmp/*.whl && rm /tmp/*.whl

# Non-root, with a fixed uid/gid so a Kubernetes securityContext (runAsUser,
# fsGroup) can match it. /data holds the SQLite store: mount a persistent
# volume there, and run ONE core per store file (single writer).
RUN groupadd --gid 10001 nthlayer \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin nthlayer \
    && mkdir /data \
    && chown nthlayer:nthlayer /data
ENV NTHLAYER_STORE_PATH=/data/nthlayer.db
VOLUME ["/data"]

USER nthlayer
WORKDIR /home/nthlayer
EXPOSE 8000

ENTRYPOINT ["nthlayer-core", "serve"]
CMD ["--host", "0.0.0.0", "--port", "8000"]
