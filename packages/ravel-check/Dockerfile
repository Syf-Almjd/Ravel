# The check engine's HTTP server alone: `ravel-security serve`, with no Ravel web app and no model server.
#   docker build -t ravel-security packages/ravel-check
#   docker run --rm -p 127.0.0.1:8080:8080 -e RAVEL_API_KEY="$(openssl rand -hex 32)" ravel-security
# docs/engine.md has the settings; every one is a RAVEL_* environment variable.
# The base image is pinned by digest, and every Python package by hash (docker/*.txt). docs/RELEASING.md says how to
# update the pins.

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY docker ./docker
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
# Build the wheel with the pinned build backend. Then, into a virtual environment with no pip of its own, install the
# server's libraries, each checked against its hash, and the wheel with no index to fetch from: a requirement of the
# package (its [server] extra included) that the pinned libraries don't meet fails the build.
RUN pip install --require-hashes --no-deps -r docker/build-requirements.txt \
 && pip wheel --no-deps --no-build-isolation --wheel-dir /wheels . \
 && python -m venv --without-pip /venv \
 && pip --python /venv/bin/python install --require-hashes --no-deps -r docker/requirements.txt \
 && pip --python /venv/bin/python install --no-index "$(ls /wheels/ravel_security-*.whl)[server]" \
 && pip --python /venv/bin/python check
# The classifier is verified by the hashes recorded in the package's code: a model file that isn't the one that was
# hashed fails the build here, not the first request.
RUN /venv/bin/ravel-security verify
# Compile every module now, checked by hash rather than by time, so the image never writes bytecode at run time.
RUN /venv/bin/python -m compileall -q -j 0 --invalidation-mode unchecked-hash /venv/lib

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
LABEL org.opencontainers.image.title="ravel-security" \
      org.opencontainers.image.description="Ravel's input and output checks for LLM apps, as an HTTP server" \
      org.opencontainers.image.source="https://github.com/Syf-Almjd/Ravel" \
      org.opencontainers.image.licenses="MIT"
COPY --from=build /venv /venv
# The server runs as a user with no home, no shell and no write access to the code or the model files.
RUN groupadd --system --gid 10001 ravel \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin ravel
USER 10001:10001
ENV PATH=/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RAVEL_HOST=0.0.0.0 \
    RAVEL_PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 CMD ["ravel-security", "health"]
ENTRYPOINT ["ravel-security"]
CMD ["serve"]
