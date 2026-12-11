
# Installation

OPUS can be installed in three ways:

* **locally with `uv` and `just`** (recommended): the server and the client run with uvicorn, optionally behind
  nginx;
* **with Docker**: uvicorn and nginx in a container, with a PostgreSQL database in another container;
* **with Apache and mod_wsgi**, as in previous versions.

To upgrade an existing installation, see [Upgrade to v1.0](upgrade.md).


## Get the code from the git repository

The web application code can be placed in any directory, e.g. `OPUS_DIR=/opt/opus`. To create the directory, clone
the git repository, then check out the last version:

    $ git clone https://github.com/ParisAstronomicalDataCentre/OPUS.git opus
    $ cd opus
    $ git checkout v1.0

Alternatively, the repository is also available at https://gitlab.obspm.fr/mservillat/OPUS.git.


## Local installation with uv and just

OPUS has been tested on MacOS, Debian/Ubuntu and CentOS, with Python 3.10 and 3.11.

### Requirements

* [uv](https://docs.astral.sh/uv/) to manage the Python environment and dependencies,
* [just](https://just.systems/) to run the commands defined in the `justfile` (`just --list` shows them),
* `git`, `curl` (used by the jobs to report their phase to the server) and `graphviz` (provenance graphs),
* `nginx`, only to run OPUS behind nginx.

Install `uv`, then `just` with `uv`:

    $ curl -LsSf https://astral.sh/uv/install.sh | sh
    $ uv tool install rust-just

The others can be installed e.g. with `brew`, `apt-get`... depending on the system.

### Python environment

In the OPUS directory, create the virtual environment `.venv` and install the dependencies:

    $ just install          # uv sync --no-dev (or just install-dev, with the development tools)

### Configuration

The settings of the server and the client have default values in the code (package `opus_config`). The local
configuration is done in a `.env` file in the OPUS directory, with variables prefixed with `OPUS_`. A template is
provided (`.env.dist`), and a `.env` file with random values for the secrets can be generated from it, then edited:

    $ just env > .env
    $ chmod 600 .env

This file contains confidential tokens and passwords, and any specific configuration of OPUS (URLs, Storage,
SLURM...). It should be readable only by the user running OPUS, and never be added to git. The template is self
descriptive for basic features, for more advanced features see [Configuration](settings.md).

OPUS stores its logs, job files and database in a dedicated directory, declared in `.env` as `OPUS_VAR_PATH`
(`local_var` in the OPUS directory by default, or e.g. `/var/opt/opus`). This directory has to be writable by the
user running OPUS. It is created at the first start.

The unit tests may be run to check the main features of the UWS server and client:

    $ just test
    $ just coverage         # with the coverage of the code (or just coverage html: report in htmlcov/)

The tests use SQLite and run the jobs with the Local manager. If Docker is available, the migration of the database
is also tested on PostgreSQL, in a temporary `postgres:18` container (else this test is skipped).

### Run with the development servers

The server and the client can be run directly with uvicorn, in two different shell sessions:

    $ just server           # UWS server on http://localhost:8082
    $ just client           # client on http://localhost:8080

With the default settings (`OPUS_BASE_URL=http://localhost:8082` and `OPUS_UWS_CLIENT_ENDPOINT=http://localhost:8080`),
the client is then available at http://localhost:8080.

### Run behind nginx

nginx gives access to the server and the client on the same port, under the path prefixes of the URLs set in `.env`,
e.g. `/opus_server` and `/opus_client`:

    OPUS_BASE_URL=http://localhost/opus_server
    OPUS_UWS_CLIENT_ENDPOINT=http://localhost/opus_client

`OPUS_UWS_CLIENT_ENDPOINT` can also be a path on the host of `OPUS_BASE_URL` (e.g. `/client`). The prefixes are used
both in the nginx configuration and by the server and client to build their links, so they are only set in `.env`
(the nginx configuration has to be generated again after a change).

Then generate the nginx configuration (`nginx/nginx.conf`, from the settings), and start the server, the client and
nginx:

    $ just nginx_conf
    $ just start
    $ just stop             # to stop them

The client is then available at http://localhost/opus_client/. nginx runs as the local user, with its logs in
`$OPUS_VAR_PATH/logs` and its temporary files in `$OPUS_VAR_PATH/nginx`. It listens on port 80: this is allowed for
a local user on MacOS, but on Linux the ports below 1024 are reserved to root (see e.g. the setting
`net.ipv4.ip_unprivileged_port_start`, or change the port in `generate_nginx_config.py`).

`OPUS_BASE_URL` has to be reachable from the machine running the jobs, as the jobs use it to report their phase to
the server.


## Installation with Docker

OPUS can be run in a container (uvicorn + nginx) with a PostgreSQL database. Templates are provided for the image and
the services, they should be copied and modified, and the settings of the container are generated in `.env.docker`
(with random values for the secrets):

    $ cp Dockerfile.dist Dockerfile
    $ cp docker-compose.dist.yml docker-compose.yml
    $ just env .env.docker.dist > .env.docker
    $ chmod 600 .env.docker

The settings in `.env.docker` are given to the container as environment variables (`env_file` in
`docker-compose.yml`), they are not part of the image. `OPUS_BASE_URL` has to be reachable from inside the container,
as jobs use it to report their phase to the server. Then build and start the services:

    $ docker compose up --build -d

The OPUS client is then available at http://localhost/opus_client/. The data (logs, jobs, results) is stored in the
`opus_data` volume, and the database in the `db_data` volume.

The database (`db` service) is created with the user, database name and password of `.env.docker`
(`OPUS_PGSQL_USER`, `OPUS_PGSQL_DATABASE` and `OPUS_PGSQL_PASSWORD`, a random value generated with the other
secrets), when the `db_data` volume is created. To change the password later, change it in the database, then in
`.env.docker`, and restart the services:

    $ docker compose exec db psql -U opus -d opus -c "ALTER USER opus PASSWORD '<new password>'"
    $ docker compose up -d

The ports of PostgreSQL (5432) and Adminer (8081) are published on the local interface of the host only. On a server,
Adminer can be reached through an SSH tunnel (`ssh -L 8081:localhost:8081 <server>`), or both services' ports can be
removed from `docker-compose.yml`.

### Deployment on a Debian server

These steps deploy OPUS with HTTPS on a Debian VM, in `/opt/opus`, with `opus.example.org` as the host name. The VM
needs a DNS name, as the calls made from the container depend on it. `OPUS_BASE_URL`
has to use this name, without a port: an IP address is not supported, as the jobs in the container would then
report their phase through the public address and be denied.

**1. Install Docker** from the Docker repository (the `docker-compose-plugin` package), then `git` and `curl`:

    $ sudo apt-get update
    $ sudo apt-get install -y ca-certificates curl git
    $ sudo install -m 0755 -d /etc/apt/keyrings
    $ sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    $ echo "deb [signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo $VERSION_CODENAME) stable" | sudo tee /etc/apt/sources.list.d/docker.list
    $ sudo apt-get update
    $ sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    $ sudo usermod -aG docker $USER    # then log in again: members of this group are equivalent to root

Install `uv` and `just` as described in the local installation, they are used to generate the settings.

**2. Open the ports** 80 and 443 in the firewall of the VM or of the hosting provider. Note that the ports published
by Docker bypass `ufw`: the `ports` of `docker-compose.yml` decide what is reachable.

**3. Get the code and generate the settings** (see [Get the code](#get-the-code-from-the-git-repository)), as a user
in the `docker` group, and with `/opt/opus` writable by this user:

    $ cd /opt/opus
    $ cp Dockerfile.dist Dockerfile
    $ cp docker-compose.dist.yml docker-compose.yml
    $ just env .env.docker.dist > .env.docker
    $ chmod 600 .env.docker

Then set the URLs, and uncomment the certificate files, in `.env.docker`:

    OPUS_BASE_URL=https://opus.example.org/opus_server
    OPUS_UWS_CLIENT_ENDPOINT=https://opus.example.org/opus_client
    OPUS_TLS_CERT_FILE=/etc/opus/tls/fullchain.pem
    OPUS_TLS_KEY_FILE=/etc/opus/tls/privkey.pem

**4. Install the certificate and start the services**. Copy the current certificate for this host name to `tls/`, with
`fullchain.pem` containing the certificate and its intermediates. It has to be valid, as the client verifies it when
calling the server through `OPUS_BASE_URL`. nginx serves HTTP only as long as these files do not exist:

    $ mkdir -p tls
    $ install -m 644 /path/to/fullchain.pem tls/fullchain.pem
    $ install -m 600 /path/to/privkey.pem tls/privkey.pem
    $ docker compose up --build -d

When the certificate is renewed, install the new files and reload nginx, without interrupting the jobs, with the path
of the directory containing them:

    $ sudo RENEWED_LINEAGE=/path/to/certificate ./docker-tls-deploy.sh

**5. Check the deployment**. The client is at https://opus.example.org/opus_client/. Log in as `opus-admin` (`OPUS_ADMIN_NAME`) with
`OPUS_ADMIN_DEFAULT_PW` from `.env.docker`, and change this password, then that of `testuser`. Run a test job: if it
stays in the same phase, see `docker compose logs opus-app` and the logs in the `opus_data` volume.

**6. Schedule the maintenance and the backups** with `cron` on the host, e.g. daily (see the
[Admin guide](admin_guide.md), and use a directory that is copied outside the VM):

    0 3 * * * cd /opt/opus && docker compose exec -T opus-app curl -sS http://localhost:8082/handler/maintenance/__all__
    0 2 * * * cd /opt/opus && docker compose exec -T db pg_dump -U opus opus | gzip > /var/backups/opus_db.sql.gz

The result files and the database of the client users (`db/flask_login.db`) are in the `opus_data` volume, named
`opus_opus_data` if the directory is `/opt/opus`. To back it up:

    $ docker run --rm -v opus_opus_data:/data:ro -v /var/backups:/backup debian tar czf /backup/opus_data.tar.gz -C /data .

Also keep a copy of `.env.docker`: without its secrets, the passwords of the client users are no longer valid.

To update OPUS, see [Upgrade](upgrade.md), or for a version with the same settings: `git pull`, compare `Dockerfile` and
`docker-compose.yml` with their templates, then `docker compose up --build -d`. Restarting the `opus-app` container
stops the running jobs of the Local manager.


## Installation with Apache and mod_wsgi

OPUS can also be run by the Apache 2 web server with the WSGI module (mod_wsgi). The Python environment and the
configuration are prepared as for a local installation (see above: `just install`, then the `.env` file). The
URLs in `.env` are those given by Apache, e.g.:

    OPUS_BASE_URL=https://example.com/opus_server
    OPUS_UWS_CLIENT_ENDPOINT=https://example.com/opus_client

The `.env` file has to be readable by the web server user (e.g. `www-data`, `apache`, `_www`...), and
`OPUS_VAR_PATH` writable by this user.

### WSGI module

The WSGI module should be installed in the Python environment of OPUS, and a `wsgi.conf` file generated to setup the
Apache web server (it loads the module and sets the Python environment):

    $ uv pip install mod_wsgi
    $ uv run mod_wsgi-express module-config > wsgi.conf

Note that `uv sync` (or `just install`) removes the packages that are not dependencies of OPUS, such as mod_wsgi:
use `uv sync --no-dev --inexact` to keep it.

### Web server configuration

The server and the client are run with the scripts `uws_server/wsgi.py` and `uws_client/wsgi.py`. For convenience,
the following links can be created:

    $ cd $OPUS_DIR
    $ ln -sf uws_server/wsgi.py wsgi_server.py
    $ ln -sf uws_client/wsgi.py wsgi_client.py

Apache should be setup by providing the necessary .conf files in the APACHE_CONF directory (e.g. for CentOS this
directory should be `APACHE_CONF=/etc/httpd/conf.d/`; for Debian/Ubuntu, the files should be placed in
`/etc/apache2/sites-available/` with a link from `/etc/apache2/sites-enabled/`, for MacOS the file can be copied
to `/etc/apache2/other/`).

First copy the WSGI module configuration (as root):

    # cp wsgi.conf $APACHE_CONF

Then create a `opus.conf` file to define the virtual host for the OPUS server and client (in `$APACHE_CONF` for
example, or inside `/etc/apache2/extra/httpd-vhosts.conf` for MacOS). A template is given in
`apache/apache_opus.dist.conf`, the paths have to be adapted (`/opt/opus` for the OPUS directory, `/var/opt/opus`
for `OPUS_VAR_PATH`):

    <VirtualHost *:80>
        ServerName example.com
        ServerAdmin  a@b.com
        DocumentRoot /opt/opus
        ErrorLog "/var/opt/opus/logs/apache_error.log"
        CustomLog "/var/opt/opus/logs/apache_access.log" combined
        WSGIApplicationGroup %{GLOBAL}
        WSGIDaemonProcess opus_client display-name=%{GROUP} processes=1 threads=5
        WSGIScriptAlias /opus_client "/opt/opus/wsgi_client.py" process-group=opus_client
        WSGIDaemonProcess opus_server display-name=%{GROUP} processes=1 threads=5
        WSGIScriptAlias /opus_server "/opt/opus/wsgi_server.py" process-group=opus_server
        Alias /static "/opt/opus/uws_client/static"
        WSGIPassAuthorization On
        <Directory "/opt/opus">
            AllowOverride None
            Require all granted
        </Directory>
    </VirtualHost>

After this configuration, the server must be restarted, and logs checked:

    # apachectl restart


## SLURM Work Cluster configuration

In order to send and manage jobs on a SLURM Work Cluster, the UWS Server must be specifically configured.

A dedicated account must be defined on the SLURM Work Cluster and declared in the UWS Server settings
(`OPUS_SLURM_URL`, `OPUS_SLURM_USER`). The UWS Server connects to this account with SSH, its public key has to be
added to `.ssh/authorized_keys` of the dedicated account on the cluster. By default, the key of the account running
OPUS is used (`~/.ssh`). With `OPUS_SLURM_KEYGEN=true`, the UWS Server uses its own key instead, e.g. if the account
running OPUS (e.g. `www-data`) has no home directory: at its first start, it creates the key in the `ssh` directory of
`OPUS_VAR_PATH` (owned by the account running OPUS). The public key is then shown on the **Client Preferences** page
of the client (administrator), to add on the cluster, e.g. from a session of the dedicated account:

    $ echo 'ssh-ed25519 AAAA... opus@<server>' >> ~/.ssh/authorized_keys

With `OPUS_SLURM_KEYGEN=true`, the host key of the cluster is recorded at the first connection (`known_hosts` in the
same directory), and an existing key can be used instead of a new one: copy it to `OPUS_VAR_PATH/ssh/id_ed25519` (and `id_ed25519.pub`), owned by the account
running OPUS, with the permissions `600`, before starting the server. Special cases (port, jump host...) can be set
in an ssh config file given by `OPUS_SLURM_SSH_CONFIG`. The private key must stay private: keep the backups of
`OPUS_VAR_PATH` as private as the `.env` file.

The UWS Server sends the files of each job (parameters, job definition, uploaded input files) to the jobdata directory
of the job on the cluster (`OPUS_SLURM_JOBDATA_PATH`) with `scp`, before submitting it: the cluster does not need to
connect to the UWS Server with SSH. The jobs only send their phase changes to `OPUS_BASE_URL` with `curl` (HTTP or
HTTPS), and the UWS Server retrieves their results with `scp`.

The oncompletion plugin can be added to SLURM to send a signal on specific SLURM events (TIMEOUT, PREEMPTED, ...).
This is done by adding in the dedicated script (e.g. `/usr/local/sbin/slurm_job_completion.sh`) a curl command for
the SLURM account (`<UID>`) that sends a signal to the `<BASE_URL>` as follow:

    if [[ "$UID" -eq <UID> ]]; then
        curl -k --max-time 10 -d jobid="$JOBID" -d phase="$JOBSTATE" <BASE_URL>/handler/job_event
    fi
