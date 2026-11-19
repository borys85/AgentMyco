FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Зависимости отдельно от кода — слой кэшируется при сборке.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --upgrade pip && pip install -e .

COPY . .

# Каталог для SQLite создаётся в образе заранее и принадлежит appuser: именованный
# том api_data наследует владельца и права этой папки при первом монтировании.
# Без этого Docker создаёт точку монтирования от root, и приложение под appuser
# падает с "unable to open database file" (restart: unless-stopped превращает
# это в бесконечный цикл перезапусков).
RUN mkdir -p /app/data \
    && useradd --create-home appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://localhost:8000/health', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "agentmyco.main:app", "--host", "0.0.0.0", "--port", "8000"]
