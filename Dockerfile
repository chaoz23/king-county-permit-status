FROM python:3.12-slim
# Zero-dependency server; only the lookup sources need TLS roots.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY lookup.py city_utils.py route.py server.py routing_data.json tool.json vendor_map.json ./
# Optional: last weekly sweep, surfaced on /healthz (build still works without it)
COPY source_health.jso[n] ./
# The usage volume mounts here. A named volume takes its ownership from this
# path in the image on first use; without it the mount is root-owned, the
# unprivileged server cannot write, and telemetry silently records nothing.
RUN useradd -r -u 10001 kcps && mkdir -p /var/lib/kcps && chown kcps /var/lib/kcps
USER kcps
ENV KCPS_PORT=8080 KCPS_TRUST_PROXY=1 PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s CMD python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=4)"
CMD ["python3", "server.py"]
