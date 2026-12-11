#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Unit tests for the managers of the jobs (uws_server/managers.py)
"""

import os
import shutil
import stat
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
        """uploads: {path on the server: name in the workdir}"""
        self.jdl = FakeJDL(jdl_path)
        self.uploads = uploads

    def parameters_to_bash(self, get_files=False):
        params = f'p="{" ".join(self.uploads.values())}"'
        files = {"path": list(self.uploads), "name": list(self.uploads.values())}
        return params, {**files, "url": ["https://example.org/data.fits"]}


class TestSLURMManager:

    @pytest.fixture
    def commands(self, monkeypatch, tmp_path):
        """Commands sent to the cluster (ssh, scp), with the content of the files sent"""
        monkeypatch.setattr(managers.settings, "SLURM_URL", "cluster.example.org")
        monkeypatch.setattr(managers.settings, "SLURM_USER", "opus")
        monkeypatch.setattr(managers.settings, "SLURM_JOBDATA_PATH", "/data/jobdata")
        monkeypatch.setattr(type(managers.settings), "TEMP_PATH", property(lambda self: str(tmp_path / "temp")))
        monkeypatch.setattr(managers.settings, "SLURM_KEYGEN", True)
        monkeypatch.setattr(managers, "ensure_ssh_key", lambda: "/var/opus/ssh/id_ed25519")
        sent = []

        def check_output(cmd, **kwargs):
            sent.append({"cmd": cmd, "files": {
                os.path.basename(f): Path(f).read_text() for f in cmd[1:-1] if os.path.isfile(f)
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
        # two files with the same name (e.g. results of two jobs), with unique names in the workdir
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        (tmp_path / "a" / "out.txt").write_text("a")
        (tmp_path / "b" / "out.txt").write_text("b")
        job = FakeJob(str(jdl), {
            str(upload): "input_my file.txt",
            str(tmp_path / "a" / "out.txt"): "input_out.txt",
            str(tmp_path / "b" / "out.txt"): "input_out_1.txt",
        })
        assert managers.SLURMManager().start(job) == "1234"
        # all the commands use the key of OPUS (options removed below)
        opts = managers.ssh_options()
        assert opts[:2] == ["-i", "/var/opus/ssh/id_ed25519"] and "BatchMode=yes" in opts
        for c in commands:
            assert c["cmd"][1:1 + len(opts)] == opts
        cmds = [[c["cmd"][0], *c["cmd"][1 + len(opts):]] for c in commands]
        assert cmds[0] == ["ssh", "opus@cluster.example.org", "mkdir -p /data/jobdata/job-1/uploads"]
        # parameters, job definition and sbatch file to jobdata
        assert cmds[1][-1] == "opus@cluster.example.org:/data/jobdata/job-1/"
        assert set(commands[1]["files"]) == {"parameters.sh", "test_job.json", "sbatch.sh"}
        # uploaded input files to jobdata/uploads
        # input files to jobdata/uploads, with their name in the workdir
        assert cmds[2][:2] == ["scp", "-p"]
        assert cmds[2][-1] == "opus@cluster.example.org:/data/jobdata/job-1/uploads/"
        assert commands[2]["files"] == {"input_my file.txt": "data", "input_out.txt": "a", "input_out_1.txt": "b"}
        assert cmds[3] == ["ssh", "opus@cluster.example.org", "sbatch /data/jobdata/job-1/sbatch.sh"]
        # the job copies the inputs to its workdir, and only downloads the URIs: no scp from the server
        sbatch = commands[1]["files"]["sbatch.sh"]
        assert "cp -p $jd/uploads/'input_my file.txt' $wd/'input_my file.txt'" in sbatch
        assert "cp -p $jd/uploads/input_out_1.txt $wd/input_out_1.txt" in sbatch
        assert "curl -OJ https://example.org/data.fits" in sbatch
        assert "scp" not in sbatch
        assert not (tmp_path / "temp" / "job-1_slurm").exists()  # temporary files removed

    def test_start_without_uploads(self, commands, tmp_path):
        jdl = tmp_path / "test_job.json"
        jdl.write_text("{}")
        managers.SLURMManager().start(FakeJob(str(jdl), {}))
        assert [c["cmd"][0] for c in commands] == ["ssh", "scp", "ssh"]


class TestSSHKey:
    """SSH key of OPUS for the SLURM manager, in SLURM_SSH_PATH (no home directory needed)"""

    @pytest.fixture
    def ssh_path(self, monkeypatch, tmp_path):
        path = tmp_path / "ssh"
        monkeypatch.setattr(type(managers.settings), "SLURM_SSH_PATH", property(lambda self: str(path)))
        return path

    @pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen not installed")
    def test_created_once(self, ssh_path, caplog):
        key = managers.ensure_ssh_key()
        assert key == str(ssh_path / "id_ed25519")
        assert stat.S_IMODE(os.stat(ssh_path).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
        public_key = managers.ssh_public_key()
        assert public_key.startswith("ssh-ed25519 ")
        # the key is not logged
        assert public_key.split()[1] not in caplog.text and "authorized_keys" in caplog.text
        # never overwritten
        managers.ensure_ssh_key()
        assert managers.ssh_public_key() == public_key

    def test_no_key(self, ssh_path):
        assert managers.ssh_public_key() is None

    def test_options_without_keygen(self, ssh_path, monkeypatch):
        """Default: key of the account running OPUS (~/.ssh), no key created"""
        monkeypatch.setattr(managers.settings, "SLURM_KEYGEN", False)
        assert managers.ssh_options() == ["-o", "BatchMode=yes"]
        assert not ssh_path.exists()

    def test_options(self, ssh_path, monkeypatch):
        monkeypatch.setattr(managers.settings, "SLURM_KEYGEN", True)
        monkeypatch.setattr(managers, "ensure_ssh_key", lambda: str(ssh_path / "id_ed25519"))
        opts = managers.ssh_options()
        assert f"UserKnownHostsFile={ssh_path}/known_hosts" in opts and "-F" not in opts
        monkeypatch.setattr(managers.settings, "SLURM_SSH_CONFIG", "/etc/opus/ssh_config")
        assert managers.ssh_options()[:2] == ["-F", "/etc/opus/ssh_config"]
