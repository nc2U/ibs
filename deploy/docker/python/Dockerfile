# ========================================
# Stage 1: Builder
# Multi-stage build for Django Application
# ========================================
FROM python:3.14 AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app/django

# Install build dependencies only
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential \
      libpq-dev \
 && rm -rf /var/lib/apt/lists/*

# Create isolated virtualenv for clean multi-stage transfer
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy requirements to /tmp so requirements.txt is not leaked into /app/django
COPY deploy/docker/python/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r /tmp/requirements.txt

# Copy Django application source code (secrets/media/static excluded via .dockerignore)
COPY app/django/ .

# Collect static files (no database connection required)
ENV DJANGO_SETTINGS_MODULE=_config.settings
RUN python manage.py collectstatic --noinput --clear

# ========================================
# Stage 2: Runtime
# ========================================
FROM python:3.14-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Seoul \
    DJANGO_SETTINGS_MODULE=_config.settings

# Install runtime dependencies, Korean locale & fonts (WeasyPrint / Pillow / python-magic)
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      locales \
      tzdata \
      libpq5 \
      fontconfig \
      shared-mime-info \
      fonts-nanum \
      fonts-nanum-extra \
      libmagic1 \
      libgobject-2.0-0 \
      libpango-1.0-0 \
      libpangocairo-1.0-0 \
      libcairo2 \
      libgdk-pixbuf-2.0-0 \
      libffi8 \
      libgirepository-1.0-1 \
      libxml2 \
      libpangoft2-1.0-0 \
      libjpeg62-turbo \
      libtiff6 \
      libfreetype6 \
      liblcms2-2 \
      libwebp7 \
      libopenjp2-7 \
 && sed -i 's/# ko_KR.UTF-8 UTF-8/ko_KR.UTF-8 UTF-8/' /etc/locale.gen \
 && locale-gen \
 && update-locale LANG=ko_KR.UTF-8 \
 && fc-cache -f \
 && rm -rf /var/lib/apt/lists/*

ENV LANG=ko_KR.UTF-8 \
    LC_ALL=ko_KR.UTF-8

WORKDIR /app/django

# Copy isolated virtualenv and Django application + collected static files from builder
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=builder /app/django /app/django

# Note: .env file is mounted from NFS at runtime and excluded via .dockerignore

EXPOSE 8000

# ASGI Server (Daphne: HTTP + WebSocket Channels)
ENTRYPOINT ["daphne"]
CMD ["-b", "0.0.0.0", "-p", "8000", "_config.asgi:application"]
