#!/usr/bin/env bash
# Deploy one image tag to a deploy folder: wait for running papers, keep the current images as the
# rollback point, pull, start, wait until healthy.
# Usage: deploy.sh <deploy_dir> <ui_port> <image_tag>
set -euo pipefail

DIR=$1; PORT=$2; TAG=$3
REG=${BSP_REGISTRY:-rejuvebio}
WAIT_RUNS_MIN=${WAIT_RUNS_MIN:-60}      # how long to wait for running papers to finish
HEALTH_MIN=${HEALTH_MIN:-15}            # how long to wait for the new stack to be healthy
HERE=$(cd "$(dirname "$0")" && pwd)

mkdir -p "$DIR"
cp "$HERE/docker-compose.deploy.yml" "$DIR/docker-compose.yml"
cd "$DIR"
PROJECT=$(basename "$DIR")
export BSP_PORT=$PORT BSP_REGISTRY=$REG
compose() { docker compose -p "$PROJECT" "$@"; }

if [[ ! -f .env ]]; then
  echo "[ERROR] $DIR/.env is missing (LLM servers, keys); create it once by hand"; exit 1
fi
mkdir -p data hf-cache

# 1. Do not cut a running paper: wait until the API reports no active runs
if curl -sf "http://127.0.0.1:$PORT/api/status" > /dev/null; then
  for i in $(seq 1 $((WAIT_RUNS_MIN * 2))); do
    ACTIVE=$(curl -sf "http://127.0.0.1:$PORT/api/status" | python3 -c "import sys,json; print(json.load(sys.stdin).get('active_runs',0))" || echo 0)
    [[ "$ACTIVE" == "0" ]] && break
    [[ $i == $((WAIT_RUNS_MIN * 2)) ]] && { echo "[ERROR] $ACTIVE run(s) still active after $WAIT_RUNS_MIN min; deploy stopped"; exit 1; }
    echo "Waiting: $ACTIVE active run(s)"; sleep 30
  done
fi

# 2. Rollback point: the images now running, tagged <project>-rollback (one only, the older one is replaced)
for SVC in api frontend; do
  CID=$(compose ps -q $SVC 2>/dev/null || true)
  if [[ -n "$CID" ]]; then
    IMG=$(docker inspect -f '{{.Image}}' "$CID")
    REPO=$([[ $SVC == api ]] && echo backend || echo frontend)
    docker tag "$IMG" "$REG/bio-semantic-parser-$REPO:$PROJECT-rollback"
    echo "Rollback point for $SVC: $IMG"
  fi
done

# 3. First deploy: config/ comes from the image; later deploys keep the server's own config
export BSP_TAG=$TAG
[[ "${BSP_PULL:-1}" == 1 ]] && compose pull
if [[ ! -d config ]]; then
  docker run --rm --entrypoint tar "$REG/bio-semantic-parser-backend:$TAG" -C /app -c config | tar -x
fi

# 4. Start and wait until healthy
compose up -d --remove-orphans
for i in $(seq 1 $((HEALTH_MIN * 6))); do
  if curl -sf "http://127.0.0.1:$PORT/api/status" | grep -q '"status":"running"'; then
    echo "$TAG" > .deployed_tag
    echo "[SUCCESS] $PROJECT healthy on 127.0.0.1:$PORT with tag $TAG"
    compose ps
    docker image prune -f > /dev/null
    exit 0
  fi
  sleep 10
done
echo "[ERROR] $PROJECT not healthy after $HEALTH_MIN min"
compose logs --tail 150 api
exit 1
