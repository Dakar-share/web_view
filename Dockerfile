# Multi-arch image: linux/amd64 + linux/arm64 (Playwright ships Chromium for both).
# Build & push a manifest list:
#   docker buildx build --platform linux/amd64,linux/arm64 \
#     -t <registry>/dakar/web_screen:<version> --push .
#
# The base image is multi-arch, every package below is available on both arches,
# and Chromium comes from Playwright itself instead of the distro package, so the
# same Dockerfile works on x86 and arm64.
FROM python:3.12.11-slim-bookworm

ARG TARGETARCH
ARG VERSION
ARG DEBIAN_FRONTEND=noninteractive

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHON_IN_DOCKER=PYTHON_IN_DOCKER \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    VERSION=${VERSION}

WORKDIR /app

# fonts-wqy-zenhei covers CJK in ~15MB; fonts-noto-cjk would add ~250MB.
# procps provides ps / kill / top for in-container debugging.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata fonts-wqy-zenhei procps \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt

# Playwright's own Chromium (+ the system libs it needs via --with-deps) keeps the
# browser in lock-step with the pinned Python package on every architecture.
# --only-shell installs just chromium-headless-shell (~320MB instead of ~930MB);
# web_capture.py always launches headless, so the full browser is never used.
RUN mkdir -p /data /ms-playwright \
    && PIP_ROOT_USER_ACTION=ignore pip install \
        --no-cache-dir \
        --no-compile \
        --disable-pip-version-check \
        -r /tmp/requirements.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /tmp/* /root/.cache /var/lib/apt/lists/* /usr/share/doc/* /usr/share/man/*

COPY scripts/*.py /app/

CMD ["python3", "main.py"]
