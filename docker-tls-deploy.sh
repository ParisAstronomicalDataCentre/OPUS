#!/bin/bash
# Install a certificate for HTTPS in the OPUS container, without stopping the jobs (see docs/install.md).
# Deploy hook of certbot, which gives the directory of the certificate in RENEWED_LINEAGE, or by hand:
#     sudo RENEWED_LINEAGE=<directory with fullchain.pem and privkey.pem> ./docker-tls-deploy.sh
set -e
cd "$(dirname "$0")"
install -m 644 "$RENEWED_LINEAGE/fullchain.pem" tls/fullchain.pem
install -m 600 "$RENEWED_LINEAGE/privkey.pem" tls/privkey.pem
docker compose exec -T opus-app sh -c \
    'uv run --no-sync python generate_nginx_config.py && nginx -c "$PWD/nginx/nginx.conf" -s reload'
