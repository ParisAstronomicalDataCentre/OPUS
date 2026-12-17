#!/usr/bin/env python
# Copyright (c) 2016 by Mathieu Servillat
# Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
"""
Unit tests for the UWS client (Flask test client), with a simulated Identity Provider, and a
UWS server running in a thread for the requests sent by the client (live_server fixture)
"""

import io
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest
from authlib.integrations.base_client import OAuthError
from flask_security.utils import hash_password
from test_oidc import FakeIdP  # simulated Identity Provider for the server

from uws_client import uws_client as c
from uws_server import oidc as server_oidc
from uws_server.settings import settings as server_settings

IDP_NAME = "TestIdP"
PASSWORD = "local-test-password-123"
_count = [0]


def unique_email(prefix="user"):
    _count[0] += 1
    return f"{prefix}{_count[0]}.{int(time.time() * 1000)}@example.org"


def signed_in(client):
    return client.get("/accounts/profile").status_code == 200


def menu(client):
    """Name, login type and 'Change password' in the menu of the home page"""
    html = client.get("/").get_data(as_text=True)
    who = re.search(r"Signed in as <strong>([^<]*)</strong> \(([^)]*)\)", html)
    return (who.group(1), who.group(2), "Change password" in html) if who else None


def client_log():
    with open(f"{c.settings.LOG_PATH}/client{c.settings.LOG_FILE_SUFFIX}_debug.log") as f:
        return f.read()


class FakeOAuthSession:
    """Records the revocations of tokens"""

    def __init__(self, idp):
        self.idp = idp

    def revoke_token(self, url, token=None, token_type_hint=None, **kwargs):
        if self.idp.unreachable:
            raise ConnectionError("Identity Provider unreachable")
        self.idp.revoked.append((token_type_hint, token))


class ClientIdP:
    """Simulated Identity Provider for the client (the network calls of authlib are replaced)"""

    def __init__(self, monkeypatch):
        self.client = c.oauth._clients[IDP_NAME]
        self.token = None
        self.userinfo = {}
        self.metadata = {"revocation_endpoint": "https://idp.test/revoke"}
        self.revoked = []
        self.refreshed = 0
        self.unreachable = False
        self.error = None  # error returned by the Identity Provider to the callback
        monkeypatch.setattr(self.client, "authorize_access_token", self._authorize_access_token)
        monkeypatch.setattr(self.client, "userinfo", lambda **kw: dict(self.userinfo))
        monkeypatch.setattr(self.client, "load_server_metadata", self._metadata)
        monkeypatch.setattr(self.client, "_get_oauth_client", lambda **kw: FakeOAuthSession(self))
        monkeypatch.setattr(self.client, "fetch_access_token", self._refresh)

    def _authorize_access_token(self, **kwargs):
        if self.error:
            raise OAuthError(error=self.error[0], description=self.error[1])
        return dict(self.token)

    def _metadata(self):
        if self.unreachable:
            raise ConnectionError("Identity Provider unreachable")
        return dict(self.metadata)

    def _refresh(self, grant_type=None, refresh_token=None, **kwargs):
        if self.unreachable:
            raise ConnectionError("Identity Provider unreachable")
        self.refreshed += 1
        return {"access_token": f"ACCESS-REFRESHED-{self.refreshed}", "expires_at": int(time.time()) + 300}

    def login(self, client, email=None, email_verified=True, sub=None, access_token="ACCESS-1"):
        self.token = {"access_token": access_token, "refresh_token": "REFRESH-1", "id_token": "IDTOKEN-1",
                      "token_type": "Bearer", "expires_at": int(time.time()) + 300}
        self.userinfo = {"sub": sub or f"sub-{email}"}
        if email:
            self.userinfo["email"] = email
        if email_verified is not None:
            self.userinfo["email_verified"] = email_verified
        with client.session_transaction() as s:
            s["oidc_idp"] = IDP_NAME
        return client.get("/accounts/oidc/callback")


@pytest.fixture
def idp(monkeypatch):
    return ClientIdP(monkeypatch)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setitem(c.app.config, "WTF_CSRF_ENABLED", False)
    return c.app.test_client()


@pytest.fixture
def local_user():
    email = unique_email("local")
    with c.app.app_context():
        c.user_datastore.create_user(email=email, password=hash_password(PASSWORD), roles=["user"])
        c.db.session.commit()
    return email


def password_login(client, email):
    client.post("/accounts/login", data={"email": email, "password": PASSWORD})


def stored_token(email):
    with c.app.app_context():
        user = c.User.query.filter_by(email=email).one()
        row = c.OIDCToken.query.filter_by(user_id=user.id).first()
        return json.loads(row.token) if row else None


class TestPages:

    def test_home_signed_out(self, client):
        html = client.get("/").get_data(as_text=True)
        assert "Local login" in html
        assert html.index("Register") < html.index("Local login")  # Register at the left
        assert IDP_NAME in html  # button of the Identity Provider
        assert 'id="authenticated" style="display:none" value="false"' in html
        assert client.get("/accounts/register").status_code == 200

    def test_idp_icon(self, client, monkeypatch):
        """Icon of an Identity Provider: the given URL, with the default icon if it does not work, or if none is given"""
        default = "/static/images/openid.jpg"
        idp = {"title": "IAM", "description": "", "url": "https://iam.test/config"}
        monkeypatch.setitem(c.app.config, "OIDC_IDPS", [dict(idp, url_logo="https://iam.test/logo.png")])
        html = client.get("/").get_data(as_text=True)
        assert '<img src="https://iam.test/logo.png"' in html
        assert 'onerror="this.onerror=null; this.src=\'/static/images/openid.jpg\';"' in html
        for logo in [{}, {"url_logo": ""}]:
            monkeypatch.setitem(c.app.config, "OIDC_IDPS", [dict(idp, **logo)])
            assert f'<img src="{default}"' in client.get("/").get_data(as_text=True)

    def test_register_link_hidden_when_disabled(self, client, monkeypatch):
        monkeypatch.setitem(c.app.config, "SECURITY_REGISTERABLE", False)
        assert "Register" not in client.get("/").get_data(as_text=True)

    def test_roles(self):
        with c.app.app_context():
            assert sorted(r.name for r in c.Role.query.all()) == ["admin", "oidc", "user"]


class TestRegister:

    def register(self, client, email, password="register-Password-42"):
        data = {"email": email, "password": password, "password_confirm": password}
        return client.post("/accounts/register", data=data)

    def test_register(self, client, live_server):
        email = f"register{time.time_ns()}@example.org"
        response = self.register(client, email)
        assert response.status_code == 302
        with c.app.app_context():
            token = c.User.query.filter_by(email=email).one().token  # token for the UWS server
        # the user is logged in, and its account is created on the server, with its token
        assert signed_in(client)
        job_storage = getattr(__import__("uws_server.storage").storage, server_settings.STORAGE + "JobStorage")()
        assert [u["token"] for u in job_storage.get_users(name=email)] == [token]

    def test_register_username(self, client):
        """A user name that is not an email address is accepted"""
        name = f"register{time.time_ns()}"
        assert self.register(client, name).status_code == 302
        with c.app.app_context():
            assert c.User.query.filter_by(email=name).one()

    def test_register_existing(self, client):
        email = f"register{time.time_ns()}@example.org"
        self.register(client, email)
        client.post("/accounts/logout")
        response = self.register(client, email)
        assert response.status_code == 200  # form shown again, with an error
        assert "is already associated with an account" in response.get_data(as_text=True)


class TestPasswordLogin:

    def test_login_other_host_name(self, client, local_user):
        """The client is reached with another host name than UWS_CLIENT_ENDPOINT (e.g. opus-docker.localhost
        instead of localhost): the redirections after login and logout stay on this host"""
        base_url = "http://opus-docker.localhost"
        response = client.post("/accounts/login", data={"email": local_user, "password": PASSWORD}, base_url=base_url)
        assert response.status_code == 302
        assert response.headers["Location"] in ("/", f"{base_url}/")
        response = client.post("/accounts/logout", base_url=base_url)
        assert response.status_code == 302
        assert response.headers["Location"] in ("/accounts/login", f"{base_url}/accounts/login")
        # client behind nginx, with a path prefix (uvicorn --root-path /opus_client, i.e. SCRIPT_NAME)
        prefixed = f"{base_url}/opus_client"
        response = client.post("/accounts/login", data={"email": local_user, "password": PASSWORD}, base_url=prefixed)
        assert response.headers["Location"] in ("/opus_client/", f"{base_url}/opus_client/")
        response = client.post("/accounts/logout", base_url=prefixed)
        assert response.headers["Location"] in ("/opus_client/accounts/login", f"{base_url}/opus_client/accounts/login")

    def test_login_logout(self, client, local_user):
        password_login(client, local_user)
        assert signed_in(client)
        # the token is not given to the browser (pages and session cookie)
        with c.app.app_context():
            token = c.User.query.filter_by(email=local_user).one().token
        assert token not in client.get("/").get_data(as_text=True)
        with client.session_transaction() as session:
            assert "auth" not in session and token not in str(dict(session))
        assert menu(client) == (local_user, "Local", True)
        client.post("/accounts/logout")
        assert not signed_in(client)
        assert "is now logged out" in client.get("/").get_data(as_text=True)

    def test_sign_out_menu(self, client, local_user, monkeypatch):
        """Sign out is a form (POST only from Flask-Security 5.9), without CSRF token"""
        password_login(client, local_user)
        assert '<form method="post" action="/accounts/logout">' in client.get("/").get_data(as_text=True)
        monkeypatch.setitem(c.app.config, "WTF_CSRF_ENABLED", True)
        assert client.post("/accounts/logout").status_code == 302
        assert not signed_in(client)

    def test_abandoned_oidc_login(self, client, local_user):
        with client.session_transaction() as s:
            s["oidc_idp"] = IDP_NAME  # OIDC login started, then abandoned
        password_login(client, local_user)
        assert menu(client) == (local_user, "Local", True)


class TestOIDCLogin:

    def test_refused_by_idp(self, client, idp):
        """Error returned by the Identity Provider (e.g. scope not allowed for the client): message, no error 500"""
        idp.error = ("invalid_scope", "Scope 'offline_access' not allowed for client 'opus-test'")
        response = idp.login(client, email=unique_email("refused"))
        assert response.status_code == 303 and response.headers["Location"] == "/"
        html = client.get("/").get_data(as_text=True)
        assert f"Login with {IDP_NAME} failed: Scope &#39;offline_access&#39; not allowed" in html
        assert 'class="alert alert-danger alert-dismissible' in html  # error kept until closed
        assert not signed_in(client)
        with client.session_transaction() as s:
            assert "oidc_idp" not in s
        assert "refused by the Identity Provider: invalid_scope" in client_log()

    def test_idp_unreachable(self, client, idp):
        idp.unreachable = True  # discovery fails
        response = client.get(f"/accounts/oidc/login/{IDP_NAME}")
        assert response.status_code == 303
        assert "the Identity Provider cannot be reached" in client.get("/").get_data(as_text=True)

    def test_new_account(self, client, idp):
        email = unique_email("oidc")
        idp.login(client, email=email.upper())
        assert menu(client) == (email, IDP_NAME, False)  # no "Change password"
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            assert sorted(r.name for r in user.roles) == ["oidc", "user"]
        assert stored_token(email)["refresh_token"] == "REFRESH-1"

    def test_no_email(self, client, idp):
        idp.login(client, sub="sub-without-email", email_verified=None)
        assert menu(client)[0] == "sub-without-email"

    def test_email_not_verified(self, client, idp):
        idp.login(client, email=unique_email("unverified"), email_verified=False)
        assert not signed_in(client)

    def test_local_account(self, client, idp, local_user):
        # a local account is only used if the Identity Provider verified the email
        idp.login(client, email=local_user, email_verified=None)
        assert not signed_in(client)
        idp.login(client, email=local_user, email_verified=True)
        assert menu(client) == (local_user, IDP_NAME, False)

    def test_no_secrets_in_logs(self, client, idp):
        idp.login(client, email=unique_email("secret"), access_token="SECRET-ACCESS-TOKEN")
        client.get("/accounts/profile")
        client.get("/")
        log = client_log()
        assert "SECRET-ACCESS-TOKEN" not in log and "REFRESH-1" not in log and "IDTOKEN-1" not in log


class TestOIDCLogout:

    def logout(self, client):
        response = client.post("/accounts/oidc/logout")
        return response.headers["Location"]

    def test_sign_out_menu(self, client, idp, monkeypatch):
        idp.login(client, email=unique_email("menu"))
        assert '<form method="post" action="/accounts/oidc/logout">' in client.get("/").get_data(as_text=True)
        assert client.get("/accounts/oidc/logout").status_code == 405
        assert signed_in(client)
        monkeypatch.setitem(c.app.config, "WTF_CSRF_ENABLED", True)
        assert client.post("/accounts/oidc/logout").status_code == 302
        assert not signed_in(client)

    def test_revocation(self, client, idp):
        email = unique_email("logout")
        idp.login(client, email=email)
        assert self.logout(client) == "/"
        assert idp.revoked == [("refresh_token", "REFRESH-1"), ("access_token", "ACCESS-1")]
        assert not signed_in(client)
        assert stored_token(email) is None

    def test_idp_unreachable(self, client, idp):
        email = unique_email("unreachable")
        idp.login(client, email=email)
        idp.unreachable = True
        assert self.logout(client) == "/"
        assert not signed_in(client)  # signed out anyway
        assert stored_token(email) is None

    def test_rp_initiated_logout(self, client, idp):
        idp.metadata["end_session_endpoint"] = "https://idp.test/logout"
        idp.login(client, email=unique_email("rp"))
        location = urlparse(self.logout(client))
        params = {k: v[0] for k, v in parse_qs(location.query).items()}
        assert location.netloc + location.path == "idp.test/logout"
        assert params == {"post_logout_redirect_uri": "http://localhost/", "client_id": "opus-test",
                          "id_token_hint": "IDTOKEN-1"}

    def test_logout_url(self, client, idp, monkeypatch):
        idps = [dict(c.settings.OIDC_IDPS[0], logout_url="https://idp.test/web-logout")]
        monkeypatch.setattr(c.settings, "OIDC_IDPS", idps)
        idp.login(client, email=unique_email("logouturl"))
        assert self.logout(client) == "https://idp.test/web-logout"


class TestServerAuth:
    """Authentication of the requests sent by the client to the server"""

    def test_basic(self, client, local_user):
        password_login(client, local_user)
        with client:
            client.get("/")
            auth, headers = c.server_auth()
        assert (auth.username, headers) == (local_user, {})

    def test_oidc(self, client, idp, monkeypatch):
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "OIDC")
        email = unique_email("bearer")
        idp.login(client, email=email)
        with client:
            client.get("/")
            auth, headers = c.server_auth()
            token = c.current_user.token
        assert auth is None
        assert headers == {"Authorization": "Bearer ACCESS-1", "X-Opus-Token": token}

    def test_refresh(self, client, idp, monkeypatch):
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "OIDC")
        email = unique_email("refresh")
        idp.login(client, email=email)
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            row = c.OIDCToken.query.filter_by(user_id=user.id).one()
            token = json.loads(row.token)
            token["expires_at"] = int(time.time()) - 10
            row.token = json.dumps(token)
            c.db.session.commit()
        with client:
            client.get("/")
            assert c.server_auth()[1]["Authorization"] == "Bearer ACCESS-REFRESHED-1"
        assert stored_token(email)["id_token"] == "IDTOKEN-1"  # kept for the logout
        assert stored_token(email)["refresh_token"] == "REFRESH-1"

    def test_refresh_failure(self, client, idp, monkeypatch):
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "OIDC")
        email = unique_email("norefresh")
        idp.login(client, email=email)
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            row = c.OIDCToken.query.filter_by(user_id=user.id).one()
            token = json.loads(row.token)
            token["expires_at"] = int(time.time()) - 10
            row.token = json.dumps(token)
            c.db.session.commit()
        idp.unreachable = True
        with client:
            client.get("/")
            auth, headers = c.server_auth()
        assert auth.username == email and headers == {}  # Basic


class TestProxy:
    """Requests sent through the client to the UWS server running in a thread"""

    def test_jdl(self, client, local_user, live_server):
        password_login(client, local_user)
        response = client.get("/proxy/jdl")
        assert response.status_code == 200
        assert "jobnames" in response.get_json()

    def test_profile_slurm_defaults(self, client, local_user, live_server, monkeypatch):
        """SLURM manager on the server: the defaults of the jobs are shown on the profile page (read-only)"""
        password_login(client, local_user)
        assert "SLURM" not in client.get("/accounts/profile").get_data(as_text=True)  # no manager in the tests
        monkeypatch.setattr(server_settings, "MANAGER", "SLURM")
        monkeypatch.setattr(server_settings, "SLURM_SBATCH_DEFAULT", {"partition": "short", "mem": "1gb"})
        page = client.get("/accounts/profile").get_data(as_text=True)
        assert re.search(r'name="slurm_partition" [^>]*value="short" disabled', page)
        assert re.search(r'name="slurm_account" [^>]*value="\(default of the account on the cluster\)" disabled', page)
        assert "can be changed for a job with the parameter slurm_partition" in page
        # the token can still be saved (the SLURM fields are disabled, not sent)
        assert client.post("/accounts/profile", data={"token": stored_token(local_user)}).status_code == 303

    def test_repeated_parameter(self, client, local_user, live_server):
        """All the values of a repeated parameter are sent to the server (e.g. PHASE filter of the job list, used to
        list the archived jobs too)"""
        password_login(client, local_user)
        client.post("/proxy/uws/test_", data={"runId": "repeated-phase"})  # PENDING job
        listed = client.get("/proxy/uws/test_", query_string="PHASE=COMPLETED&PHASE=PENDING").get_data(as_text=True)
        assert "repeated-phase" in listed
        listed = client.get("/proxy/uws/test_", query_string="PHASE=COMPLETED&PHASE=ARCHIVED").get_data(as_text=True)
        assert "repeated-phase" not in listed

    def test_several_files(self, client, local_user, monkeypatch):
        """All the files of an input of several files are sent to the server"""
        password_login(client, local_user)
        sent = {}

        def fake_post(url, **kwargs):
            sent.update(url=url, **kwargs)
            response = c.requests.Response()
            response.status_code = 200
            response._content = b""
            response._content_consumed = True
            return response

        monkeypatch.setattr(c.requests, "post", fake_post)
        data = {"text": "x", "input": [(io.BytesIO(b"A"), "a.txt"), (io.BytesIO(b"B"), "b.txt")]}
        client.post("/proxy/uws/test_files", data=data, content_type="multipart/form-data")
        assert [(name, f[0]) for name, f in sent["files"]] == [("input", "a.txt"), ("input", "b.txt")]

    def test_head(self, client, local_user, live_server):
        """HEAD: status of a GET without its content (used to check a result file before its download)"""
        password_login(client, local_user)
        response = client.head("/proxy/jdl")
        assert response.status_code == 200 and response.get_data() == b""
        response = client.head("/proxy/store", query_string={"ID": "unknown-entity"})
        assert response.status_code == 404
        assert "<pre>" in client.get("/proxy/store", query_string={"ID": "unknown-entity"}).get_data(as_text=True)

    def test_external_server_no_credentials(self, client, local_user, monkeypatch):
        """External UWS service (e.g. TAP server set in the Client Preferences, UWS_AUTH = None): the name and token
        of the user are not sent"""
        password_login(client, local_user)
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "None")
        monkeypatch.setitem(c.app.config, "UWS_SERVER_URL", "http://tap.example.org")
        sent = {}

        def fake_get(url, **kwargs):
            sent.update(url=url, **kwargs)
            response = c.requests.Response()
            response.status_code = 200
            response._content = b"<uws:jobs/>"
            response._content_consumed = True
            response.headers["content-type"] = "text/xml"
            return response

        monkeypatch.setattr(c.requests, "get", fake_get)
        response = client.get("/proxy/tap/async", query_string="PHASE=COMPLETED")
        assert response.status_code == 200 and response.get_data() == b"<uws:jobs/>"
        assert sent["url"] == "http://tap.example.org/tap/async"
        assert sent["auth"] is None and sent["headers"] == {}

    def test_head_timeout(self, client, local_user, monkeypatch):
        """HEAD with a server that does not answer (e.g. results of some external services): 504, no hanging"""
        password_login(client, local_user)

        def no_answer(url, **kwargs):
            assert kwargs["timeout"]
            raise c.requests.exceptions.Timeout()

        monkeypatch.setattr(c.requests, "head", no_answer)
        assert client.head("/proxy/store", query_string={"ID": "x"}).status_code == 504

    def test_anonymous_refused(self, client, live_server, monkeypatch):
        monkeypatch.setattr(server_settings, "ALLOW_ANONYMOUS", False)
        assert client.get("/proxy/jdl").status_code == 403

    def test_secret_fields_masked_in_logs(self, client, local_user, live_server):
        password_login(client, local_user)
        client.post("/proxy/uws/test_", data={"runId": "masked", "user_token": "SECRET-FIELD-VALUE"})
        assert "SECRET-FIELD-VALUE" not in client_log()

    def test_oidc_to_server(self, client, idp, live_server, monkeypatch):
        """Client in OIDC mode: the access token (JWT) is validated by the server"""
        server_idp = FakeIdP()
        monkeypatch.setattr(server_oidc.requests, "get", server_idp.get)
        monkeypatch.setattr(server_settings, "OIDC_IDPS", [{"title": "IAM", "url": "https://iam.test/.well-known/openid-configuration"}])
        server_oidc._providers.clear()
        server_oidc._userinfo.clear()
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "OIDC")
        email = unique_email("e2e")
        idp.login(client, email=email, access_token=server_idp.token(email=email))
        response = client.post("/proxy/uws/test_", data={"runId": "via-oidc"})
        assert response.status_code == 200
        with c.app.app_context():
            opus_token = c.User.query.filter_by(email=email).one().token
        job_storage = getattr(__import__("uws_server.storage").storage, server_settings.STORAGE + "JobStorage")()
        assert job_storage.get_users(name=email, token=opus_token)
        assert "(200, OIDC)" in client_log()


class TestAdminPages:

    def test_client_accounts(self, client, local_user):
        client.post("/accounts/login", data={"email": c.settings.ADMIN_NAME,
                                             "password": c.settings.ADMIN_DEFAULT_PW.get_secret_value()})
        users = client.get("/admin/user/", query_string={"search": local_user})  # 20 accounts per page
        assert users.status_code == 200 and local_user in users.get_data(as_text=True)
        assert client.get("/admin/role/").status_code == 200

    def test_new_account(self, client, live_server):
        """Account created by the administrator: active by default, and created on the server (with its token)"""
        self.admin_login(client)
        form = client.get("/admin/user/new/").get_data(as_text=True)
        assert re.search(r'<input[^>]*checked[^>]*name="active"|<input[^>]*name="active"[^>]*checked', form)
        email = unique_email("new")
        response = client.post("/admin/user/new/", data={"email": email, "password": PASSWORD, "active": "y"},
                               follow_redirects=True)
        assert response.status_code == 200
        assert f"The account of {email} is created on the server" in response.get_data(as_text=True)
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            assert user.active
            token = user.token
        job_storage = getattr(__import__("uws_server.storage").storage, server_settings.STORAGE + "JobStorage")()
        assert [u["token"] for u in job_storage.get_users(name=email)] == [token]
        # the password is hashed (the user can log in), and kept when the account is edited without password
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            assert user.password != PASSWORD
            user_id = user.id
        client.post(f"/admin/user/edit/?id={user_id}", data={"email": email, "password": "", "active": "y"})
        client.post("/accounts/logout")
        password_login(client, email)
        assert signed_in(client)

    def test_deactivate_account(self, client, live_server):
        """Account deactivated or activated by the administrator: the same on the server"""
        self.admin_login(client)
        email = unique_email("deactivated")
        client.post("/admin/user/new/", data={"email": email, "password": PASSWORD, "active": "y"})
        with c.app.app_context():
            user = c.User.query.filter_by(email=email).one()
            user_id, token = user.id, user.token
        job_storage = getattr(__import__("uws_server.storage").storage, server_settings.STORAGE + "JobStorage")()
        # unchecked "active" (absent from the form)
        response = client.post(f"/admin/user/edit/?id={user_id}", data={"email": email, "password": ""},
                               follow_redirects=True)
        assert f"The account of {email} is deactivated on the server" in response.get_data(as_text=True)
        assert not job_storage.is_active(email, token)
        response = client.post(f"/admin/user/edit/?id={user_id}", data={"email": email, "password": "", "active": "y"},
                               follow_redirects=True)
        assert f"The account of {email} is activated on the server" in response.get_data(as_text=True)
        assert job_storage.is_active(email, token)
        # saved without change: nothing sent
        response = client.post(f"/admin/user/edit/?id={user_id}", data={"email": email, "password": "", "active": "y"},
                               follow_redirects=True)
        assert "on the server" not in response.get_data(as_text=True)

    def test_client_accounts_refused(self, client, local_user):
        password_login(client, local_user)  # not an administrator
        assert client.get("/admin/user/").status_code in (302, 403)

    def admin_login(self, client):
        client.post("/accounts/login", data={"email": c.settings.ADMIN_NAME,
                                             "password": c.settings.ADMIN_DEFAULT_PW.get_secret_value()})

    def test_log_viewer(self, client, live_server):
        self.admin_login(client)
        # one page for all the log files: server and nginx (through the proxy), client
        html = client.get("/admin/logs").get_data(as_text=True)
        options = re.findall(r'<option value="(\w+)" data-url="([^"]+)"', html)
        server = [f for f, url in options if url == "http://localhost/proxy/log"]
        assert server == ["server", "server_debug", "nginx_access", "nginx_error"]
        assert [f for f, url in options if url == "/admin/client_log/text"] == ["client", "client_debug"]
        assert '<option value="client_debug" data-url="/admin/client_log/text" selected>' in client.get(
            "/admin/logs?file=client_debug").get_data(as_text=True)
        # previous pages
        assert client.get("/admin/server_log").headers["Location"] == "/admin/logs?file=server"
        assert client.get("/admin/client_log").headers["Location"] == "/admin/logs?file=client"
        # client log
        response = client.get("/admin/client_log/text", query_string={"FILE": "client_debug", "LINES": 5})
        assert response.status_code == 200 and response.mimetype == "text/plain"
        assert 0 < len(response.get_data(as_text=True).splitlines()) <= 5
        assert client.get("/admin/client_log/text", query_string={"FILE": "../x"}).status_code == 400
        # server log, through the proxy (as the log viewer)
        response = client.get("/proxy/log", query_string={"FILE": "server", "LINES": 20})
        assert response.status_code == 200
        assert len(response.get_data(as_text=True).splitlines()) <= 20

    def test_server_accounts_delete(self, client, live_server):
        """Server Accounts page: an account is deleted with its token (through the proxy)"""
        from uws_server import storage as server_storage
        job_storage = getattr(server_storage, server_settings.STORAGE + "JobStorage")()
        name = unique_email("server")
        for token in ["token-a", "token-b"]:
            job_storage.add_user(name, token=token)
        self.admin_login(client)
        assert client.delete(f"/proxy/scim/Users/{name}").status_code == 409  # 2 accounts with this name
        assert client.delete(f"/proxy/scim/Users/{name}", query_string={"token": "token-a"}).status_code == 200
        assert [u["token"] for u in job_storage.get_users(name=name)] == ["token-b"]

    def test_job_definitions(self, client, live_server):
        self.admin_login(client)
        assert "Job Definitions</a>" in client.get("/").get_data(as_text=True)  # admin menu
        html = client.get("/admin/server_jobs").get_data(as_text=True)
        assert "Job definitions to validate" in html and "Validated job definitions" in html
        response = client.get("/proxy/jdl_admin/pending")  # through the proxy (as the page)
        assert response.status_code == 200 and "pending" in response.json

    def test_maintenance(self, client, live_server):
        self.admin_login(client)
        assert "Check (dry run)" in client.get("/admin/maintenance").get_data(as_text=True)
        response = client.get("/proxy/maintenance")  # dry run, through the proxy (as the page)
        assert response.status_code == 200 and response.json["apply"] is False
        assert set(response.json["summary"]) >= {"to_archive", "archived", "phase", "dates", "ok"}

    def test_maintenance_selection(self, client, live_server):
        """Maintenance page: the changes selected and the action for the jobs to archive reach the server (through
        the proxy)"""
        self.admin_login(client)
        report = client.get("/proxy/maintenance", query_string={"ARCHIVE_ACTION": "delete"}).get_json()
        assert not report["apply"] and report["archive_action"] == "delete"
        data = {"APPLY": ["phase", "to_delete"], "ARCHIVE_ACTION": "archive"}
        report = client.post("/proxy/maintenance", data=data).get_json()
        assert report["apply"] and report["applied"] == ["phase", "to_delete"]
        assert client.post("/proxy/maintenance", data={"APPLY": "none"}).get_json()["applied"] == []

    def test_log_viewer_refused(self, client, local_user, live_server):
        password_login(client, local_user)  # not an administrator
        for url in ["/admin/logs", "/admin/client_log/text"]:
            assert client.get(url).status_code in (302, 403)
        assert client.get("/proxy/log").status_code == 403  # refused by the server


class TestPreferences:

    def test_warning_at_admin_login(self, client, local_user, monkeypatch):
        """The administrator is warned at login if the Client Preferences differ from the settings"""
        login = {"email": c.settings.ADMIN_NAME, "password": c.settings.ADMIN_DEFAULT_PW.get_secret_value()}
        # default preferences: no warning
        page = client.post("/accounts/login", data=login, follow_redirects=True).get_data(as_text=True)
        assert "is now logged in" in page and "differ from the settings" not in page
        client.post("/accounts/logout")
        # another server: warning with the values and their defaults, kept until closed
        monkeypatch.setitem(c.app.config, "UWS_SERVER_URL", "http://tap.example.org")
        page = client.post("/accounts/login", data=login, follow_redirects=True).get_data(as_text=True)
        assert "Client Preferences</a> differ from the settings" in page
        assert f"UWS_SERVER_URL = http://tap.example.org (default: {c.SETTINGS_CONFIG['UWS_SERVER_URL']})" in page
        assert 'class="alert alert-warning alert-dismissible' in page
        client.post("/accounts/logout")
        # not for the other users
        password_login(client, local_user)
        assert "differ from the settings" not in client.get("/").get_data(as_text=True)

    def test_ssh_key(self, client, monkeypatch):
        """SLURM manager: public SSH key of the server shown, to add to authorized_keys on the cluster"""
        login = {"email": c.settings.ADMIN_NAME, "password": c.settings.ADMIN_DEFAULT_PW.get_secret_value()}
        client.post("/accounts/login", data=login)
        assert "<h4 class=\"mt-4\">SSH key of the server" not in client.get("/admin/preferences").get_data(as_text=True)
        key = {"manager": "SLURM", "public_key": "ssh-ed25519 AAAA opus@test", "user": "vouws", "host": "cluster"}
        monkeypatch.setattr(c, "server_ssh_key", lambda: key)
        page = client.get("/admin/preferences").get_data(as_text=True)
        assert "<h4 class=\"mt-4\">SSH key of the server" in page and "~vouws/.ssh/authorized_keys" in page
        assert "echo 'ssh-ed25519 AAAA opus@test' &gt;&gt; ~/.ssh/authorized_keys" in page

    def test_defaults_and_saved_values(self, monkeypatch):
        with c.app.test_request_context():
            admin = c.user_datastore.find_user(email=c.settings.ADMIN_NAME)
            c.login_user(admin)
            view = c.preferences
            while hasattr(view, "__wrapped__"):
                view = view.__wrapped__
            html = view()
        assert f"Default: {c.settings.UWS_SERVER_URL}" in html
        # only the values that differ from the settings are saved
        monkeypatch.setitem(c.app.config, "UWS_AUTH", "OIDC")
        c.save_config()
        with open(c.settings.CONFIG_FILE) as f:
            assert f.read().strip() == "UWS_AUTH: OIDC"
        monkeypatch.setitem(c.app.config, "UWS_AUTH", c.SETTINGS_CONFIG["UWS_AUTH"])
        c.save_config()
        with open(c.settings.CONFIG_FILE) as f:
            assert f.read().strip() == "{}"
