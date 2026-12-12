FROM python:3.12-alpine

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN addgroup -S app && adduser -S -G app app
WORKDIR /app
COPY app.py /app/app.py
USER app
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=2s --retries=3 --start-period=2s \
  CMD wget -q -O /dev/null http://127.0.0.1:${PORT:-8080}/healthz || exit 1
ENTRYPOINT ["python", "-u", "/app/app.py"]
