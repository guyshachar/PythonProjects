#!/bin/bash
# Deploys the CheerApp API to the shared RefereeX EC2 swarm host (ssh alias ec2-guy).
#   ./deploy.sh
# Builds an arm64 image locally, ships it over ssh (docker save | docker load - no registry, so the
# image is never published anywhere), then `docker stack deploy`s backend/docker-compose.prod.yml as
# cheerapp_prod_stack. The API runs `alembic upgrade head` on start.
# Public URL: https://api-cheerapp.refereex.com (shared Cloudflare tunnel route, set up once).
set -euo pipefail
SSH_HOST="${SSH_HOST:-ec2-guy}"
REMOTE_DIR="cheerApp"
STACK="cheerapp_prod_stack"
IMAGE="cheerapp-api:prod"
cd "$(dirname "${BASH_SOURCE[0]}")"

echo "[***] Building $IMAGE (linux/arm64)"
docker buildx build --platform linux/arm64 -f backend/Dockerfile -t "$IMAGE" --load .

echo "[***] Shipping image to $SSH_HOST"
docker save "$IMAGE" | gzip | ssh "$SSH_HOST" "gunzip | docker load"

echo "[***] Deploying stack $STACK"
# Server-side secrets file: generated values are added once; WhatsApp settings are filled in by hand.
ssh "$SSH_HOST" "mkdir -p ~/$REMOTE_DIR && cd ~/$REMOTE_DIR && umask 077 && touch cheerapp.env && \
  (grep -q '^CHEERAPP_DB_PASSWORD=' cheerapp.env || echo CHEERAPP_DB_PASSWORD=\$(openssl rand -hex 24) >> cheerapp.env) && \
  (grep -q '^CHEERAPP_JWT_SECRET=' cheerapp.env || echo CHEERAPP_JWT_SECRET=\$(openssl rand -hex 32) >> cheerapp.env)"
scp -q backend/docker-compose.prod.yml "$SSH_HOST:$REMOTE_DIR/docker-compose.prod.yml"
ssh "$SSH_HOST" "cd ~/$REMOTE_DIR && set -a && . ./cheerapp.env && set +a && docker stack deploy -c docker-compose.prod.yml $STACK && docker service update --force --quiet ${STACK}_api"

echo "[***] Done. Check: curl https://api-cheerapp.refereex.com/time"
