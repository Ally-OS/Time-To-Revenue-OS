FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes --no-deps --only-binary=:all: -r requirements.lock \
    && mkdir -m 0700 -p /state && chown -R 10001:10001 /state
COPY app.py store.py site.json editor.js style.css ./
USER 10001:10001
ENTRYPOINT ["python", "app.py", "--data", "/state/installation"]
CMD ["serve", "--bind", "0.0.0.0", "--port", "8061", "--key-file", "/run/af01/reviewer-key"]
