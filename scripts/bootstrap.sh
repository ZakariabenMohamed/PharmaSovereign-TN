#!/usr/bin/env bash
# Container entrypoint of the `app` service: migrate -> seed -> deploy contract -> gRPC server -> Django API.
set -euo pipefail
cd /app
python backend/manage.py migrate --noinput
python backend/manage.py seed_track2
python scripts/deploy_contract.py
python grpc_service/server.py &
exec python backend/manage.py runserver 0.0.0.0:8000
