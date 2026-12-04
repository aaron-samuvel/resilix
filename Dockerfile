# One container: the control plane supervises the four demo services + load generator as child processes.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HOST=0.0.0.0 PORT=7100 RESILIX_DATA_DIR=/data LOG_FORMAT=json
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY resilix ./resilix
RUN useradd -m -u 10001 resilix && mkdir -p /data && chown resilix /data
USER resilix
VOLUME /data
EXPOSE 7100
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:7100/ready', timeout=2)" || exit 1
STOPSIGNAL SIGTERM
CMD ["python", "-m", "resilix.app"]
