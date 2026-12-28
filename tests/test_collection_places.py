"""Where the copies stand and how the collection is narrowed down by it, and copies that are taken
out and put back: what the lists say has to be what was entered."""
import pytest

from conftest import ADMIN, FRIEREN, MIKU, REM, TWINS, login, query


@pytest.fixture
def add(client):
    def add(figure_id, **fields):
        answer = client.post("/api/collection", json={"figure_id": figure_id, **fields})
        assert answer.status_code == 201, answer.get_json()
        return answer.get_json()
    return add


@pytest.fixture
def places(client):
    """places() -> the places on offer with their figures; places("Regal") -> the figures there."""
    def places(location=None):
        data = client.get("/api/collection", query_string={"location": location, "sort": "name"} if location else {}).get_json()
        return data["facets"]["location"] if location is None else [figure["id"] for figure in data["figures"]]
    return places


def test_a_figure_is_found_at_every_place_one_of_its_copies_stands(add, places):
    add(MIKU, location="Vitrine")
    add(MIKU, location="Regal")
    add(MIKU, location="Regal")
    add(FRIEREN, location=" Regal ")
    add(TWINS, location="Regal 2")
    add(REM)
    assert places() == [["Regal", 2], ["Regal 2", 1], ["Vitrine", 1]], "figures are counted, not copies, and spaces around do not matter"
    assert sorted(places("Regal")) == [MIKU, FRIEREN] and places("Regal 2") == [TWINS]
    assert places("Vitrine") == [MIKU] and places("Keller") == []


def test_places_with_umlauts_and_signs(add, places):
    for figure_id, place in ((MIKU, "Büro – Fach 3/4"), (REM, "Kiste „A“ & B"), (TWINS, "100 % sicher")):
        add(figure_id, location=place)
        assert places(place) == [figure_id], place


def test_a_place_with_a_comma_is_one_place(add, places):
    add(MIKU, location="Vitrine 2, Fach 3")
    assert places() == [["Vitrine 2, Fach 3", 1]] and places("Vitrine 2, Fach 3") == [MIKU]


def test_the_filter_narrows_the_list_and_leaves_the_totals(client, add):
    add(MIKU, location="Vitrine", quantity=2, purchase_price=100)
    add(FRIEREN, location="Regal", purchase_price=45)
    data = client.get("/api/collection", query_string={"location": "Regal"}).get_json()
    assert (data["shown"]["figures"], data["shown"]["spent"]) == (1, 45) and (data["stats"]["figures"], data["stats"]["spent"]) == (2, 245)


def test_another_accounts_places_are_not_shown(add, places):
    add(MIKU, location="Vitrine")
    login(ADMIN).post("/api/collection", json={"figure_id": REM, "location": "Tresor"})
    assert places() == [["Vitrine", 1]] and places("Tresor") == []


def test_a_deleted_copy_comes_back_with_everything_it_said(client, add):
    entry = add(MIKU, quantity=3, condition="loose", purchase_price="1.299,95", purchased_at="2024-02-29", shop='Laden "Süd"', location="Vitrine", notes="Kratzer\nlinks")
    fields = ("figure_id", "quantity", "condition", "purchase_price", "purchased_at", "shop", "location", "notes")
    deleted = client.delete(f"/api/collection/{entry['id']}").get_json()["deleted"]
    assert client.post("/api/collection", json={key: deleted[key] for key in fields}).status_code == 201
    [back] = query("SELECT * FROM collection_entries")
    assert {key: back[key] for key in fields} == {key: entry[key] for key in fields}


def test_taking_out_one_copy_leaves_the_others(client, add):
    first, second = add(MIKU, location="Vitrine"), add(MIKU, location="Regal")
    client.delete(f"/api/collection/{first['id']}")
    assert [row["id"] for row in query("SELECT id FROM collection_entries")] == [second["id"]]
    assert client.get(f"/api/figures/{MIKU}").get_json()["owned"] == 1


def test_a_copy_only_returns_to_its_own_arrived_preorder(client, add):
    arrived = client.post("/api/preorders", json={"figure_id": MIKU, "status": "delivered"}).get_json()["id"]
    open_order = client.post("/api/preorders", json={"figure_id": MIKU}).get_json()["id"]
    foreign = login(ADMIN).post("/api/preorders", json={"figure_id": MIKU, "status": "delivered"}).get_json()["id"]
    assert add(MIKU, preorder_id=arrived)["preorder_id"] == arrived
    assert [add(MIKU, preorder_id=number)["preorder_id"] for number in (open_order, foreign, 999, "x", None)] == [None] * 5
    assert add(REM, preorder_id=arrived)["preorder_id"] is None, "another figure"
