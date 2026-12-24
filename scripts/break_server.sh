#!/usr/bin/env bash
# Поломка учебного сервера выбранным сценарием (выполняется на хосте).
# Использование: scripts/break_server.sh <scenario>
# Сценарии: app-port | app-perms | cron | nginx-conf | health
set -euo pipefail

cd "$(dirname "$0")/.."

SCENARIO="${1:-help}"

case "$SCENARIO" in
  app-port)
    echo "[break] Приложение будет слушать 8010, nginx проксирует на 8000 -> 502"
    docker compose exec target bash /opt/lab/breakages/break-app-port.sh
    ;;
  app-perms)
    echo "[break] Приложение не сможет читать /etc/bonusapp.conf и будет падать при старте"
    docker compose exec target bash /opt/lab/breakages/break-app-perms.sh
    ;;
  cron)
    echo "[break] Бэкапы БД остановятся (скрипт перенесён в .disabled)"
    docker compose exec target bash /opt/lab/breakages/break-cron.sh
    ;;
  nginx-conf)
    echo "[break] nginx будет проксировать на 8002 (приложение на 8000) -> 502 при живом приложении"
    docker compose exec target bash /opt/lab/breakages/break-nginx-conf.sh
    ;;
  health)
    docker compose exec target curl -sk https://127.0.0.1/health
    echo
    ;;
  *)
    cat <<'USAGE'
Использование: scripts/break_server.sh <scenario>

Сценарии (см. lab/scenarios.md):
  app-port     конфликт порта приложения и nginx (рестарт службы не помогает)
  app-perms    приложение теряет доступ к конфигу (права)
  cron         останавливаются бэкапы БД (ловится watcher'ом)
  nginx-conf   неверный proxy_pass в nginx
  health       проверка живости лабы (не поломка)
USAGE
    exit 1
    ;;
esac
