FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    DB_PATH=/app/data/studylens.db

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . ./server

RUN mkdir -p /app/data && chmod 777 /app/data

EXPOSE 7860 8080

# Запускает FastAPI + встроенного Telegram-бота в одном процессе (экономия RAM + единый SQLite/HTTP пул).
# На VPS через docker-compose можно задать DISABLE_EMBEDDED_BOT=1 и запускать бота отдельным контейнером.
CMD ["sh", "-c", "exec uvicorn server.api:app --host 0.0.0.0 --port ${PORT:-7860} --workers 1 --timeout-keep-alive 65"]
