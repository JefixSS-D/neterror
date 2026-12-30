#!/usr/bin/env bash
# однократная установка на Ubuntu/Debian VPS
set -euo pipefail
cd "$(dirname "$0")/.."

echo ">>> Установка Docker..."
apt-get update -qq
apt-get install -y -qq ca-certificates curl git
if ! command -v docker >/dev/null; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

if [ ! -f .env ]; then
  cp .env.example .env
  SECRET=$(python3 -c "import secrets;print(secrets.token_hex(32))")
  sed -i "s|LICENSE_SECRET=.*|LICENSE_SECRET=${SECRET}|" .env
  echo ">>> Создан .env со случайным LICENSE_SECRET. Заполни CF_ACCOUNT_ID / CF_API_TOKEN / BOT_TOKEN / TUNNEL_TOKEN"
fi

echo ">>> Запуск..."
docker compose -f deploy/docker-compose.yml up -d --build
echo ">>> Готово. Проверка: curl http://127.0.0.1:8000/health"
