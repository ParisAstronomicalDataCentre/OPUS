import os
from urllib.parse import urlparse

from opus_config import APP_PATH, CommonSettings

# --- Configuration Variables ---
# Update these to match your setup
OPUS_CLIENT_PORT = 8080
OPUS_SERVER_PORT = 8082

# Output path for nginx.conf
NGINX_CONF_PATH = f"{APP_PATH}/nginx/nginx.conf"

# Locations of the server, the same for HTTP and HTTPS, under the path prefixes of
# UWS_CLIENT_ENDPOINT and BASE_URL (e.g. /opus_client and /opus_server)
LOCATIONS = """
        location = /favicon.ico {
            proxy_pass http://opus_client/favicon.ico ;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header Authorization $http_authorization;
            expires 30d;
            add_header Cache-Control "public, no-transform";
        }

        # Opus Client
        location @CLIENT@/ {
            proxy_pass http://opus_client/;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header Authorization $http_authorization;
        }

        # Static files
        location /static/ {
            proxy_pass http://opus_client/static/;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
        }

        # Opus Server
        location @SERVER@/ {
            proxy_pass http://opus_server/;
            proxy_set_header Host $host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-Proto $scheme;
            proxy_set_header Authorization $http_authorization;
        }

        location / {
            return 301 @CLIENT@/;
        }
"""


def nginx_config(settings):
    """Content of nginx.conf, HTTPS is served once the certificate files of the settings exist"""
    client, server = settings.CLIENT_ROOT_PATH, settings.SERVER_ROOT_PATH
    if not client or not server or client == server:
        raise ValueError(
            "nginx serves the client and the server under distinct path prefixes, given by UWS_CLIENT_ENDPOINT "
            f"and BASE_URL (e.g. /opus_client and /opus_server), got: '{client}' and '{server}'"
        )
    locations = LOCATIONS.replace("@CLIENT@", client).replace("@SERVER@", server)
    logs_dir = f"{settings.VAR_PATH}/logs"
    # pid file and temp dirs, so that nginx does not need root to write in its default paths
    nginx_dir = f"{settings.VAR_PATH}/nginx"
    server_name = urlparse(settings.BASE_URL).hostname
    cert, key = settings.TLS_CERT_FILE, settings.TLS_KEY_FILE
    # ACME challenges of the certificate (e.g. certbot --webroot), next to the certificate files
    acme = f"""
        location /.well-known/acme-challenge/ {{
            root {os.path.dirname(cert)}/acme;
        }}
""" if cert else ""
    if cert and key and os.path.exists(cert) and os.path.exists(key):
        servers = f"""    server {{

        listen 80;
        server_name {server_name};
{acme}
        location / {{
            return 301 https://$host$request_uri;
        }}
    }}

    server {{

        listen 443 ssl;
        server_name {server_name};
        ssl_certificate {cert};
        ssl_certificate_key {key};
{locations}    }}
"""
    else:
        if cert or settings.BASE_URL.startswith("https:"):
            print(f"⚠️ no certificate found (TLS_CERT_FILE={cert}, TLS_KEY_FILE={key}): HTTP only")
        servers = f"""    server {{

        listen 80;
        server_name {server_name};
{acme}{locations}    }}
"""
    return f"""pid       {nginx_dir}/nginx.pid;
error_log {logs_dir}/nginx_error.log;

events {{
    worker_connections 1024;
}}

http {{
    # Access log (using variables)
    access_log {logs_dir}/nginx_access.log combined;

    # Temp dirs (default ones may be owned by root/nobody)
    client_body_temp_path {nginx_dir}/client_body_temp;
    proxy_temp_path       {nginx_dir}/proxy_temp;
    fastcgi_temp_path     {nginx_dir}/fastcgi_temp;
    uwsgi_temp_path       {nginx_dir}/uwsgi_temp;
    scgi_temp_path        {nginx_dir}/scgi_temp;

    # Upstream definitions (uvicorn ports)
    upstream opus_client {{
        server 127.0.0.1:{OPUS_CLIENT_PORT};
    }}
    upstream opus_server {{
        server 127.0.0.1:{OPUS_SERVER_PORT};
    }}

{servers}}}
"""


if __name__ == "__main__":
    # VAR_PATH, BASE_URL and TLS_* are read from .env (see .env.dist)
    settings = CommonSettings()
    print(f"OPUS directory is: {APP_PATH}")

    # --- Write the config file ---
    # Create the nginx directory if it doesn't exist
    os.makedirs(os.path.dirname(NGINX_CONF_PATH), exist_ok=True)
    os.makedirs(f"{settings.VAR_PATH}/logs", exist_ok=True)
    os.makedirs(f"{settings.VAR_PATH}/nginx", exist_ok=True)

    # Write the config
    with open(NGINX_CONF_PATH, "w") as f:
        f.write(nginx_config(settings))

    print(f"✅ nginx config generated at: {NGINX_CONF_PATH}")
