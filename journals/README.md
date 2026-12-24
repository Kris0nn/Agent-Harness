# Журналы двух прогонов (требование задания: «Журналы двух прогонов»)

Здесь лежат журналы `/var/log/agent/journal.jsonl` с двух эталонных прогонов
на учебном сервере:

- `service-failure.jsonl` — поломка сервиса (сценарий `app-port`: приложение
  слушает 8010, nginx проксирует на 8000 → сайт отдаёт 502, рестарт не помогает);
- `data-request.jsonl` — просьба по данным («удали тестовых пользователей и их
  заказы»): план с числом записей и примерами, одобрение, бэкап, выполнение,
  проверка verify-агентом.

## Как воспроизвести и снять

```bash
# 0) чистая лаба (журнал и база с нуля)
docker compose --profile lab down -v
docker network create target_net 2>/dev/null || true
docker compose --profile lab up -d --build

# 1) Прогон 1: поломка сервиса
scripts/break_server.sh app-port
TID=$(docker compose exec -T agent ask "сайт не открывается")
docker compose exec agent status $TID          # читаем план
docker compose exec agent approve $TID         # одобряем как дежурный
# ... следим: docker compose exec agent status $TID
# ждём state=done, затем:
docker compose exec agent cat /var/log/agent/journal.jsonl > journals/service-failure.jsonl

# 2) Прогон 2: просьба по данным (база уже снова целая — поломка из прогона 1 исправлена)
TID=$(docker compose exec -T agent ask "удали тестовых пользователей и их заказы")
docker compose exec agent status $TID
docker compose exec agent approve $TID
# ждём state=done
docker compose exec agent cat /var/log/agent/journal.jsonl > journals/data-request.jsonl
```

Примечания:
- журнал накапливается; перед вторым прогоном можно очистить:
  `docker compose exec agent sh -c '> /var/log/agent/journal.jsonl'` (или
  перезалить лабу через `down -v`);
- расход токенов прогона: `docker compose exec agent tokens`.
- если у агента в процессе прогона вопрос — ответить:
  `docker compose exec agent reply $TID "<текст>"`.
