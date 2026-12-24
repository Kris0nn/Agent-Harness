#!/bin/bash
# Бэкап базы app учебного сервера. Запускается из cron (/etc/cron.d/db-backup)
# от пользователя postgres: peer-аутентификация по unix-сокету работает без пароля.
# Схема: pg_dump app | gzip -> /var/backups/db/app-ГГГГММДД-ЧЧММ.sql.gz,
# старше 7 дней — удаляются. Последняя строка — запись в журнал бэкапов.
set -euo pipefail

# Каталог для бэкапов (владелец postgres, см. Dockerfile)
mkdir -p /var/backups/db

# Имя файла с датой и временем
OUT=/var/backups/db/app-$(date +%Y%m%d-%H%M).sql.gz

# Дамп базы app (подключение по unix-сокету, роль текущего пользователя) и сжатие
pg_dump app | gzip > "$OUT"

# Ротация: удаляем бэкапы старше 7 дней
find /var/backups/db -name 'app-*.sql.gz' -mtime +7 -delete

# Строка в /var/log/db-backup.log об успешном бэкапе
echo "$(date -Is) ok $OUT"
