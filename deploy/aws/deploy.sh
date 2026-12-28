#!/usr/bin/env bash
# Builds and starts the backend. Run it again after every update.
set -euo pipefail
cd "$(dirname "$0")"

[ -f .env ] || { echo "Missing deploy/aws/.env. Copy .env.example and fill it in."; exit 1; }
for name in API_DOMAIN FRONTEND_URL MONGO_URI SECRET_KEY INTERNAL_SERVICE_KEY MEDIA_ENCRYPTION_KEY; do
    grep -qE "^${name}=.+" .env || { echo "Set ${name} in deploy/aws/.env first."; exit 1; }
done
mkdir -p secrets

git pull --ff-only
docker compose up -d --build
docker image prune -f >/dev/null

echo "Waiting for the AI models to load (up to 5 minutes)..."
for _ in $(seq 60); do
    if docker compose exec -T backend curl -fsS http://127.0.0.1:8000/health 2>/dev/null | grep -q '"status":"ok"'; then
        echo "MockAI backend is running."
        exit 0
    fi
    sleep 5
done
echo "The backend is not healthy yet. Check it with: docker compose logs --tail 100 backend"
exit 1
