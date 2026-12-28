"""Restoring a backup is the one step that rewrites a whole account at once: what comes back is what
was saved, a restore that fails changes nothing, nobody else's rows are touched, and taking it back
really takes it back."""
import copy
import csv
import io
import json
import sqlite3

import pytest

from conftest import ADMIN, FRIEREN, MIKU, REM, TWINS, default_list, login, ophir_figures, query

WRITTEN_BY_A_RESTORE = ("figures", "collection_entries", "preorders", "preorder_events", "watchlists", "watchlist_entries", "import_operations")


def contents():
    """Every row of the tables a restore writes to."""
    return {table: query(f"SELECT * FROM {table} ORDER BY id") for table in WRITTEN_BY_A_RESTORE}


def fill(client):
    """An account with a bit of everything, in the spellings that tend to get lost on the way."""
    client.patch(f"/api/figures/{MIKU}", json={"brand": "GSC", "height_mm": 230, "attributes": {"Sockel": "rund, 12 cm"}, "description": "Zeile 1\nZeile 2"})
    client.post("/api/collection", json={"figure_id": MIKU, "quantity": 2, "condition": "loose", "purchase_price": "1.299,99", "purchased_at": "2024-02-29",
                                         "shop": 'Laden "Süd"', "location": "Vitrine $1", "notes": "Kratzer; links\nKarton fehlt – 🎀"})
    client.post("/api/collection", json={"figure_id": MIKU, "condition": "sealed", "purchased_at": "2025"})
    moved = client.post("/api/preorders", json={"figure_id": TWINS, "shop": "Shop A", "order_number": "A-1", "ordered_at": "2025-11-30", "price": 250,
                                                "shipping": 15.5, "paid": 100, "expected_release": "2026-10", "notes": "Anzahlung überwiesen"}).get_json()
    client.patch(f"/api/preorders/{moved['id']}", json={"expected_release": "2027-01"})
    arrived = client.post("/api/preorders", json={"figure_id": FRIEREN, "shop": "Shop B", "ordered_at": "2024-03-01", "quantity": 3, "price": 100}).get_json()
    client.patch(f"/api/preorders/{arrived['id']}", json={"status": "delivered", "delivered_at": "2024-08-15", "tracking": "DE123"})
    client.post("/api/preorders", json={"figure_id": REM, "status": "cancelled", "shop": "Shop C", "ordered_at": "2023-01"})
    client.post(f"/api/watchlists/{default_list(client)}/figures", json={"figure_id": FRIEREN, "target_price": "49,95", "note": "nur mit Karton"})
    grails = client.post("/api/watchlists", json={"name": "Größte Wünsche"}).get_json()["id"]
    client.post(f"/api/watchlists/{grails}/figures", json={"figure_id": REM})
    for table in ("collection_entries", "preorders", "watchlist_entries"):
        query(f"UPDATE {table} SET created_at='2024-01-0' || id || 'T08:00:00+00:00'")   # entered long before the restore
    return client.get("/api/export.json").get_json()


def comparable(backup):
    """What a backup says about the account, whatever ids the instance gave the figures. Market
    values are only informational in a backup (docs/code/backup.md) and left out."""
    names = {figure["ref"]: figure["name"] for figure in backup["figures"]}

    def named(row):
        return {**{key: value for key, value in row.items() if key != "figure_ref"}, "figure": names[row["figure_ref"]]}
    return {
        "figures": sorted(({key: value for key, value in figure.items() if key not in ("ref", "market_value")} for figure in backup["figures"]),
                          key=lambda figure: figure["name"]),
        "collection": [named(row) for row in backup["collection"]],
        "preorders": [named(row) for row in backup["preorders"]],
        "watchlists": [{**item, "entries": [named(entry) for entry in item["entries"]]} for item in backup["watchlists"]],
    }


def apply(client, backup, strategy="add"):
    return client.post("/api/import/json/apply", json={"data": backup, "strategy": strategy})


def undo(client, answer):
    return client.post(f"/api/import/{answer.get_json()['operation_id']}/undo", json={})


# ---- complete ------------------------------------------------------------------------------------

NOT_IN_A_BACKUP = {"id", "user_id", "figure_id", "list_id", "preorder_id", "updated_at", "created_by", "image_key"}   # what only this instance knows


def test_a_backup_holds_every_column_of_every_row(client):
    """A column added later is easily forgotten in the export, and missed only after a restore."""
    backup = fill(client)
    saved = {"figures": backup["figures"], "collection_entries": backup["collection"], "preorders": backup["preorders"],
             "watchlist_entries": [entry for item in backup["watchlists"] for entry in item["entries"]]}
    for table, entries in saved.items():
        rows = query(f"SELECT * FROM {table} ORDER BY id")
        if table == "figures":
            rows = [{**row, "attributes": json.loads(row["attributes"])} for row in rows if row["id"] in {entry["ref"] for entry in entries}]
        wanted = [{key: value for key, value in row.items() if key not in NOT_IN_A_BACKUP and (table, key) != ("figures", "created_at")} for row in rows]
        assert [{key: entry.get(key, "missing") for key in wanted[0]} for entry in entries] == wanted, table


def test_a_backup_put_on_an_empty_instance_comes_out_the_same(client):
    backup = fill(client)
    for table in ("collection_entries", "preorders", "watchlist_entries", "figures"):
        query(f"DELETE FROM {table}")
    other = login(ADMIN)
    assert apply(other, backup).status_code == 200
    assert comparable(other.get("/api/export.json").get_json()) == comparable(backup)


def test_replacing_with_the_own_backup_ends_where_it_started_however_often(client):
    backup, catalogue = fill(client), query("SELECT * FROM figures ORDER BY id")
    for _ in range(2):
        assert apply(client, backup, "replace").status_code == 200
    assert comparable(client.get("/api/export.json").get_json()) == comparable(backup)
    assert query("SELECT * FROM figures ORDER BY id") == catalogue, "nothing is created or changed in the catalogue"


def test_a_backup_from_before_newer_fields_restores_with_their_defaults(client):
    """The first version had no brand (migration 4); a hand-made file may lack more."""
    backup = {"format": "ophir-figures-backup", "version": 1, "figures": [{"ref": "a", "name": "Alte Figur"}],
              "collection": [{"figure_ref": "a"}], "preorders": [{"figure_ref": "a", "shop": "Shop A"}]}
    answer = apply(client, backup)
    assert answer.status_code == 200, answer.get_json()
    figure = query("SELECT * FROM figures WHERE name='Alte Figur'")[0]
    assert (figure["brand"], figure["attributes"], figure["msrp_currency"], figure["created_by"]) == ("", "{}", "JPY", 1)
    assert [(row["quantity"], row["condition"], row["purchase_price"]) for row in query("SELECT * FROM collection_entries")] == [(1, "boxed", None)]
    assert [(row["status"], row["quantity"], row["paid"]) for row in query("SELECT * FROM preorders")] == [("ordered", 1, 0)]


# ---- all or nothing ------------------------------------------------------------------------------

def with_extra(backup, part, row):
    broken = copy.deepcopy(backup)
    broken["figures"].append({"ref": "neu", "name": "Neue Figur"})
    if part == "watchlists":
        broken["watchlists"][-1]["entries"].append(row)
    else:
        broken[part].append(row)
    return broken


@pytest.mark.parametrize("part, row", [
    ("preorders", {"figure_ref": "neu", "status": "verschollen"}),
    ("preorders", {"figure_ref": "neu", "ordered_at": "gestern"}),
    ("collection", {"figure_ref": "neu", "quantity": 0}),
    ("collection", {"figure_ref": "fehlt"}),
    ("watchlists", {"figure_ref": "fehlt"}),
])
def test_one_wrong_row_at_the_end_leaves_the_account_as_it_was(client, part, row):
    backup = fill(client)
    before = contents()
    answer = apply(client, with_extra(backup, part, row), "replace")
    assert answer.status_code == 400 and answer.get_json()["error"]
    assert contents() == before


def test_a_disk_that_fills_up_during_a_restore_costs_nothing(client, monkeypatch):
    """SQLite itself gives up in the middle: the old collection is already deleted by then, but only
    inside the transaction. With room again, the same restore goes through."""
    backup = fill(client)
    backup["collection"] += [{"figure_ref": MIKU, "notes": "x" * 2000} for _ in range(400)]
    before, connect = contents(), sqlite3.connect

    def connect_without_room(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.execute("PRAGMA max_page_count=1")   # never less than the file has: it cannot grow any more
        return connection
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect_without_room)
        assert apply(client, backup, "replace").status_code == 500
    assert contents() == before
    assert apply(client, backup, "replace").get_json()["collection"] == len(backup["collection"])


# ---- next to what is there ----------------------------------------------------------------------

def test_orders_of_the_same_day_are_told_apart_by_their_number(client):
    for number in ("A-1", "A-2"):
        client.post("/api/preorders", json={"figure_id": REM, "shop": "Shop A", "ordered_at": "2025-11-30", "order_number": number})
    apply(login(ADMIN), client.get("/api/export.json").get_json())
    assert [row["order_number"] for row in query("SELECT order_number FROM preorders WHERE user_id=2 ORDER BY id")] == ["A-1", "A-2"]


def test_wishes_that_are_there_already_keep_their_target_and_outlast_the_undo(client):
    own = default_list(client)
    client.patch(f"/api/watchlists/{own}", json={"name": "Meine Wünsche"})
    client.post(f"/api/watchlists/{own}/figures", json={"figure_id": MIKU, "target_price": 50, "note": "gebraucht"})
    client.post(f"/api/watchlists/{own}/figures", json={"figure_id": FRIEREN})
    client.post("/api/collection", json={"figure_id": REM})
    before = contents()
    backup = client.get("/api/export.json").get_json()
    [wishes] = backup["watchlists"]
    wishes["name"] = "Wunschliste"
    wishes["entries"] = [{"figure_ref": MIKU, "target_price": 40}, {"figure_ref": FRIEREN, "target_price": 20}, {"figure_ref": REM, "target_price": 30}]
    answer = apply(client, backup)
    assert [(item["id"], item["name"], item["count"]) for item in client.get("/api/watchlists").get_json()] == [(own, "Meine Wünsche", 3)], "one default list"
    assert [(row["figure_id"], row["target_price"], row["note"]) for row in query("SELECT * FROM watchlist_entries ORDER BY id")] == [
        (MIKU, 50, "gebraucht"), (FRIEREN, None, ""), (REM, 30, "")]
    assert undo(client, answer).status_code == 200
    after = contents()
    assert {table: after[table] for table in after if table != "import_operations"} == {table: before[table] for table in before if table != "import_operations"}


# ---- accounts ------------------------------------------------------------------------------------

def test_restore_and_undo_leave_every_other_account_alone(client, admin):
    backup = fill(client)
    apply(admin, backup)
    others = "SELECT * FROM {} WHERE user_id=2 ORDER BY id"
    before = [query(others.format(table)) for table in ("collection_entries", "preorders", "watchlists")]
    answer = apply(client, {**backup, "collection": []}, "replace")
    assert [query(others.format(table)) for table in ("collection_entries", "preorders", "watchlists")] == before
    assert undo(client, answer).status_code == 200
    assert [query(others.format(table)) for table in ("collection_entries", "preorders", "watchlists")] == before


def test_a_restore_is_taken_back_once_and_only_by_its_account(client, admin):
    answer = apply(client, fill(client), "replace")
    before = contents()
    assert undo(admin, answer).status_code == 404
    assert contents() == before
    assert undo(client, answer).status_code == 200
    after = contents()
    assert undo(client, answer).status_code == 400
    assert contents() == after, "a second undo must not put the old copies back twice"


def test_a_restored_figure_somebody_else_uses_by_now_stays(client, admin):
    answer = apply(client, {"format": "ophir-figures-backup", "figures": [{"ref": 1, "name": "Neue Figur"}, {"ref": 2, "name": "Ungenutzt"}],
                            "collection": [{"figure_ref": 1}]})
    figure = query("SELECT id FROM figures WHERE name='Neue Figur'")[0]["id"]
    admin.post("/api/collection", json={"figure_id": figure})
    assert undo(client, answer).status_code == 200
    assert [row["name"] for row in query("SELECT name FROM figures WHERE name IN ('Neue Figur','Ungenutzt')")] == ["Neue Figur"]
    assert [row["user_id"] for row in query("SELECT user_id FROM collection_entries")] == [2]


def test_copies_come_back_without_a_preorder_deleted_in_the_meantime(client):
    preorder = client.post("/api/preorders", json={"figure_id": REM, "status": "delivered"}).get_json()
    answer = apply(client, {"format": "ophir-figures-backup", "figures": [], "collection": []}, "replace")
    client.delete(f"/api/preorders/{preorder['id']}")
    assert undo(client, answer).status_code == 200
    assert [(row["figure_id"], row["preorder_id"]) for row in query("SELECT * FROM collection_entries")] == [(REM, None)]


# ---- what a restore still gets wrong -------------------------------------------------------------

def test_two_alike_preorders_both_come_back(client):
    client.post("/api/preorders", json={"figure_id": REM, "status": "delivered", "ordered_at": "", "price": 80, "notes": "Erstauflage"})
    client.post("/api/preorders", json={"figure_id": REM, "status": "paid", "ordered_at": "", "price": 120, "notes": "Neuauflage"})
    other = login(ADMIN)
    apply(other, client.get("/api/export.json").get_json())
    assert [row["notes"] for row in query("SELECT notes FROM preorders WHERE user_id=2 ORDER BY id")] == ["Erstauflage", "Neuauflage"]


def test_copies_of_lookalikes_stay_with_their_own_figure(client):
    bonus = client.post("/api/figures", json={"name": "Hatsune Miku: Racing 2024 Bonus Ver.", "jan": "4580590123456", "force": True}).get_json()["id"]
    client.post("/api/collection", json={"figure_id": MIKU, "notes": "Standard"})
    client.post("/api/collection", json={"figure_id": bonus, "notes": "Bonus"})
    apply(client, client.get("/api/export.json").get_json(), "replace")
    assert {row["notes"]: row["figure_id"] for row in query("SELECT * FROM collection_entries")} == {"Standard": MIKU, "Bonus": bonus}


def test_a_copy_goes_to_the_lookalike_with_the_same_details(client):
    def create(scale):
        return client.post("/api/figures", json={"name": "Zwilling", "manufacturer": "Alter", "scale": scale, "force": True}).get_json()["id"]
    create("1/7")
    large = create("1/4")
    client.post("/api/collection", json={"figure_id": large})   # only this one is in the backup
    backup = client.get("/api/export.json").get_json()
    apply(client, backup, "replace")
    assert [row["figure_id"] for row in query("SELECT * FROM collection_entries")] == [large]


def test_a_lookalike_the_catalogue_does_not_have_is_created(client):
    def figure(ref, scale):
        return {"ref": ref, "name": "Zwilling", "manufacturer": "Alter", "scale": scale}
    known = client.post("/api/figures", json=figure(0, "1/4")).get_json()["id"]
    backup = {"format": "ophir-figures-backup", "figures": [figure(1, "1/7"), figure(2, "1/4")],
              "collection": [{"figure_ref": 1, "notes": "klein"}, {"figure_ref": 2, "notes": "groß"}]}
    assert client.post("/api/import/json/preview", json={"data": backup}).get_json()["figures_new"] == 1
    assert apply(client, backup).get_json()["figures_created"] == 1
    owned = {row["notes"]: (row["figure_id"], row["scale"]) for row in query("SELECT c.notes,c.figure_id,f.scale FROM collection_entries c JOIN figures f ON f.id=c.figure_id")}
    assert owned["groß"] == (known, "1/4") and owned["klein"][1] == "1/7"
    assert apply(client, backup).get_json()["figures_created"] == 0, "restored again, both are found"


def test_a_figure_with_another_jan_is_another_product(client):
    figure = {"ref": 77, "name": "Hatsune Miku: Racing 2024 Ver.", "manufacturer": "Good Smile Company", "jan": "4580590999999"}
    backup = {"format": "ophir-figures-backup", "figures": [figure], "collection": [{"figure_ref": 77}]}
    assert apply(client, backup).get_json()["figures_created"] == 1
    assert query("SELECT f.jan FROM collection_entries c JOIN figures f ON f.id=c.figure_id") == [{"jan": "4580590999999"}]
    assert apply(client, backup).get_json()["figures_created"] == 0, "restored again, it is found"


def test_the_rest_of_a_replaced_collection_comes_back_when_a_figure_is_gone(client):
    gone = client.post("/api/figures", json={"name": "Versehentlich angelegt"}).get_json()["id"]
    client.post("/api/collection", json={"figure_id": gone})
    client.post("/api/collection", json={"figure_id": MIKU, "notes": "wertvoll"})
    answer = apply(client, {"format": "ophir-figures-backup", "figures": [], "collection": []}, "replace")
    client.delete(f"/api/figures/{gone}")
    taken_back = undo(client, answer)
    assert taken_back.status_code == 200 and taken_back.get_json()["skipped"] == 1
    assert "wertvoll" in [row["notes"] for row in query("SELECT notes FROM collection_entries")]


def test_replaced_copies_of_a_merged_figure_come_back_to_the_other(client, admin):
    double = client.post("/api/figures", json={"name": "Doppelt angelegt"}).get_json()["id"]
    client.post("/api/collection", json={"figure_id": double, "notes": "wertvoll"})
    answer = apply(client, {"format": "ophir-figures-backup", "figures": [], "collection": []}, "replace")
    assert admin.post("/api/admin/catalog/merge", json={"source": double, "target": MIKU}).status_code == 200
    assert "skipped" not in undo(client, answer).get_json()
    assert query("SELECT figure_id,notes FROM collection_entries") == [{"figure_id": MIKU, "notes": "wertvoll"}]


def test_two_replacing_restores_are_taken_back_one_after_the_other(client):
    client.post("/api/collection", json={"figure_id": MIKU, "notes": "ursprünglich"})
    answers = [apply(client, {"format": "ophir-figures-backup", "figures": [{"ref": 1, "name": "figma Rem"}], "collection": [{"figure_ref": 1, "notes": note}]}, "replace")
               for note in ("Sicherung 1", "Sicherung 2")]
    for answer in reversed(answers):
        assert undo(client, answer).status_code == 200
    assert [row["notes"] for row in query("SELECT notes FROM collection_entries")] == ["ursprünglich"]


# ---- tables --------------------------------------------------------------------------------------

def test_csv_cells_keep_separators_quotes_and_line_breaks(client):
    fill(client)
    text = client.get("/api/export.csv").data.decode("utf-8-sig")
    header, *rows = csv.reader(io.StringIO(text, newline=""), delimiter=";")
    assert all(len(row) == len(header) for row in rows) and len(rows) == 3
    copy_of_miku = next(dict(zip(header, row)) for row in rows if row[header.index("Anzahl")] == "2")
    assert (copy_of_miku["Shop"], copy_of_miku["Notizen"], copy_of_miku["Kaufpreis (EUR)"], copy_of_miku["Marktwert (EUR)"]) == \
        ('Laden "Süd"', "Kratzer; links\nKarton fehlt – 🎀", "1299,99", "")


def test_a_gift_costs_nothing_and_an_unknown_price_is_empty(client):
    for price in (0, None):
        client.post("/api/collection", json={"figure_id": MIKU, "purchase_price": price})
    header, *rows = csv.reader(io.StringIO(client.get("/api/export.csv").data.decode("utf-8-sig"), newline=""), delimiter=";")
    assert [row[header.index("Kaufpreis (EUR)")] for row in rows] == ["0,00", ""]


@pytest.mark.parametrize("table", ["export.csv", "export/preorders.csv"])
def test_csv_cells_are_never_formulas(client, table):
    for number, text in enumerate(("=1+1", "+49 123", "-2+3", "@SUM(A1)")):
        figure = client.post("/api/figures", json={"name": text, "manufacturer": f"Hersteller {number}"}).get_json()["id"]
        client.post("/api/collection", json={"figure_id": figure, "notes": text})
        client.post("/api/preorders", json={"figure_id": figure, "notes": text})
    _, *rows = csv.reader(io.StringIO(client.get(f"/api/{table}").data.decode("utf-8-sig"), newline=""), delimiter=";")
    assert len(rows) == 4
    assert [cell for row in rows for cell in row if cell.startswith(("=", "+", "-", "@"))] == []


def test_the_download_is_a_json_file_in_plain_utf_8(client):
    fill(client)
    answer = client.get("/api/export.json")
    assert "attachment; filename=ophir-figures-backup-" in answer.headers["Content-Disposition"]
    assert "Größte Wünsche" in answer.data.decode("utf-8"), "readable, not escaped"
    assert json.loads(answer.data)["watchlists"][1]["name"] == "Größte Wünsche"


def test_an_unfinished_link_in_a_backup_does_not_stop_the_restore(client):
    answer = apply(client, {"format": "ophir-figures-backup", "figures": [{"ref": 1, "name": "Alte Figur", "source_url": "https://"}], "collection": [{"figure_ref": 1}]})
    assert answer.get_json()["collection"] == 1
    assert query("SELECT source_url FROM figures WHERE name='Alte Figur'") == [{"source_url": ""}]


def test_of_two_alike_preorders_the_missing_one_comes_back(client):
    first, second = (client.post("/api/preorders", json={"figure_id": REM, "price": price}).get_json()["id"] for price in (50, 70))
    backup = client.get("/api/export.json").get_json()
    client.delete(f"/api/preorders/{first}")
    assert apply(client, backup).get_json()["preorders_skipped"] == 1
    assert sorted(row["price"] for row in query("SELECT price FROM preorders")) == [50, 70]
