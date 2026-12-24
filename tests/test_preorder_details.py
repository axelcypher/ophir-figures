"""Preorders after they were entered: what saving the whole dialog again may change, arrivals taken
back, what is still to pay, and releases known only to the year."""
import datetime as clock
import time

import pytest

import ophir_figures
from conftest import ADMIN, FRIEREN, MIKASA, MIKU, REM, TWINS, default_list, login, query

OPEN = ("ordered", "paid", "shipped")


def order(client, figure_id=TWINS, **fields):
    response = client.post("/api/preorders", json={"figure_id": figure_id, **fields})
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def change(client, preorder, **fields):
    response = client.patch(f"/api/preorders/{preorder['id']}", json=fields)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def form(preorder, **typed):
    """What the preorder dialog sends when it is saved: every field, as text."""
    def amount(value):
        return "" if value in (None, 0) else f"{value:g}".replace(".", ",")
    return {**{key: preorder[key] for key in ("status", "expected_release", "shop", "order_number", "ordered_at", "tracking", "notes")},
            "quantity": str(preorder["quantity"]), "price": amount(preorder["price"]), "shipping": amount(preorder["shipping"]),
            "paid": amount(preorder["paid"]), **typed}


def copies():
    return query("SELECT id,figure_id,quantity,condition,purchase_price,purchased_at,shop,location,notes FROM collection_entries ORDER BY id")


# ---- An order that has arrived ------------------------------------------------------------------

@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-2: jedes Speichern einer angekommenen Vorbestellung legt das gebuchte Exemplar neu an, Zustand, Aufbewahrungsort und Notizen sind weg")
def test_saving_an_arrived_order_leaves_what_was_entered_on_its_copy(client):
    arrived = order(client, status="delivered", price=240, shipping=20, shop="AmiAmi", ordered_at="2025-10-01")
    client.patch(f"/api/collection/{arrived['booked_entry_ids'][0]}", json={"condition": "loose", "location": "Vitrine 2", "notes": "signiert"})
    before = copies()
    change(client, arrived, **form(arrived, tracking="JP123456789"))
    assert copies() == before


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-2: ein verkauftes und aus der Sammlung entferntes Exemplar steht nach dem Speichern seiner Vorbestellung wieder in der Sammlung")
def test_a_copy_taken_out_of_the_collection_stays_out(client):
    arrived = order(client, status="delivered", price=240, ordered_at="2025-10-01")
    client.delete(f"/api/collection/{arrived['booked_entry_ids'][0]}")
    change(client, arrived, **form(arrived, notes="im Mai verkauft"))
    assert copies() == []


def test_a_correction_of_an_arrived_order_reaches_its_copy(client):
    arrived = order(client, status="delivered", price=240, shipping=20, shop="AmiAmi", ordered_at="2025-10-01")
    change(client, arrived, **form(arrived, quantity="2", price="300,50", shipping="", shop="Solaris Japan", ordered_at="2025-10-03"))
    (copy,) = copies()
    assert (copy["quantity"], copy["purchase_price"], copy["shop"], copy["purchased_at"]) == (2, 150.25, "Solaris Japan", "2025-10-03")


def test_an_order_arrives_only_once(client):
    preorder = order(client)
    for _ in range(3):
        change(client, preorder, status="delivered")
    assert len(copies()) == 1
    change(client, preorder, notes="Karton leicht eingedrückt", tracking="JP1", expected_release="2026-11")
    assert len(copies()) == 1


@pytest.mark.parametrize("status", [*OPEN, "cancelled"])
def test_taking_an_arrival_back_takes_out_only_what_it_booked(client, status):
    client.post("/api/collection", json={"figure_id": TWINS, "notes": "vom Flohmarkt"})
    first, second = order(client, status="delivered", order_number="1"), order(client, status="delivered", order_number="2")
    taken_back = change(client, first, status=status)
    assert (taken_back["delivered_at"], taken_back["booked_entry_ids"]) == (None, [])
    assert [copy["notes"] for copy in copies()] == ["vom Flohmarkt", "Vorbestellung 2"]
    assert change(client, first, status="delivered")["delivered_at"], "and it can arrive again"
    assert len(copies()) == 3 and second["booked_entry_ids"]


@pytest.mark.parametrize("amounts, per_copy", [
    ({}, None), ({"price": 0}, 0), ({"shipping": 15}, 5), ({"price": 100}, 33.33), ({"price": "89,97", "shipping": "0,03"}, 30),
])
def test_what_a_booked_copy_cost(client, amounts, per_copy):
    order(client, status="delivered", quantity=3, **amounts)
    assert copies()[0]["purchase_price"] == per_copy


def test_a_copy_is_dated_when_it_was_ordered_or_else_when_it_arrived(client):
    order(client, MIKU, status="delivered", ordered_at="2025-10-01", delivered_at="2025-12-24")
    undated = order(client, REM)
    change(client, undated, ordered_at="")
    change(client, undated, status="delivered", delivered_at="2025-12-24")
    assert [copy["purchased_at"] for copy in copies()] == ["2025-10-01", "2025-12-24"]


def test_an_arrival_keeps_the_day_that_was_entered(client):
    preorder = order(client)
    assert change(client, preorder, status="delivered", delivered_at="24.12.2025")["delivered_at"] == "2025-12-24"


def test_a_deleted_order_takes_its_history_along_and_nothing_else(client):
    first, second = order(client, expected_release="2099-01"), order(client, REM)
    change(client, first, expected_release="2099-03")
    client.delete(f"/api/preorders/{first['id']}")
    assert [row["preorder_id"] for row in query("SELECT preorder_id FROM preorder_events")] == [second["id"]]
    assert [row["id"] for row in client.get("/api/preorders?status=all").get_json()["preorders"]] == [second["id"]]


# ---- What is still to pay -----------------------------------------------------------------------

@pytest.mark.parametrize("amounts, total, outstanding", [
    ({}, None, 0), ({"paid": 20}, None, 0), ({"price": 100}, 100, 100), ({"shipping": 12.5}, 12.5, 12.5),
    ({"price": "0,10", "shipping": "0,20"}, 0.3, 0.3), ({"price": 100, "shipping": 20, "paid": 30}, 120, 90),
    ({"price": 100, "paid": 130}, 100, 0),
])
def test_the_open_amount(client, amounts, total, outstanding):
    preorder = order(client, **amounts)
    assert (preorder["total"], preorder["outstanding"]) == (total, outstanding)


@pytest.mark.parametrize("status, open_amount", [("ordered", 70), ("shipped", 70), ("paid", 0), ("delivered", 0), ("cancelled", 0)])
def test_only_an_open_order_is_still_to_be_paid(client, status, open_amount):
    preorder = order(client, price=100, paid=30)
    assert change(client, preorder, status=status)["outstanding"] == open_amount
    assert client.get("/api/preorders").get_json()["stats"]["outstanding"] == open_amount


@pytest.mark.parametrize("amounts, paid, logged", [({"price": 100, "paid": 30}, 100, True), ({"price": 100, "paid": 130}, 130, False), ({}, 0, False)])
def test_marked_as_paid_never_lowers_what_was_paid(client, amounts, paid, logged):
    preorder = change(client, order(client, **amounts), status="paid")
    assert preorder["paid"] == paid
    assert ("paid" in [event["kind"] for event in preorder["events"]]) is logged


def test_an_order_entered_as_paid_is_paid(client):
    assert order(client, status="paid", price=100)["paid"] == 100


def test_the_overview_adds_up_open_orders_only(client):
    order(client, TWINS, price=100, paid=40, quantity=2)
    order(client, MIKU, price="50,50", status="shipped")
    order(client, REM, price=999, status="cancelled")
    order(client, FRIEREN, price=999, status="delivered")
    stats = client.get("/api/preorders").get_json()["stats"]
    assert {key: stats[key] for key in ("open", "open_copies", "open_total", "paid", "outstanding", "cancelled", "delivered")} == {
        "open": 2, "open_copies": 3, "open_total": 150.5, "paid": 40, "outstanding": 110.5, "cancelled": 1, "delivered": 1}


# ---- When it was ordered, when it comes ---------------------------------------------------------

@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-14: bleibt „Bestellt am“ im Dialog leer (dort steht „heute“), hat die Vorbestellung kein Bestelldatum")
def test_an_order_without_a_date_was_placed_today(client):
    now = clock.datetime.now(clock.timezone.utc)
    assert order(client, ordered_at="")["ordered_at"] in {now.date().isoformat(), now.astimezone().date().isoformat()}


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="the time zone of a process cannot be changed here")
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-14: „heute“ ist der Tag in UTC, kurz nach Mitternacht also noch gestern")
def test_today_is_the_day_on_the_clock_on_the_wall(client, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()

    class HalfPastMidnight(clock.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.datetime(2026, 6, 30, 22, 30, tzinfo=clock.timezone.utc).astimezone(tz)
    try:
        monkeypatch.setattr(ophir_figures.config, "datetime", HalfPastMidnight)
        assert order(client)["ordered_at"] == "2026-07-01"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_shops_release_counts_before_the_catalogues(client):
    assert order(client, TWINS)["expected_release"] == "2026-12"
    assert order(client, TWINS, expected_release="03/2027")["expected_release"] == "2027-03"
    assert order(client, TWINS, expected_release="")["expected_release"] == ""


def test_only_a_changed_release_is_noted(client):
    preorder = order(client, expected_release="2099-03")
    unchanged = change(client, preorder, **form(preorder))
    assert [event["kind"] for event in unchanged["events"]] == ["created"]
    open_end = change(client, preorder, expected_release="")
    assert [(event["old_value"], event["new_value"]) for event in open_end["events"][1:]] == [("2099-03", "")]
    assert open_end["delays"] == 0, "no longer known is not a later month"


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-15: eine Vorbestellung, von der nur das Jahr bekannt ist, gilt das ganze Jahr über als überfällig")
def test_a_release_some_time_this_year_is_not_overdue(client):
    order(client, expected_release=str(clock.datetime.now(clock.timezone.utc).year))
    assert client.get("/api/preorders").get_json()["stats"]["overdue"] == 0


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="BUG OF-15: wird aus dem Jahr ein Monat desselben Jahres, zählt das als Verschiebung")
def test_a_release_becoming_more_precise_is_no_delay(client):
    preorder = order(client, expected_release="2099")
    assert change(client, preorder, expected_release="2099-05")["delays"] == 0


@pytest.mark.parametrize("old, new, delays", [("2099", "2100", 1), ("2099-05", "2099", 0), ("2099-05", "2100", 1), ("", "2099-05", 0), ("2099-05-01", "2099-06-01", 1)])
def test_a_later_release_is_a_delay(client, old, new, delays):
    assert change(client, order(client, expected_release=old), expected_release=new)["delays"] == delays


def test_overdue_and_due_this_month(client):
    today = clock.datetime.now(clock.timezone.utc).date().isoformat()
    for figure_id, release in ((MIKU, "2020"), (REM, "2020-06-30"), (TWINS, today), (FRIEREN, ""), (MIKASA, "2099-01")):
        order(client, figure_id, expected_release=release)
    stats = client.get("/api/preorders").get_json()["stats"]
    assert (stats["overdue"], stats["due_this_month"], stats["next_month"]) == (2, 1, today[:7])


# ---- Lists and other accounts -------------------------------------------------------------------

def test_an_order_takes_the_figure_off_all_of_the_own_lists_and_no_others(client):
    other = login(ADMIN)
    second = client.post("/api/watchlists", json={"name": "Grails"}).get_json()["id"]
    for account, list_id in ((client, default_list(client)), (client, second), (other, default_list(other))):
        account.post(f"/api/watchlists/{list_id}/figures", json={"figure_id": TWINS})
    client.post(f"/api/watchlists/{second}/figures", json={"figure_id": MIKU})
    order(client, TWINS, remove_from_wishlists=True)
    assert [item["id"] for item in client.get(f"/api/watchlists/{second}/figures").get_json()["figures"]] == [MIKU]
    assert client.get(f"/api/watchlists/{default_list(client)}/figures").get_json()["figures"] == []
    assert [item["id"] for item in other.get(f"/api/watchlists/{default_list(other)}/figures").get_json()["figures"]] == [TWINS]


def test_the_dashboard_shows_the_next_eight_open_orders(client):
    for month in range(1, 11):
        order(client, MIKU, expected_release=f"2099-{month:02d}")
    order(client, REM, expected_release="")
    order(client, FRIEREN, expected_release="2098-01", status="cancelled")
    upcoming = client.get("/api/dashboard").get_json()["preorders"]["upcoming"]
    assert [row["expected_release"] for row in upcoming] == [f"2099-{month:02d}" for month in range(1, 9)]


@pytest.mark.parametrize("payload, status", [
    ({}, 400), ({"figure_id": "x"}, 400), ({"figure_id": 999}, 404), ({"figure_id": TWINS, "quantity": 100}, 400),
    ({"figure_id": TWINS, "quantity": "zwei"}, 400), ({"figure_id": TWINS, "paid": -1}, 400), ({"figure_id": TWINS, "ordered_at": "31.02.2026"}, 400),
])
def test_a_refused_order_leaves_nothing_behind(client, payload, status):
    assert client.post("/api/preorders", json=payload).status_code == status
    assert query("SELECT (SELECT COUNT(*) FROM preorders) + (SELECT COUNT(*) FROM preorder_events) + (SELECT COUNT(*) FROM collection_entries) n") == [{"n": 0}]


def test_a_refused_change_changes_nothing(client):
    preorder = order(client, price=100)
    for fields in ({"status": "delivered", "price": "viel"}, {"status": "weg"}, {"expected_release": "bald"}, {}):
        assert client.patch(f"/api/preorders/{preorder['id']}", json=fields).status_code == 400
    assert client.get("/api/preorders").get_json()["preorders"] == [preorder] and copies() == []
