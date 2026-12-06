FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
RUN pip install --no-cache-dir "psycopg[binary]==3.3.9" && useradd --system --no-create-home runner && mkdir /data && chown runner /data
COPY edu_runner ./edu_runner
USER runner
ENV RUNNER_HOST=0.0.0.0 RUNNER_REGISTRY_PATH=/data/registry.sqlite
CMD ["python", "-m", "edu_runner"]
