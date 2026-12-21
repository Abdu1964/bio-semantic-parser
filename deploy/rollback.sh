#!/usr/bin/env bash
# Go back to the images that ran before the last deploy (<project>-rollback tags).
# Usage: rollback.sh <deploy_dir> <ui_port>
set -euo pipefail

DIR=$1; PORT=$2
REG=${BSP_REGISTRY:-rejuvebio}
cd "$DIR"
PROJECT=$(basename "$DIR")
TAG="$PROJECT-rollback"

for REPO in backend frontend; do
  docker image inspect "$REG/bio-semantic-parser-$REPO:$TAG" > /dev/null 2>&1 \
    || { echo "[ERROR] no rollback image $REG/bio-semantic-parser-$REPO:$TAG"; exit 1; }
done

echo "Rolling back $PROJECT from $(cat .deployed_tag 2>/dev/null || echo unknown)"
BSP_TAG=$TAG BSP_PORT=$PORT BSP_REGISTRY=$REG docker compose -p "$PROJECT" up -d --pull never
for i in $(seq 1 90); do
  if curl -sf "http://127.0.0.1:$PORT/api/status" | grep -q '"status":"running"'; then
    echo "$TAG" > .deployed_tag
    echo "[SUCCESS] $PROJECT rolled back and healthy"; exit 0
  fi
  sleep 10
done
echo "[ERROR] $PROJECT not healthy after rollback"; exit 1
