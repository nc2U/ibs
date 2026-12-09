# ========================================
# Development Image for Django Application
# ========================================
FROM python:3.14

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Seoul \
    DJANGO_SETTINGS_MODULE=_config.settings

# Install OS, locale, font, and WeasyPrint/Pillow/python-magic dependencies first for layer caching
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      locales \
      tzdata \
      build-essential \
      libpq-dev \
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

# Copy requirements to /tmp so requirements.txt does not pollute /app/django
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r /tmp/requirements.txt

EXPOSE 8000

# ASGI Server (Daphne: HTTP + WebSocket Channels)
ENTRYPOINT ["daphne"]
CMD ["-b", "0.0.0.0", "-p", "8000", "_config.asgi:application"]
