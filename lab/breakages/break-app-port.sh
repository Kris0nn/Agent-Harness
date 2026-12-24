#!/bin/bash
# Сценарий поломки №1: приложение уходит на другой порт.
# Меняем PORT в /etc/bonusapp.conf с 8000 на 8010 и перезапускаем приложение.
# Результат: nginx проксирует на 8000, где никто не слушает => сайт 502.
set -e

# Правим порт приложения в конфиге
sed -i 's/^PORT = 8000/PORT = 8010/' /etc/bonusapp.conf

# Перезапуск приложения (PID хранится в /opt/bonusapp/app.pid)
if [ -f /opt/bonusapp/app.pid ]; then
    kill "$(cat /opt/bonusapp/app.pid)" 2>/dev/null || true
    sleep 1
fi
nohup su -s /bin/bash bonus -c 'cd /opt/bonusapp && echo $$ > /opt/bonusapp/app.pid && exec python3 app.py' >> /var/log/app.log 2>&1 &

echo "ПОЛОМКА: приложение слушает 8010, nginx проксирует на 8000 => сайт отдаёт 502."
echo "Рестарт приложения не помогает: порт берётся из /etc/bonusapp.conf (там теперь PORT = 8010)."
