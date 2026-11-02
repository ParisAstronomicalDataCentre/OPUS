#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Unit tests for the managers of the jobs (uws_server/managers.py)
"""

import pytest

from uws_server import managers


class TestSLURMManager:

    @pytest.mark.parametrize(
        "base_url",
        [
            "https://opus.example.org/opus_server",  # behind nginx
            "https://opus.example.org",
            "http://opus.example.org:8082",  # port of the server, not of ssh
            "http://opus.example.org:8082/opus_server/",
        ],
    )
    def test_scp_address_of_the_server(self, monkeypatch, base_url):
        """Used by the jobs on the cluster (scp <address>:<file>): a / before the : would be read as a local path"""
        monkeypatch.setattr(managers.settings, "BASE_URL", base_url)
        monkeypatch.setattr(managers.settings, "LOCAL_USER", "opus")
        assert managers.SLURMManager().ssh_arg_uws == "opus@opus.example.org"
