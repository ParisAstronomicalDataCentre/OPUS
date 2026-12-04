#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Unit tests for the managers of the jobs (uws_server/managers.py)
"""

import os
from pathlib import Path

import pytest

from uws_server import managers


class FakeJDL:
    content = {"generated": {}}

    def __init__(self, path):
        self.path = path

    def _get_filename(self, jobname):
        return self.path


class FakeJob:
    jobid = "job-1"
    jobname = "test_job"
    execution_duration = 60
    parameters = {}

    def __init__(self, jdl_path, uploads):
        self.jdl = FakeJDL(jdl_path)
        self.uploads = uploads

    def parameters_to_bash(self, get_files=False):
        params = "\n".join(f'p{i}="input_{os.path.basename(f)}"' for i, f in enumerate(self.uploads))
        return params, {"path": self.uploads, "url": ["https://example.org/data.fits"]}


class TestSLURMManager:

    @pytest.fixture
    def commands(self, monkeypatch, tmp_path):
        """Commands sent to the cluster (ssh, scp), with the content of the files sent"""
        monkeypatch.setattr(managers.settings, "SLURM_URL", "cluster.example.org")
        monkeypatch.setattr(managers.settings, "SLURM_USER", "opus")
        monkeypatch.setattr(managers.settings, "SLURM_JOBDATA_PATH", "/data/jobdata")
        monkeypatch.setattr(type(managers.settings), "TEMP_PATH", property(lambda self: str(tmp_path / "temp")))
        sent = []

        def check_output(cmd, **kwargs):
            sent.append({"cmd": cmd, "files": {
                os.path.basename(f): Path(f).read_text() for f in cmd[2:-1]
            } if cmd[0] == "scp" else {}})
            return "Submitted batch job 1234\n" if "sbatch" in cmd[-1] else ""

        monkeypatch.setattr(managers.sp, "check_output", check_output)
        return sent

    def test_start_sends_the_files(self, commands, tmp_path):
        """The server sends the files of the job: the cluster does not connect to the server"""
        jdl = tmp_path / "test_job.json"
        jdl.write_text("{}")
        upload = tmp_path / "my file.txt"
        upload.write_text("data")
        job = FakeJob(str(jdl), [str(upload)])
        assert managers.SLURMManager().start(job) == "1234"
        cmds = [c["cmd"] for c in commands]
        assert cmds[0] == ["ssh", "opus@cluster.example.org", "mkdir -p /data/jobdata/job-1/uploads"]
        # parameters, job definition and sbatch file to jobdata
        assert cmds[1][-1] == "opus@cluster.example.org:/data/jobdata/job-1/"
        assert set(commands[1]["files"]) == {"parameters.sh", "test_job.json", "sbatch.sh"}
        # uploaded input files to jobdata/uploads
        assert cmds[2] == ["scp", "-p", str(upload), "opus@cluster.example.org:/data/jobdata/job-1/uploads/"]
        assert cmds[3] == ["ssh", "opus@cluster.example.org", "sbatch /data/jobdata/job-1/sbatch.sh"]
        # the job copies the inputs to its workdir, and only downloads the URIs: no scp from the server
        sbatch = commands[1]["files"]["sbatch.sh"]
        assert "cp -p $jd/uploads/'my file.txt' $wd/'input_my file.txt'" in sbatch
        assert "curl -OJ https://example.org/data.fits" in sbatch
        assert "scp" not in sbatch
        assert not (tmp_path / "temp" / "job-1_slurm").exists()  # temporary files removed

    def test_start_without_uploads(self, commands, tmp_path):
        jdl = tmp_path / "test_job.json"
        jdl.write_text("{}")
        managers.SLURMManager().start(FakeJob(str(jdl), []))
        assert [c["cmd"][0] for c in commands] == ["ssh", "scp", "ssh"]
