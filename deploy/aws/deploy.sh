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

# A full build needs about 14 GB. A code-only update reuses the cached packages
# and needs far less. The record of the last build says which one this is.
backend=../../backend
record="$HOME/.mockai-last-build"
packages=$(cat "$backend/Dockerfile.aws" "$backend"/requirements*.txt | sha256sum | cut -d' ' -f1)
if [ "$(cat "$record" 2>/dev/null)" = "$packages" ] && ! docker system df --format '{{.Type}} {{.TotalCount}}' | grep -qx 'Build Cache 0'; then
    need=6
else
    need=16
fi
free=$(df --output=avail -BG / | tail -1 | tr -dc '0-9')
echo "Disk: ${free} GB free, ${need} GB needed."
if [ "$free" -lt "$need" ]; then
    echo "Removing the old version first. The backend is offline until the build finishes (about 10 minutes)."
    docker compose rm -sf backend
    docker image rm -f mockai-backend >/dev/null 2>&1 || true
    docker builder prune -af >/dev/null
fi

rm -f "$record"
if ! docker compose build backend; then
    docker builder prune -af >/dev/null
    echo "The build failed. Fix the error above and run this script again."
    exit 1
fi
echo "$packages" > "$record"

docker compose up -d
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
