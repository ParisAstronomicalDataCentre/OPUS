#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Defines classes for UWS objects job and job_list
"""

import datetime as dt
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ETree

import requests
import yaml
from blinker import signal

from . import managers, storage, uws_jdl
from .settings import (
    ACTIVE_PHASES,
    CONTROL_PARAMETERS_KEYS,
    DT_FMT,
    JOB_ATTRIBUTES,
    UWS_PARAMETERS,
    logger,
    settings,
)

# ---------
# Exceptions/Warnings


class JobAccessDeniedError(Exception):
    """User has no right to access job"""

    pass


class TooManyJobsError(Exception):
    """Maximum number of active jobs reached (NJOBS_MAX)"""

    pass


class EntityAccessDeniedError(Exception):
    """User has no right to access job"""

    pass


class ParameterTooLongError(Exception):
    """Parameter value is longer than its storage column"""

    pass


class InvalidInputError(Exception):
    """Input of a job (used entity) missing, or not found (not in the entity store, URL not reachable)"""

    pass


def execution_duration(value):
    """Execution duration of a job in seconds (0 for unlimited), capped at EXECUTION_DURATION_MAX (if not 0)

    Raises ValueError if the value is not an integer, or is negative
    """
    duration = int(value)
    if duration < 0:
        raise ValueError(f"negative execution duration: {duration}")
    duration_max = settings.EXECUTION_DURATION_MAX
    if duration_max and (duration == 0 or duration > duration_max):
        return duration_max
    return duration


# Maximum length of parameter values, as defined for the storage columns (see storage.py)
PARAMETER_MAX_LENGTH = {"runId": 64}  # jobs.run_id
PARAMETER_MAX_LENGTH_DEF = 255  # job_parameters.value


def check_parameter_length(pname, value):
    """Raise ParameterTooLongError if value cannot be stored (PostgreSQL rejects it, SQLite does not)"""
    max_length = PARAMETER_MAX_LENGTH.get(pname, PARAMETER_MAX_LENGTH_DEF)
    if isinstance(value, str) and len(value) > max_length:
        raise ParameterTooLongError(
            f"Value of parameter '{pname}' is too long ({len(value)} characters, max {max_length})"
        )


# ---------
# Helper function


def is_downloadable(url):
    """
    Does the url contain a downloadable resource
    """
    h = requests.head(url, allow_redirects=True)
    header = h.headers
    content_type = header.get("content-type")
    if "html" in content_type.lower():
        logger.warning("Found HTML page, nothing to download")
        return False
    content_length = header.get("content-length", None)
    if content_length and content_length > 2e8:  # 200 mb approx
        logger.warning("File is too large to be downloaded")
        return False
    return True


def get_filename_from_cd(cd):
    """
    Get filename from content-disposition
    """
    if not cd:
        return None
    fname = re.findall('filename="(.+)"', cd)
    if len(fname) == 0:
        return None
    return fname[0]


def is_multiple_input(pdef):
    """True if the input (used entity of the JDL) is a list of files: a file input (url given) with a multiplicity
    of * or more than 1 (an empty multiplicity means one file)"""
    multiplicity = str(pdef.get("multiplicity") or "").strip()
    return bool(pdef.get("url")) and (multiplicity == "*" or (multiplicity.isdigit() and int(multiplicity) > 1))


def unique_file_name(directory, file_name):
    """File name that does not exist yet in directory (prefixed by a number if needed)"""
    name, i = file_name, 1
    while os.path.exists(os.path.join(directory, name)):
        name = f"{i}_{file_name}"
        i += 1
    return name


# ---------
# User class


class User:
    """A user is defined by a name and a persistent ID (TOKEN) or token
    The TOKEN remains constant for a given user using a given client.
    Ideally it is a more general TOKEN set during the authentication (e.g with eduGain/Shibboleth).
    The user name/token can be sent via Basic access authentication
    """

    def __init__(self, name="anonymous", token="anonymous"):
        self.name = name
        self.token = token

    def __str__(self):
        return self.name

    def __eq__(self, other):
        """Override the default Equals behavior"""
        return self.name == other.name and self.token == other.token

    def check_admin(self):
        return self == User(settings.ADMIN_NAME, settings.ADMIN_TOKEN.get_secret_value())


special_users = [
    User(settings.ADMIN_NAME, settings.ADMIN_TOKEN.get_secret_value()),
    User("job_event", settings.JOB_EVENT_TOKEN.get_secret_value()),
    User("maintenance", settings.MAINTENANCE_TOKEN.get_secret_value()),
    User("test_", "test_"),
]


def check_permissions(job):
    """Check if user has rights to create/edit such a job, else raise JobAccessDeniedError"""
    if settings.CHECK_PERMISSIONS:
        if job.user in special_users:
            # logger.debug('Permission granted for special user {} (job {}/{})'.format(job.user.name, job.jobname, job.jobid))
            pass
        else:
            if job.jobname and job.jobname not in ["test_"] and not job.storage.has_access(job.user, job.jobname):
                    raise JobAccessDeniedError(
                        f"User {job.user.name} does not have permission to create/edit {job.jobname} jobs"
                    )
    # else:
    #    logger.debug('Permissions not checked for job {}/{}'.format(job.jobname, job.jobid))


def check_owner(job):
    """Check if user has rights to create/edit such a job, else raise JobAccessDeniedError"""
    if settings.CHECK_OWNER:
        if job.user in special_users:
            pass
        else:
            if job.user == User(job.owner, job.owner_token):
                pass
            else:
                raise JobAccessDeniedError(
                    f"User {job.user.name} is not the owner of the job"
                )


def upper2underscore(inputstring):
    return "".join(
        "_" + char.lower() if char.isupper() else char for char in inputstring
    ).lstrip("_")


# ---------
# Job class


class Job:
    """Job with UWS attributes and methods to create, set and show job information"""

    # Each Job contains:
    # • Exactly one Execution Phase.
    # • Exactly one Execution Duration.
    # • Exactly one Destruction Time
    # • Zero or one Quote.
    # • Exactly one Results List.
    # • Exactly one Owner.
    # • Zero or one Run Identifier.
    # • Zero or one Error.
    # In addition a job has a number of other properties (e.g. creationTime) which are set automatically
    # by the UWS and are not able to be directly manipulated by the client, hence are not represented
    # as separate object.

    def __init__(
        self,
        jobname,
        jobid,
        user,
        get_attributes=True,
        get_parameters=False,
        get_results=False,
        from_post=None,
        from_process_id=False,
        run_check_owner=True,
    ):
        """Initialize from storage or from POST

        from_post should contain the request object if not None
        """
        # Job description
        self.jobname = jobname
        if from_process_id:
            # use process_id to restore jobname and jobid
            self.jobid = None
            self.process_id = jobid
        else:
            if not jobid:
                # Create new jobid
                jobid = settings.new_job_id()
            self.jobid = jobid
            self.process_id = None
        self.user = user
        # Link to the storage, e.g. SQLite, see settings.py
        # self.storage = storage.__dict__[STORAGE + 'JobStorage']()
        # logger.debug('Init storage for job {}'.format(self.jobid))
        self.storage = getattr(storage, settings.STORAGE + "JobStorage")()

        # Check if user has rights to create/edit such a job, else raise JobAccessDeniedError
        check_permissions(self)

        # Link to the job manager, e.g. SLURM, see settings.py
        # self.manager = managers.__dict__[MANAGER + 'Manager']()
        self.manager = getattr(managers, settings.MANAGER + "Manager")()
        # Prepare jdl attribute, see settings.py
        # self.jdl = uws_jdl.__dict__[JDL]()
        self.jdl = getattr(uws_jdl, settings.JDL)()

        # Fill job attributes
        if from_post:
            # Check if max number of running jobs is not reached
            jobs = self.storage.get_list(self, phase=ACTIVE_PHASES, where_owner=True)
            if settings.NJOBS_MAX and len(jobs) >= settings.NJOBS_MAX:
                raise TooManyJobsError(
                    f"Maximum number of active jobs reached for {user.name} ({settings.NJOBS_MAX})"
                )
            # Create a new PENDING job and save to storage
            now = dt.datetime.now()
            destruction = dt.timedelta(
                settings.DESTRUCTION_INTERVAL
            )  # default interval for UWS server
            duration = dt.timedelta(
                0, execution_duration(settings.EXECUTION_DURATION_DEF)
            )  # default duration, then the one of the job definition (see set_from_post)
            self.phase = "PENDING"
            self.quote = duration.total_seconds()
            self.execution_duration = duration.total_seconds()
            self.error = None
            self.creation_time = now.strftime(DT_FMT)
            self.start_time = None  # now.strftime(DT_FMT)
            self.end_time = None  # (now + duration).strftime(DT_FMT)
            self.destruction_time = (now + destruction).strftime(DT_FMT)
            self.owner = user.name
            self.owner_token = user.token
            self.run_id = None
            self.parameters = {}
            self.results = {}
            # Set parameters from POSTed info (the job is saved at the beginning, removed if the creation fails)
            try:
                self.set_from_post(from_post.POST, from_post.files)
            except Exception:
                self._remove_failed_creation()
                raise

        elif get_attributes or get_parameters or get_results:
            # Get from storage
            self.storage.read(
                self,
                get_attributes=get_attributes,
                get_parameters=get_parameters,
                get_results=get_results,
                from_process_id=from_process_id,
            )
            # Check if the user is the owner of the job, else raise JobAccessDeniedError
            if run_check_owner:
                check_owner(self)

        else:
            # Create blank job with None values, do not save to storage
            now = dt.datetime.now()
            self.phase = "UNKONWN"
            self.quote = None
            self.execution_duration = None
            self.error = None
            self.creation_time = now.strftime(DT_FMT)
            self.start_time = None
            self.end_time = None
            self.destruction_time = None
            self.owner = None
            self.owner_token = None
            self.run_id = None
            self.parameters = {}
            self.results = {}

        if not self.jobname:
            logger.debug(f"Attribute jobname not given for jobid {self.jobid}")


    def close(self):
        if hasattr(self, "storage") and self.storage is not None:
            self.storage.close()
            self.storage = None

    # ----------
    # Method to read job description from JDL file
    # ----------

    def get_result_filename(self, rname):
        """Get the filename corresponding to the result name"""
        self.jdl.read(self.jobname)
        if not self.parameters:
            # need to read all parameters
            self.storage.read(
                self, get_attributes=True, get_parameters=True, get_results=True
            )
        if rname in self.parameters:
            # The result filename is a defined parameter of the job
            fname = self.parameters[rname]["value"]
            fname = fname.split("/")[-1]
        elif rname in self.jdl.content["parameters"]:
            # The result filename is a parameter with a default value in the JDL
            fname = self.jdl.content["parameters"][rname]["default"]
        else:
            # The result filename is the name given as default in the JDL
            fname = self.jdl.content["generated"][rname]["default"]
        logger.debug(f"Result filename for '{rname}' is {fname}")
        return fname

    # ----------
    # Method to get job attributes from storage or POST
    # ----------

    def _upload_input(self, pname, f, job_upload_dir, content_type):
        """Save a file uploaded for the input pname, register it in the entity store

        Returns: entity, path of the file"""
        os.makedirs(job_upload_dir, exist_ok=True)
        file_name = unique_file_name(job_upload_dir, f.filename)
        f.save(os.path.join(job_upload_dir, file_name))
        logger.info(f"Input '{pname}' is a file from the form and was uploaded as {file_name}")
        # Add in Used table, check if file already exists in entity store (hash + ID in name or jobid)
        entity = self.storage.register_entity(
            file_name=file_name,
            file_dir=job_upload_dir,
            used_jobid=self.jobid,
            used_role=pname,
            owner=self.user.name,
            owner_token=self.user.token,
            content_type=content_type,
        )
        return entity, f"{job_upload_dir}/{file_name}"

    def _get_input(self, pname, value, url_jdl, job_upload_dir, content_type):
        """Get the file of the input pname given as value: an identifier of the entity store, a URL, or an
        identifier used with the URL template of the JDL (url_jdl)

        Returns: entity, path of the file; None if the value is given as is to the job (no url in the JDL)"""
        # Input is an identifier in the entity store
        store_url = f"{settings.BASE_URL}/store?ID="
        store_url_proxy = f"{settings.UWS_CLIENT_ENDPOINT}/proxy/store?ID="
        in_store = True  # value given as the URL of the entity store of this server
        if store_url in value:
            entity_id = value.split(store_url)[1]
        elif store_url_proxy in value:
            entity_id = value.split(store_url_proxy)[1]
        else:
            entity_id = value
            in_store = False
        entity = self.storage.get_entity(entity_id, silent=True)
        if entity:
            self.storage.add_used(entity_id, self.jobid, role=pname, owner=self.user.name)
            path = f"{entity.get('file_dir')}/{entity.get('file_name')}"
            logger.info(f"Input '{pname}' found in the entity store with ID={entity_id}: {path}")
            return entity, path
        if in_store:
            raise InvalidInputError(f"Input '{pname}': result {entity_id} not found in the entity store")
        # Input is a URL
        if not value:
            raise InvalidInputError(
                f"Input '{pname}' is required: give a file, an identifier of the entity store, or a URL"
            )
        if any(value.startswith(s) for s in ["http://", "https://"]):
            furl = value
        elif url_jdl and any(url_jdl.startswith(s) for s in ["http://", "https://"]):
            # take URL given in JDL, and replace $ID
            furl = url_jdl.replace("$ID", value)
        elif not url_jdl:
            return None
        else:
            raise InvalidInputError(f"Input '{pname}': '{value}' is not an identifier of the entity store, nor a URL")
        # try to upload file from URL
        try:
            r = requests.get(furl, allow_redirects=True, timeout=60)
        except requests.exceptions.RequestException as e:
            logger.warning(f"Cannot upload URL for input '{pname}': {furl}\n{e}")
            raise InvalidInputError(f"Input '{pname}': cannot get {furl} ({type(e).__name__})") from e
        if r.status_code != 200:
            raise InvalidInputError(f"Input '{pname}': cannot get {furl} (HTTP {r.status_code})")
        # file name given by the server, else the end of the URL path
        file_name = get_filename_from_cd(r.headers.get("content-disposition"))
        file_name = os.path.basename(file_name or urllib.parse.urlparse(furl).path) or pname
        os.makedirs(job_upload_dir, exist_ok=True)
        file_name = unique_file_name(job_upload_dir, file_name)
        with open(os.path.join(job_upload_dir, file_name), "wb") as f:
            f.write(r.content)
        entity = self.storage.register_entity(
            file_name=file_name,
            file_dir=job_upload_dir,
            used_jobid=self.jobid,
            used_role=pname,
            owner=self.user.name,
            owner_token=self.user.token,
            content_type=content_type,
        )
        logger.info(f"Input '{pname}' is given as a URL and was uploaded: {furl}")
        # Parameter value is converted to the file name on server (uploaded in job_upload_dir)
        return entity, f"{job_upload_dir}/{file_name}"

    def set_from_post(self, post, files):
        """Set attributes and parameters from POST"""
        logger.info(
            f"POST: {dict(post)}"
        )
        # Check values before anything is saved
        for pname, value in post.items():
            check_parameter_length(pname, value)
        # Read JDL
        self.jdl.read(self.jobname)
        try:
            self.execution_duration = execution_duration(
                self.jdl.content.get("executionDuration", settings.EXECUTION_DURATION_DEF)
            )
        except (TypeError, ValueError):
            logger.warning(f"Invalid executionDuration in the job definition of {self.jobname}, default used")
            self.execution_duration = execution_duration(settings.EXECUTION_DURATION_DEF)
        # OPUS internal attributes
        for pname in ["control_parameters", "csrf_token"]:
            if pname in post:
                post.pop(pname)
        # UWS standard attributes keywords, and other control paramerters (e.g. SLURM)
        for pname in CONTROL_PARAMETERS_KEYS:
            if pname in post:
                value = post.pop(pname)
                self.parameters[pname] = {
                    "value": value,
                    "byref": False,
                    "entity_id": None,
                }
                logger.info(
                    f"Control parameter: '{pname}' = {value}"
                )
                if pname in UWS_PARAMETERS:
                    # remove the prefix uws_ to update the class attribute
                    pname = upper2underscore(
                        pname.split("uws_")[-1]
                    )
                    # self.parameters[pname] = {'value': value, 'byref': False}
                    setattr(self, pname, value)

        # Save job as is for now
        self.storage.save(self, save_attributes=True, save_parameters=True)

        job_upload_dir = os.path.join(settings.UPLOADS_PATH, self.jobid)

        # Search input/used entities as defined in JDL
        for pname, pdef in self.jdl.content.get("used", {}).items():
            content_type = pdef.get("content_type", None)
            url_jdl = pdef.get("url", None)
            multiple = is_multiple_input(pdef)

            # 1/ Input is a file from the form (so an entity), several files for a multiple input
            uploads = files.getall(pname) if hasattr(files, "getall") else ([files[pname]] if pname in files else [])
            if uploads:
                post.pop(pname, None)  # pop pname as the case is treated
                if not multiple:
                    uploads = uploads[-1:]
                inputs = [self._upload_input(pname, f, job_upload_dir, content_type) for f in uploads]
            else:
                # 2/ Input is a value (identifier or URL), or a list of values for a multiple input
                if pname in post:
                    value = post.pop(pname)
                    logger.info(f"Input '{pname}' is a value set from form (identifier or URL): {value}")
                else:
                    value = pdef["default"]
                    logger.info(f"Input '{pname}' is a value set by default (identifier or URL): {value}")
                items = value.replace(",", " ").split() if multiple else [value]
                if multiple and not items:
                    raise InvalidInputError(
                        f"Input '{pname}' is required: give files, identifiers of the entity store, or URLs"
                    )
                inputs = [
                    self._get_input(pname, item, url_jdl, job_upload_dir, content_type) for item in items
                ]
                if not multiple and inputs[0] is None:
                    # value or identifier(s) without access URL in JDL: given as is to the job
                    self.parameters[pname] = {"value": value, "byref": False, "entity_id": None}
                    logger.info(f"Input '{pname}' is kept as a value: {value}")
                    continue

            # Add Input entity to UWS parameters
            if multiple:
                max_files = pdef.get("multiplicity", "")
                if max_files.isdigit() and len(inputs) > int(max_files):
                    raise InvalidInputError(f"Input '{pname}': {len(inputs)} files given, {max_files} at most")
                # list of the identifiers of the entities (see parameters_to_bash)
                value = " ".join(entity["entity_id"] for entity, path in inputs)
                check_parameter_length(pname, value)
                self.parameters[pname] = {"value": value, "byref": True, "entity_id": None}
            else:
                entity, path = inputs[0]
                self.parameters[pname] = {
                    "value": f"file://{path}",
                    "byref": True,
                    "entity_id": entity.get("entity_id", None),
                }

        # Search JDL defined parameters in POST
        for pname in self.jdl.content.get("parameters", {}):
            # Check if it is a used entity
            if pname not in self.parameters:
                # TODO: use JDL to check if value is valid
                ptype = self.jdl.content["parameters"][pname]["datatype"]
                if pname in post:
                    value = post.pop(pname)
                    logger.info(
                        f"Parameter in JDL (set from POST): '{pname}' = {value}"
                    )
                else:
                    # pname not in post, so use default value given in JDL
                    value = self.jdl.content["parameters"][pname]["default"]
                    logger.info(
                        f"Parameter in JDL (set to default): '{pname}' = {value}"
                    )
                self.parameters[pname] = {
                    "value": value,
                    "byref": False,
                    "entity_id": None,
                }
            else:
                # pname not found in POST
                pass

        # Other POST parameters
        for pname in post:
            # Those parameters won't be used for job control, or stored as used entities, but they will be loaded
            # in the environment during execution
            if pname not in ["PHASE"]:
                value = post[pname]
                self.parameters[pname] = {
                    "value": value,
                    "byref": False,
                    "entity_id": None,
                }
                logger.info(
                    f"Parameter not in JDL: '{pname}' = {value}"
                )
        # for fname, f in files.iteritems():
        # Save to storage
        self.storage.save(self, save_attributes=True, save_parameters=True)

    # ----------
    # Method to set a job attribute or parameter
    # ----------

    def set_attribute(self, attr, value):
        """Set job attribute and save to storage"""
        if hasattr(self, attr):
            # self.__dict__[attr] = value
            setattr(self, attr, value)
            # self.save_description()
            self.storage.save(
                self, save_attributes=True, save_parameters=False, save_results=False
            )
        else:
            raise KeyError(attr)

    def set_parameter(self, pname, value):
        """Set job attribute and save to storage"""
        check_parameter_length(pname, value)
        self.parameters[pname]["value"] = value
        # self.save_description()
        self.storage.save(
            self, save_attributes=False, save_parameters=pname, save_results=False
        )

    # ----------
    # Methods to export a job description
    # ----------

    def parameters_to_bash(self, separator="\n", get_files=False):
        """Make parameter file content for given job

        Returns:
            All parameters as a list of bash variables
            Dictionnary of files uploaded (from the 'form' or given as an 'URI')
        """
        self.jdl.read(self.jobname)
        params = ["# Required parameters"]
        # files to get: URLs (downloaded in the working directory), paths on the server with their names in the
        # working directory (unique names, input_<file name>)
        files = {"url": [], "path": [], "name": []}
        used = self.jdl.content.get("used", {})

        def local_file(path, entity_id=None, no_space=False):
            """Add a file of the server to files, return its name in the working directory: <entity_id>_<file name>
            for an entity of the store (as the files downloaded from the store, unique and traceable), else
            input_<file name>"""
            base = path.split("/")[-1]
            if no_space:
                base = re.sub(r"\s+", "_", base)
            prefix = f"{entity_id}_" if entity_id else "input_"
            name = base if base.startswith(prefix) and entity_id else prefix + base
            unique, i = name, 1
            root, ext = os.path.splitext(name)
            while unique in files["name"]:
                # (same file given twice, or same name without entity): <name>_1.<ext>
                unique = f"{root}_{i}{ext}"
                i += 1
            name = unique
            files["path"].append(path)
            files["name"].append(name)
            return name

        def file_value(pvalue, entity_id=None):
            """Convert the value of a file input (URL or file:// path) to the file name in the working directory"""
            # Test if file is given as a URI, prefixed by http*
            if any(s in pvalue for s in ["http://", "https://"]):
                files["url"].append(pvalue)
                return pvalue.split("/")[-1]
            # Test if file was uploaded from the form, and given the "file://" prefix (see self.set_from_post())
            if "file://" in pvalue:
                return local_file(pvalue.split("file://")[-1], entity_id=entity_id)
            return pvalue

        # Job parameters
        for pname, pdict in self.parameters.items():
            pvalue = pdict["value"]
            if get_files:
                if pname in used and is_multiple_input(used[pname]) and pdict.get("byref"):
                    # list of identifiers of the entity store (see self.set_from_post()): space-separated file names
                    names = []
                    for eid in pvalue.split():
                        entity = self.storage.get_entity(eid, silent=True)
                        if not entity:
                            raise InvalidInputError(f"Input '{pname}': {eid} not found in the entity store")
                        path = f"{entity['file_dir']}/{entity['file_name']}"
                        names.append(local_file(path, entity_id=eid, no_space=True))
                    pvalue = " ".join(names)
                else:
                    entity_id = pdict.get("entity_id")
                    pvalue = file_value(pvalue, entity_id=entity_id if entity_id not in ("", "0") else None)
            params.append(pname + '="' + pvalue + '"')
        # Used
        params.append("# Used")
        for pname, pdict in used.items():
            if pname not in self.parameters:
                pvalue = pdict["default"]
                if get_files:
                    pvalue = file_value(pvalue)
                params.append(pname + '="' + pvalue + '"')
        # Results
        params.append("# Results")
        for rname, rdict in self.jdl.content.get("generated", {}).items():
            if rname not in self.parameters:
                rvalue = rdict["default"]
                params.append(rname + '="' + rvalue + '"')
        # Other parameters
        params.append("# Other parameters")
        for pname, pdict in self.jdl.content.get("parameters", {}).items():
            if (pname not in self.parameters) and (pname not in self.results):
                params.append(pname + '="' + pdict["default"] + '"')
        # Return list of bash variables
        if get_files:
            return separator.join(params) + "\n", files
        else:
            return separator.join(params) + "\n"

    def parameters_to_json(self):
        """Make parameter file content for given job

        Returns:
            parameter list as a string
        """
        params = []
        for pname, pdict in self.parameters.items():
            params.append('"{}": "{}"'.format(pname, pdict["value"]))
        return "{" + ", ".join(params) + "}"

    def _parameters_to_xml_fill(self, xml_params):
        # Add each parameter that has a value
        for pname, pdict in self.parameters.items():
            if pdict.get("value", False):
                value = pdict["value"]
                # Check if parameter is referencing an entity
                eid = pdict.get("entity_id", 0)
                if eid and eid != "0":
                    # Convert to URL for XML output
                    url = settings.ARCHIVE_URL.format(ID=pdict["entity_id"])
                    if url.startswith("/"):
                        url = f"{settings.BASE_URL}{url}"
                    value = url
                value = urllib.parse.quote_plus(urllib.parse.unquote_plus(value))
                by_ref = str(pdict["byref"]).lower()
                ETree.SubElement(
                    xml_params,
                    "uws:parameter",
                    attrib={"id": pname, "byReference": by_ref},
                ).text = value

    def parameters_to_xml(self):
        """Returns the XML representation of job parameters"""
        xmlns_uris = {
            "xmlns:uws": "http://www.ivoa.net/xml/UWS/v1.0",
            "xmlns:xlink": "http://www.w3.org/1999/xlink",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:schemaLocation": "http://www.ivoa.net/xml/UWS/v1.0 http://ivoa.net/xml/UWS/UWS-v1.0.xsd",
        }
        xml_params = ETree.Element("uws:parameters", attrib=xmlns_uris)
        # Add each parameter that has a value
        self._parameters_to_xml_fill(xml_params)
        return ETree.tostring(xml_params)

    def _results_to_xml_fill(self, xml_results):
        for rname, r in self.results.items():
            if r["url"]:
                attrib = {
                    "id": rname,
                    "xlink:href": r["url"],
                    "mime-type": r["content_type"] or "text/plain",
                    "name": r.get("file_name", ""),
                    "hash": r.get("hash", ""),
                }
                ETree.SubElement(xml_results, "uws:result", attrib=attrib)

    def results_to_xml(self):
        """Returns the XML representation of job results"""
        xmlns_uris = {
            "xmlns:uws": "http://www.ivoa.net/xml/UWS/v1.0",
            "xmlns:xlink": "http://www.w3.org/1999/xlink",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:schemaLocation": "http://www.ivoa.net/xml/UWS/v1.0 http://ivoa.net/xml/UWS/UWS-v1.0.xsd",
        }
        xml_results = ETree.Element("uws:results", attrib=xmlns_uris)
        # Add each result that has a value
        self._results_to_xml_fill(xml_results)
        return ETree.tostring(xml_results)

    def to_xml(self):
        """Returns the XML representation of a job (uws:job)"""

        def add_sub_elt(root, tag, value, attrib=None):
            if value:
                if not attrib:
                    attrib = {}
                ETree.SubElement(root, tag, attrib=attrib).text = str(value)
            else:
                ETree.SubElement(root, tag, attrib={"xsi:nil": "true"})

        xmlns_uris = {
            "xmlns:uws": "http://www.ivoa.net/xml/UWS/v1.0",
            "xmlns:xlink": "http://www.w3.org/1999/xlink",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:schemaLocation": "http://www.ivoa.net/xml/UWS/v1.0 http://ivoa.net/xml/UWS/UWS-v1.0.xsd",
        }
        xml_job = ETree.Element("uws:job", attrib=xmlns_uris)
        add_sub_elt(xml_job, "uws:jobId", self.jobid)
        add_sub_elt(xml_job, "uws:runId", self.run_id)
        add_sub_elt(xml_job, "uws:ownerId", self.owner)
        add_sub_elt(xml_job, "uws:phase", self.phase)
        add_sub_elt(xml_job, "uws:creationTime", self.creation_time)
        add_sub_elt(xml_job, "uws:startTime", self.start_time)
        add_sub_elt(xml_job, "uws:endTime", self.end_time)
        add_sub_elt(xml_job, "uws:quote", self.quote)
        add_sub_elt(xml_job, "uws:executionDuration", self.execution_duration)
        add_sub_elt(xml_job, "uws:destruction", self.destruction_time)
        xml_params = ETree.SubElement(xml_job, "uws:parameters")
        self._parameters_to_xml_fill(xml_params)
        xml_results = ETree.SubElement(xml_job, "uws:results")
        self._results_to_xml_fill(xml_results)
        add_sub_elt(xml_job, "uws:errorSummary", self.error)
        xml_jobinfo = ETree.SubElement(xml_job, "uws:jobInfo")
        # ETree.SubElement(xml_jobinfo, 'process_id').text = str(self.process_id)
        add_sub_elt(xml_jobinfo, "process_id", str(self.process_id))
        # logger.debug(self.jobid)
        try:
            return ETree.tostring(xml_job)
        except Exception as e:
            raise UserWarning(f"Cannot serialize job {self.jobid}: {e}") from e

    # ----------
    # Metadata management
    # ----------

    def add_result_entry(self, rid, entity):
        # url, content_type, entity_id):
        #             # ['access_url'], entity['content_type'], entity['entity_id'])
        self.results[rid] = {
            "url": entity["access_url"],
            "content_type": entity["content_type"],
            "entity_id": entity["entity_id"],
            "file_name": entity["file_name"],
            "hash": entity["hash"],
        }

    def add_results(self):
        now = dt.datetime.now()
        # TODO: retrieve entity identifiers from internal provenance if present
        ip_name = os.path.join(settings.JOBDATA_PATH, self.jobid, "internal_provenance.json")
        if os.path.isfile(ip_name):
            with open(ip_name) as f:
                pdoc = yaml.safe_load(f)
            if "entity" in pdoc:
                for eid in pdoc["entity"]:
                    eattr = pdoc["entity"][eid]
                    einfo = {}
                    if "prov:location" in eattr:
                        fdir, fname = os.path.split(eattr["prov:location"])
                        einfo["file_name"] = fname
                        if os.path.isfile(
                            os.path.join(settings.RESULTS_PATH, self.jobid, fname)
                        ):
                            einfo["file_dir"] = os.path.join(settings.RESULTS_PATH, self.jobid)
                        elif os.path.isfile(
                            os.path.join(settings.UPLOADS_PATH, self.jobid, fname)
                        ):
                            einfo["file_dir"] = os.path.join(settings.UPLOADS_PATH, self.jobid)
                        elif fdir:
                            einfo["file_dir"] = fdir
                        else:
                            einfo["file_dir"] = "."
                        # register entity from name, file_name, include jobid
                        # einfo["file_name"] = self.jobid + "_" + fname
                        entity = self.storage.register_entity(
                            from_entity=eid,
                            owner=self.owner,
                            owner_token=self.owner_token,
                            **einfo,
                        )
                        logger.info(f"Entity added to job {self.jobid}: {str(entity)}")
        # Read results.yml to know generated results (those that are located in the results directory)
        rf_name = os.path.join(settings.JOBDATA_PATH, self.jobid, "results.yml")
        result_list = {}
        if os.path.isfile(rf_name):
            with open(rf_name) as rf:
                result_list = yaml.safe_load(rf)
        for rname in result_list:
            rinfo = dict(result_list[rname])
            logger.debug(rinfo)
            entity = self.storage.register_entity(
                jobid=self.jobid,
                creation_time=now.strftime(DT_FMT),
                owner=self.owner,
                owner_token=self.owner_token,
                # result_name = rinfo['result_name'],
                # result_value = rinfo['result_value'],
                # hash = rinfo['hash'],
                # content_type = rinfo['content_type'],
                # file_name = rinfo['file_name'],
                # file_dir = rinfo['file_dir'],
                **rinfo,
            )
            rid = rinfo["result_name"]
            if "*" in rinfo["result_value"]:
                rid = rname
            self.add_result_entry(rid, entity)
            # ['access_url'], entity['content_type'], entity['entity_id'])
            logger.info(f"Result added to job {self.jobid}: {rid}")

        # access_url computed for UWS server (retrieve endpoint with entity_id)
        #                     or distant server (url given with $ID to replace by entity_id)

        # # Get JDL to know expected job results (but already done in copy_results() from Manager)
        # if not self.jdl.content:
        #     self.jdl.read(self.jobname)
        # # Check results and all links to db (maybe not all results listed in JDL have been created)
        # for rname, r in self.jdl.content['generated'].iteritems():
        #     rfname = self.get_result_filename(rname)
        #     rfpath = '{}/{}/{}'.format(RESULTS_PATH, self.jobid, rfname)
        #     if os.path.isfile(rfpath):
        #         self.add_result_entry(rname, rfname, r['content_type'])
        #     else:
        #         logger.info('No result for {}'.format(rname))

    def add_logs(self):
        # Link job logs stdout and stderr (added as a result)
        rfdir = f"{settings.JOBDATA_PATH}/{self.jobid}/"
        for rname in ["stdout", "stderr"]:
            rfname = rname + ".log"
            if os.path.isfile(rfdir + rfname):
                url = f"{settings.BASE_URL}/{settings.UWS_SERVER_ENDPOINT}/{self.jobname}/{self.jobid}/{rname}"
                rattr = {
                    "access_url": url,
                    "content_type": "text/plain",
                    "entity_id": None,
                    "file_name": rname,
                    "hash": None,
                }
                self.add_result_entry(rname, rattr)
            else:
                logger.warning(f"Log file missing: {rfname}")

    def add_provenance(self):
        # Create PROV files (added as a result)
        logger.debug("Adding provenance")
        if settings.GENERATE_PROV:
            from . import provenance

            rfdir = f"{settings.JOBDATA_PATH}/{self.jobid}/"
            ptypes = ["json", "xml", "svg"]
            content_types = {
                "json": "application/json",
                "xml": "text/xml",
                "svg": "image/svg+xml",
            }
            try:
                # TODO: check input entities and retrieve their provenance...
                pdoc = provenance.job2prov(self.jobid, self.user, show_generated=True)
                # TODO: merge with internal provenance (retrieve entity identifiers and save them instead ?
                provenance.prov2json(pdoc, rfdir + "provenance.json")
                provenance.prov2xml(pdoc, rfdir + "provenance.xml")
            except Exception as e:
                logger.error("ERROR in provenance files creation: " + str(e))
                raise
            try:
                provenance.prov2svg(pdoc, rfdir + "provenance.svg")
            except Exception as e:
                logger.error("ERROR in provenance svg creation: " + str(e))
                raise
            for ptype in ptypes:
                # PROV JSON
                rname = "prov" + ptype
                rfname = "provenance." + ptype
                if os.path.isfile(rfdir + rfname):
                    url = f"{settings.BASE_URL}/{settings.UWS_SERVER_ENDPOINT}/{self.jobname}/{self.jobid}/prov{ptype}"
                    rattr = {
                        "access_url": url,
                        "content_type": content_types[ptype],
                        "entity_id": None,
                        "file_name": rfname,
                        "hash": None,
                    }
                    self.add_result_entry(rname, rattr)
                else:
                    logger.warning(f"Provenance file missing: {rfname}")

    # ----------
    # Actions on a job
    # ----------

    def start(self):
        """Start job

        Job can be started only if it is in PENDING state
        """
        # Test if status is PENDING as expected
        if self.phase == "PENDING":
            process_id = self.manager.start(self)
        else:
            raise UserWarning(f"Job {self.jobid} is not in the PENDING state")
        try:
            # Test if process_id is an integer
            process_id = int(process_id)
        except ValueError as e:
            raise RuntimeError(
                f"Bad process_id returned for job {self.jobid}:\nprocess_id:\n{process_id}"
            ) from e
        self.process_id = process_id
        # No need to change times: job not started yet
        # now = dt.datetime.now()
        # duration = dt.timedelta(0, self.execution_duration)
        # destruction = dt.timedelta(DESTRUCTION_INTERVAL)
        # self.start_time = now.strftime(DT_FMT)
        # self.end_time = None  # (now + duration).strftime(DT_FMT)
        # self.destruction_time = (now + destruction).strftime(DT_FMT)
        # Change phase to QUEUED
        self.change_status("QUEUED")

    def abort(self):
        """Abort job

        Job can be aborted if it is in one of the following states:
        - PENDING
        - QUEUED / HELD / SUSPENDED
        - EXECUTING
        """
        if self.phase in ["PENDING"]:
            pass
        elif self.phase in ["QUEUED", "HELD", "SUSPENDED", "EXECUTING"]:
            # Send command to manager
            self.manager.abort(self)
        else:
            raise UserWarning(
                f"Job {self.jobid} cannot be aborted while in phase {self.phase}"
            )
        # Change phase to ABORTED
        self.change_status("ABORTED", "Job aborted by user " + self.user.name)

    def archive(self):
        """Archive job: the files of its results are deleted, its description is kept

        The result files and the uploaded files of the job are removed. The results of the job and their entities are
        kept, as its logs and provenance files (job data directory): they are needed for the provenance.
        """
        self.change_status("ARCHIVED", f"Job archived (phase was {self.phase})")
        self.remove_result_files()

    def result_files_dirs(self):
        """Existing directories of the result files and uploaded files of the job (removed when it is archived)"""
        paths = [f"{settings.RESULTS_PATH}/{self.jobid}", f"{settings.UPLOADS_PATH}/{self.jobid}"]
        return [path for path in paths if os.path.isdir(path)]

    def remove_result_files(self):
        """Remove the result files and the uploaded files of the job (archived job: its description, logs and
        provenance are kept), e.g. for a job archived by a previous version, which kept the files"""
        for path in self.result_files_dirs():
            shutil.rmtree(path)
        logger.info(f"Result files of job {self.jobid} deleted (archived)")

    def _remove_failed_creation(self):
        """Remove the job, its files and its uploaded entities, after a failed creation (see __init__)"""
        try:
            self.storage.remove_entities_in_dir(os.path.join(settings.UPLOADS_PATH, self.jobid))
            self.delete()
            logger.info(f"Job {self.jobname} {self.jobid} removed (creation failed)")
        except Exception as e:
            logger.warning(f"Cannot remove the job {self.jobid} after a failed creation: {e}")

    def delete(self):
        """Delete job

        Job can be deleted at any time.
        """
        if self.phase not in ["PENDING"]:
            # Send command to manager
            self.manager.delete(self)
        # Remove uploaded files corresponding to jobid if needed
        uploads_dir = f"{settings.UPLOADS_PATH}/{self.jobid}"
        if os.path.isdir(uploads_dir):
            shutil.rmtree(uploads_dir)
        # Remove jobdata files corresponding to jobid if needed
        jobdata_dir = f"{settings.JOBDATA_PATH}/{self.jobid}"
        if os.path.isdir(jobdata_dir):
            shutil.rmtree(jobdata_dir)
        # Remove results files corresponding to jobid if needed
        results_dir = f"{settings.RESULTS_PATH}/{self.jobid}"
        if os.path.isdir(results_dir):
            shutil.rmtree(results_dir)
        # Remove job and entities from storage
        # TODO: remove or keep entities ? may break the provenance...
        self.storage.remove_entity(jobid=self.jobid)
        self.storage.delete(self)

    def get_status(self):
        """Get job status

        Job can get its status from the manager if it has been started and it is not in a final phase:
        - QUEUED / HELD / SUSPENDED
        - EXECUTING
        """
        if self.phase not in ["PENDING", "COMPLETED", "ERROR", "ABORTED", "UNKNOWN"]:
            # Send command to manager
            new_phase = self.manager.get_status(self)
            if new_phase != self.phase:
                # Change phase
                self.change_status(new_phase)
        return self.phase

    def change_status(self, new_phase, error=""):
        """Update job object, e.g. from a job_event or from get_status if phase has changed

        Job can be updated if it has been started and it is not in a final phase:
        - QUEUED / HELD / SUSPENDED
        - EXECUTING
        """
        now = dt.datetime.now()
        if self.phase in [
            "PENDING",
            "QUEUED",
            "EXECUTING",
            "HELD",
            "SUSPENDED",
            "ERROR",
            "UNKNOWN",
        ]:
            if new_phase not in [
                "QUEUED",
                "EXECUTING",
                "HELD",
                "SUSPENDED",
                "ABORTED",
                "ERROR",
                "COMPLETED",
                "ARCHIVED",
            ]:
                raise UserWarning(
                    f"Phase change not allowed: {self.phase} --> {new_phase}"
                )
        else:
            # phase is in ['COMPLETED', 'ABORTED', 'ARCHIVED']
            if new_phase in ["ARCHIVED"]:
                if self.phase not in ["COMPLETED", "ABORTED", "ERROR"]:
                    raise UserWarning(
                        f"Job {self.jobid} cannot be updated to {new_phase} while in phase {self.phase}"
                    )
            else:
                raise UserWarning(
                    f"Job {self.jobid} cannot be updated to {new_phase} while in terminal phase {self.phase}"
                )
        # Set start_time
        if new_phase in ["QUEUED"]:
            self.start_time = now.strftime(DT_FMT)
        if new_phase in ["COMPLETED", "ABORTED", "ERROR"] and self.phase not in ["ERROR"]:
                # Get results, logs
                try:
                    self.end_time = now.strftime(DT_FMT)
                    self.manager.get_jobdata(self)
                    # Add results, logs, provenance (if they exist...) to job control db
                    self.add_results()
                    self.add_logs()
                except Exception:
                    self.phase = "ERROR"
                    error = f"Cannot get jobdata for job {self.jobid}"
                    logger.error(error)
                    if self.error:
                        self.error += ". " + error
                    else:
                        self.error = error
                    self.end_time = now.strftime(DT_FMT)
                    self.storage.save(self)
                    change_status_signal = signal("job_status")
                    result = change_status_signal.send(
                        "change_status", sig_jobid=self.jobid, sig_phase=self.phase
                    )
                    raise
        # Increment error message if needed
        if new_phase in ["ERROR", "ABORTED", "ARCHIVED"]:
            # Set job.error or add
            if self.error:
                self.error += ". " + error
            else:
                self.error = error
            # If phase is already ABORTED, keep it
            if self.phase == "ABORTED":
                new_phase = "ABORTED"
        # Set end_time
        if new_phase in ["COMPLETED", "ABORTED"]:
            self.end_time = now.strftime(DT_FMT)
        if new_phase == "ERROR" and self.phase != "ERROR":
            self.end_time = now.strftime(DT_FMT)
        # Update phase
        self.phase = new_phase
        # Save job description
        self.storage.save(self)
        # Send signal (e.g. if WAIT command expecting signal)
        change_status_signal = signal("job_status")
        result = change_status_signal.send(
            "change_status", sig_jobid=self.jobid, sig_phase=self.phase
        )
        # logger.debug('Signal sent for status change ({} --> {}). Results: \n{}'.format(previous_phase, self.phase, str(result)))
        # Add provenance files
        if new_phase in ["COMPLETED"]:
            try:
                self.add_provenance()
                self.storage.save(self)
            except Exception:
                error = f"Cannot generate provenance files for job {self.jobid}"
                logger.warning(error, exc_info=True)


# -------------
# JobList class


class JobList:
    """JobList with attributes and function to fetch from storage and return as XML"""

    def __init__(
        self,
        jobname,
        user,
        phase=None,
        after=None,
        last=None,
        where_owner=True,
        include_archived=False,
    ):
        self.jobname = jobname
        self.jobid = "joblist"
        self.user = user
        # Link to the storage, e.g. SQLAlchemyJobStorage, see settings.py
        # logger.debug('Init storage for joblist')
        self.storage = getattr(storage, settings.STORAGE + "JobStorage")()

        # Check if user has rights to create/edit such a job, else raise JobAccessDeniedError
        check_permissions(self)

        # Check if user is admin, then get all jobs
        if user.check_admin():
            where_owner = False
            # logger.debug('User is the admin: list all jobs')

        self.jobs = self.storage.get_list(
            self,
            phase=phase,
            after=after,
            last=last,
            where_owner=where_owner,
            include_archived=include_archived,
        )

    def close(self):
        if hasattr(self, "storage") and self.storage is not None:
            self.storage.close()
            self.storage = None

    def to_xml(self):
        """Returns the XML representation of jobs (uws:jobs)"""
        # xml_out = [
        #     '<?xml version="1.0" encoding="UTF-8"?>',
        #     '<uws:jobs ',
        #     'xmlns:uws="http://www.ivoa.net/xml/UWS/v1.0" ',
        #     'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" ',
        #     'xsi:schemaLocation="http://www.ivoa.net/xml/UWS/v1.0 http://ivoa.net/xml/UWS/UWS-v1.0.xsd" ',
        #     'xmlns:xlink="http://www.w3.org/1999/xlink">',
        # ]
        # for job in self.jobs:
        #     href = '{}/{}/{}'.format(BASE_URL, self.jobname, job['jobid'])
        #     xml_out.append('<uws:jobref id="{}" xlink:href="{}">'.format(job['jobid'], href))
        #     xml_out.append('<uws:phase>{}</uws:phase>'.format(job['phase']))
        #     xml_out.append('</uws:jobref>')
        # xml_out.append('</uws:jobs>')
        # return ''.join(xml_out)

        xmlns_uris = {
            "xmlns:uws": "http://www.ivoa.net/xml/UWS/v1.0",
            "xmlns:xlink": "http://www.w3.org/1999/xlink",
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:schemaLocation": "http://www.ivoa.net/xml/UWS/v1.0 http://ivoa.net/xml/UWS/UWS-v1.0.xsd",
        }
        xml_jobs = ETree.Element("uws:jobs", attrib=xmlns_uris)
        for job in self.jobs:
            href = "{}/{}/{}".format(settings.BASE_URL, self.jobname, job["jobid"])
            xml_job = ETree.SubElement(
                xml_jobs,
                "uws:jobref",
                attrib={
                    "id": job["jobid"],
                    "xlink:href": href,
                },
            )
            ETree.SubElement(xml_job, "uws:phase").text = job["phase"]
            ETree.SubElement(xml_job, "uws:runId").text = job["run_id"]
            if self.user.check_admin():
                ETree.SubElement(xml_job, "uws:ownerId").text = job["owner"]
            ETree.SubElement(xml_job, "uws:creationTime").text = str(
                job["creation_time"]
            )
        try:
            return ETree.tostring(xml_jobs)
        except Exception as e:
            raise UserWarning(f"Cannot serialize joblist: {e}") from e

    def to_html(self):
        """Returns the HTML representation of jobs"""
        html = ""
        for row in self.jobs:
            # Job ID
            jobid = row["jobid"]
            job = Job(
                self.jobname,
                jobid,
                self.user,
                get_attributes=True,
                get_parameters=True,
                get_results=True,
            )
            html += "<h3>Job " + jobid + "</h3>"
            for k in JOB_ATTRIBUTES:
                html += k + " = " + str(getattr(job, k)) + "<br>"
            # Parameters
            html += "<strong>Parameters:</strong><br>"
            for pname, p in job.parameters.items():
                html += pname + " = " + p["value"] + "<br>"
            # Results
            html += "<strong>Results</strong><br>"
            for rname, r in job.results.items():
                html += "{} ({}): {} <br>".format(
                    str(rname), r["content_type"], r["url"]
                )
        return html
