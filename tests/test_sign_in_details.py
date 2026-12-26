"""The sign-in beyond the forms: the round trip to an identity provider over real requests, what a
password change and a second account with nearly the same name do, and shared sign-ins that were
tampered with. The rules for matching accounts are in test_security.py and test_shared_auth.py."""
import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from itsdangerous import URLSafeTimedSerializer

import oauth_client
import ophir_auth
from conftest import DEMO, login, ophir_figures, query
from local_web import local_web

app = ophir_figures.app


@pytest.fixture
def provider(monkeypatch):
    """An identity provider on 127.0.0.1 that knows one person (provider.person) and signs them in
    for the code "code-1"."""
    json_type = {"Content-Type": "application/json"}
    monkeypatch.setattr(oauth_client, "_discovery_cache", {})
    with local_web() as web:
        web.person = {"sub": "idp-1", "email": "kim@example.org", "email_verified": True, "preferred_username": "Kim"}
        web.settings = {**ophir_figures.config.OAUTH_CONFIG_DEFAULTS, "enabled": True, "client_id": "ophir", "client_secret": "client-secret",
                        "discovery_url": f"{web.base}/.well-known/openid-configuration"}
        monkeypatch.setattr(ophir_figures.auth, "resolve_oauth_config", lambda: web.settings)

        def tokens(handler):
            if parse_qs(handler.body).get("code") != ["code-1"]:
                return 400, json_type, b'{"error": "invalid_grant"}'
            return 200, json_type, b'{"access_token": "token-1", "token_type": "Bearer", "expires_in": 300}'

        def person(handler):
            known = handler.headers.get("Authorization") == "Bearer token-1"
            return (200, json_type, json.dumps(web.person).encode()) if known else (401, {}, b"")

        web.answers = {
            "/.well-known/openid-configuration": (200, json_type, json.dumps({"authorization_endpoint": f"{web.base}/authorize", "token_endpoint": f"{web.base}/token",
                                                                               "userinfo_endpoint": f"{web.base}/userinfo"}).encode()),
            "/token": tokens, "/userinfo": person,
        }
        yield web


def start(browser, target="/"):
    """Sends the browser to the provider; what it takes along there."""
    location = urlsplit(browser.get(f"/oauth/login?next={target}").headers["Location"])
    return {"to": location.path, **{key: values[0] for key, values in parse_qs(location.query).items()}}


def back(browser, state, code="code-1"):
    return browser.get(f"/oauth/callback?code={code}&state={state}").headers["Location"]


# ---- the round trip ------------------------------------------------------------------------------

def test_the_round_trip_to_the_provider(anonymous, provider):
    asked = start(anonymous, "/?route=collection")
    assert (asked["to"], asked["response_type"], asked["client_id"], asked["scope"]) == ("/authorize", "code", "ophir", "openid email profile")
    assert asked["redirect_uri"] == "http://localhost/oauth/callback" and asked["code_challenge_method"] == "S256" and len(asked["state"]) >= 20
    assert back(anonymous, asked["state"]) == "/?route=collection"
    assert anonymous.get("/api/bootstrap").get_json()["user"]["display_name"] == "Kim"

    [(_, _, headers, body)] = [seen for seen in provider.seen if seen[1] == "/token"]
    sent = {key: values[0] for key, values in parse_qs(body).items()}
    assert (sent["grant_type"], sent["code"], sent["redirect_uri"]) == ("authorization_code", "code-1", asked["redirect_uri"])
    challenge = base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == asked["code_challenge"], "the verifier belongs to this sign-in"
    assert base64.b64decode(headers["Authorization"].removeprefix("Basic ")) == b"ophir:client-secret"


def test_an_answer_counts_once_and_only_in_the_browser_that_asked(anonymous, provider):
    state = start(anonymous)["state"]
    other = app.test_client()
    assert back(other, state) == "/login?error=state_mismatch" and other.get("/api/bootstrap").status_code == 401
    assert back(anonymous, state) == "/"
    anonymous.post("/logout")
    assert back(anonymous, state) == "/login?error=state_mismatch" and anonymous.get("/api/bootstrap").status_code == 401
    assert provider.paths().count("/token") == 1


@pytest.mark.parametrize("break_it", [
    lambda web: web.answers.pop("/token"), lambda web: web.answers.update({"/token": (200, {}, b"<html>")}), lambda web: web.answers.pop("/userinfo"),
    lambda web: web.answers.update({"/userinfo": (200, {}, b"not json")}), lambda web: web.person.pop("sub"),
], ids=["no tokens", "a page instead of tokens", "no user info", "no json", "nobody"])
def test_a_provider_that_fails_signs_nobody_in(anonymous, provider, break_it):
    state = start(anonymous)["state"]
    break_it(provider)
    assert back(anonymous, state) == "/login?error=provider_error"
    assert back(anonymous, state) == "/login?error=state_mismatch", "an answer counts once, a failed one too"
    assert anonymous.get("/api/bootstrap").status_code == 401 and query("SELECT COUNT(*) n FROM users")[0]["n"] == 2


def test_a_refused_user_info_request_signs_nobody_in_and_says_why_in_the_log(anonymous, provider, caplog):
    provider.answers["/userinfo"] = 403, {"WWW-Authenticate": 'Bearer error="insufficient_scope"', "Content-Type": "application/json"}, b'{"sub": "idp-1"}'
    assert back(anonymous, start(anonymous)["state"]) == "/login?error=provider_error"
    assert "403" in caplog.text and "insufficient_scope" in caplog.text and "token-1" not in caplog.text


def test_a_provider_that_cannot_be_reached_is_a_message(anonymous, provider):
    provider.answers.clear()
    assert anonymous.get("/oauth/login").headers["Location"] == "/login?error=provider_error"


@pytest.fixture
def limits(monkeypatch):
    """The time limit of every request the app makes, by path."""
    seen, send = {}, requests.adapters.HTTPAdapter.send

    def noted(self, request, **options):
        seen[urlsplit(request.url).path] = options.get("timeout")
        return send(self, request, **options)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", noted)
    return seen


def test_a_silent_provider_is_not_waited_for_forever(anonymous, provider, limits):
    back(anonymous, start(anonymous)["state"])
    assert limits["/.well-known/openid-configuration"] and limits["/userinfo"]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-29: der Abruf der Tokens beim Anbieter hat kein Zeitlimit")
def test_a_provider_silent_at_the_tokens_is_not_waited_for_forever(anonymous, provider, limits):
    back(anonymous, start(anonymous)["state"])
    assert limits["/token"]


# ---- accounts ------------------------------------------------------------------------------------

def test_an_identity_belongs_to_one_account(client, provider):
    query("UPDATE users SET oauth_provider='generic', oauth_subject='idp-1' WHERE username='admin'")
    assert back(client, start(client)["state"]) == "/?oauth_error=already_linked"
    assert query("SELECT username FROM users WHERE oauth_subject='idp-1'") == [{"username": "admin"}]
    assert client.get("/api/bootstrap").get_json()["user"]["username"] == "demo", "still signed in as before"


@pytest.mark.parametrize("matching", ["email", "auto_provision"])
def test_an_account_of_another_identity_is_not_handed_over_for_its_email(anonymous, provider, matching):
    provider.settings["account_matching"] = matching
    query("UPDATE users SET email='kim@example.org', oauth_provider='generic', oauth_subject='idp-9' WHERE username='demo'")
    back(anonymous, start(anonymous)["state"])
    assert query("SELECT oauth_subject FROM users WHERE username='demo'") == [{"oauth_subject": "idp-9"}]
    assert (anonymous.get("/api/bootstrap").get_json().get("user") or {}).get("username") != "demo"


@pytest.mark.parametrize("before, after", [("", "kim@example.org"), ("own@example.org", "own@example.org")])
def test_linking_an_identity_keeps_the_accounts_own_email(client, provider, before, after):
    query("UPDATE users SET email=? WHERE username='demo'", (before,))
    assert back(client, start(client)["state"]) == "/?linked=1"
    assert query("SELECT email, oauth_subject FROM users WHERE username='demo'") == [{"email": after, "oauth_subject": "idp-1"}]


@pytest.mark.parametrize("password", ["", " ", "x"])
def test_an_account_without_a_password_has_no_way_in_with_one(anonymous, password):
    query("UPDATE users SET password_hash='', oauth_subject='idp-1' WHERE username='demo'")
    assert anonymous.post("/login", data={"username": "demo", "password": password}).status_code == 401


@pytest.mark.xfail(strict=True, raises=AssertionError, reason='BUG OF-30: „kim“ gilt neben „Kim“ als frei, danach lässt sich keins der beiden Konten mehr bearbeiten')
def test_an_account_from_the_provider_can_be_managed_next_to_a_similar_name(admin, anonymous, provider):
    admin.post("/api/admin/users", json={"username": "Kim", "password": "a-long-password"})
    back(anonymous, start(anonymous)["state"])
    [mine] = [user for user in admin.get("/api/admin/users").get_json() if user["oauth_linked"]]
    # The dialog sends the whole account, whatever was changed.
    saved = admin.patch(f"/api/admin/users/{mine['id']}", json={**{key: mine[key] for key in ("username", "display_name", "email")}, "role": "admin"})
    assert saved.status_code == 200, saved.get_json()


def test_the_sign_in_of_a_deleted_account_opens_no_other_one(admin):
    kim = admin.post("/api/admin/users", json={"username": "kim", "password": "a-long-password"}).get_json()["id"]
    browser = login(("kim", "a-long-password"))
    assert admin.delete(f"/api/admin/users/{kim}").status_code == 200
    assert admin.post("/api/admin/users", json={"username": "lee", "password": "another-password", "role": "admin"}).status_code == 201
    assert browser.get("/api/admin/users").status_code == 401 and browser.get("/api/bootstrap").status_code == 401


def test_a_new_password_replaces_the_old_one(client):
    refused = client.post("/api/account/password", json={"current_password": "falsch", "new_password": "ein-neues-passwort"})
    assert refused.status_code == 401 and login(DEMO).get("/api/bootstrap").status_code == 200
    client.post("/api/account/password", json={"current_password": DEMO[1], "new_password": "ein-neues-passwort"})
    with app.test_client() as again:
        assert again.post("/login", data={"username": DEMO[0], "password": DEMO[1]}).status_code == 401
        assert again.post("/login", data={"username": DEMO[0], "password": "ein-neues-passwort"}).status_code == 302


# ---- the shared sign-in --------------------------------------------------------------------------

KEY = app.config["SECRET_KEY"]
PERSON = {"sub": "7", "username": "kim", "name": "Kim", "email": "", "role": "user"}


def signed(content, salt=ophir_auth.SALT):
    return URLSafeTimedSerializer(KEY, salt=salt).dumps(content)


def with_role(token, role):
    """The token with another role in its readable part and the signature it had."""
    serializer = URLSafeTimedSerializer(KEY, salt=ophir_auth.SALT)
    payload, stamp, signature = token.rsplit(".", 2)
    changed = serializer.dump_payload({**serializer.load_payload(payload.encode()), "role": role}).decode()
    return ".".join((changed, stamp, signature))


@pytest.mark.parametrize("token", [
    with_role(ophir_auth.sign(KEY, PERSON), "admin"), ophir_auth.sign(KEY, PERSON)[:-1], ophir_auth.sign(KEY, {**PERSON, "sub": ""}),
    signed({"v": 1, **PERSON}, salt="cookie-session"), signed({"v": 2, **PERSON}), signed(["7"]), "", "a.b.c",
], ids=["another role", "cut off", "nobody", "signed for something else", "a later version", "no object", "empty", "nonsense"])
def test_a_shared_sign_in_that_was_tampered_with_is_none(monkeypatch, token):
    monkeypatch.setattr(ophir_figures.config, "AUTH_MODE", "slave")
    browser = app.test_client()
    browser.set_cookie(ophir_auth.COOKIE, token)
    assert browser.get("/api/bootstrap").status_code == 401
    assert query("SELECT COUNT(*) n FROM users")[0]["n"] == 2, "and leaves no account behind"


def test_an_untouched_shared_sign_in_is_taken(monkeypatch):
    monkeypatch.setattr(ophir_figures.config, "AUTH_MODE", "slave")
    browser = app.test_client()
    browser.set_cookie(ophir_auth.COOKIE, with_role(ophir_auth.sign(KEY, PERSON), "user"))
    assert browser.get("/api/bootstrap").get_json()["user"]["username"] == "kim"


@pytest.fixture
def visitor(monkeypatch):
    """visitor(role="admin") -> who this app takes the person for that the master signed in."""
    monkeypatch.setattr(ophir_figures.config, "AUTH_MODE", "slave")
    browser = app.test_client()

    def visit(**changes):
        browser.set_cookie(ophir_auth.COOKIE, ophir_auth.sign(KEY, {**PERSON, **changes}))
        return browser.get("/api/bootstrap").get_json()["user"]
    return visit


def test_whoever_the_master_signs_in_next_is_somebody_else_here_too(visitor):
    assert [visitor(sub=sub, username=name)["username"] for sub, name in (("7", "kim"), ("8", "lee"), ("7", "kim"))] == ["kim", "lee", "kim"]


@pytest.mark.parametrize("role, here", [("admin", "admin"), ("user", "user"), ("", "user"), ("owner", "user")])
def test_only_an_admin_at_the_master_is_one_here(visitor, role, here):
    assert visitor(role=role)["role"] == here
    assert query("SELECT role FROM users WHERE auth_subject='7'") == [{"role": here}]


def test_an_account_of_somebody_else_at_the_master_is_not_handed_over_for_its_email(visitor):
    query("UPDATE users SET email='kim@example.org', auth_subject='3' WHERE username='demo'")
    assert visitor(email="kim@example.org")["username"] == "kim"
    assert query("SELECT auth_subject FROM users WHERE username='demo'") == [{"auth_subject": "3"}]
