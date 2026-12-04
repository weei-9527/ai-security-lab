FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS base
RUN apt-get update \
    && apt-get install --no-install-recommends -y libzstd1=1.5.7+dfsg-1+deb13u1 \
    && rm -rf /var/lib/apt/lists/*

FROM base AS build
WORKDIR /build
COPY deploy/requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: setuptools==84.2.1 \
    && python -m pip wheel --no-cache-dir --only-binary=:all: --no-deps --wheel-dir /wheels -r requirements.txt
COPY pyproject.toml README.md LICENSE ./
COPY src/asl ./src/asl
RUN python -m pip wheel --no-cache-dir --no-build-isolation --no-deps --wheel-dir /wheels .

FROM base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /wheels /wheels
COPY deploy/requirements.txt /tmp/asl-requirements.txt
RUN python -m pip install --no-cache-dir --no-index --no-deps --find-links=/wheels \
        -r /tmp/asl-requirements.txt ai-security-lab \
    && python -m pip check \
    && rm -rf /wheels /tmp/asl-requirements.txt \
    && groupadd --gid 10001 asl \
    && useradd --uid 10001 --gid 10001 --no-create-home asl
USER 10001:10001
WORKDIR /tmp
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--worker-tmp-dir", "/tmp", "--no-control-socket", "asl.web:create_app()"]
