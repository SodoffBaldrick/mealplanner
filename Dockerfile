# Meal Planner runs on the Python standard library only, so there is nothing to install.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Stamped by CI so /api/health can tell you which commit is deployed.
ARG GIT_SHA=dev
ENV MEALPLANNER_BUILD=${GIT_SHA}

# gosu lets the entrypoint fix volume ownership as root, then drop privileges.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /config \
    && chown -R app:app /config

WORKDIR /srv
COPY app/ /srv/app/
COPY docker/entrypoint.sh /usr/local/bin/entrypoint
RUN chmod 0755 /usr/local/bin/entrypoint

EXPOSE 9019

# /config exists here, so the app writes its config and markdown files there on
# first start. Everything is editable and backed up from that one folder.
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request,sys; port=os.environ.get('MEALPLANNER_PORT','9019'); sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+port+'/api/health', timeout=3).status == 200 else 1)"]

# Starts as root, chowns the volumes if needed, then runs as PUID:PGID.
ENTRYPOINT ["/usr/local/bin/entrypoint"]
CMD ["python", "-u", "app/server.py"]
