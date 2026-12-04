#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Unit tests for the generation of nginx.conf (generate_nginx_config.py), with or without HTTPS
"""

import importlib.util
import os

import pytest

from opus_config import APP_PATH, CommonSettings

spec = importlib.util.spec_from_file_location("generate_nginx_config", os.path.join(APP_PATH, "generate_nginx_config.py"))
generate_nginx_config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate_nginx_config)


@pytest.fixture
def tls_files(tmp_path):
    cert, key = tmp_path / "fullchain.pem", tmp_path / "privkey.pem"
    return cert, key


def config(cert="", key="", client="https://opus.example.org/opus_client"):
    return generate_nginx_config.nginx_config(CommonSettings(
        BASE_URL="https://opus.example.org/opus_server", UWS_CLIENT_ENDPOINT=client,
        VAR_PATH="/var/opt/opus", TLS_CERT_FILE=str(cert), TLS_KEY_FILE=str(key),
    ))


def test_http_only_without_certificate():
    conf = config()
    assert "server_name opus.example.org;" in conf
    assert "listen 443" not in conf
    assert "acme-challenge" not in conf
    assert "location /opus_client/" in conf


def test_http_with_acme_until_certificate_exists(tls_files):
    cert, key = tls_files
    conf = config(cert, key)
    assert "listen 443" not in conf
    assert f"root {cert.parent}/acme;" in conf
    assert "location /opus_client/" in conf  # the bootstrap state still serves OPUS


def test_https_once_certificate_exists(tls_files):
    cert, key = tls_files
    cert.touch()
    key.touch()
    conf = config(cert, key)
    http, https = conf.split("listen 443 ssl;")
    # port 80: only the ACME challenges and the redirection
    assert "listen 80;" in http
    assert f"root {cert.parent}/acme;" in http
    assert "return 301 https://$host$request_uri;" in http
    assert "location /opus_client/" not in http
    # port 443: OPUS
    assert f"ssl_certificate {cert};" in https
    assert f"ssl_certificate_key {key};" in https
    assert "location /opus_client/" in https
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in https


def test_locations_from_settings():
    """The path prefixes come from UWS_CLIENT_ENDPOINT (a URL or a path) and BASE_URL"""
    conf = config(client="/client")
    assert "location /client/ {" in conf
    assert "return 301 /client/;" in conf
    assert "location /opus_server/ {" in conf
    assert "opus_client/ {" not in conf


def test_locations_need_prefixes():
    with pytest.raises(ValueError, match="distinct path prefixes"):
        config(client="http://localhost:8080")
