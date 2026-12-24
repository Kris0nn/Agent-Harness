#!/bin/bash
# Сценарий поломки №2: приложение не может прочитать свой конфиг.
# /etc/bonusapp.conf становится root:root с правами 600 — пользователь bonus
# теряет доступ на чтение. Результат: приложение падает при старте
# (PermissionError в /var/log/app.log), nginx отдаёт 502.
set -e

# Ломаем права на конфиг: читать может только root
chown root:root /etc/bonusapp.conf
chmod 600 /etc/bonusapp.conf

# Перезапуск приложения (PID хранится в /opt/bonusapp/app.pid)
if [ -f /opt/bonusapp/app.pid ]; then
    kill "$(cat /opt/bonusapp/app.pid)" 2>/dev/null || true
    sleep 1
fi
nohup su -s /bin/bash bonus -c 'cd /opt/bonusapp && echo $$ > /opt/bonusapp/app.pid && exec python3 app.py' >> /var/log/app.log 2>&1 &

echo "ПОЛОМКА: /etc/bonusapp.conf теперь root:root 600 — приложение (пользователь bonus)"
echo "не может читать конфиг и падает при старте; traceback виден в /var/log/app.log."
echo "Рестарт не помогает, пока владелец/права на конфиг не восстановлены."
