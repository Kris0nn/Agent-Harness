# Образ контейнера agent: харнесс агентов (свой цикл поверх DeepSeek API),
# тестовый вход (CLI ask/status/approve/reject/reply) и веб-канал на FastAPI.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Агенты работают НЕ от root (требование задания).
# /keys и /lab_keys существуют в образе и принадлежат agent (uid 10001):
# при первом монтировании named volume наследует владельца каталога образа,
# поэтому keygen (USER agent) может записать туда ключи.
RUN useradd -u 10001 -m -s /usr/sbin/nologin agent \
 && mkdir -p /data /memory /var/log/agent /keys /lab_keys /app \
 && chown -R agent:agent /data /memory /var/log/agent /keys /lab_keys

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ /app/app/

# Тестовый вход по контракту: docker compose exec agent ask "..."
# (docker exec вызывает команду напрямую, минуя ENTRYPOINT, поэтому
# команды должны быть исполнимыми файлами на PATH).
RUN set -eu; \
    for c in ask status approve reject reply tokens; do \
      printf '#!/bin/sh\nexec python3 -m app.main "$@"\n' > "/usr/local/bin/$c"; \
      chmod 0755 "/usr/local/bin/$c"; \
    done \
 && chown -R agent:agent /app

USER agent

EXPOSE 8080

ENTRYPOINT ["python3", "-m", "app.main"]
CMD ["serve"]
