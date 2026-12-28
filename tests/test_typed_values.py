"""What people type into the money and date fields (prices.parse_amount, figures.normalize_date) and
the fields it ends up in: the usual spellings give the value that was meant, everything else is a
message. A number read wrongly is never noticed, it just stands in the collection."""
import pytest

from conftest import MIKU, default_list, query
from ophir_figures.figures import normalize_date
from ophir_figures.prices import PRICE_LIMIT, parse_amount

EURO_FIELDS = {
    "market value": (lambda client, amount: client.post(f"/api/figures/{MIKU}/prices", json={"amount": amount}), "SELECT amount v FROM price_observations"),
    "purchase price": (lambda client, amount: client.post("/api/collection", json={"figure_id": MIKU, "purchase_price": amount}),
                       "SELECT purchase_price v FROM collection_entries"),
    "preorder price": (lambda client, amount: client.post("/api/preorders", json={"figure_id": MIKU, "price": amount}), "SELECT price v FROM preorders"),
    "target price": (lambda client, amount: client.post(f"/api/watchlists/{default_list(client)}/figures", json={"figure_id": MIKU, "target_price": amount}),
                     "SELECT target_price v FROM watchlist_entries"),
}


@pytest.fixture(params=EURO_FIELDS)
def euro_field(request, client):
    """One of the fields that hold euros: type(amount) sends it, stored() is what the database has."""
    send, stored = EURO_FIELDS[request.param]

    class Field:
        type = staticmethod(lambda amount: send(client, amount))
        stored = staticmethod(lambda: [row["v"] for row in query(stored)])
    return Field


# ---- money ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, amount", [
    ("189,90", 189.9), ("189.90", 189.9), ("189,9", 189.9), ("189", 189), (189.9, 189.9), (189, 189), ("0", 0), (0, 0),
    ("1.299,00", 1299), ("1,299.00", 1299), ("1.299", 1299), ("1,299", 1299), ("1 299,00", 1299), ("1\u00a0299,00 €", 1299),
    ("19.800", 19800), ("1.000.000", 1_000_000), ("12.345,67", 12345.67), ("12,345.67", 12345.67),
    ("189,90 €", 189.9), ("€189.90", 189.9), ("EUR 189,90", 189.9), ("189,90 eur", 189.9), ("  45,5  ", 45.5),
    ("9,9999", 10), (0.1 + 0.2, 0.3),                     # cents, not float dust
])
def test_amounts_are_read_as_they_are_written_here_and_elsewhere(typed, amount):
    assert parse_amount(typed) == (amount, None)


@pytest.mark.parametrize("typed", ["teuer", "12,34,56", "1.2.3", "12-15", "ca. 50", "--5", "€", True, [1], {"a": 1}, float("nan"), float("inf"), "nan", "inf"])
def test_what_is_no_number_is_said_so(typed):
    assert parse_amount(typed, "Kaufpreis") == (None, "Kaufpreis ist keine Zahl.")


@pytest.mark.parametrize("typed", [-1, "-5", "-1.299,00", "1.000.000,01", PRICE_LIMIT + 1, "1e9"])
def test_amounts_outside_of_the_range_are_refused(typed):
    amount, error = parse_amount(typed, "Kaufpreis")
    assert amount is None and "außerhalb" in error


def test_an_empty_amount_is_no_amount_and_not_zero(client):
    assert parse_amount("") == (None, None) and parse_amount(None) == (None, None)
    assert parse_amount("", "Marktwert", allow_none=False) == (None, "Marktwert fehlt.")
    entry = client.post("/api/collection", json={"figure_id": MIKU, "purchase_price": "99,95"}).get_json()
    assert client.patch(f"/api/collection/{entry['id']}", json={"purchase_price": 0}).get_json()["purchase_price"] == 0, "a present"
    assert client.patch(f"/api/collection/{entry['id']}", json={"purchase_price": ""}).get_json()["purchase_price"] is None, "not known"


def test_every_money_field_reads_the_same_spellings(euro_field):
    assert euro_field.type("1.299,90 €").status_code in (200, 201)
    assert euro_field.stored() == [1299.9]


def test_a_wrong_amount_leaves_nothing_behind(euro_field):
    for typed in ("teuer", "-3", "2.000.000"):
        assert euro_field.type(typed).status_code == 400, typed
    assert euro_field.stored() == []


def test_an_amount_in_another_currency_is_not_taken_for_euros(euro_field):
    taken = [typed for typed in ("¥19.800", "19800 JPY", "$129.99", "£45") if euro_field.type(typed).status_code != 400]
    assert (taken, euro_field.stored()) == ([], [])


def test_the_original_price_may_carry_its_currency(client):
    figure = client.patch(f"/api/figures/{MIKU}", json={"msrp": "¥19.800", "msrp_currency": "jpy"}).get_json()
    assert (figure["msrp"], figure["msrp_currency"]) == (19800, "JPY")
    figure = client.patch(f"/api/figures/{MIKU}", json={"msrp": "$129.99", "msrp_currency": "USD"}).get_json()
    assert (figure["msrp"], figure["msrp_currency"]) == (129.99, "USD")


# ---- dates ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, date", [
    ("2025-3-5", "2025-03-05"), ("2025.03.14", "2025-03-14"), ("5.3.2025", "2025-03-05"), ("3.2025", "2025-03"), ("2025年", "2025"),
    ("Sept. 2025", "2025-09"), ("MÄRZ 2025", "2025-03"), ("dezember 2025", "2025-12"), ("29.02.2024", "2024-02-29"), (2025, "2025"),
    ("  2025-03 ", "2025-03"), (None, ""),
])
def test_more_spellings_of_dates(typed, date):
    assert normalize_date(typed) == (date, None)


@pytest.mark.parametrize("typed", ["31.02.2025", "29.02.2025", "2025-13", "13/2025", "14/03/2025", "2025-00-10", "14.03.25", "1899", "2201", "0000", "bald",
                                   "Ende 2025", "Q3 2025", "2025-03-14T10:00", "2025-03-14 bis 2025-04-01"])
def test_what_is_no_date_is_said_so(typed):
    date, error = normalize_date(typed, "Kaufdatum")
    assert date is None and error.startswith(f"Kaufdatum „{typed}“ ist kein Datum")


def test_a_wrong_date_changes_nothing_of_the_row(client):
    entry = client.post("/api/collection", json={"figure_id": MIKU, "shop": "AmiAmi", "purchased_at": "2025-03"}).get_json()
    refused = client.patch(f"/api/collection/{entry['id']}", json={"shop": "Solaris", "purchased_at": "31.02.2025"})
    assert refused.status_code == 400 and "31.02.2025" in refused.get_json()["error"]
    assert query("SELECT shop, purchased_at FROM collection_entries") == [{"shop": "AmiAmi", "purchased_at": "2025-03"}]


# ---- height --------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, height", [("250", 250), (250, 250), ("250 mm", 250), (" 250MM ", 250), (1, 1), ("5000", 5000), ("", None), (None, None)])
def test_a_height_is_in_millimetres(client, typed, height):
    assert client.patch(f"/api/figures/{MIKU}", json={"height_mm": typed}).get_json()["height_mm"] == height


@pytest.mark.parametrize("typed", [5001, "25000", "-5", "25,5", "25 cm"])
def test_a_height_that_cannot_be_right_is_refused(client, typed):
    client.patch(f"/api/figures/{MIKU}", json={"height_mm": 250})
    refused = client.patch(f"/api/figures/{MIKU}", json={"height_mm": typed})
    assert refused.status_code == 400 and "Millimetern" in refused.get_json()["error"]
    assert query(f"SELECT height_mm FROM figures WHERE id={MIKU}") == [{"height_mm": 250}]


@pytest.mark.parametrize("field", ["source_url", "image_url"])
@pytest.mark.parametrize("link", ["https://", "http:///bild.jpg", "https://[abc"])
def test_a_link_without_a_host_is_refused(client, field, link):
    answer = client.patch(f"/api/figures/{MIKU}", json={field: link})
    assert (answer.status_code, answer.get_json()["error"]) == (400, "Der Link ist unvollständig.")
