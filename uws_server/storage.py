#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Those classes handle the storage of the job information on the server
(e.g. files, relational database, ...)

Specific functions are expected for a storage class to save and read job information:
* save
* read
* delete
* get_job_list

Rq: sometimes we need access to the job attributes only, not the parameters or results,
therefore it is possible to retrieve only attributes, parameters or results so as to limit
the number of database access (in the case of a relational database)
"""

import hashlib
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import declarative_base, sessionmaker

from .settings import JOB_ATTRIBUTES, logger, settings

# ---------
# Register a Custom Adapter for SQLite


def adapt_datetime(value: datetime) -> str:
    return value.isoformat()

def adapt_date(value: date) -> str:
    return value.isoformat()

# Register the adapters globally
sqlite3.register_adapter(datetime, adapt_datetime)
sqlite3.register_adapter(date, adapt_date)


# ---------
# Exceptions/Warnings


class NotFoundWarning(Warning):
    """Warning used if Storage does not contain the information"""

    pass


# ---------
# Storage classes


class JobStorage:
    """
    Manage job information storage. This class defines required functions executed
    by the UWS server save(), read(), delete()
    """

    def save(self, job, save_attributes=True, save_parameters=True, save_results=True):
        """Save job information to storage (attributes, parameters and results)"""
        pass

    def read(
        self,
        job,
        get_attributes=True,
        get_parameters=True,
        get_results=True,
        from_process_id=False,
    ):
        """Read job information from storage"""
        pass

    def delete(self, job):
        """Delete job information from storage"""
        pass

    def get_list(self, joblist, phase=None, where_owner=True):
        """Get job list from storage"""
        pass


class UserStorage:
    """
    Manage user information storage.
    """

    def get_users(self):
        """Get list of users with their token and roles"""
        pass

    def add_user(self, name, token, roles=""):
        """Add user"""
        pass

    def remove_user(self, name, token):
        """Remove user from storage"""
        pass

    def update_user(self, name, key, value):
        """Update user attribute"""
        pass

    def is_active(self, name, token):
        """Check if the account name + token is active (True if not found)"""
        return True

    def add_role(self, name, token, role=""):
        """Add role to user, i.e. access to a job"""
        pass

    def remove_role(self, name, token, role=""):
        """Remove role from user, i.e. access to a job"""
        pass

    def has_role(self, name, token, role=""):
        """Check if user has role"""
        pass

    def has_access(self, user, jobname):
        """Check if user has access to the job"""
        pass


class EntityStorage:
    """
    Manage Entity storage.
    """

    def get_hash(self, path):
        """Generate SHA hash for given file
        :param fname:
        :return: hax hash
        """
        BUF_SIZE = 65536  # lets read stuff in 64kb chunks!  # noqa: N806
        sha = getattr(hashlib, "sha" + settings.SHA_ALGO)()
        with open(path, "rb") as f:
            while True:
                data = f.read(BUF_SIZE)
                if not data:
                    break
                sha.update(data)
        return sha.hexdigest()

    def register_entity(
        self,
        jobid,
        file_name,
        file_url,
        file_dir=None,
        hash=None,
        owner="anonymous",
        owner_token="anonymous",
    ):
        """Add entity, store hash and properties, return entity_id"""
        pass

    def remove_entity(self, entity_id, owner="anonymous", owner_token="anonymous"):
        """Remove entity"""
        pass

    def add_used(self, entity_id, jobid, role=None, owner=None):
        """Add Used relation: the entity is used by the job"""
        pass

    def get_entity(self, entity_id):
        """Return all entity attributes"""
        pass

    def search_entity(
        self,
        entity_id=None,
        jobid=None,
        result_name=None,
        file_name=None,
        hash=None,
        owner="anonymous",
        owner_token="anonymous",
    ):
        """Search entity, return all entity attributes, maybe for several entities"""
        pass


# ----------
# SQLAlchemy


class SQLAlchemyJobStorage(JobStorage, UserStorage, EntityStorage):

    def __init__(self, db_string=settings.SQLALCHEMY_DB):
        self.engine = create_engine(
            db_string
        )  # , connect_args={'check_same_thread': False})
        self.Base = declarative_base()
        # self.Base = automap_base()
        # dt_format = u'%(year)04d/%(month)02d/%(day)02dT%(hour)02d:%(min)02d:%(second)02d'
        # dt_regexp = u'(\d+)/(\d+)/(\d+)T(\d+):(\d+):(\d+)'
        # mydatetime = DateTime().with_variant(sqlite.DATETIME(storage_format=dt_format, regexp=dt_regexp), 'sqlite')
        # mydatetime = DateTime().with_variant(sqlite.TIMESTAMP(), 'sqlite')
        if settings.STORAGE_TYPE == "SQLite":
            mydatetime = DateTime().with_variant(String(19), "sqlite")
            myboolean = Boolean().with_variant(String(5), "sqlite")
        else:
            mydatetime = DateTime()
            myboolean = Boolean()

        class Job(self.Base):
            __tablename__ = "jobs"
            jobid = Column(String(80), primary_key=True)  # uuid: max=36
            jobname = Column(String(255))
            phase = Column(String(10))
            quote = Column(Integer(), nullable=True)
            execution_duration = Column(Integer(), nullable=True)
            error = Column(Text(), nullable=True)
            creation_time = Column(mydatetime)
            start_time = Column(mydatetime, nullable=True)
            end_time = Column(mydatetime, nullable=True)
            destruction_time = Column(mydatetime, nullable=True)
            owner = Column(String(64), nullable=True)
            owner_token = Column(String(128), nullable=True)
            run_id = Column(String(64), nullable=True)
            process_id = Column(BigInteger(), nullable=True)

        class Parameter(self.Base):
            __tablename__ = "job_parameters"
            jobid = Column(
                String(80), ForeignKey("jobs.jobid"), primary_key=True
            )  # uuid: max=36
            name = Column(String(255), primary_key=True)
            value = Column(String(255), nullable=True)
            byref = Column(myboolean, default=False, nullable=True)
            # from_entity = Column(myboolean, default=False, nullable=True)
            entity_id = Column(
                String(255), ForeignKey("entities.entity_id"), nullable=True
            )

        class Result(self.Base):
            __tablename__ = "job_results"
            jobid = Column(
                String(80), ForeignKey("jobs.jobid"), primary_key=True
            )  # uuid: max=36
            name = Column(String(255), primary_key=True)
            url = Column(String(255), nullable=True)
            content_type = Column(String(64), nullable=True)
            entity_id = Column(
                String(255), ForeignKey("entities.entity_id"), nullable=True
            )

        class User(self.Base):
            __tablename__ = "users"
            # A user is identified by name + token: the same name (e.g. an email) can have
            # several accounts, one per token (e.g. one per client), with their own roles
            # and jobs (see migrate_users.py for databases created by previous versions)
            name = Column(String(80), primary_key=True)
            token = Column(String(255), primary_key=True, default=settings.new_token)
            roles = Column(String(255), default="")
            active = Column(Boolean(), default=True)
            first_connection = Column(mydatetime)
            # last_login = Column(mydatetime)
            # TODO: add last_connection, ips?,
            # TODO: roles as a table with FK to jobnames,

        class Entity(self.Base):
            __tablename__ = "entities"
            entity_id = Column(String(80), primary_key=True)
            value = Column(String(255), nullable=True)
            file_name = Column(String(255), nullable=True)
            file_dir = Column(String(255), nullable=True)
            hash = Column(String(255), nullable=True)
            # hash_type = Column(String(255), nullable=True)
            creation_time = Column(mydatetime)
            content_type = Column(String(255), nullable=True)
            access_url = Column(String(255), nullable=True)
            owner = Column(String(64))
            # owner = name + token, as for jobs (see migrate_users.py for databases created by previous versions)
            owner_token = Column(String(128), nullable=True)
            # was generated by:
            jobid = Column(
                String(80), ForeignKey("jobs.jobid"), nullable=True
            )  # uuid: max=36
            result_name = Column(String(255), nullable=True)
            result_value = Column(String(255), nullable=True)
            # derivation
            from_entity = Column(String(80), nullable=True)

        class Used(self.Base):
            __tablename__ = "used"
            entity_id = Column(
                String(80), ForeignKey("entities.entity_id"), primary_key=True
            )
            jobid = Column(
                String(80), ForeignKey("jobs.jobid"), primary_key=True
            )  # uuid: max=36
            role = Column(String(255), nullable=True)
            owner = Column(String(64), nullable=True)

        # self.Base.prepare(self.engine, reflect=True)
        self.Base.metadata.create_all(self.engine)
        self.Job = Job  # self.Base.classes.jobs
        self.Parameter = Parameter  # self.Base.classes.job_parameters
        self.Result = Result  # self.Base.classes.job_results
        self.User = User
        self.Entity = Entity
        self.Used = Used
        self.Session = sessionmaker(bind=self.engine)
        # TODO: use get_session each time, and be sure to close it
        # self.session = self.Session()

    @contextmanager
    def get_session(self):
        """Yield a session and ensure it is closed."""
        session = self.Session()
        try:
            yield session
        finally:
            session.close()

    def close(self):
        if hasattr(self, "engine") and self.engine is not None:
            self.engine.dispose()
            self.engine = None

    # ----------
    # UserStorage methods

    def get_users(self, name=None, token=None):
        """Get list of users with their token and roles"""
        with self.get_session() as session:
            if name:
                if token:
                    rows = (
                        session.query(self.User)
                        .filter_by(name=name, token=token)
                        .all()
                    )
                else:
                    rows = session.query(self.User).filter_by(name=name).all()
            else:
                rows = session.query(self.User).all()
        users = []
        if rows:
            users = [r.__dict__ for r in rows]
        else:
            logger.error("No user found in db")
        return users

    def add_user(self, name, token=None, roles=None):
        """Add user"""
        with self.get_session() as session:
            if token:
                row = (
                    session.query(self.User).filter_by(name=name, token=token).first()
                )
            else:
                logger.debug("No token given, it will be automatically generated")
                row = session.query(self.User).filter_by(name=name).first()
            if not row:
                d = {
                    "name": name,
                    "first_connection": datetime.now(),
                }
                if token:
                    d["token"] = token
                if roles:
                    d["roles"] = roles
                # new account (never update the token of an existing account)
                u = self.User(**d)
                session.add(u)
                try:
                    session.commit()
                    logger.info(f"User {name} added to db")
                except IntegrityError:
                    # added by a parallel request (first requests of a new user)
                    session.rollback()
                    logger.debug(f"User {name} already added to db")
            # else:
            #    logger.debug('User {} already exists in db'.format(name))

    def remove_user(self, name, token=None):
        """Remove user from storage"""
        with self.get_session() as session:
            if token:
                row = (
                    session.query(self.User).filter_by(name=name, token=token).first()
                )
            else:
                logger.debug("No token given")
                rows = session.query(self.User).filter_by(name=name).all()
                if len(rows) > 1:
                    logger.warning(
                        f"No user removed: more than one user found with name {name}."
                    )
                    return ""
                row = rows[0] if rows else None
            if row:
                session.delete(row)
                session.commit()
                logger.info(f"User {name} removed from db")
                return name
            else:
                logger.error(f"User {name} was not removed from db")
                return ""

    def update_user(self, name, key, value, token=None):
        """Update user attribute"""
        with self.get_session() as session:
            if token:
                row = (
                    session.query(self.User).filter_by(name=name, token=token).first()
                )
            else:
                logger.debug("No token given")
                row = session.query(self.User).filter_by(name=name).first()
            # row = session.query(self.User).filter_by(name=name, token=token).first()
            if row:
                setattr(row, key, value)
                session.commit()
                logger.debug(f"User {name} updated: {key}={value}")
                return name
            else:
                logger.error(f"User {name} not found in db")

    def is_active(self, name, token):
        """Check if the account name + token is active (True if not found, or not set)"""
        with self.get_session() as session:
            row = session.query(self.User).filter_by(name=name, token=token).first()
            return row is None or row.active is not False

    def get_roles(self, user):
        with self.get_session() as session:
            row = (
                session.query(self.User)
                .filter_by(name=user.name, token=user.token)
                .first()
            )
        roles = []
        if row:
            roles = row.roles.split(",")
        return roles

    def add_role(self, name, token, role=""):
        """Add role to user, i.e. access to a job"""
        with self.get_session() as session:
            row = session.query(self.User).filter_by(name=name, token=token).first()
            if row:
                roles = row.roles.split(",")
                if role in roles:
                    logger.debug(f'Role "{role}" already set for user {name}')
                else:
                    roles.append(role)
                    row.roles = ",".join(roles)
                    session.merge(row)
                    session.commit()
                    logger.debug(f'Role "{role}" added for user {name}')
            else:
                logger.error(f"User {name} not found in db")

    def remove_role(self, name, token, role=""):
        """Get job list from storage, i.e. access to a job"""
        with self.get_session() as session:
            row = session.query(self.User).filter_by(name=name, token=token).first()
            if row:
                roles = row.roles.split(",")
                if role in roles:
                    roles.remove(role)
                    row.roles = ",".join(roles)
                    session.merge(row)
                    session.commit()
                    logger.debug(f'Role "{role}" removed for user {name}')
                else:
                    logger.debug(f'Role "{role}" not found for user {name}')
            else:
                logger.error(f"User {name} not found in db")

    def has_role(self, name, token, role=""):
        with self.get_session() as session:
            row = session.query(self.User).filter_by(name=name, token=token).first()
        if row:
            roles = row.roles.split(",")
            if ("all" in roles) or (role in roles):
                # logger.debug('Role \"{}\" found for user {}:{}'.format(role, name, token))
                return True
            else:
                logger.debug(f'Role "{role}" not found for user {name}')
                return False

    def has_access(self, user, jobname):
        """Check if user has access to the job, i.e that job is in list of roles"""
        if user.check_admin():
            return True
        return self.has_role(user.name, user.token, role=jobname)

    # ----------
    # JobStorage methods

    def _save_parameter(self, job, pname):
        # Save job parameter to db
        eid = job.parameters[pname]["entity_id"]
        if not eid or eid == "0":
            eid = None
        d = {
            "jobid": job.jobid,
            "name": pname,
            "value": job.parameters[pname]["value"],
            "byref": job.parameters[pname]["byref"],
            "entity_id": eid,
        }
        p = self.Parameter(**d)
        with self.get_session() as session:
            session.merge(p)
            session.commit()

    def _save_result(self, job, rname):
        # Save job result to db
        d = {
            "jobid": job.jobid,
            "name": rname,
            "url": job.results[rname]["url"],
            "content_type": job.results[rname]["content_type"],
            "entity_id": job.results[rname]["entity_id"],
        }
        r = self.Result(**d)
        with self.get_session() as session:
            session.merge(r)
            session.commit()

    def save(self, job, save_attributes=True, save_parameters=True, save_results=True):
        """Save job information to storage (attributes, parameters and results)"""
        if save_attributes:
            # Save job description to db
            d = {col: job.__dict__[col] for col in JOB_ATTRIBUTES}
            j = self.Job(**d)
            with self.get_session() as session:
                session.merge(j)
                session.commit()
        if save_parameters:
            if isinstance(save_parameters, str):
                # Save the given job parameter to db
                pname = save_parameters
                self._save_parameter(job, pname)
            else:
                # Save all job parameters to db
                for pname in list(job.parameters.keys()):
                    self._save_parameter(job, pname)
        if save_results:
            # Save job results to db
            for rname in list(job.results.keys()):
                self._save_result(job, rname)

    def read(
        self,
        job,
        get_attributes=True,
        get_parameters=True,
        get_results=True,
        from_process_id=False,
    ):
        """Read job information from storage"""
        with self.get_session() as session:
            if get_attributes:
                if from_process_id:
                    # Query db for jobname and jobid using process_id
                    row = (
                        session.query(self.Job)
                        .filter_by(process_id=job.process_id)
                        .first()
                    )
                    if not row:
                        raise NotFoundWarning(
                            f"Job with process_id={job.process_id} NOT FOUND"
                        )
                    # job.jobname = row.jobname
                    # job.jobid = row.jobid
                else:
                    row = session.query(self.Job).filter_by(jobid=job.jobid).first()
                    if not row:
                        raise NotFoundWarning(f'Job "{job.jobid}" NOT FOUND')
                for k in JOB_ATTRIBUTES:
                    if k in list(row.__dict__.keys()):
                        job.__dict__[k] = row.__dict__[k]
            if get_parameters:
                # Query db for job parameters
                params = session.query(self.Parameter).filter_by(jobid=job.jobid).all()
                # Format results to a parameter dict
                params_dict = {
                    row.name: {
                        "value": row.value,
                        "byref": row.byref,
                        "entity_id": row.entity_id,
                    }
                    for row in params
                }
                job.parameters = params_dict
            else:
                job.parameters = {}
            if get_results:
                # Query db for job results
                results = session.query(self.Result).filter_by(jobid=job.jobid).all()
                results_dict = {}
                for rrow in results:
                    rrow_dict = {
                        "url": rrow.url,
                        "content_type": rrow.content_type,
                        "entity_id": rrow.entity_id,
                    }
                    entity = (
                        session.query(self.Entity)
                        .filter_by(entity_id=rrow.entity_id)
                        .first()
                    )
                    if entity:
                        # logger.debug(entity)
                        rrow_dict["file_name"] = entity.entity_id + "_" + entity.file_name
                        rrow_dict["hash"] = entity.hash
                    results_dict[rrow.name] = rrow_dict
                job.results = results_dict
            else:
                job.results = {}

    def delete(self, job):
        """Delete job information from storage"""
        with self.get_session() as session:
            session.query(self.Parameter).filter_by(jobid=job.jobid).delete()
            session.query(self.Result).filter_by(jobid=job.jobid).delete()
            session.query(self.Job).filter_by(jobid=job.jobid).delete()
            session.commit()

    def get_list(
        self,
        joblist,
        phase=None,
        after=None,
        last=None,
        where_owner=True,
        include_archived=False,
    ):
        """Get job list from storage, newest first (last: only the given number of most recent jobs, UWS 1.1)"""
        with self.get_session() as session:
            query = session.query(self.Job).filter_by(jobname=joblist.jobname)
            if phase:
                query = query.filter(self.Job.phase.in_(phase))
            elif not include_archived:
                query = query.filter(self.Job.phase.notin_(["ARCHIVED"]))
            if after:
                query = query.filter(self.Job.creation_time >= after)
            if where_owner:
                query = query.filter_by(owner=joblist.user.name)
                query = query.filter_by(owner_token=joblist.user.token)
            query = query.order_by(self.Job.creation_time.desc())
            if last:
                query = query.limit(last)
            jobs = query.all()
            djobs = [job.__dict__ for job in jobs]
            return djobs

    # ----------
    # EntityStorage methods

    def remove_entities_in_dir(self, file_dir):
        """Remove the entities of the files of a directory (e.g. files uploaded for a job)"""
        with self.get_session() as session:
            entity_ids = [e.entity_id for e in session.query(self.Entity).filter_by(file_dir=file_dir)]
            if entity_ids:
                session.query(self.Used).filter(self.Used.entity_id.in_(entity_ids)).delete(synchronize_session=False)
                session.query(self.Entity).filter(self.Entity.entity_id.in_(entity_ids)).delete(synchronize_session=False)
                session.commit()

    def add_used(self, entity_id, jobid, role=None, owner=None):
        """Add Used relation: the entity is used by the job"""
        with self.get_session() as session:
            session.merge(self.Used(entity_id=entity_id, jobid=jobid, role=role, owner=owner))
            session.commit()
        logger.info(f"Adding Used relation (entity_id={entity_id}, jobid={jobid}, role={role})")

    def register_entity(self, **kwargs):
        # jobid, result_name, file_name, file_dir=None, access_url=None, hash=None, content_type=None,
        # owner='anonymous', owner_token='anonymous'):
        """Find or add entity, store hash and properties, return entity_id"""
        entity = {}
        # Check for required attributes in kwargs
        # for k in ['owner']:
        #     if not k in kwargs:
        #         raise UserWarning('Attribute {} is missing to register an entity'.format(k))

        with self.get_session() as session:
            # Files
            if "file_name" in kwargs:
                if "file_dir" not in kwargs:
                    logger.warning(f"No file_dir given for file entity: {kwargs}")
                    kwargs["file_dir"] = "."
                # Redefine file_dir if ARCHIVE is Local (the generated file has been copied to RESULTS_PATH)
                if settings.ARCHIVE == "Local":
                    if "result_name" in kwargs:
                        kwargs["file_dir"] = os.path.join(settings.RESULTS_PATH, kwargs["jobid"])
                    elif "used_jobid" in kwargs:
                        kwargs["file_dir"] = os.path.join(
                            settings.UPLOADS_PATH, kwargs["used_jobid"]
                        )
                # Compute hash if not given (look for file in file_dir)
                if "hash" not in kwargs:
                    full_path = os.path.join(kwargs["file_dir"], kwargs["file_name"])
                    if os.path.isfile(full_path):
                        kwargs["hash"] = self.get_hash(full_path)

                # Check if file already exists --> first hash, then test if filename contains entity_id or jobid if found
                if "hash" in kwargs:
                    elist = (
                        session.query(self.Entity).filter_by(hash=kwargs["hash"]).all()
                    )
                    if elist:
                        for row in elist:
                            if str(row.entity_id) in kwargs["file_name"]:
                                # Entity has the expected entity_id in its name
                                entity = {
                                    col.name: getattr(row, col.name) for col in row.__table__.columns
                                }
                                entity_id = entity["entity_id"]
                                logger.info(
                                    "Entity found for {} with same hash, and file_name contains entity_id".format(
                                        kwargs["file_name"]
                                    )
                                )
                            elif (
                                "jobid" in kwargs
                                and str(row.jobid) == str(kwargs.get("jobid"))
                                or str(row.jobid) in kwargs["file_name"]
                            ):
                                # Entity has the jobid that generated it in its name
                                entity = {
                                    col.name: getattr(row, col.name) for col in row.__table__.columns
                                }
                                entity_id = entity["entity_id"]
                                logger.info(
                                    "Entity found for {} with same hash, and file_name contains jobid".format(
                                        kwargs["file_name"]
                                    )
                                )
                            else:
                                used = (
                                    session.query(self.Used)
                                    .filter_by(
                                        entity_id=row.entity_id, jobid=kwargs.get("jobid")
                                    )
                                    .first()
                                )
                                if used and (row.file_name == kwargs["file_name"]):
                                    # Entity has already been used by the same job (and is now exposed as a UWS result)
                                    entity = {
                                        col.name: getattr(row, col.name)
                                        for col in row.__table__.columns
                                    }
                                    entity_id = entity["entity_id"]
                                    logger.info(
                                        "Entity found for {} with same hash, was used by the same job and is now exposed as a UWS result".format(
                                            kwargs["file_name"]
                                        )
                                    )

            # Value (may be an identifier)
            if "value" in kwargs:
                for k in ["name"]:
                    if k not in kwargs:
                        raise UserWarning(f"Attribute {k} is missing to register an entity")
                # entity is a value or an ID
                row = (
                    session.query(self.Entity)
                    .filter_by(entity_id=kwargs["value"])
                    .first()
                )
                if row:
                    entity_id = kwargs["value"]
                    entity = {col.name: getattr(row, col.name) for col in row.__table__.columns}
                    logger.info(f"Entity found with value=entity_id={entity_id}")
                else:
                    # Not found in entity store, is it an entity_id or a simple value ?
                    pass

            # Unknown entity, use existing entity_id or generate a new one
            if not entity:
                if "entity_id" in kwargs:
                    # Store given identifier for the new entity
                    row = (
                        session.query(self.Entity)
                        .filter_by(entity_id=entity_id)
                        .first()
                    )
                    if row:
                        entity = {col.name: getattr(row, col.name) for col in row.__table__.columns}
                        logger.info(f"Entity found from given entity_id={entity_id}")
                else:
                    # Generate unique identifier for the new entity
                    entity_id = settings.new_entity_id(**kwargs)

            # Check if entity is being used (pop used_jobid and used_role and add Used entry)
            if "used_jobid" in kwargs:
                jobid = kwargs.pop("used_jobid")
                role = kwargs.pop("used_role", None)
                used = self.Used(
                    entity_id=entity_id, jobid=jobid, role=role, owner=kwargs["owner"]
                )
                session.merge(used)
                session.commit()
                logger.info(
                    "Adding Used relation for file_name={} (entity_id={}, jobid={})".format(
                        kwargs["file_name"], entity_id, jobid
                    )
                )

            # Register new entity
            if not entity:
                # Store new entity and return attributes
                kwargs["entity_id"] = entity_id
                # Define access_url if not given
                if "access_url" not in kwargs:
                    url = settings.ARCHIVE_URL.format(ID=entity_id)
                    if url.startswith("/"):
                        url = f"{settings.BASE_URL}{url}"
                    kwargs["access_url"] = url
                # Store info in DB
                e = self.Entity(**kwargs)
                session.merge(e)
                session.commit()
                # Return entity attributes
                logger.info(f"New entity registered: {str(kwargs)}")
                return kwargs
            else:
                # Return existing entity attributes
                logger.info(f"Existing entity found: {str(entity)}")
                # TODO: update entity with kwargs?
                return entity

    def remove_entity(self, entity_id=None, jobid=None, owner="anonymous"):
        """Remove entity"""
        with self.get_session() as session:
            if entity_id:
                session.query(self.Entity).filter_by(entity_id=entity_id).delete()
                session.query(self.Used).filter_by(entity_id=entity_id).delete()
            elif jobid:
                session.query(self.Entity).filter_by(jobid=jobid).delete()
                session.query(self.Used).filter_by(jobid=jobid).delete()
            session.commit()

    def get_entity(self, entity_id, silent=False):
        """Return all entity attributes"""
        with self.get_session() as session:
            query = session.query(self.Entity).filter_by(entity_id=entity_id)
        row = query.first()
        if not row:
            if silent:
                return {}
            else:
                raise NotFoundWarning(f'Result "{entity_id}" NOT FOUND')
        return {col.name: getattr(row, col.name) for col in row.__table__.columns}

    def search_entity(
        self,
        entity_id=None,
        jobid=None,
        result_name=None,
        file_name=None,
        hash=None,
        owner="anonymous",
        owner_token="anonymous",
    ):
        """Search entity, return all entity attributes, maybe for several entities"""
        with self.get_session() as session:
            if entity_id:
                return self.get_entity(entity_id, silent=True)
            elif jobid and result_name:
                query = session.query(self.Entity).filter_by(
                    jobid=jobid, result_name=result_name
                )
                row = query.first()
                if not row:
                    raise NotFoundWarning(
                        f"Entity with jobid={jobid} and result_name={result_name} NOT FOUND"
                    )
                return {col.name: getattr(row, col.name) for col in row.__table__.columns}
            elif file_name and hash:
                query = session.query(self.Entity).filter_by(
                    file_name=file_name, hash=hash
                )
                row = query.first()
                if not row:
                    raise NotFoundWarning(
                        f"Entity with file_name={file_name} and hash={hash} NOT FOUND"
                    )
                return {col.name: getattr(row, col.name) for col in row.__table__.columns}
            elif hash:
                query = session.query(self.Entity).filter_by(hash=hash)
                row = query.first()
                if not row:
                    raise NotFoundWarning(f"Entity with hash={hash} NOT FOUND")
                return {col.name: getattr(row, col.name) for col in row.__table__.columns}
            else:
                pass
            pass
