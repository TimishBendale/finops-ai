# One image for both services; docker-compose.yml selects the command.
# It uses the portable SQLite mode and contains no Microsoft ODBC driver.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --create-home app \
    && mkdir -p data \
    && chown app:app /app data
USER app

EXPOSE 8000 8501

CMD ["sh", "-c", "python scripts/init_db.py && exec python -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
