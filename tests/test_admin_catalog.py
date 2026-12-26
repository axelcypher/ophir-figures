"""The admin's look over the shared catalogue: which figures are doubled or unused, merging doubles
without losing anybody's rows, and deleting only what nobody uses."""
import pytest

from conftest import ADMIN, FRIEREN, MIKASA, MIKU, REM, TWINS, default_list, login, ophir_figures, query

ACCOUNT_TABLES = ("collection_entries", "preorders", "watchlist_entries", "price_observations")


def merge(admin, source, target):
    return admin.post("/api/admin/catalog/merge", json={"source": source, "target": target})


def add_figure(client, name, **fields):
    return client.post("/api/figures", json={"name": name, "force": True, **fields}).get_json()["id"]


def contents():
    return {table: query(f"SELECT * FROM {table} ORDER BY id") for table in ("figures", "watchlists", *ACCOUNT_TABLES)}


def test_the_overview_points_out_lookalikes_and_what_nobody_uses(admin, client):
    same_jan = add_figure(client, "Miku (Racing)", jan="4580590123456")
    same_name = add_figure(client, "FIGMA  Rem!", manufacturer="Max Factory", edition="Bonus")
    client.post("/api/collection", json={"figure_id": MIKU})
    admin.post("/api/collection", json={"figure_id": MIKU, "quantity": 5})
    client.post("/api/preorders", json={"figure_id": TWINS})
    client.post(f"/api/watchlists/{default_list(client)}/figures", json={"figure_id": FRIEREN})
    overview = admin.get("/api/admin/catalog").get_json()
    assert overview["duplicates"] == [[MIKU, same_jan], [REM, same_name]]
    assert sorted(overview["unused"]) == [REM, MIKASA, same_jan, same_name]
    rows = {row["id"]: row for row in overview["figures"]}
    assert (rows[MIKU]["owners"], rows[TWINS]["preorders"], rows[FRIEREN]["wished"]) == (2, 1, 1)


def test_merging_moves_every_accounts_rows_to_the_figure_that_stays(admin, client):
    double = add_figure(client, "figma Rem (doppelt)")
    for account, note in ((client, "demo"), (admin, "admin")):
        account.post("/api/collection", json={"figure_id": double, "notes": note, "purchase_price": 80})
        account.post("/api/preorders", json={"figure_id": double, "status": "delivered", "notes": note})
    client.post("/api/collection", json={"figure_id": REM, "notes": "schon da"})
    client.post(f"/api/figures/{double}/prices", json={"amount": 95})
    entries, preorders = query("SELECT id FROM collection_entries ORDER BY id"), query("SELECT id FROM preorders ORDER BY id")

    assert merge(admin, double, REM).get_json() == {"merged": True}
    assert query("SELECT 1 FROM figures WHERE id=?", (double,)) == []
    for table, ids in (("collection_entries", entries), ("preorders", preorders)):
        assert query(f"SELECT id FROM {table} WHERE figure_id=? ORDER BY id", (REM,)) == ids, "every row is still there, now under the one figure"
    assert {row["notes"]: row["user_id"] for row in query("SELECT notes,user_id FROM preorders")} == {"demo": 1, "admin": 2}
    assert client.get(f"/api/figures/{REM}").get_json()["market_value"] == 95, "the market values move along"


def test_merging_keeps_one_wish_per_list_the_one_of_the_figure_that_stays(admin, client):
    double = add_figure(client, "figma Rem (doppelt)")
    both, only_double = default_list(client), client.post("/api/watchlists", json={"name": "Geburtstag"}).get_json()["id"]
    client.post(f"/api/watchlists/{both}/figures", json={"figure_id": REM, "target_price": 70})
    client.post(f"/api/watchlists/{both}/figures", json={"figure_id": double, "target_price": 40})
    client.post(f"/api/watchlists/{only_double}/figures", json={"figure_id": double, "target_price": 50, "note": "mit Karton"})
    assert merge(admin, double, REM).status_code == 200
    wishes = query("SELECT list_id,figure_id,target_price,note FROM watchlist_entries ORDER BY list_id")
    assert [tuple(row.values()) for row in wishes] == [(both, REM, 70, ""), (only_double, REM, 50, "mit Karton")]


@pytest.mark.parametrize("payload, status", [
    ({"source": MIKU, "target": MIKU}, 400), ({"source": MIKU}, 400), ({"source": "viele", "target": REM}, 400),
    ({"source": MIKU, "target": 999}, 404), ({"source": 999, "target": MIKU}, 404),
])
def test_a_merge_that_cannot_be_right_changes_nothing(admin, client, payload, status):
    client.post("/api/collection", json={"figure_id": MIKU})
    before = contents()
    assert admin.post("/api/admin/catalog/merge", json=payload).status_code == status
    assert contents() == before


def test_a_merge_that_breaks_off_leaves_both_figures_with_their_rows(admin, client):
    """The database refuses the last step; what was already moved goes back."""
    double = add_figure(client, "figma Rem (doppelt)")
    client.post("/api/collection", json={"figure_id": double})
    client.post(f"/api/watchlists/{default_list(client)}/figures", json={"figure_id": double})
    before = contents()
    query("CREATE TRIGGER keep BEFORE DELETE ON figures BEGIN SELECT RAISE(ABORT, 'refused'); END")
    try:
        assert merge(admin, double, REM).status_code == 400
        assert contents() == before
    finally:
        query("DROP TRIGGER keep")


def test_only_figures_nobody_uses_are_deleted(admin, client):
    client.post("/api/collection", json={"figure_id": MIKU})
    client.post("/api/preorders", json={"figure_id": TWINS, "status": "cancelled"})
    client.post(f"/api/watchlists/{default_list(client)}/figures", json={"figure_id": FRIEREN})
    before = contents()
    for figure in (MIKU, TWINS, FRIEREN):
        assert admin.delete(f"/api/admin/catalog/{figure}").status_code == 409, "in a collection, preordered (even cancelled) or wished"
    assert contents() == before
    assert admin.delete(f"/api/admin/catalog/{MIKASA}").get_json() == {"deleted": True}
    assert admin.delete(f"/api/admin/catalog/{MIKASA}").status_code == 404
    assert [row["id"] for row in query("SELECT id FROM figures ORDER BY id")] == [MIKU, FRIEREN, REM, TWINS]


def test_tidying_up_is_for_admins(client):
    before = contents()
    assert merge(client, MIKU, REM).status_code == 403
    assert client.delete(f"/api/admin/catalog/{MIKASA}").status_code == 403
    assert contents() == before


def test_the_sso_secret_never_leaves_the_server_and_survives_a_save_without_it(admin):
    settings = {"enabled": True, "client_id": "ophir", "client_secret": "sehr-geheim", "discovery_url": "https://idp.example.test/.well-known", "account_matching": "manual"}
    assert admin.post("/api/admin/oauth", json=settings).status_code == 200
    shown = admin.get("/api/admin/oauth")
    assert "sehr-geheim" not in shown.get_data(as_text=True) and shown.get_json()["client_secret_set"] is True
    assert admin.post("/api/admin/oauth", json={**settings, "client_secret": "", "provider_name": "Anmeldung"}).status_code == 200
    with ophir_figures.app.app_context():
        stored = ophir_figures.auth.resolve_oauth_config()
    assert (stored["client_secret"], stored["provider_name"]) == ("sehr-geheim", "Anmeldung")
    assert admin.post("/api/admin/oauth", json={**settings, "account_matching": "irgendwie"}).status_code == 400
    assert login(ADMIN).get("/api/admin/oauth").get_json()["account_matching"] == "manual"
