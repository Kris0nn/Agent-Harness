# Учебный сервер лаборатории (контейнер target): изображает обычный Linux-сервер.
# Внутри: Debian + sshd (пользователь ops, вход по ключу, sudo без пароля),
# nginx с HTTPS (самоподписанный сертификат), Flask-приложение «Портал бонусов»
# на PostgreSQL, cron-задача бэкапа БД.
#
# Секретов и ключей в образе НЕТ: SSH-ключ приходит volume-ом от keygen-сервиса
# (см. docker-compose.yml), TLS-сертификат генерируется в entrypoint.sh при старте.
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive
# Python не буферизует вывод — логи приложения сразу видны в /var/log/app.log
ENV PYTHONUNBUFFERED=1

# Все зависимости — одним слоем, без рекомендаций, с очисткой кэша apt.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      openssh-server sudo nginx postgresql python3 python3-flask python3-psycopg2 \
      cron openssl curl procps iproute2 less vim-tiny \
 && rm -rf /var/lib/apt/lists/*

# Пользователи:
#   ops   — рабочий аккаунт для агентов: вход по SSH-ключу, sudo без пароля;
#   bonus — системный пользователь приложения (без shell), под ним работает
#           Flask и роль БД bonus (права только SELECT).
RUN useradd -m -s /bin/bash ops \
 && useradd -m -s /usr/sbin/nologin bonus \
 && echo 'ops ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ops \
 && chmod 0440 /etc/sudoers.d/ops \
 && mkdir -p /opt/bonusapp /opt/lab /opt/lab/breakages /var/backups/db /etc/nginx/ssl \
 && chown postgres:postgres /var/backups/db \
 && chown bonus:bonus /opt/bonusapp

# Конфигурация и данные лаборатории
COPY setup/app.py /opt/bonusapp/app.py
COPY setup/bonusapp.conf /etc/bonusapp.conf
COPY setup/nginx-bonus.conf /etc/nginx/sites-available/bonus.conf
COPY setup/seed.sql /opt/lab/seed.sql
COPY setup/backup-db.sh /usr/local/bin/backup-db.sh
COPY setup/cron-db-backup /etc/cron.d/db-backup
COPY breakages/*.sh /opt/lab/breakages/
COPY entrypoint.sh /entrypoint.sh

# Включаем сайт bonus, убираем дефолтный сайт nginx; права на скрипты и cron-файл.
RUN ln -sf /etc/nginx/sites-available/bonus.conf /etc/nginx/sites-enabled/bonus.conf \
 && rm -f /etc/nginx/sites-enabled/default \
 && chmod 755 /usr/local/bin/backup-db.sh /entrypoint.sh /opt/lab/breakages/*.sh \
 && chmod 644 /etc/cron.d/db-backup

EXPOSE 22 80 443

ENTRYPOINT ["/entrypoint.sh"]
