#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Defines the Manager classes that defines the interfaces between the UWS server
and the job manager (e.g. SLURM)

Specific functions are expected for those classes:
* start
* abort
* delete
* get_status
* get_info
* get_jobdata
* cp_script
"""

import contextlib
import datetime as dt
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess as sp
import threading

import psutil
import requests

from .settings import PHASE_CONVERT, SLURM_PARAMETERS, logger, settings

# -------------
# Manager class


class Manager:
    """
    Manage job execution. This class defines required functions executed
    by the UWS server: start(), abort(), delete(), get_status(), get_info(),
    get_jobdata() and cp_script().
    """

    def __init__(self):
        # PATHs
        self.scripts_path = settings.SCRIPTS_PATH
        self.jobdata_path = settings.JOBDATA_PATH
        self.workdir_path = settings.LOCAL_WORKDIR_PATH
        self.results_path = settings.RESULTS_PATH

    # jobdata_path = '.'
    # scripts_path = '.'
    # workdir_path = '.'
    # results_path = '.'

    def _make_batch(self, job, jobid_var="$$", get_input_files=None):
        """Make batch file to run the job and signal status to the UWS server directly

        Returns:
            batch file content as a string
        """
        if get_input_files is None:
            get_input_files = []
        jd = f"{self.jobdata_path}/{job.jobid}"
        wd = f"{self.workdir_path}/{job.jobid}"
        rs = f"{self.results_path}/{job.jobid}"
        # Need JDL for results description
        if not job.jdl.content:
            job.jdl.read(job.jobname)
        # Create sbatch
        batch = [
            "### INIT",
            f"JOBID={jobid_var}",
            'echo "JOBID is $JOBID"',
            "timestamp() {",
            '    date +"%Y-%m-%dT%H:%M:%S"',
            "}",
            'echo "[`timestamp`] Initialize job"',
        ]
        # Error/Suspend/Term handler (send signals to server with curl)
        batch.extend(
            [
                #'set -e ',
                "job_event() {",
                '    if [ -z "$2" ]',
                "    then",
                "        curl -k -s -o $jd/job_curl_signal_$1.log"
                f' -d "jobid=$JOBID" -d "phase=$1" {settings.BASE_URL}/handler/job_event',
                "    else",
                '        echo "$1 $2"',
                "        curl -k -s -o $jd/job_curl_signal_$1.log"
                f' -d "jobid=$JOBID" -d "phase=$1" --data-urlencode "error_msg=$2" {settings.BASE_URL}/handler/job_event',
                "    fi",
                "}",
                "error_handler() {",
                '    if [ -z "$1" ]; then',
                '        msg="Error in ${BASH_SOURCE[1]##*/} running command: $BASH_COMMAND"',
                "    else",
                "        msg=$1",
                "    fi",
                "    touch $jd/job_error",
                '    echo "[`timestamp`] ERROR"',
                '    echo "$msg"',
                '    echo "Files in workdir:"',
                "    ls -lth | tail -n +2",
                '    echo "[`timestamp`] Copy results"',
                "    copy_results",
                '    job_event "ERROR" "$msg"',
                "    rm -rf $wd",
                "    trap - SIGHUP SIGINT SIGQUIT SIGTERM ERR EXIT",
                "    exit 1",
                "}",
                "term_handler() {",
                '    msg="Early termination in ${BASH_SOURCE[1]##*/} (signal $1 received)"',
                "    touch $jd/job_error",
                '    echo "[`timestamp`] ERROR"',
                '    echo "$msg"',
                '    echo "Files in workdir:"',
                "    ls -lth | tail -n +2",
                '    echo "[`timestamp`] Copy results"',
                "    copy_results",
                '    job_event "ERROR" "$msg"',
                "    rm -rf $wd",
                "    trap - SIGHUP SIGINT SIGQUIT SIGTERM ERR EXIT",
                "    exit 1",
                "}",
                "for sig in SIGHUP SIGINT SIGQUIT SIGTERM; do",
                '     trap "term_handler $sig" $sig',
                "done",
                # the job script may stop the job with exit (it is sourced): report the error
                "exit_handler() {",
                "    code=$?",
                '    if [ "$code" -ne 0 ]; then',
                '        error_handler "Job script exited with code $code"',
                "    fi",
                "}",
                'trap "error_handler" ERR',
                'trap "exit_handler" EXIT',
                #'trap "term_handler" SIGHUP SIGINT SIGQUIT SIGTERM',
            ]
        )
        # Function to copy results from wd to jd
        cp_results = [
            "copy_results() {",
            "    touch $jd/job_copy_results",
        ]
        for rname, r in job.jdl.content.get("generated", {}).items():
            # TODO: copy directly to archive directory (?)
            rfname = job.get_result_filename(rname)
            line = [
                "    flist=`ls {rfname} 2>/dev/null`",
                '    if ([ -z "{rfname}" ] || [ -z $flist ]); then',
                '        echo "NOT FOUND: {rname}={rfname}"',
                "    else",
                "        for fresult in $flist; do",
                "            hash=`shasum -a "
                + settings.SHA_ALGO
                + " $fresult | awk '{{print $1}}'`",
                "            echo $fresult: >> $jd/results.yml",
                '            echo "  result_name: {rname}" >> $jd/results.yml',
                "            echo \"  result_value: '{rfname}'\" >> $jd/results.yml",
                '            echo "  file_name: $fresult" >> $jd/results.yml',
                '            echo "  file_dir: $rs" >> $jd/results.yml',
                '            echo "  content_type: {rtype}" >> $jd/results.yml',
                '            echo "  hash: "$hash >> $jd/results.yml',
                '            echo "Found and copied {rname}={rfname} --> $fresult";',
                "            mv $fresult $rs/$fresult;",
                "        done",
                "    fi",
            ]
            cp_results.append(
                "\n".join(line).format(
                    rname=rname, rfname=rfname, rtype=r["content_type"]
                )
            )
            # cp_results.append(
            #     '    [ -f $wd/{fname} ]'
            #     ' && {{ cp $wd/{fname} $rs; echo "Found and copied: {rname}={fname}"; }}'
            #     ' || echo "NOT FOUND: {rname}={fname}"'
            #     ''.format(rname=rname, fname=fname)
            # )
        cp_results.append("}")
        batch.extend(cp_results)
        # Set $wd and $jd
        batch.extend(
            [
                "### PREPARE DIRECTORIES",
                f"jd={jd}",
                f"wd={wd}",
                f"rs={rs}",
                f"cp {self.scripts_path}/{job.jobname}.sh $jd",
                "mkdir -p $rs",
                "mkdir -p $wd",
                "cd $wd",
                # 'echo "User is `id`"',
                # 'echo "Working dir is $wd"',
                # 'echo "JobData dir is $jd"',
                # Move uploaded files to working directory if they exist
                #'echo "[`timestamp`] Prepare input files"',
                #'for filename in $up/*; do [ -f "$filename" ] && cp $filename $wd; done',
                # Load variables from params file
            ]
        )
        # Move/Get input files
        if get_input_files:
            batch.extend(
                [
                    "### PREPARE INPUT FILES",
                    'echo "[`timestamp`] Get input files"',
                ]
            )
            batch.extend(get_input_files)
            batch.extend(
                [
                    "ls -lth | tail -n +2",
                ]
            )
        # Execution
        batch.extend(
            [
                "### PREPARE INPUT PARAMETERS",
                'echo "[`timestamp`] Set input parameters"',
                "cat $jd/parameters.sh",
                ". $jd/parameters.sh",
                "### EXECUTION",
                'job_event "EXECUTING"',
                'echo "[`timestamp`] Start job *****"',
                "touch $jd/job_start",
                # Run script in the current environment
                f". $jd/{job.jobname}.sh",
                "touch $jd/job_done",
                'echo "[`timestamp`] Job done *****"',
                "### COPY RESULTS",
                'echo "Files in workdir:"',
                "ls -lth | tail -n +2",
                'echo "[`timestamp`] Copy results"',
                "copy_results",
                "if [[ -f internal_provenance.json ]]; then",
                "  cp internal_provenance.json $jd",
                "fi",
                "### CLEAN",
                "rm -rf $wd",
                "trap - SIGHUP SIGINT SIGQUIT SIGTERM ERR EXIT",
                'job_event "COMPLETED"',
                "exit 0",
            ]
        )
        return batch

    def start(self, job):
        """Start job
        :return: process_id, jobid on work cluster
        """
        # Make directories if needed
        # Create parameter file
        # Copy input files to workdir_path
        # Create batch file, e.g. batch = self._make_batch(job)
        # Execute batch
        return 0

    def abort(self, job):
        """Abort/Cancel job"""
        pass

    def delete(self, job):
        """Delete job"""
        pass

    def get_status(self, job):
        """Get job status (phase)
        :return: job status (phase)
        """
        return job.phase

    def get_info(self, job):
        """Get job info
        :return: dictionary with job info
        """
        return {"phase": job.phase}

    def get_jobdata(self, job):
        """Get job results"""
        pass

    def cp_script(self, jobname, script=None):
        """Copy job script (script: file to copy, default: the validated script of the job)"""
        pass


# -------------
# Local Manager class


class LocalManager(Manager):
    """
    Manage job execution locally.
    Note that get_status(), get_info(), get_jobdata() and cp_script() functions
    are not needed as the job runs on the UWS server directly
    """

    poll_interval = 2  # poll processes regularly to avoid zombies
    suspended_processes = (
        []
    )  # suspended processes, restart signals will be sent regularly
    killed_processes = set()  # processes killed on request (abort, delete): no ERROR event sent for them

    def __init__(self):
        # PATHs
        self.scripts_path = settings.SCRIPTS_PATH
        self.jobdata_path = settings.JOBDATA_PATH
        self.workdir_path = settings.LOCAL_WORKDIR_PATH
        self.results_path = settings.RESULTS_PATH

    def _send_signal(self, process_id, phase, error_msg=""):
        data = {"jobid": process_id, "phase": phase}
        if error_msg:
            data["error_msg"] = error_msg
        url = f"{settings.BASE_URL}/handler/job_event"
        response = requests.post(url, data)
        logger.info(f"job event sent {response.content}")
        if response.status_code == 409:
            # the job has already its final phase (e.g. aborted): event ignored by the server
            logger.info(f"job event {phase} ignored: {response.text}")
        elif response.status_code != 200:
            logger.error(response.content)
        del response

    def _poll_process(self, popen, job):
        rcode = popen.poll()
        process_id = popen.pid
        # Actions depending on rcode value
        if not rcode:
            try:
                p = psutil.Process(process_id)
            except psutil.NoSuchProcess:
                logger.info(f"process {process_id} ended (NoSuchProcess)")
                if job.phase == "EXECUTING":
                    self._send_signal(
                        process_id, "ERROR", error_msg="Process terminated with errors"
                    )
                return
            # TODO: Handle sleeping, idle, suspended processes?...
            # Handle stopped processes
            if p.status() in [psutil.STATUS_STOPPED, psutil.STATUS_TRACING_STOP]:
                logger.info(f"process {process_id} stopped")
                try:
                    # Try to restart the process by sending SIGCONT
                    os.kill(process_id, signal.SIGCONT)
                except OSError as e:
                    if "No such process" in str(e):
                        logger.warning(f"No such process ({process_id})")
                    else:
                        logger.warning(str(e))
                if p.status() == psutil.STATUS_STOPPED:
                    # If this did not work, change status to SUSPENDED for now
                    self._send_signal(process_id, "SUSPENDED")
                    self.suspended_processes.append(process_id)
                else:
                    # If this worked, continue execution
                    if process_id in self.suspended_processes:
                        self._send_signal(process_id, "EXECUTING")
                        self.suspended_processes.remove(process_id)
                    logger.info(f"process {process_id} continued")
                # Rerun _poll_process after some time
                threading.Timer(
                    self.poll_interval, self._poll_process, [popen, job]
                ).start()
            else:
                # Let the process run
                logger.debug(f"process {process_id} running")
                # Rerun _poll_process after some time
                threading.Timer(
                    self.poll_interval, self._poll_process, [popen, job]
                ).start()
        # Handle processes killed on request (abort, delete): the server already knows
        elif process_id in self.killed_processes:
            self.killed_processes.discard(process_id)
            logger.info(f"process {process_id} killed on request (rcode={rcode})")
        # Handle killed processes
        elif rcode == -9:
            logger.info(f"process {process_id} killed during execution")
            self._send_signal(
                process_id, "ERROR", error_msg="Process killed during execution"
            )
        # Handle processes terminated with errors
        elif rcode <= -1:
            logger.info(f"process {process_id} terminated with errors")
            self._send_signal(
                process_id, "ERROR", error_msg="Process terminated with errors"
            )
        # Otherwise process has terminated
        else:
            logger.info(f"process {process_id} terminated (rcode=0)")
            if job.phase == "EXECUTING":
                self._send_signal(
                    process_id, "ERROR", error_msg="Process terminated (rcode=0)"
                )

    def start(self, job):
        """Start job locally
        :return: process_id
        """
        # Make directories if needed
        jd = f"{self.jobdata_path}/{job.jobid}"
        wd = f"{self.workdir_path}/{job.jobid}"
        if not os.path.isdir(jd):
            os.makedirs(jd)
        if not os.path.isdir(wd):
            os.makedirs(wd)
        # Create parameter file
        param_file = f"{jd}/parameters.sh"
        with open(param_file, "w") as f:
            # parameters are a list of key=value (easier for bash sourcing)
            params, files = job.parameters_to_bash(get_files=True)
            f.write(params)
        os.chmod(param_file, 0o744)
        get_input_files = []
        # Copy job description file
        jdl_fname = job.jdl._get_filename(job.jobname)
        get_input_files.append(f"cp -p {jdl_fname} {jd}")
        # Copy input files to workdir_path (scp if uploaded from form, or wget if given as a URI)
        for fname, fname_wd in zip(files["path"], files["name"], strict=True):
            get_input_files.append(f"cp -p {shlex.quote(fname)} {wd}/{shlex.quote(fname_wd)}")
        for furl in files["url"]:
            fname = furl.split("/")[-1]
            # response = requests.get(furl, stream=True)
            # with open('{}/{}'.format(wd, fname), 'wb') as out_file:
            #     shutil.copyfileobj(response.raw, out_file)
            # del response
            get_input_files.append(f"curl -OJ {furl}")
        # Create batch file
        batch = [
            f"#!{settings.BATCH_SHELL}",
            "### INIT LocalManager",
            # Redirect stdout and stderr to files
            f"exec >{jd}/stdout.log 2>{jd}/stderr.log",
        ]
        batch.extend(self._make_batch(job, get_input_files=get_input_files))
        batch_file = f"{jd}/batch.sh"
        with open(batch_file, "w") as f:
            f.write("\n".join(batch))
        os.chmod(batch_file, 0o744)
        # Execute batch using sp
        cmd = [batch_file]
        # logger.debug(' '.join(cmd))
        # in its own process group (session), so that the job and all its child processes can be stopped
        popen = sp.Popen(cmd, start_new_session=True)
        # poll popen regularly
        self._poll_process(popen, job)
        # Return process_id
        return popen.pid

    def _kill(self, job):
        """Kill the job and its child processes (SIGKILL => no error sent, just killed)"""
        if not job.process_id:
            return
        # the end of the process is expected: no ERROR event (see _poll_process)
        with contextlib.suppress(ValueError):
            self.killed_processes.add(int(job.process_id))
        try:
            # process group of the job (see start), with all its child processes
            os.killpg(job.process_id, signal.SIGKILL)
            return
        except ProcessLookupError:
            # job started by a previous version (not a process group): kill the batch process only
            pass
        except PermissionError as e:
            logger.info(str(e))
            return
        try:
            os.kill(job.process_id, signal.SIGKILL)
        except ProcessLookupError:
            logger.info(f"No such process ({job.process_id}) for job {job.jobname} {job.jobid}")
        except OSError as e:
            logger.info(str(e))

    def abort(self, job):
        """Abort/Cancel job"""
        self._kill(job)

    def delete(self, job):
        """Delete job"""
        # jobdata is already deleted by the server
        self._kill(job)


# -------------
# SLURM Manager class


# ----------
# SSH key of OPUS for the SLURM manager, with SLURM_KEYGEN (in SLURM_SSH_PATH, created at start, owned by the user
# running OPUS)

SSH_KEY_NAME = "id_ed25519"


def ssh_key_file():
    return os.path.join(settings.SLURM_SSH_PATH, SSH_KEY_NAME)


def ensure_ssh_key():
    """Create the SSH key pair of OPUS if it does not exist yet (never overwritten), return the private key file

    The public key has to be added to .ssh/authorized_keys of SLURM_USER on the cluster (shown on the Client
    Preferences page of the client)."""
    key = ssh_key_file()
    if not os.path.isfile(key):
        os.makedirs(settings.SLURM_SSH_PATH, exist_ok=True)
        os.chmod(settings.SLURM_SSH_PATH, 0o700)
        comment = f"opus@{socket.gethostname()}"
        sp.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", key],
            check=True, capture_output=True, text=True,
        )
        # (the key is not logged)
        logger.info(
            f"SSH key of OPUS created in {settings.SLURM_SSH_PATH}: its public key has to be added to "
            f".ssh/authorized_keys of {settings.SLURM_USER} on {settings.SLURM_URL} (see the Client Preferences page)"
        )
    return key


def ssh_public_key():
    """Public key of OPUS (None if not created yet)"""
    try:
        with open(ssh_key_file() + ".pub") as f:
            return f.read().strip()
    except OSError:
        return None


def ssh_options():
    """Options of ssh/scp to connect to the cluster: with SLURM_KEYGEN, the key of OPUS (no home directory needed),
    else the key of the account running OPUS (~/.ssh)"""
    options = ["-F", settings.SLURM_SSH_CONFIG] if settings.SLURM_SSH_CONFIG else []
    if settings.SLURM_KEYGEN:
        options += [
            "-i", ensure_ssh_key(),
            "-o", "IdentitiesOnly=yes",
            "-o", f"UserKnownHostsFile={settings.SLURM_SSH_PATH}/known_hosts",
            "-o", "StrictHostKeyChecking=accept-new",  # host key of the cluster recorded at the first connection
        ]
    return options + ["-o", "BatchMode=yes"]  # no password prompt: fails at once if the key is not accepted


class SLURMManager(Manager):
    """
    Manage interactions with SLURM queue manager (e.g. on tycho.obspm.fr)
    The ssh key should be placed in the .ssh/authorized_keys file on the SLURM work cluster for the account used
    """

    def __init__(self):
        # Set basic attributes
        self.host = settings.SLURM_URL
        self.user = settings.SLURM_USER
        self.mail = settings.SLURM_MAIL_USER
        self.ssh_arg = self.user + "@" + self.host
        self.ssh_opts = ssh_options()
        # PATHs
        self.scripts_path = settings.SLURM_SCRIPTS_PATH
        self.jobdata_path = settings.SLURM_JOBDATA_PATH
        self.workdir_path = settings.SLURM_WORKDIR_PATH
        self.results_path = settings.SLURM_RESULTS_PATH

    def _make_sbatch(self, job, get_input_files=None):
        """Make sbatch file content for given job

        Returns:
            sbatch file content as a string
        """
        if get_input_files is None:
            get_input_files = []
        jd = f"{self.jobdata_path}/{job.jobid}"
        duration = dt.timedelta(0, int(job.execution_duration))
        # duration format is 00:01:00 for 1 min
        duration_str = (
            str(duration).replace(" days", "").replace(" day", "").replace(", ", "-")
        )
        # Create sbatch
        sbatch = [
            f"#!{settings.BATCH_SHELL}",
            "### INIT SLURM",
            f"#SBATCH --job-name={job.jobname}",
            f"#SBATCH --error={jd}/stderr.log",
            f"#SBATCH --output={jd}/stdout.log",
            f"#SBATCH --mail-user={self.mail}",
            "#SBATCH --mail-type=ALL",
            "#SBATCH --no-requeue",
            f"#SBATCH --time={duration_str}",
        ]
        # Insert server/job specific sbatch commands
        for k in SLURM_PARAMETERS:
            subk = k.split("slurm_")[-1]
            if subk in settings.SLURM_SBATCH_DEFAULT:
                # Check if parameter is given in job.parameters or use default
                v = job.parameters.get(k, {"value": settings.SLURM_SBATCH_DEFAULT[subk]})
                sbatch.append("#SBATCH --{}={}".format(subk, v["value"]))
            elif k in job.parameters:
                v = job.parameters.get(k)
                sbatch.append("#SBATCH --{}={}".format(subk, v["value"]))
        # Script init and execution
        sbatch.extend(
            self._make_batch(
                job, jobid_var="$SLURM_JOBID", get_input_files=get_input_files
            )
        )
        # On completion, SLURM executes the script /usr/local/sbin/completion_script.sh
        # """
        # # vouws
        # if [[ "$UID" -eq 1834 ]]; then
        #     curl -k --max-time 10 -d jobid="$JOBID" -d phase="$JOBSTATE" https://voparis-uws-test.obspm.fr/handler/job_event
        # fi
        # """
        return sbatch

    def start(self, job):
        """Start job on SLURM server

        The files of the job (parameters, job definition, uploaded input files) are sent by the server with scp, as
        SLURM_USER: the cluster does not connect to the server (no ssh key needed from the cluster to the server).

        Returns:
            process_id on SLURM server
        """
        # Create jobdata dir, and its uploads dir for the input files (copied to the workdir by the job: the workdir
        # is created on the node, it may be on a filesystem local to the node)
        jd = f"{self.jobdata_path}/{job.jobid}"
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"mkdir -p {jd}/uploads"]
        try:
            sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        except sp.CalledProcessError as e:
            logger.warning(f"{e.cmd}: {e.output}")
            if "File exists" in str(e.output):
                logger.warning(
                    f"force start {job.jobname} {job.jobid} (directories exist)"
                )
            else:
                raise
        # Files sent to jobdata, prepared with their final name in a temporary directory
        tmp_dir = f"{settings.TEMP_PATH}/{job.jobid}_slurm"
        try:
            os.makedirs(tmp_dir, exist_ok=True)
            get_input_files = []
            # Create parameter file
            param_file_local = f"{tmp_dir}/parameters.sh"
            with open(param_file_local, "w") as f:
                # parameters are a list of key=value (easier for bash sourcing)
                params, files = job.parameters_to_bash(get_files=True)
                f.write(params)
            # Input files on the server: sent to jobdata/uploads with their name in the workdir (unique names, links
            # in the temporary directory, followed by scp), then copied to the workdir by the job
            uploads = []
            if files["path"]:
                os.makedirs(f"{tmp_dir}/uploads")
            for fname, fname_wd in zip(files["path"], files["name"], strict=True):
                uploads.append(f"{tmp_dir}/uploads/{fname_wd}")
                os.symlink(os.path.abspath(fname), uploads[-1])
                get_input_files.append(f"cp -p $jd/uploads/{shlex.quote(fname_wd)} $wd/{shlex.quote(fname_wd)}")
            # Input files given as a URI: downloaded by the job
            for furl in files["url"]:
                get_input_files.append(f"curl -OJ {furl}")
            # Create sbatch file
            sbatch_file_local = f"{tmp_dir}/sbatch.sh"
            sbatch_file_distant = f"{jd}/sbatch.sh"
            with open(sbatch_file_local, "w") as f:
                sbatch = self._make_sbatch(job, get_input_files=get_input_files)
                f.write("\n".join(sbatch))
            # Send the files of the job to jobdata (parameters.sh, job definition, sbatch.sh), then the uploaded input
            # files to jobdata/uploads (synchronous: the job is submitted once its files are on the cluster)
            jdl_fname = job.jdl._get_filename(job.jobname)
            self._send([param_file_local, jdl_fname, sbatch_file_local], f"{jd}/")
            if uploads:
                self._send(uploads, f"{jd}/uploads/")
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        # Start job using sbatch
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"sbatch {sbatch_file_distant}"]
        # logger.debug(' '.join(cmd))
        process_out = str(
            sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        )
        # Get process_id from output (e.g. "Submitted batch job 9421")
        process_id = re.match("Submitted batch job ([0-9]*).*", process_out).group(1)
        # logger.debug(process_id)
        return process_id

    def _send(self, paths, destination):
        """Copy local files to a directory of the cluster (scp -p, as SLURM_USER)"""
        cmd = ["scp", *self.ssh_opts, "-p", *paths, f"{self.ssh_arg}:{destination}"]
        logger.debug(" ".join(cmd))
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)

    def abort(self, job):
        """Abort job on SLURM server"""
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"scancel {job.process_id}"]
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)

    def delete(self, job):
        """Delete job on SLURM server"""
        if job.phase not in ["COMPLETED", "ERROR"]:
            cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"scancel {job.process_id}"]
            try:
                sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
            except sp.CalledProcessError as e:
                logger.warning(f"{e.cmd}: {e.output}")
                if "Invalid job id specified" in e.output:
                    logger.warning(f"force delete {job.jobname} {job.jobid}")
                else:
                    raise
        # Delete workdir_path
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"rm -rf {self.workdir_path}/{job.jobid}"]
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        # Delete jobdata_path
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"rm -rf {self.jobdata_path}/{job.jobid}"]
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        # Delete results_path
        cmd = ["ssh", *self.ssh_opts, self.ssh_arg, f"rm -rf {self.results_path}/{job.jobid}"]
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)

    def get_status(self, job):
        """Get job status (phase) from SLURM server

        Returns:
            job status (phase)
        """
        cmd = [
            "ssh",
            *self.ssh_opts,
            self.ssh_arg,
            f"sacct -j {job.process_id}",
            "-o state -P -n",
        ]
        phase = sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        # Take first line: there is a trailing \n in output, and possibly several lines
        phase = phase.split("\n")[0]
        if phase in PHASE_CONVERT:
            phase = PHASE_CONVERT[phase]["phase"]
        return phase

    def get_info(self, job):
        """Get job info from SLURM server

        Returns:
            dictionary with info (jobid, start, end, elapsed, state)
        """
        # sacct -j 9000 -o jobid,start,end,elapsed,state -P -n
        cmd = [
            "ssh",
            *self.ssh_opts,
            self.ssh_arg,
            f"sacct -j {job.process_id}",
            "-o jobid,start,end,elapsed,state -P -n",
        ]
        logger.debug(" ".join(cmd))
        info = sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        info_dict = info.split("|")
        return info_dict

    def get_jobdata(self, job):
        """Get job results from SLURM server

        Returns:
            list of results?
        """
        # Retrieve jobdata (scripts used, stdout/err...)
        cmd = [
            "scp",
            *self.ssh_opts,
            "-rp",
            f"{self.ssh_arg}:{self.jobdata_path}/{job.jobid}",
            settings.JOBDATA_PATH,
        ]
        logger.debug(" ".join(cmd))
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
        # Retrieve results
        if settings.COPY_RESULTS:
            cmd = [
                "scp",
                *self.ssh_opts,
                "-rp",
                f"{self.ssh_arg}:{self.results_path}/{job.jobid}",
                settings.RESULTS_PATH,
            ]
            logger.debug(" ".join(cmd))
            try:
                sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
            except Exception:
                logger.debug(f"Cannot get results for job {job.jobid}")

    def cp_script(self, jobname, script=None):
        """Copy job script to SLURM server (script: file to copy, default: the validated script of the job)"""
        cmd = [
            "scp",
            *self.ssh_opts,
            script or f"{settings.SCRIPTS_PATH}/{jobname}.sh",
            f"{self.ssh_arg}:{self.scripts_path}/{jobname}.sh",
        ]
        logger.debug(" ".join(cmd))
        sp.check_output(cmd, stderr=sp.STDOUT, universal_newlines=True)
