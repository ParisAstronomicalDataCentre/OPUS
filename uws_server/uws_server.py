#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
""" """

import copy
import datetime as dt
import io
import ipaddress
import os
import re
import shutil
import smtplib
import subprocess as sp
import sys
import threading
import traceback
from email.mime.text import MIMEText
from subprocess import CalledProcessError
from urllib.parse import urljoin

import requests
from blinker import signal
from bottle import (
    BaseRequest,
    Bottle,
    HTTPError,
    abort,
    redirect,
    request,
    response,
    run,
    static_file,
)

from opus_config import logs

from . import jdl_history, maintenance, managers, migrate_users, oidc, storage, uws_jdl
from .settings import (
    ACTIVE_PHASES,
    APP_PATH,
    DT_FMT,
    PHASE_CONVERT,
    PHASES,
    SLURM_PARAMETERS,
    CustomAdapter,
    logger_init,
    set_log_username,
    settings,
)
from .uws_classes import (
    EntityAccessDeniedError,
    InvalidInputError,
    Job,
    JobAccessDeniedError,
    JobList,
    ParameterTooLongError,
    TooManyJobsError,
    User,
    execution_duration,
    special_users,
)

# Note: this import will also import .settings

# Create a new application
app = Bottle()
BaseRequest.MEMFILE_MAX = settings.MEMFILE_MAX

# Logger adding the user name of the current request (set by set_user)
logger = CustomAdapter(logger_init, {})


@app.hook("before_request")
def reset_log_username():
    """The thread may have handled a request of another user before"""
    set_log_username()

# Warn if the users table was created by a previous version, add the owner token of the entities
# (see migrate_users.py)
migrate_users.check_users_schema()
migrate_users.migrate_entities()
# Remove the job definitions of tmp/ identical to the validated version (kept by previous versions)
jdl_history.remove_identical_pending()
# SLURM manager: create the SSH key of OPUS to connect to the cluster (public key shown in the client preferences)
if settings.MANAGER == "SLURM" and settings.SLURM_KEYGEN:
    try:
        managers.ensure_ssh_key()
    except (OSError, sp.CalledProcessError) as e:
        logger.warning(f"Cannot create the SSH key of OPUS in {settings.SLURM_SSH_PATH}: {e}")


# ----------
# Set user
# ----------


# Handling the OPTIONS method
# https://github.com/bottlepy/bottle/issues/402
@app.route("/<:re:.*>", method="OPTIONS")
def options_request():
    # response.set_header('Access-Control-Allow-Origin', '*')
    response.set_header(
        "Access-Control-Allow-Headers", "Authorization, X-Requested-With"
    )
    # pass


# @app.hook('after_request')
# def enableCORSAfterRequestHook():
#    response.set_header('Access-Control-Allow-Origin', '*')


# @hook('after_request')
# def enable_cors():
#    response.headers['Access-Control-Allow-Origin'] = '*'


@app.hook("before_request")
def strip_path():
    request.environ["PATH_INFO"] = request.environ["PATH_INFO"].rstrip("/")


# @app.hook('before_request')
def set_user(jobname=None):
    """Set user from request header"""
    # Use anonymous as default
    user_name = "anonymous"
    user_token = "anonymous"
    user = User(user_name, user_token)
    # OpenID Connect access token (Bearer), with the OPUS token of the account (X-Opus-Token):
    # the access token proves the identity (name), the OPUS token selects the account
    authorization = request.headers.get("Authorization", "")
    if authorization.startswith("Bearer "):
        user_token = request.headers.get("X-Opus-Token", "")
        if not user_token:
            raise HTTPError(
                401,
                "The OPUS token of the user is required with an access token (header X-Opus-Token)",
                **{"WWW-Authenticate": 'Bearer error="invalid_request"'},
            )
        try:
            user_name = oidc.user_name(authorization[len("Bearer "):].strip())
        except oidc.OIDCError as e:
            logger.warning(f"OIDC access token refused: {e}")
            raise HTTPError(
                401, str(e), **{"WWW-Authenticate": 'Bearer error="invalid_token"'}
            ) from None
    # Check if REMOTE_USER is set by web server or use Basic Auth from header
    elif request.auth:
        user_name, user_token = request.auth
        if not user_token:
            user_token = "remote_user"
        # logger.debug('{}:{}'.format(user_name, user_token))
    # # Set user from GET
    # if 'user' in request.GET:
    #     user_name = request.GET['user']
    #     if 'user_token' in request.GET:
    #         user_token = request.GET['user_token']
    #     else:
    #         user_token = request.GET['user']
    #     logger.debug('user information from GET ({}:{})'.format(user_name, user_token))
    # # Set user from REMOTE_USER if not empty
    # remote_user = request.environ.get('REMOTE_USER', '')
    # if remote_user:
    #     user_name = remote_user
    #     user_token = remote_user
    #     logger.debug('REMOTE_USER is set: {}'.format(user_name))
    # # Use Basic access authentication
    # auth = request.headers.get('Authorization')
    # Using WSGI, the header is changed to HTTP_AUTHORIZATION
    # if not auth:
    #     auth = request.headers.get('HTTP_AUTHORIZATION')
    # if auth:
    #     logger.debug('Authorization: {}'.format(auth))
    #     user_name, user_token = parse_auth(auth)
    #     logger.debug('Authorization: {}:{}'.format(user_name, user_token))
    # Create user object
    if user_name:
        user = User(user_name, user_token)
    # Add user name at the end of each log entry
    set_log_username(user.name)
    if user == User("anonymous", "anonymous") and not settings.ALLOW_ANONYMOUS:
        abort_403("User anonymous not allowed on this server")
    # Add user if not in db
    job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
    job_storage.add_user(user.name, token=user.token)
    # A deactivated account is refused (except the admin account, to avoid a lockout)
    if user.name != settings.ADMIN_NAME and not job_storage.is_active(user.name, user.token):
        abort_403(f"User {user.name} is deactivated on this server")
    # Check and add roles from APP_TOKEN
    if settings.APP_TOKENS and user_token in settings.APP_TOKENS:
        # An application token was found and roles will be added
        active = settings.APP_TOKENS[user_token]["active"]
        app_name = settings.APP_TOKENS[user_token]["name"]
        app_jobs = settings.APP_TOKENS[user_token]["jobs"]
        logger.debug(
            f"APP_TOKEN {app_name} found for user {user_name}, roles associated: {app_jobs}"
        )
        for jobname in app_jobs:
            if job_storage.has_role(user_name, user_token, jobname):
                if not active:
                    job_storage.remove_role(user_name, user_token, role=jobname)
            else:
                if active:
                    job_storage.add_role(user_name, user_token, role=jobname)
    return user


def get_real_ip():
    # logger.debug(request.remote_addr)
    # logger.debug(request.environ.get('HTTP_X_REAL_IP'))
    # logger.debug(request.environ.get('HTTP_X_FORWARDED_FOR'))
    ip = request.environ.get(
        "HTTP_X_REAL_IP",
        request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr),
    )
    return ip


def match_ip(ip, ips):
    """Name of the first pattern of ips ({pattern: name}, see JOB_SERVERS) matching the IP, None if none matches:
    an IP matches the same IP, or a pattern ending with * (start of the IP, e.g. "192.168.1.*")"""
    if not ip:
        return None
    # several IPs (X-Forwarded-For): the last one is given by the nearest proxy
    ip = ip.split(",")[-1].strip()
    try:
        address = ipaddress.ip_address(ip)
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped  # e.g. ::ffff:127.0.0.1
        ip = str(address)
    except ValueError:
        return None
    for pattern, name in ips.items():
        if pattern.endswith("*"):
            if ip.startswith(pattern[:-1]):
                return name
        elif ipaddress.ip_address(pattern) == address:
            return name
    return None


def is_job_server(func):
    """Test if request comes from a job server"""

    def is_job_server_wrapper(*args, **kwargs):
        # the IP has to match an IP of JOB_SERVERS (or a set of IPs, e.g. "192.168.1.*")
        ip = get_real_ip()
        name = match_ip(ip, settings.JOB_SERVERS)
        if name is not None:
            logger.info(f"Access authorized to {request.urlparts.path} for {ip} ({name})")
        else:
            abort_403(f"{ip} is not a job server")
        return func(*args, **kwargs)

    return is_job_server_wrapper


def is_client_trusted(func):
    """Test if request comes from a trusted client"""

    def is_client_trusted_wrapper(*args, **kwargs):
        # the IP has to match an IP of TRUSTED_CLIENTS (or a set of IPs, e.g. "192.168.1.*")
        ip = get_real_ip()
        name = match_ip(ip, settings.TRUSTED_CLIENTS)
        if name is not None:
            logger.info(f"Access authorized to {request.urlparts.path} for {ip} ({name})")
        else:
            abort_403(f"{ip} is not a trusted client")
        return func(*args, **kwargs)

    return is_client_trusted_wrapper


def is_localhost(func):
    """Test if localhost"""

    def is_localhost_wrapper(*args, **kwargs):
        ip = get_real_ip()
        if ip != settings.BASE_IP and ip != "::1" and ip != "127.0.0.1":
            abort_403(f"{ip} is not localhost")
        return func(*args, **kwargs)

    return is_localhost_wrapper


def is_admin(func):
    """Decorator to test if user is the admin
    :param func:
    :return:
    """

    def is_admin_wrapper(*args, **kwargs):
        user = set_user()  # noqa: F841
        if not user.check_admin():
            abort_403(f"{user.name} is not an admin")
        return func(*args, **kwargs)

    return is_admin_wrapper


# ----------
# Abort functions
# ----------


class BadRequestError(Exception):
    pass


def abort_400(msg=""):
    """HTTP Error 400

    Returns:
        400 Bad Request
    """
    logger.warning(f"Bad Request: {msg} ({request.urlparts.path})")
    abort(400, f"{msg}")


def abort_403(msg=""):
    """HTTP Error 403

    Returns:
        403 Forbidden
    """
    logger.warning(f"Forbidden: {msg} ({request.urlparts.path})")
    abort(403, f"{msg}")
    # abort(403, 'You don\'t have permission to access {} on this server. \n{}'
    #            ''.format(request.urlparts.path, msg))


def abort_404(msg=None):
    """HTTP Error 404

    Returns:
        404 Not Found
        404 Not Found + message
    """
    if msg:
        logger.warning(f"Not Found: {msg} ({request.urlparts.path})")
        abort(404, msg)
    else:
        logger.warning("Not Found")
        abort(404)


def abort_500(msg=None):
    """HTTP Error 500

    Returns:
        500 Internal Server Error
        500 Internal Server Error + message
    """
    if msg:
        logger.warning(msg)
        abort(500, msg)
    else:
        logger.warning("Internal Server Error")
        abort(500)


def abort_500_except(msg=None, msg_public=None):
    """Show exception and traceback on web page if DEBUG=true

    Returns:
        HTTPError status if the exception is an HTTPError
        500 Internal Server Error
        500 Internal Server Error + traceback (on DEBUG=true)
    """
    # message = "{0}: {1!r}".format(type().__name__, ex.args)
    exc_info = sys.exc_info()
    # Keep status of HTTPError raised in the try block (e.g. 413 from bottle, 403, 404)
    if isinstance(exc_info[1], HTTPError):
        logger.warning(f"{exc_info[1].status}: {exc_info[1].body}")
        raise exc_info[1]
    tb = traceback.format_exception(*exc_info)
    message = "".join(tb)
    if msg:
        message += msg
    if isinstance(exc_info[1], sp.CalledProcessError):
        # command run by the server (e.g. ssh/scp to the SLURM cluster): its error message helps (e.g. "Host key
        # verification failed", "Permission denied (publickey)")
        message += f"\nOutput: {exc_info[1].output}"
        msg_public = msg_public or command_error(exc_info[1])
    logger.error("\n" + message)
    if settings.DEBUG:
        abort(500, message)
    else:
        if not msg_public:
            msg_public = "Internal Server Error"
        abort(500, msg_public)


def command_error(e):
    """Short public message for a command that failed: its name, exit code, and the end of its output"""
    cmd = e.cmd[0] if isinstance(e.cmd, (list, tuple)) else str(e.cmd).split()[0]
    lines = [line.strip() for line in str(e.output or "").splitlines() if line.strip()]
    output = " ".join(lines[-3:])[-500:]
    return f"Command {cmd} failed (exit code {e.returncode})" + (f": {output}" if output else "")


# ----------
# Helper functions
# ----------


@app.route("/")
def home():
    # TODO: server and client may have different URLS...
    logger.info("Access to home page")
    logger.info("  Python sys.version: " + sys.version.replace("\n", " "))
    logger.info("  Python sys.exec_prefix: " + sys.exec_prefix)
    resp_status_code = 0
    try:
        # UWS_CLIENT_ENDPOINT is a URL, or a path on the host of BASE_URL (e.g. /opus_client)
        client_url = urljoin(settings.BASE_URL, settings.UWS_CLIENT_ENDPOINT)
        resp = requests.get(client_url)
        resp_status_code = resp.status_code
    except Exception as e:
        msg_txt = "Client is not responding"
        logger.warning(msg_txt)
        logger.warning(repr(e))
    if resp_status_code == 200:
        logger.info("Redirect to client: " + client_url)
        redirect(client_url)
    return "OPUS - https://opus-job-manager.readthedocs.io"


@app.route("/favicon.ico")
def favicon():
    return static_file("favicon.ico", root=APP_PATH)


def send_mail(send_to, subject, msg):
    try:
        server = smtplib.SMTP(settings.MAIL_SERVER, settings.MAIL_PORT)
        # server.starttls()
        # server.login("YOUR EMAIL ADDRESS", "YOUR PASSWORD")
        mail_text = MIMEText(msg, "plain")
        mail_text["Subject"] = subject
        mail_text["From"] = settings.SENDER_EMAIL
        mail_text["To"] = send_to
        server.sendmail(settings.SENDER_EMAIL, send_to, mail_text.as_string())
        server.quit()
    except Exception:
        logger.error("Unable to send email")
        raise HTTPError(424, "Unable to send email") from None


# ----------
# SCIM v2 API for user management
# ----------


@app.get(settings.SCIM_ENDPOINT + "/ServiceProviderConfig")
def scim_serviceproviderconfig():
    scim_config_json = {
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
        "patch": {"supported": False},
        "bulk": {"supported": False, "maxOperations": 1000, "maxPayloadSize": 1048576},
        "filter": {"supported": False, "maxResults": 200},
        "changePassword": {"supported": False},
        "sort": {"supported": False},
        "etag": {"supported": False},
        "authenticationSchemes": [{"type": "httpbasic", "name": "HTTP Basic"}],
    }
    # response.content_type = 'application/json; charset=UTF-8'
    return scim_config_json


@app.get(settings.SCIM_ENDPOINT + "/Schemas")
def scim_schemas():
    scim_schemas_json = {
        "id": "urn:ietf:params:scim:schemas:core:2.0:User",
        "name": "User",
        "description": "User Account",
        "attributes": [
            {
                "name": "userName",
                "type": "string",
                "multiValued": False,
                "description": "Unique identifier for the User, typically used by the user to directly authenticate to the service provider. Each User MUST include a non-empty userName value.  This identifier MUST be unique across the service provider's entire set of Users. REQUIRED.",
                "required": True,
                "caseExact": False,
                "mutability": "readWrite",
                "returned": "default",
                "uniqueness": "server",
            },
            {
                "name": "token",
                "type": "string",
                "multiValued": False,
                "description": "The User's token.",
                "required": True,
                "caseExact": True,
                "mutability": "writeOnly",
                "returned": "never",
                "uniqueness": "none",
            },
            {
                "name": "roles",
                "type": "string",
                "multiValued": True,
                "description": "A coma-separated list of roles for the User",
                "required": False,
                "mutability": "readWrite",
                "returned": "default",
            },
            {
                "name": "active",
                "type": "boolean",
                "multiValued": False,
                "description": "A Boolean value indicating the User's administrative status.",
                "required": False,
                "mutability": "readWrite",
                "returned": "default",
            },
        ],
    }
    return scim_schemas_json


@app.get(settings.SCIM_ENDPOINT + "/ResourceTypes")
def scim_resourcetypes():
    scim_resourcetypes_json = {
        "itemsPerPage": 1,
        "startIndex": 1,
        "Resources": [
            {
                "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"],
                "id": "Users",
                "name": "User",
                "endpoint": "/Users",
                "description": "User Account",
                "schema": "urn:scim:schemas:core:2.0:User",
            }
        ],
    }
    return scim_resourcetypes_json


@app.get(settings.SCIM_ENDPOINT + "/ResourceTypes/User")
def scim_resourcetypes_user():
    scim_resourcetypes_json = {
        "id": "Users",
        "schemas": ["urn:scim:schemas:core:2.0:ResourceType"],
        "name": "User",
        "description": "Core User",
        "endpoint": "/Users",
        "schema": "urn:scim:schemas:core:2.0:User",
    }
    return scim_resourcetypes_json


def user2scim(u):
    user_dict = {
        "schemas": ["urn:scim:schemas:core:2.0:User"],
        "id": u["name"],
        "userName": u["name"],
        "meta": {
            "resourceType": "User",
            "created": str(u["first_connection"]),
            "lastModified": str(u["first_connection"]),
            "location": "scim/v2/Users/" + u["name"],
        },
    }
    for attr in ["token", "roles", "active"]:
        user_dict[attr] = u[attr]
    return user_dict


@app.get(settings.SCIM_ENDPOINT + "/Users")
@is_client_trusted
@is_admin
def get_users():
    job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
    users = job_storage.get_users()
    scim_user_resources = []
    for u in users:
        # do not expose opus-admin
        if u["name"] != settings.ADMIN_NAME:
            scim_user_resources.append(user2scim(u))
    scim_users = {
        "itemsPerPage": 10000,
        "startIndex": 1,
        "Resources": scim_user_resources,
    }
    return scim_users


@app.post(settings.SCIM_ENDPOINT + "/Users")
@is_client_trusted
@is_admin
def create_user():
    name = request.POST.get("name", "")
    if name:
        token = request.POST.get("token", "")
        roles = request.POST.get("roles", None)
        job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
        job_storage.add_user(name, token=token, roles=roles)
        # the same name may have several accounts (one per token)
        users = job_storage.get_users(name=name, token=token or None)
        if users:
            u = users[0]
            logger.info("User created: " + name)
            return user2scim(u)
        else:
            abort_404(f"No user found with name {name}")
    else:
        abort_500("No user name provided")


@app.get(settings.SCIM_ENDPOINT + "/Users/<name>")
@is_client_trusted
@is_admin
def get_user(name):
    job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
    # the same name may have several accounts (one per token)
    token = request.query.get("token", None)
    users = job_storage.get_users(name=name, token=token)
    if len(users) > 1:
        abort(409, f"{len(users)} accounts found with name {name}, give the token")
    if users:
        u = users[0]
        return user2scim(u)
    else:
        abort_404(f"No user found with name {name}")


@app.post(settings.SCIM_ENDPOINT + "/Users/<name>")
@is_client_trusted
@is_admin
def patch_user(name):
    job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
    token = request.POST.get("user_token", None)
    if token:
        users = job_storage.get_users(name=name, token=token)
        if users:
            u = users[0]
            # the token is changed last, the account is found with the current token
            for k in ["roles", "active", "token"]:
                if k in request.POST:
                    value = request.POST[k]
                    if k == "active":
                        value = value.lower() in ["true", "1", "on", "yes"]
                    u[k] = value
                    # save modified user
                    job_storage.update_user(name, k, value, token=token)
                    logger.info("User patched: " + name)
            return user2scim(u)
        else:
            abort_404(f"No user found with name {name}")
    else:
        abort_404(f"No token found for user name {name}")


@app.route(settings.SCIM_ENDPOINT + "/Users/<name>", method="DELETE")
@is_client_trusted
@is_admin
def delete_user(name):
    """Delete the account name + token (?token=, or user_token in the body), the token is needed if
    several accounts have this name"""
    job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
    token = request.query.get("token") or request.POST.get("user_token") or None
    users = job_storage.get_users(name=name, token=token)
    if len(users) > 1:
        abort(409, f"{len(users)} accounts found with name {name}, give the token")
    if not users:
        abort_404(f"No user found with name {name}")
    job_storage.remove_user(name, token=users[0]["token"])
    logger.info("User deleted: " + name)
    response.content_type = "text/plain; charset=UTF-8"
    return "Success"


# ----------
# JDL functions
# ----------

# /jdl = list of job descriptions
# /jdl/<jobname> = description for this job (json ? votable ?)
# /jdl/<jobname>/votable
# /jdl/<jobname>/json
# /jdl/<jobname>/script
# /jdl/<jobname> POST = create or modify
# /jdl/<jobname> DELETE = delete
# /jdl/<jobname>/activate
# /jdl/<jobname>/deactivate
# /jdl/<jobname>/copy_script (to job cluster)


# ----------
# Logs (log viewer of the client)
# ----------


@app.get("/log")
@is_client_trusted
@is_admin
def get_log():
    """Last lines of a log file of the server (admin only)

    Parameters:
        FILE: server (default), server_debug, debug, nginx_access or nginx_error
        LINES: number of lines (default 100, max 10000)

    Returns:
        200 OK: text/plain
        400 Bad Request: unknown FILE
        404 Not Found: log file not found
    """
    files = logs.log_files(settings.LOG_PATH, "server", settings.LOG_FILE_SUFFIX)
    name = request.query.get("FILE", "server")
    if name not in files:
        abort_400(f"Unknown log file {name}, available: {', '.join(files)}")
    if not os.path.isfile(files[name]):
        abort_404(f"Log file {name} not found")
    response.content_type = "text/plain; charset=UTF-8"
    return "\n".join(logs.tail(files[name], logs.lines_param(request.query.get("LINES"))))


@app.get("/manager")
def get_manager():
    """Manager of the jobs, and with SLURM, the default values of the sbatch options of the jobs, which can be
    changed for a job with the job parameters slurm_<option> (e.g. shown on the profile page of the client)
    :return: json, e.g. {"manager": "SLURM", "parameters": {"slurm_partition": {"default": "short", "description": ...}}}
    """
    parameters = {}
    if settings.MANAGER == "SLURM":
        for k, description in SLURM_PARAMETERS.items():
            # None: not given to sbatch, SLURM uses the default of the account of the cluster
            default = settings.SLURM_SBATCH_DEFAULT.get(k.split("slurm_", 1)[-1])
            parameters[k] = {"default": default, "description": description}
    return {"manager": settings.MANAGER, "parameters": parameters}


@app.get("/manager/ssh_key")
@is_admin
def get_ssh_key():
    """Public SSH key of OPUS for the SLURM manager, to add to .ssh/authorized_keys of SLURM_USER on the cluster
    (created if needed), with SLURM_KEYGEN only (else public_key is None: key of the account running OPUS)
    :return: json, e.g. {"manager": "SLURM", "public_key": "ssh-ed25519 ...", "user": "vouws", "host": "tycho..."}
    """
    if settings.MANAGER != "SLURM" or not settings.SLURM_KEYGEN:
        return {"manager": settings.MANAGER, "public_key": None}
    try:
        managers.ensure_ssh_key()
    except (OSError, sp.CalledProcessError) as e:
        abort_500(f"Cannot create the SSH key of OPUS in {settings.SLURM_SSH_PATH}: {e}")
    return {
        "manager": settings.MANAGER,
        "public_key": managers.ssh_public_key(),
        "user": settings.SLURM_USER,
        "host": settings.SLURM_URL,
    }


@app.get("/jdl")
def get_jobnames():
    """
    Get list of available jobs on server
    :return: list of job names in json
    """
    user = set_user()  # noqa: F841
    try:
        # jobnames = ['copy', 'ctbin']
        # List jdl files (=available jobs)
        jdl = getattr(uws_jdl, settings.JDL)()
        jobnames_all = jdl.get_jobnames()
        jobnames = []
        if not settings.CHECK_PERMISSIONS or user.check_admin():
            jobnames = jobnames_all
        else:
            # keep jobnames accessible to user
            # db = storage.__dict__[STORAGE + 'JobStorage']()
            db = getattr(storage, settings.STORAGE + "JobStorage")()
            roles = db.get_roles(user)
            if "all" in roles:
                jobnames = jobnames_all
            else:
                jobnames = [j for j in jobnames_all if j in roles]
        jobnames.sort()
        details = {}
        dates = {}
        for j in jobnames:
            # Get JDL
            jdl.read(j)
            # map some information
            details[j] = copy.copy(jdl.content)
            # date of the current version (when it was validated)
            dates[j] = jdl_history.current_date(j)
        jobnames_json = {"jobnames": jobnames, "details": details, "dates": dates}
        return jobnames_json
    except UserWarning as e:
        abort_404(e.args[0])


# @app.post('/config/job_definition')
@app.post("/jdl")
@is_client_trusted
def create_new_job_definition():
    """Use posted parameters to create a new JDL file for the given job"""
    # No need to authenticate, users can propose new jobs that will have to be validated
    # Check if client is trusted? not really needed
    jobname = ""
    user = set_user()  # noqa: F841
    try:
        jobname = request.forms.get("name").split("/")[-1]
        if jobname:
            # Create JDL file from job_jdl
            # jdl = uws_jdl.__dict__[JDL]()
            jdl = getattr(uws_jdl, settings.JDL)()
            jdl.set_from_post(request.forms, user)
            # Save as a new job description
            jdl.save("tmp/" + jobname)
            jdl_history.log_event(jobname, "submitted", user.name, version=jdl.content.get("version"), via="form")
        else:
            abort_500("No jobname given")
    except Exception:
        abort_500_except()
    # Response
    return {"jobname": jobname}


@app.post("/jdl/import_jdl")
@is_client_trusted
def import_job_definition():
    """Use posted parameters to create a new JDL file for the given job"""
    # No need to authenticate, users can propose new jobs that will have to be validated
    # Check if client is trusted? not really needed
    jobname = ""
    user = set_user()  # noqa: F841
    try:
        # Save JDL file as new for this jobname
        f = request.files.get("jdl_file", None)
        if f:
            # now = dt.datetime.now().isoformat().split('.')[0]
            # Get jobname from file name (?)
            jdl = getattr(uws_jdl, settings.JDL)()
            jobname = f.filename.split(jdl.extension)[
                0
            ]  # e.g. remove _vot.xml at the end of filename
            if jobname == f.filename:  # else remove extension
                jobname = os.path.splitext(os.path.basename(f.filename))[0]
            if jobname:
                logger.debug(jobname)
                fname_temp = jdl._get_filename("tmp/" + jobname)
                logger.debug(fname_temp)
                if os.path.isfile(fname_temp):
                    os.remove(fname_temp)
                f.save(fname_temp)
                # Read JDL
                logger.debug("tmp/" + jobname)
                jdl.read("tmp/" + jobname)
                if jdl.content["name"]:
                    if jdl.content["name"] != jobname:
                        logger.warning(
                            "Jobname and filename not matching, JDL renamed: {} ({})".format(
                                jdl.content["name"], f.filename
                            )
                        )
                        jobname = jdl.content["name"]
                        fname_mv = jdl._get_filename("tmp/" + jobname)
                        shutil.move(fname_temp, fname_mv)
                else:
                    logger.warning(
                        f"No jobname found, using filename to define jobname: {jobname} ({f.filename})"
                    )
                    jdl.content["name"] = jobname
                # Save JDL
                jdl.save("tmp/" + jobname)
                jdl_history.log_event(
                    jobname, "submitted", user.name, version=jdl.content.get("version"), via="import"
                )
            else:
                abort_500("No jobname found for file " + f.filename)
    except Exception:
        abort_500_except()
    # Return code 200 and jobname
    return {"jobname": jobname}
    # redirect('/client/job_definition?jobname={}&msg=validated'.format(jobname), 303)


@app.post("/jdl/tmp/<jobname>/validation_request")
@is_client_trusted
def validation_request_job_definition(jobname):
    """Use filled form to create a JDL file for the given job"""
    # Check if client is trusted (only admin should be allowed to validate a job)
    user = set_user()  # noqa: F841
    try:
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl_src = f"{jdl.jdl_path}/tmp/{jobname}{jdl.extension}"
        if os.path.isfile(jdl_src):
            # send email to admin
            # mail.
            mail_subject = f"OPUS job validation request: {jobname}"
            mail_text = f"{mail_subject}\n{settings.BASE_URL}/jdl/tmp/{jobname}/json\n(from: {user.name})"
            mail_sent = False
            try:
                send_mail(settings.ADMIN_EMAIL, mail_subject, mail_text)
                mail_sent = True
                logger.info("Validation request sent to admin: " + jobname)
            finally:
                # recorded even if the email cannot be sent (see the Job Definitions page of the client)
                jdl_history.log_event(jobname, "validation_requested", user.name, email="sent" if mail_sent else "failed")
        else:
            logger.info("No JDL  found for validation: " + jdl_src)
            abort_500("No JDL file found for " + jobname)
    except HTTPError as e:
        raise e
    except Exception:
        abort_500_except()
    # Return code 200
    return {"jobname": jobname}


# @app.get('/config/validate_job/<jobname>')
@app.post("/jdl/tmp/<jobname>/validate")
@is_client_trusted
@is_admin
def validate_job_definition(jobname):
    """Validate the job definition submitted in tmp/: the current version (if any) is kept in saved/"""
    user = set_user()  # noqa: F841
    try:
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl_src = f"{jdl.jdl_path}/tmp/{jobname}{jdl.extension}"
        jdl_dst = f"{jdl.jdl_path}/{jobname}{jdl.extension}"
        script_src = f"{jdl.scripts_path}/tmp/{jobname}.sh"
        script_dst = f"{jdl.scripts_path}/{jobname}.sh"
        if not os.path.isfile(jdl_src):
            logger.info("No JDL found for validation: " + jdl_src)
            abort_500("No JDL file found for " + jobname)
        if not os.path.isfile(script_src):
            logger.info("No job script found for validation: " + script_src)
            abort_500("No job script found for " + jobname)
        # Copy the script to the job manager first (e.g. SLURM cluster): if it fails, the job definition is not
        # validated (still to validate)
        manager = getattr(managers, settings.MANAGER + "Manager")()
        manager.cp_script(jobname, script=script_src)
        logger.info("Job script copied to work cluster: " + jobname)
        # Keep the current version in saved/ (job definition and script with the same name)
        saved = None
        if os.path.isfile(jdl_dst):
            jdl.read(jobname)  # need version for saved files
            mt = dt.datetime.fromtimestamp(os.path.getmtime(jdl_dst)).strftime(DT_FMT)
            saved = jdl_history.saved_stem(jobname, jdl.content["version"], mt)
            os.rename(jdl_dst, f"{jdl.jdl_path}/saved/{saved}{jdl.extension}")
            if os.path.isfile(script_dst):
                os.rename(script_dst, f"{jdl.scripts_path}/saved/{saved}.sh")
            logger.info("Previous job definition saved: " + saved)
        # Move from tmp/ (no longer to validate)
        shutil.move(jdl_src, jdl_dst)
        shutil.move(script_src, script_dst)
        # date of the files: validation (used to name this version when it is saved)
        os.utime(jdl_dst)
        os.utime(script_dst)
        logger.info("Job definition and script validated: " + jobname)
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl.read(jobname)
        jdl_history.log_event(jobname, "validated", user.name, version=jdl.content.get("version"), saved=saved)
    except Exception:
        abort_500_except()
    # Return code 200
    return {"jobname": jobname}


@app.delete("/jdl/tmp/<jobname>")
@is_client_trusted
@is_admin
def reject_job_definition(jobname):
    """Reject the job definition submitted in tmp/ (removed), with an optional MESSAGE for the history"""
    user = set_user()  # noqa: F841
    try:
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl_src = f"{jdl.jdl_path}/tmp/{jobname}{jdl.extension}"
        if not os.path.isfile(jdl_src):
            abort_404(f"No job definition submitted for {jobname}")
        os.remove(jdl_src)
        script_src = f"{jdl.scripts_path}/tmp/{jobname}.sh"
        if os.path.isfile(script_src):
            os.remove(script_src)
        jdl_history.log_event(jobname, "rejected", user.name, message=request.query.get("MESSAGE", ""))
    except Exception:
        abort_500_except()
    return {"jobname": jobname}


# ----------
# History of the job definitions (admin)
# ----------


@app.get("/jdl_admin/pending")
@is_client_trusted
@is_admin
def get_pending_job_definitions():
    """Job definitions submitted in tmp/ and not validated (new, or different from the current version)"""
    try:
        return {"pending": jdl_history.pending()}
    except Exception:
        abort_500_except()


@app.get("/jdl_admin/<jobname>/history")
@is_client_trusted
@is_admin
def get_job_definition_history(jobname):
    """Versions (pending, current, saved) and events of a job definition"""
    try:
        return {"jobname": jobname, "versions": jdl_history.versions(jobname), "events": jdl_history.events(jobname)}
    except ValueError as e:
        abort_400(str(e))
    except Exception:
        abort_500_except()


@app.get("/jdl_admin/inactive")
@is_client_trusted
@is_admin
def get_inactive_job_definitions():
    """Job definitions found in the history without validated version (deleted, or never validated)"""
    try:
        return {"inactive": jdl_history.inactive()}
    except Exception:
        abort_500_except()


@app.post("/jdl_admin/<jobname>/restore")
@is_client_trusted
@is_admin
def restore_job_definition(jobname):
    """Validate again a saved VERSION (id of a saved version, see history): the job can be run again. The current
    version, if any, is kept in saved/"""
    user = set_user()  # noqa: F841
    vid = request.forms.get("VERSION", "")
    try:
        version, saved = jdl_history.restore(jobname, vid)
        manager = getattr(managers, settings.MANAGER + "Manager")()
        manager.cp_script(jobname)
        jdl_history.log_event(jobname, "restored", user.name, version=version, restored=vid, saved=saved)
    except ValueError as e:
        abort_400(str(e))
    except FileNotFoundError as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()
    return {"jobname": jobname, "version": version}


@app.get("/jdl_admin/<jobname>/diff")
@is_client_trusted
@is_admin
def get_job_definition_diff(jobname):
    """Unified diff between two versions (FROM, TO: pending, current, or the id of a saved version)"""
    try:
        return jdl_history.diff(jobname, request.query.get("FROM", "current"), request.query.get("TO", "pending"))
    except ValueError as e:
        abort_400(str(e))
    except FileNotFoundError as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# @app.get('/config/cp_script/<jobname>')
@app.post("/jdl/<jobname:path>/copy_script")
@is_client_trusted
@is_admin
def cp_script(jobname):
    """copy script to job manager for the given job"""
    # Check if client is trusted (only admin should be allowed to validate a job)
    try:
        # Copy script to job manager
        script_dst = f"{settings.SCRIPTS_PATH}/{jobname}.sh"
        if os.path.isfile(script_dst):
            # manager = managers.__dict__[MANAGER + 'Manager']()
            manager = getattr(managers, settings.MANAGER + "Manager")()
            manager.cp_script(jobname)
            logger.info("Job script copied to work cluster: " + jobname)
        else:
            logger.info("No job script found for job: " + jobname)
            abort_500("No job script found for " + jobname)
            # redirect('/client/job_definition?jobname={}&msg=notfound'.format(jobname), 303)
    except Exception:
        abort_500_except()
    # Return code 200
    response.content_type = "text/plain; charset=UTF-8"
    return f"Script copied for job {jobname}"
    # redirect('/client/job_definition?jobname={}&msg=script_copied'.format(jobname), 303)


@app.get("/jdl/<jobname:path>/script")
def get_script(jobname):
    """
    Get script file as text
    :param jobname:
    :return:
    """
    # user = set_user()  # noqa: F841
    # db = getattr(storage, STORAGE + 'JobStorage')()
    # if db.has_access(user, jobname):
    #     fname = '{}/{}.sh'.format(SCRIPTS_PATH, jobname)
    #     if os.path.isfile(fname):
    #         response.content_type = 'text/plain; charset=UTF-8'
    #         logger.info('Job script downloaded: {}'.format(fname))
    #         return static_file(fname, root='/', mimetype='text')
    #     abort_404('No script file found for ' + jobname)
    # else:
    #     abort_403()
    user = set_user()  # noqa: F841
    try:
        db = getattr(storage, settings.STORAGE + "JobStorage")()
        if not settings.CHECK_PERMISSIONS or db.has_access(user, jobname):
            # Get JDL content
            jdl = getattr(uws_jdl, settings.JDL)()
            jdl.read_script(jobname)
            logger.info(f"Job script downloaded: {jobname}")
            response.content_type = "text/plain; charset=UTF-8"
            return jdl.content["script"]
        else:
            abort_403()
    except UserWarning as e:
        abort_404(e.args[0])
    except Exception:
        abort_500_except()


@app.get("/jdl/<jobname:path>/json")
def get_jdl_json(jobname):
    """
    Get json description file for jobname
    :param jobname:
    :return: json description
    """
    user = set_user()  # noqa: F841
    try:
        getattr(storage, settings.STORAGE + "JobStorage")()
        # if not CHECK_PERMISSIONS or db.has_access(user, jobname) or 'tmp/' in jobname:
        # Get JDL content
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl.read(jobname)
        logger.debug(f"JDL downloaded ad JSON: {jobname}")
        return jdl.content
        # else:
        #     abort_403()
    except UserWarning as e:
        abort_404(e.args[0])
    except Exception:
        abort_500_except()


@app.get("/jdl/<jobname>")
def get_jdl(jobname):
    """
    Get JDL file for jobname
    :param jobname:
    :return: VOTable file
    """
    # logger.info(jobname)
    # user = set_user()  # noqa: F841
    try:
        # db = getattr(storage, STORAGE + "JobStorage")()
        # if not CHECK_PERMISSIONS or db.has_access(user, jobname):
        # Get JDL content
        jdl = getattr(uws_jdl, settings.JDL)()
        fname = jdl._get_filename(jobname)
        download_dir, download_fname = os.path.split(fname)
        logger.debug(download_fname)
        if os.path.isfile(fname):
            with open(fname) as f:
                jdl = f.readlines()
            logger.debug(f"JDL file downloaded: {fname}")
            return static_file(
                download_fname, root=download_dir, download=download_fname
            )
            # response.content_type = 'text/xml; charset=UTF-8'
            # return jdl
        else:
            abort_404("No VOTable file found for " + jobname)
        # else:
        #     abort_403()
    except UserWarning as e:
        abort_404(e.args[0])
    except Exception:
        abort_500_except()


@app.delete("/jdl/<jobname>")
@is_client_trusted
@is_admin
def delete_jdl(jobname):
    """Delete the job definition: the job definition and its script are kept in saved/ (_DELETED)"""
    user = set_user()  # noqa: F841
    try:
        jdl = getattr(uws_jdl, settings.JDL)()
        jdl.read(jobname)  # need version for saved files
        jdl_src = f"{jdl.jdl_path}/{jobname}{jdl.extension}"
        script_src = f"{jdl.scripts_path}/{jobname}.sh"
        mt = dt.datetime.fromtimestamp(os.path.getmtime(jdl_src)).strftime(DT_FMT)
        saved = jdl_history.saved_stem(jobname, jdl.content["version"], mt, deleted=True)
        shutil.move(jdl_src, f"{jdl.jdl_path}/saved/{saved}{jdl.extension}")
        logger.info("JDL file archived and deleted: " + saved)
        if os.path.isfile(script_src):
            shutil.move(script_src, f"{jdl.scripts_path}/saved/{saved}.sh")
            logger.info("Job script archived and deleted: " + saved)
        else:
            logger.warning("No job script found: " + script_src)
        jdl_history.log_event(jobname, "deleted", user.name, version=jdl.content.get("version"), saved=saved)
    except UserWarning as e:
        abort_404(e.args[0])
    except Exception:
        abort_500_except()
    # Return code 200
    return {"jobname": jobname}


# ----------
# Results and provenance
# ----------


@app.route("/store/<eid>/<fname>")
def get_result_file(eid, fname):
    redirect(settings.BASE_URL + "/store?ID=" + eid, 303)


@app.route("/store")
def download_entity():
    """Get entity file corresponding to ID=entity_id

    Returns:
        200 OK: file (on success)
        403 Forbidden
        404 Not Found: Entity not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        if "ID" not in request.query:
            raise UserWarning('"ID" is not specified in request') from None
        entity_id = request.query["ID"]
        # logger.debug('Init storage for entity {}'.format(entity_id))
        job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
        entity = job_storage.get_entity(entity_id)

        if settings.CHECK_OWNER and user not in special_users:
            # owner = name + token (the token is unknown for some entities registered by previous versions)
            owner_token = entity.get("owner_token")
            if entity["owner"] != user.name or (owner_token is not None and owner_token != user.token):
                raise EntityAccessDeniedError(f"User {user.name} is not the owner of the entity")

        if not os.path.isfile(os.path.join(entity["file_dir"] or "", entity["file_name"] or "")):
            # file deleted: job archived (job that generated the entity, or used it for an uploaded file)
            with job_storage.get_session() as session:
                jobids = [entity["jobid"]] if entity.get("jobid") else [
                    u.jobid for u in session.query(job_storage.Used).filter_by(entity_id=entity_id)
                ]
                archived = [
                    j.jobid for j in session.query(job_storage.Job).filter(job_storage.Job.jobid.in_(jobids))
                    if j.phase == "ARCHIVED"
                ]
            if archived:
                raise storage.NotFoundWarning(
                    f"File {entity_id} is no longer available as the corresponding job {archived[0]} is archived and its result files "
                    f"were deleted"
                )
            raise storage.NotFoundWarning(f"File {entity_id} not found")
        download = (
            entity["entity_id"] + "_" + entity["file_name"]
        )  #  + os.path.splitext(entity['file_name'])[1]
        logger.debug(f"{str(entity)}")
        response.set_header("Content-type", entity["content_type"])
        return static_file(
            entity["file_name"],
            root=entity["file_dir"],
            mimetype=entity["content_type"],
            download=download,
        )
        # if any(x in entity['content_type'] for x in ['text', 'xml', 'json', 'image/png', 'image/jpeg']):
        #     return static_file(entity['file_name'], root=entity['file_dir'], mimetype=entity['content_type'],
        #                        download=download)
        # else:
        #     response.set_header('Content-Disposition', 'attachment; filename="{}"'.format(entity['file_name']))
        #     return static_file(entity['file_name'], root=entity['file_dir'], mimetype=entity['content_type'],
        #                        download=download)
    except (JobAccessDeniedError, EntityAccessDeniedError) as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()


@app.get("/provsap")
def provsap():
    """Get provenance for job/entity following IVOA ProvSAP

    Returns:
        200 OK: file (on success)
        403 Forbidden
        404 Not Found: Entity not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """

    from . import provenance

    user = set_user()  # noqa: F841
    try:
        if "ID" not in request.query:
            raise BadRequestError('"ID" is not specified in request') from None
        kwargs = {}
        kwargs["depth"] = request.query.get("DEPTH", 1)
        kwargs["model"] = request.query.get("MODEL", "IVOA")
        kwargs["direction"] = request.query.get("DIRECTION", "BACK")
        kwargs["agents"] = int(request.query.get("AGENTS", 1))
        kwargs["members"] = int(request.query.get("MEMBERS", 0))
        kwargs["descriptions"] = int(request.query.get("DESCRIPTIONS", 0))
        kwargs["configuration"] = int(request.query.get("CONFIGURATION", 1))
        respformat = request.query.get("RESPONSEFORMAT", "PROV-SVG")
        attributes = int(request.query.get("ATTRIBUTES", 1))
        gd = request.query.get("GD", "LR")
        if kwargs["depth"] == "ALL":
            kwargs["depth"] = -1
        else:
            kwargs["depth"] = int(kwargs["depth"])
        ids = request.query.getall("ID")
        pdocs = []
        for id in ids:
            show_generated = True
            # Test if ID is an entity_id, and get the related jobid (that generated the entity)
            job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
            entity = job_storage.get_entity(id, silent=True)
            if entity:
                jobid = entity.get("jobid")
                show_generated = True
                if kwargs["depth"] > 0:
                    kwargs["depth"] -= 1
            else:
                # Then it must be a jobid
                jobid = id
            # Get job properties from DB
            # job = Job('', jobid, user, get_attributes=True, get_parameters=True, get_results=True)
            # logger.info('{} {}'.format(job.jobname, jobid))
            # Return job provenance
            logger.debug(f"{kwargs}")
            pdoc = provenance.job2prov(
                jobid, user, show_generated=show_generated, **kwargs
            )
            pdocs.append(pdoc)
        # Merge all pdocs
        pdoc = pdocs.pop()
        for opdoc in pdocs:
            pdoc.update(opdoc)
        pdoc.unified()

        filename_base = "provsap_" + "_".join(ids)
        if respformat == "PROV-SVG":
            svg_content = provenance.prov2svg_content(
                pdoc, attributes=attributes, direction=gd
            )
            response.content_type = "text/xml"
            response.headers["Content-Disposition"] = (
                'filename="' + filename_base + '.svg"'
            )
            return svg_content
        elif respformat == "PROV-PNG":
            png_content = provenance.prov2png_content(
                pdoc, attributes=attributes, direction=gd
            )
            response.content_type = "image/png"
            response.headers["Content-Disposition"] = (
                'filename="' + filename_base + '.png"'
            )
            return png_content
        elif respformat == "PROV-XML":
            result = io.BytesIO()
            pdoc.serialize(result, format="xml")
            result.seek(0)
            response.content_type = "text/xml; charset=UTF-8"
            response.headers["Content-Disposition"] = (
                'filename="' + filename_base + '.xml"'
            )
            return b"\n".join(result.readlines())
        elif respformat == "PROV-JSON":  # return PROV-JSON as default
            result = io.BytesIO()
            pdoc.serialize(result, format="json")
            result.seek(0)
            response.content_type = "application/json; charset=UTF-8"
            response.headers["Content-Disposition"] = (
                'filename="' + filename_base + '.json"'
            )
            return b"\n".join(result.readlines())
        else:
            raise BadRequestError(
                f"Bad value for RESPONSEFORMAT ({respformat}).\nAvailable values are ('PROV-JSON', 'PROV-XML', 'PROV-SVG', 'PROV-PNG')."
            )
    except BadRequestError as e:
        abort_400(e.args[0])
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# ----------
# Capabilities and availability (IVOA VOSI)
# ----------


# Identifiers of the capabilities of the server (standardID):
# - UWS: defined by the UWS 1.1 Recommendation for the REST interface
# - job definitions and ProvSAP: specific to OPUS (no registered IVOA identifier), the client or other tools can
#   use them to recognize an OPUS server
CAPABILITY_VOSI_CAPABILITIES = "ivo://ivoa.net/std/VOSI#capabilities"
CAPABILITY_VOSI_AVAILABILITY = "ivo://ivoa.net/std/VOSI#availability"
CAPABILITY_UWS = "ivo://ivoa.net/std/UWS#rest-1.1"
CAPABILITY_OPUS_JDL = "https://opus-job-manager.readthedocs.io/#jdl"
CAPABILITY_OPUS_PROVSAP = "https://opus-job-manager.readthedocs.io/#provsap"

# Start of the server (availability)
UP_SINCE = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def xml_escape(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


@app.get("/capabilities")
def get_capabilities():
    """Capabilities of the server (VOSI capabilities): the endpoints of the server and the standards they follow,
    for the registries and the clients. Public: no job name or user information is given.

    Returns:
        200 OK: text/xml (vosi:capabilities)
    """
    base = settings.BASE_URL
    # (standardID, description, URL, use of the URL, attributes of the interface)
    capabilities = [
        (CAPABILITY_VOSI_CAPABILITIES, None, f"{base}/capabilities", "full", ' role="std"'),
        (CAPABILITY_VOSI_AVAILABILITY, None, f"{base}/availability", "full", ' role="std"'),
        (
            CAPABILITY_UWS,
            "UWS job lists, one per job definition: <accessURL>/<job name>",
            f"{base}{settings.UWS_SERVER_ENDPOINT}",
            "base",
            ' role="std" version="1.1"',
        ),
        (
            CAPABILITY_OPUS_JDL,
            "OPUS job definitions: list of the job names (JSON), and <accessURL>/<job name>/json for a definition",
            f"{base}/jdl",
            "base",
            "",
        ),
        (
            CAPABILITY_OPUS_PROVSAP,
            "Provenance of the jobs and results (IVOA ProvSAP): <accessURL>?ID=<job or entity identifier>",
            f"{base}/provsap",
            "base",
            "",
        ),
    ]
    lines = [
        "<?xml version='1.0' encoding='utf-8'?>",
        '<vosi:capabilities xmlns:vosi="http://www.ivoa.net/xml/VOSICapabilities/v1.0"'
        ' xmlns:vr="http://www.ivoa.net/xml/VOResource/v1.0"'
        ' xmlns:vs="http://www.ivoa.net/xml/VODataService/v1.1"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
    ]
    for standard_id, description, url, use, attributes in capabilities:
        lines.append(f'  <capability standardID="{xml_escape(standard_id)}">')
        if description:
            lines.append(f"    <description>{xml_escape(description)}</description>")
        lines.append(f'    <interface xsi:type="vs:ParamHTTP"{attributes}>')
        lines.append(f'      <accessURL use="{use}">{xml_escape(url)}</accessURL>')
        lines.append("    </interface>")
        lines.append("  </capability>")
    lines.append("</vosi:capabilities>")
    response.content_type = "text/xml; charset=UTF-8"
    return "\n".join(lines) + "\n"


@app.get("/availability")
def get_availability():
    """Availability of the server (VOSI availability): available if its database can be read. Public.

    Returns:
        200 OK: text/xml (avl:availability)
    """
    available, note = True, ""
    try:
        job_storage = getattr(storage, settings.STORAGE + "JobStorage")()
        with job_storage.get_session() as session:
            session.query(job_storage.Job.jobid).limit(1).all()
    except Exception as e:
        logger.warning(f"Availability: the database cannot be read ({type(e).__name__}: {e})")
        available, note = False, "The database of the server cannot be read"
    lines = [
        "<?xml version='1.0' encoding='utf-8'?>",
        '<avl:availability xmlns:avl="http://www.ivoa.net/xml/VOSIAvailability/v1.0">',
        f"  <avl:available>{'true' if available else 'false'}</avl:available>",
        f"  <avl:upSince>{UP_SINCE}</avl:upSince>",
    ]
    if note:
        lines.append(f"  <avl:note>{xml_escape(note)}</avl:note>")
    lines.append("</avl:availability>")
    response.content_type = "text/xml; charset=UTF-8"
    return "\n".join(lines) + "\n"


# ----------
# Server maintenance
# ----------


@app.route("/handler/maintenance/<jobname>")
@is_localhost
def maintenance_handler(jobname):
    """Performs the maintenance of the jobs, and applies the changes (e.g. run regularly by cron on the server,
    with just maintenance). jobname: name of the jobs, or __all__ for all the jobs

    Returns:
        200 OK: text/plain report (on success)
        403 Forbidden (if not localhost)
        500 Internal Server Error (on error)
    """
    try:
        report = maintenance.run(None if jobname == "__all__" else [jobname], apply=True)
    except Exception:
        abort_500_except()
    text = maintenance.to_text(report)
    for line in text.splitlines():
        logger.warning(line)
    response.content_type = "text/plain; charset=UTF-8"
    return "Maintenance report:\n" + text + "\n"


@app.route("/maintenance", method=["GET", "POST"])
@is_client_trusted
@is_admin
def maintenance_admin():
    """Maintenance of the jobs for the admin (Maintenance page of the client)

    Parameters:
        JOBNAME: name of the jobs (default: all the jobs)
        APPLY: changes to apply (POST), may be repeated: to_archive, to_delete, phase, archived_files
            (default: all), or none
        ARCHIVE_ACTION: archive (default), or delete to delete the jobs to archive (also shown by the dry run)
    GET: checks only (dry run), POST: checks and applies the changes

    Returns:
        200 OK: application/json report (see maintenance.run)
        400 Bad Request (unknown APPLY or ARCHIVE_ACTION value)
        403 Forbidden (not admin)
    """
    jobname = request.params.get("JOBNAME")
    select = [c for c in request.params.getall("APPLY") if c != "none"] if "APPLY" in request.params else None
    archive_action = request.params.get("ARCHIVE_ACTION", "archive")
    try:
        return maintenance.run(
            [jobname] if jobname else None,
            apply=request.method == "POST",
            select=select,
            archive_action=archive_action,
        )
    except ValueError as e:
        abort_400(str(e))
    except HTTPError:
        raise
    except Exception:
        abort_500_except()


# ----------
# Interface with job queue manager
# ----------


@app.post("/handler/job_event")
@is_job_server
def job_event():
    """New events for job with given process_id

    This hook expects POST commands that must come from a referenced job server
    POST should include: jobid=, phase=, error_msg=

    Returns:
        200 OK: text/plain (on success)
        403 Forbidden (if not super_user)
        404 Not Found: Job not found (on NotFoundWarning)
        409 Conflict: text/plain, event ignored (job already in a final phase, e.g. killed after an abort)
        500 Internal Server Error (on error)
    """
    try:
        user = User("job_event", settings.JOB_EVENT_TOKEN.get_secret_value())
        logger.debug(f"with POST={str(request.POST.dict)}")
        if "jobid" in request.POST:
            process_id = request.POST["jobid"]
            # Get job properties from DB based on process_id
            job = Job(
                "",
                process_id,
                user,
                get_attributes=True,
                get_parameters=True,
                get_results=True,
                from_process_id=True,
            )
            try:
                # Job already in a final phase (e.g. the process is killed after an abort): event ignored
                if "phase" in request.POST and job.phase in ["COMPLETED", "ABORTED", "ARCHIVED"]:
                    msg = f"Event {request.POST['phase']} ignored for job {job.jobname} {job.jobid} ({job.phase})"
                    logger.info(msg)
                    response.status = 409
                    response.content_type = "text/plain; charset=UTF-8"
                    return msg
                # Update job
                if "phase" in request.POST:
                    cur_phase = job.phase
                    new_phase = request.POST["phase"]
                    msg = ""
                    # If phase=ERROR, add error message if available and change job status
                    if new_phase == "ERROR":
                        msg = request.POST.get("error_msg", "")
                        job.change_status("ERROR", msg)
                        logger.info(f"ERROR reported for job {job.jobname} {job.jobid}")
                    elif new_phase not in [cur_phase]:
                        # Convert phase if needed
                        if new_phase not in PHASES:
                            if new_phase in PHASE_CONVERT:
                                new_msg = PHASE_CONVERT[new_phase]["msg"]
                                new_phase = PHASE_CONVERT[new_phase]["phase"]
                                if new_phase in ["ERROR", "ABORTED"]:
                                    msg = new_msg
                            else:
                                raise UserWarning(
                                    "Unknown new phase "
                                    + new_phase
                                    + " for job "
                                    + job.jobid
                                ) from None
                        # Change job status
                        job.change_status(new_phase, msg)
                        logger.info(
                            f"Phase {cur_phase} --> {new_phase} for job {job.jobname} {job.jobid}"
                        )
                    else:
                        raise UserWarning(f"Phase is already {new_phase}") from None
                else:
                    raise UserWarning(f"Unknown event sent for job {job.jobid}") from None
            finally:
                job.close()
        else:
            raise UserWarning("jobid is not defined in POST") from None
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()
    # Response
    response.content_type = "text/plain; charset=UTF-8"
    return ""


# ----------
# /<jobname>
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>")
def get_joblist(jobname):
    """Get list for <jobname> jobs

    Returns:
        the <jobs> element in the UWS schema, can be empty
        200 OK: text/xml (on success)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname}")
        # UWS v1.1 PHASE keyword
        phase = None
        if "PHASE" in request.query:
            # Allow for multiple PHASE keywords to be sent
            phase = re.split("&?PHASE=", request.query_string)[1:]
        # TODO: UWS v1.1 AFTER keyword
        after = request.query.get("AFTER", None)
        # TODO: UWS v1.1 LAST keyword
        last = request.query.get("LAST", None)
        joblist = JobList(jobname, user, phase=phase, after=after, last=last)
        try:
            xml_out = joblist.to_xml()
        finally:
            joblist.close()
        response.content_type = "text/xml; charset=UTF-8"
        return xml_out
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>")
def create_job(jobname):
    """Create a new job

    Returns:
        303 See other: /<jobname>/<jobid> (on success)
        400 Bad Request (on ParameterTooLongError, InvalidInputError)
        403 Forbidden (on JobAccessDeniedError)
        500 Internal Server Error (on error)
    """
    # Create new jobid for new job
    user = set_user()  # noqa: F841
    try:
        # TODO: Check if form submitted correctly, detect file size overflow?
        # Set new job description from POSTed parameters
        job = Job(jobname, "", user, from_post=request)
        try:
            logger.info(f"{jobname} {job.jobid} CREATED and PENDING")
            # If PHASE=RUN, start job
            if request.forms.get("PHASE") == "RUN":
                job.start()
                logger.info(
                    f"{jobname} {job.jobid} QUEUED with process_id={str(job.process_id)}"
                )
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except (ParameterTooLongError, InvalidInputError) as e:
        abort_400(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except TooManyJobsError:
        abort_500_except(
            msg=f"Maximum number of active jobs reached ({settings.NJOBS_MAX})",
            msg_public=f"Maximum number of active jobs reached ({settings.NJOBS_MAX})",
        )
    except CalledProcessError as e:
        abort_500_except(
            msg="STDERR output:\n" + e.output,
            msg_public="Cannot connect to the computing cluster",
        )
    except Exception:
        abort_500_except()
    # Response
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname + "/" + job.jobid, 303)


# ----------
# /<jobname>/<jobid>
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>")
def get_job(jobname, jobid):
    """Get description for job <jobid>

    Returns:
        the <job> element in the UWS schema
        200 OK: text/xml (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(
            jobname,
            jobid,
            user,
            get_attributes=True,
            get_parameters=True,
            get_results=True,
        )
        try:
            # UWS v1.1 blocking behaviour
            if job.phase in ACTIVE_PHASES:
                client_phase = request.query.get("PHASE", job.phase)
                wait_time = int(request.query.get("WAIT", 0))
                if wait_time > settings.WAIT_TIME_MAX:
                    wait_time = settings.WAIT_TIME_MAX
                if wait_time == -1:
                    wait_time = settings.WAIT_TIME_MAX
                if (client_phase == job.phase) and (wait_time > 0):
                    change_status_signal = signal("job_status")
                    change_status_event = threading.Event()

                    def receiver(sender, **kw):
                        logger.info(
                            "{}: {} is now {}".format(
                                sender, kw.get("sig_jobid"), kw.get("sig_phase")
                            )
                        )
                        # Set event if job changed
                        if (kw.get("sig_jobid") == jobid) and (
                            kw.get("sig_phase") != job.phase
                        ):
                            change_status_event.set()
                            return f"{jobid}: signal received and job updated"
                        return f"{jobid}: signal received but job not concerned"

                    # Connect to signal
                    change_status_signal.connect(receiver)
                    # Wait for signal event
                    logger.info(f"{jobid}: Blocking for {wait_time} seconds")
                    event_is_set = change_status_event.wait(wait_time)
                    logger.info(f"{jobid}: Continue execution")
                    change_status_signal.disconnect(receiver)
                    # Reload job if necessary
                    if event_is_set:
                        job = Job(
                            jobname,
                            jobid,
                            user,
                            get_attributes=True,
                            get_parameters=True,
                            get_results=True,
                        )
        finally:
            job.close()
        # Return job description in UWS format
        xml_out = job.to_xml()
        response.content_type = "text/xml; charset=UTF-8"
        return xml_out
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()


@app.delete(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>")
def delete_job(jobname, jobid):
    """Delete job with <jobid>

    Returns:
        303 See other: /<jobname> (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Delete job
            job.delete()
        finally:
            job.close()
        logger.info(f"{jobname} {jobid} DELETED")
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except CalledProcessError as e:
        abort_500_except(
            msg="STDERR output:\n" + e.output,
            msg_public="Cannot connect to the computing cluster",
        )
    except Exception:
        abort_500_except()
    # Response
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname, 303)


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>")
def post_job(jobname, jobid):
    """Alias for delete_job() if ACTION=DELETE"""
    user = set_user()  # noqa: F841
    try:
        logger.debug(f"POST: {request.POST.__dict__}")
        logger.info(f"deleting {jobname} {jobid}")
        if request.forms.get("ACTION") == "DELETE":
            # Get job properties from DB
            job = Job(jobname, jobid, user)
            try:
                # Delete job
                job.delete()
            finally:
                job.close()
            logger.info(f"{jobname} {jobid} DELETED")
        else:
            raise UserWarning("ACTION=DELETE is not specified in POST") from None
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except CalledProcessError as e:
        abort_500_except(
            msg="STDERR output:\n" + e.output,
            msg_public="Cannot connect to the computing cluster",
        )
    except Exception:
        abort_500_except()
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname, 303)


# ----------
# /<jobname>/<jobid>/phase
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/phase")
def get_phase(jobname, jobid):
    """Get the phase of job <job-id>

    Returns:
        200 OK: text/plain: one of the fixed strings (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        # logger.info('{} {}'.format(jobname, jobid))
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return job.phase
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/phase")
def post_phase(jobname, jobid):
    """Change Phase of job <jobid> --> start or abort job

    Returns:
        303 See other: /<jobname>/<jobid> (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        if "PHASE" in request.forms:
            new_phase = request.forms.get("PHASE")
            logger.info(f"PHASE={new_phase} {jobname} {jobid}")
            if new_phase == "RUN":
                # Get job properties from DB
                job = Job(
                    jobname, jobid, user, get_attributes=True, get_parameters=True
                )
                try:
                    # Check if phase is PENDING
                    if job.phase not in ["PENDING"]:
                        raise UserWarning("Job has to be in PENDING phase") from None
                    # Start job
                    job.start()
                finally:
                    job.close()
                logger.info(
                    f"{jobname} {jobid} STARTED with process_id={str(job.process_id)}"
                )
            elif new_phase == "ABORT":
                # Get job properties from DB
                job = Job(
                    jobname,
                    jobid,
                    user,
                    get_attributes=True,
                    get_parameters=True,
                    get_results=True,
                )
                try:
                    # Abort job
                    job.abort()
                finally:
                    job.close()
                logger.info(f"{jobname} {jobid} ABORTED")
            else:
                raise UserWarning("PHASE=" + new_phase + " not expected") from None
        else:
            raise UserWarning("PHASE keyword is not specified in POST") from None
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except CalledProcessError as e:
        abort_500_except(
            msg="STDERR output:\n" + e.output,
            msg_public="Cannot connect to the computing cluster",
        )
    except Exception:
        abort_500_except()
    # Response
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname + "/" + jobid, 303)


# ----------
# /<jobname>/<jobid>/executionduration
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/executionduration")
def get_executionduration(jobname, jobid):
    """Get the maximum execution duration of job <jobid>

    Returns:
        200 OK: text/plain: integer number of seconds (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return str(job.execution_duration)
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/executionduration")
def post_executionduration(jobname, jobid):
    """Change the maximum execution duration of job <jobid> (in seconds, 0 for unlimited), capped at
    EXECUTION_DURATION_MAX (if not 0): the value kept is given by GET

    Returns:
        303 See other: /<jobname>/<jobid> (on success)
        400 Bad Request: EXECUTIONDURATION missing, not an integer, or negative
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get value from POST
        if "EXECUTIONDURATION" not in request.forms:
            raise InvalidInputError("EXECUTIONDURATION keyword required") from None
        new_value = request.forms.get("EXECUTIONDURATION")
        # Check new value (capped at EXECUTION_DURATION_MAX)
        try:
            new_value = execution_duration(new_value)
        except ValueError:
            raise InvalidInputError("Execution duration must be a positive integer (seconds, 0 for unlimited)") from None
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            if job.phase == "PENDING":
                # Change value
                job.set_attribute("execution_duration", new_value)
                logger.info(f"{jobname} {jobid} set execution_duration={str(new_value)}")
            else:
                raise UserWarning(
                    f'Job "{jobid}" must be in PENDING state (currently {job.phase}) to change execution duration'
                ) from None
        finally:
            job.close()
    except InvalidInputError as e:
        abort_400(str(e))
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()
    # Response
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname + "/" + jobid, 303)


# ----------
# /<jobname>/<jobid>/destruction
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/destruction")
def get_destruction(jobname, jobid):
    """Get the destruction instant for job <jobid>

    Returns:
        200 OK: text/plain: time in ISO8601 format (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return job.destruction_time
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/destruction")
def post_destruction(jobname, jobid):
    """Change the destruction instant for job <jobid>

    Returns:
        303 See other: /<jobname>/<jobid> (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get value from POST
        if "DESTRUCTION" not in request.forms:
            raise UserWarning("DESTRUCTION keyword required") from None
        new_value = request.forms.get("DESTRUCTION")
        # Check if ISO8601 format, truncate if unconverted data remains
        try:
            dt.datetime.strptime(new_value, DT_FMT)
        except ValueError as e:
            if len(e.args) > 0 and e.args[0].startswith("unconverted data remains:"):
                new_value = new_value[:19]
            else:
                raise UserWarning(
                    f"Destruction time must be in ISO8601 format ({str(e)})"
                ) from None
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Change value
            # job.set_destruction_time(new_value)
            job.set_attribute("destruction_time", new_value)
        finally:
            job.close()
        logger.info(f"{jobname} {jobid} set destruction_time={new_value}")
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()
    # Response
    redirect(settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname + "/" + jobid, 303)


# ----------
# /<jobname>/<jobid>/error
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/error")
def get_error(jobname, jobid):
    """Get any error message associated with job <jobid>

    Returns:
        any representation appropriate to the implementing service
        200 OK: text/plain: error message (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return job.error
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# ----------
# /<jobname>/<jobid>/quote
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/quote")
def get_quote(jobname, jobid):
    """Get the Quote for job <jobid>

    Returns:
        200 OK: text/plain: integer number of seconds (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return str(job.quote)
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# ----------
# /<jobname>/<jobid>/parameters
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/parameters")
def get_parameters(jobname, jobid):
    """Get parameters for job <jobid>

    Returns:
        the <parameters> element in the UWS schema
        200 OK: text/xml (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user, get_parameters=True)
        try:
            # Return job parameters in UWS format
            xml_out = job.parameters_to_xml()
        finally:
            job.close()
        response.content_type = "text/xml; charset=UTF-8"
        return xml_out
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/parameters/<pname>")
def get_parameter(jobname, jobid, pname):
    """Get parameter <param> for job <jobid>

    Returns:
        200 OK: text/plain (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        404 Not Found: Parameter not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info("param=" + pname + " " + jobname + " " + jobid)
        # Get job properties from DB
        job = Job(jobname, jobid, user, get_parameters=True)
        try:
            # Check if param exists
            if pname not in job.parameters:
                raise storage.NotFoundWarning(
                    f'Parameter "{pname}" NOT FOUND for job "{jobid}"'
                )
            # Return parameter
            response.content_type = "text/plain; charset=UTF-8"
            return str(job.parameters[pname]["value"])
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.post(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/parameters/<pname>")
def post_parameter(jobname, jobid, pname):
    """Change the parameter value for job <jobid>

    Returns:
        303 See other: /<jobname>/<jobid>/parameters (on success)
        400 Bad Request (on ParameterTooLongError)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"pname={pname} {jobname} {jobid}")
        # Get value from POST
        if "VALUE" not in request.forms:
            raise UserWarning("VALUE keyword required") from None
        new_value = request.forms.get("VALUE")
        # Get job properties from DB
        job = Job(jobname, jobid, user, get_parameters=True)
        try:
            # TODO: Check if new_value format is correct (from JDL?)
            # Change value
            if job.phase == "PENDING":
                job.set_parameter(pname, new_value)
                logger.info(f"{jobname} {jobid} set parameter {pname}={new_value}")
            else:
                raise UserWarning(
                    f'Job "{jobid}" must be in PENDING state (currently {job.phase}) to change parameter'
                ) from None
        finally:
            job.close()
    except ParameterTooLongError as e:
        abort_400(str(e))
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except UserWarning as e:
        abort_500(e.args[0])
    except Exception:
        abort_500_except()
    # Response
    redirect(
        settings.BASE_URL + settings.UWS_SERVER_ENDPOINT + "/" + jobname + "/" + jobid + "/parameters",
        303,
    )


# ----------
# /<jobname>/<jobid>/results
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/results")
def get_results(jobname, jobid):
    """Get results for job <jobid>

    Returns:
        the <results> element in the UWS schema
        200 OK: text/xml (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user, get_results=True)
        try:
            # Return job results in UWS format
            xml_out = job.results_to_xml()
        finally:
            job.close()
        response.content_type = "text/xml; charset=UTF-8"
        return xml_out
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/results/<rname>")
def get_result(jobname, jobid, rname):
    """Get result <rname> for job <jobid>

    Returns:
        200 OK: text/plain (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        404 Not Found: Result not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"rname={rname} {jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user, get_results=True)
        try:
            # Check if result exists
            if rname not in job.results:
                raise storage.NotFoundWarning(
                    f'Result "{rname}" NOT FOUND for job "{jobid}"'
                )
            # Return result
            response.content_type = "text/plain; charset=UTF-8"
            return str(job.results[rname]["url"])
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/stdout")
def get_stdout(jobname, jobid):
    """Get stdout for job <jobid>

    Returns:
        200 OK: file (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        404 Not Found: Result not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        # Get job properties from DB
        # job = Job(jobname, jobid, user, get_results=True)
        logname = "stdout"
        logroot = f"{settings.JOBDATA_PATH}/{jobid}"
        if not os.path.isfile(os.path.join(logroot, logname + ".log")):
            # TODO: get from manager if not available, only available when EXECUTING
            raise storage.NotFoundWarning(
                f'Log "{logname}" NOT FOUND for job "{jobid}"'
            )
        # Return file
        return static_file(logname + ".log", root=logroot, mimetype="text")
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/stderr")
def get_stderr(jobname, jobid):
    """Get stderr for job <jobid>

    Returns:
        200 OK: file (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        404 Not Found: Result not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        # Get job properties from DB
        # job = Job(jobname, jobid, user, get_results=True)
        logname = "stderr"
        logroot = f"{settings.JOBDATA_PATH}/{jobid}"
        if not os.path.isfile(os.path.join(logroot, logname + ".log")):
            # TODO: get from manager if not available, only available when EXECUTING
            raise storage.NotFoundWarning(
                f'Log "{logname}" NOT FOUND for job "{jobid}"'
            )
        # Return file
        return static_file(logname + ".log", root=logroot, mimetype="text")
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/prov<provtype>")
def get_prov(jobname, jobid, provtype):
    """Get prov for job <jobid>

    Returns:
        200 OK: file (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        404 Not Found: Result not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        # Get job properties from DB
        # job = Job(jobname, jobid, user, get_results=True)
        provname = "provenance." + provtype
        provroot = f"{settings.JOBDATA_PATH}/{jobid}"
        if not os.path.isfile(os.path.join(provroot, provname)):
            raise storage.NotFoundWarning(
                f'Prov file "{provname}" NOT FOUND for job "{jobid}"'
            )
        # Return file
        content_types = {
            "json": "application/json",
            "xml": "text/xml",
            "svg": "image/svg+xml",
        }
        return static_file(provname, root=provroot, mimetype=content_types[provtype])
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# ----------
# /<jobname>/<jobid>/owner
# ----------


@app.route(settings.UWS_SERVER_ENDPOINT + "/<jobname>/<jobid>/owner")
def get_owner(jobname, jobid):
    """Get the owner of the job <jobid>

    Returns:
        200 OK: text/plain: an appropriate identifier as discussed in 3 (on success)
        404 Not Found: Job not found (on NotFoundWarning)
        500 Internal Server Error (on error)
    """
    user = set_user()  # noqa: F841
    try:
        logger.info(f"{jobname} {jobid}")
        # Get job properties from DB
        job = Job(jobname, jobid, user)
        try:
            # Return value
            response.content_type = "text/plain; charset=UTF-8"
            return job.owner
        finally:
            job.close()
    except JobAccessDeniedError as e:
        abort_403(str(e))
    except storage.NotFoundWarning as e:
        abort_404(str(e))
    except Exception:
        abort_500_except()


# ----------
# run server
# ----------


if __name__ == "__main__":
    # Run local web server
    run(app, host="localhost", port=8082, debug=False, reloader=True)
