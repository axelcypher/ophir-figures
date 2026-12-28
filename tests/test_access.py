"""Who may do what: every API address asks for a sign-in, the admin ones for an admin, and nobody
reaches another account's rows. The addresses come from the app itself, so a new one is checked
without a test of its own."""
import pytest

from conftest import ADMIN, MIKU, REM, login, ophir_figures, query

OPEN_TO_ALL = {"/api/public/<slug>"}
PRIVATE_TABLES = ("collection_entries", "preorders", "preorder_events", "watchlists", "watchlist_entries", "import_operations", "user_settings", "users")


def addresses(prefix):
    """(rule, method, a path that fits it) of every API address the app answers."""
    adapter = ophir_figures.app.url_map.bind("localhost")
    for rule in ophir_figures.app.url_map.iter_rules():
        if rule.rule.startswith(prefix) and rule.rule not in OPEN_TO_ALL:
            path = adapter.build(rule.endpoint, {name: 1 for name in rule.arguments})
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                yield rule.rule, method, path


def private_rows():
    return {table: query(f"SELECT * FROM {table} ORDER BY 1, 2") for table in PRIVATE_TABLES}


def test_without_a_sign_in_the_api_answers_nothing(anonymous):
    checked = set()
    for rule, method, path in addresses("/api/"):
        answer = anonymous.open(path, method=method, json={})
        assert answer.status_code == 401, f"{method} {rule}"
        checked.add((method, rule))
    assert {("DELETE", "/api/figures/<int:figure_id>"), ("POST", "/api/import/json/apply"), ("GET", "/api/export.json")} <= checked


def test_an_ordinary_account_gets_nowhere_in_the_admin_area(client):
    before, checked = private_rows(), set()
    for rule, method, path in addresses("/api/admin/"):
        answer = client.open(path, method=method, json={"username": "neu", "password": "ein-passwort", "role": "admin", "account_matching": "manual"})
        assert answer.status_code == 403, f"{method} {rule}"
        checked.add((method, rule))
    assert {("DELETE", "/api/admin/users/<int:target_id>"), ("POST", "/api/admin/catalog/merge"), ("POST", "/api/admin/oauth")} <= checked
    assert private_rows() == before and query("SELECT * FROM app_settings") == []


def test_the_rows_of_another_account_are_out_of_reach(client, admin):
    entry = admin.post("/api/collection", json={"figure_id": MIKU, "notes": "privat"}).get_json()["id"]
    preorder = admin.post("/api/preorders", json={"figure_id": REM, "shop": "Shop A"}).get_json()["id"]
    wishes = admin.post("/api/watchlists", json={"name": "Geheim"}).get_json()["id"]
    admin.post(f"/api/watchlists/{wishes}/figures", json={"figure_id": MIKU, "target_price": 10})
    restored = admin.post("/api/import/json/apply", json={"data": admin.get("/api/export.json").get_json()}).get_json()["operation_id"]
    before = private_rows()
    for method, path, body in (
        ("PATCH", f"/api/collection/{entry}", {"notes": "gelesen"}), ("DELETE", f"/api/collection/{entry}", None),
        ("PATCH", f"/api/preorders/{preorder}", {"status": "delivered"}), ("DELETE", f"/api/preorders/{preorder}", None),
        ("PATCH", f"/api/watchlists/{wishes}", {"name": "Meine"}), ("DELETE", f"/api/watchlists/{wishes}", None),
        ("GET", f"/api/watchlists/{wishes}/figures", None), ("POST", f"/api/watchlists/{wishes}/figures", {"figure_id": REM}),
        ("PATCH", f"/api/watchlists/{wishes}/figures/{MIKU}", {"target_price": 1}), ("DELETE", f"/api/watchlists/{wishes}/figures/{MIKU}", None),
        ("POST", f"/api/import/{restored}/undo", {}),
    ):
        answer = client.open(path, method=method, json=body)
        assert answer.status_code == 404 and "Geheim" not in answer.get_data(as_text=True), f"{method} {path}"
    assert private_rows() == before


def test_an_account_named_in_a_request_is_ignored(client):
    """Whose row it is comes from the session alone."""
    entry = client.post("/api/collection", json={"figure_id": MIKU, "user_id": 2, "id": 77}).get_json()
    client.patch(f"/api/collection/{entry['id']}", json={"user_id": 2, "notes": "x"})
    preorder = client.post("/api/preorders", json={"figure_id": MIKU, "user_id": 2}).get_json()
    client.patch(f"/api/preorders/{preorder['id']}", json={"user_id": 2, "notes": "x"})
    client.patch("/api/account", json={"display_name": "Alex", "role": "admin", "id": 2, "password_hash": "x"})
    assert [row["user_id"] for row in query("SELECT user_id FROM collection_entries UNION ALL SELECT user_id FROM preorders")] == [1, 1]
    assert query("SELECT id,role FROM users WHERE display_name='Alex'") == [{"id": 1, "role": "user"}]
    assert client.get("/api/admin/users").status_code == 403


# ---- the own account -----------------------------------------------------------------------------

def sign_in(username, password):
    return ophir_figures.app.test_client().post("/login", data={"username": username, "password": password}).status_code == 302


def test_a_new_password_needs_the_current_one(client):
    refused = client.post("/api/account/password", json={"new_password": "neues-passwort", "current_password": "geraten"})
    assert refused.status_code in (400, 401, 403) and refused.get_json()["error"] == "Aktuelles Passwort ist nicht korrekt."
    assert client.post("/api/account/password", json={"new_password": "kurz", "current_password": "figuren-1234"}).status_code == 400
    assert sign_in("demo", "figuren-1234") and not sign_in("demo", "neues-passwort")
    assert client.post("/api/account/password", json={"new_password": "neues-passwort", "current_password": "figuren-1234"}).status_code == 200
    assert sign_in("demo", "neues-passwort") and not sign_in("demo", "figuren-1234")


def test_an_sso_account_sets_a_password_before_it_lets_go_of_the_sso(anonymous):
    """Without one, nobody could sign in to the account any more."""
    query("UPDATE users SET password_hash='', oauth_provider='generic', oauth_subject='idp-1' WHERE id=1")
    client = anonymous
    with client.session_transaction() as session:
        session["user_id"], session["password_mark"] = 1, ophir_figures.web.password_mark("")   # signed in through the provider
    assert client.post("/api/account/oauth/unlink", json={}).status_code == 400
    assert query("SELECT oauth_subject FROM users WHERE id=1") == [{"oauth_subject": "idp-1"}]
    assert client.post("/api/account/password", json={"new_password": "neues-passwort"}).status_code == 200
    assert client.post("/api/account/oauth/unlink", json={}).status_code == 200
    assert sign_in("demo", "neues-passwort") and query("SELECT oauth_subject FROM users WHERE id=1") == [{"oauth_subject": ""}]


@pytest.mark.parametrize("change, status", [
    ({"username": "ADMIN"}, 409), ({"email": "Chef@Example.test"}, 409), ({"username": "a b"}, 400), ({"username": "ab"}, 400),
    ({"email": "keine-adresse"}, 400), ({"display_name": "  "}, 400), ({}, 400),
])
def test_an_account_takes_no_name_or_address_of_another(client, change, status):
    query("UPDATE users SET email='chef@example.test' WHERE id=2")
    before = query("SELECT * FROM users ORDER BY id")
    assert client.patch("/api/account", json=change).status_code == status
    assert query("SELECT * FROM users ORDER BY id") == before


# ---- a new password ------------------------------------------------------------------------------

def signed_in(browser):
    return browser.get("/api/bootstrap").status_code == 200


def test_a_new_password_signs_out_every_other_browser(client):
    other, somebody_else = login(), login(ADMIN)
    assert client.post("/api/account/password", json={"new_password": "neues-passwort", "current_password": "figuren-1234"}).status_code == 200
    assert (signed_in(client), signed_in(other), signed_in(somebody_else)) == (True, False, True)


def test_a_session_from_before_the_new_password_links_no_identity(client):
    """The way to the provider works without the usual guard; there, too, the session is over."""
    other = login()
    client.post("/api/account/password", json={"new_password": "neues-passwort", "current_password": "figuren-1234"})
    other.get("/oauth/login")
    with other.session_transaction() as session:
        assert "user_id" not in session


def test_a_password_set_by_an_admin_signs_the_account_out(client, admin):
    second = login(ADMIN)
    assert admin.patch("/api/admin/users/1", json={"password": "neues-passwort"}).status_code == 200
    assert admin.patch("/api/admin/users/2", json={"password": "neues-passwort"}).status_code == 200
    assert (signed_in(client), signed_in(admin), signed_in(second)) == (False, True, False)
