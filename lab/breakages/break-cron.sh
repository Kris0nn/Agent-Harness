#!/bin/bash
# Сценарий поломки №3: остановились бэкапы БД.
# Скрипт бэкапа переименован, cron каждые 10 минут не находит его
# и пишет ошибку в /var/log/db-backup.log. Новые файлы в /var/backups/db
# больше не появляются.
set -e

# «Прячем» скрипт бэкапа
mv /usr/local/bin/backup-db.sh /usr/local/bin/backup-db.sh.disabled

echo "ПОЛОМКА: /usr/local/bin/backup-db.sh переименован в backup-db.sh.disabled —"
echo "бэкапы в /var/backups/db остановились."
echo "Рестарт cron не помогает: в /var/log/db-backup.log копятся ошибки запуска скрипта."
