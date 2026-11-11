#!/bin/sh
# Deploy (or roll back to) an athena release on the server:
#   scripts/deploy-athena.sh 0.2.0
# 1. backs up the database (athena-YYYY-MM-DD-pre-<version>.dump), if the stack runs,
# 2. checks out the release tag athena-v<version> (compose files, backup script),
# 3. sets ATHENA_VERSION in .env, pulls the images and restarts changed services.
# Migrations run when the worker starts. Details: docs/athena/deployment.md
set -eu

version="${1:-}"
case "$version" in
  [0-9]*.[0-9]*.[0-9]*) ;;
  *) echo "usage: $0 X.Y.Z (a released athena version, tag athena-vX.Y.Z)" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."

if [ ! -f .env ] || ! grep -q '^COMPOSE_FILE=.*docker-compose.prod.yml' .env; then
  echo "error: .env must set COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml" >&2
  exit 1
fi

if docker compose ps --status running --services 2>/dev/null | grep -qx athena-backup; then
  echo "backing up the database before the update"
  docker compose exec -T athena-backup sh /backup/backup.sh once "pre-$version"
fi

git fetch --quiet --tags origin
git -c advice.detachedHead=false checkout --quiet "athena-v$version"

if grep -q '^ATHENA_VERSION=' .env; then
  sed -i.bak "s/^ATHENA_VERSION=.*/ATHENA_VERSION=$version/" .env && rm -f .env.bak
else
  printf '\nATHENA_VERSION=%s\n' "$version" >> .env
fi

docker compose pull --quiet
docker compose up -d --remove-orphans
echo "athena $version deployed; check: docker compose ps"
