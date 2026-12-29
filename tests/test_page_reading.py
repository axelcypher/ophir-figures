"""Product pages as shops really write them (link_import.py): encodings, the ways to state a price,
sizes and dates in running text, half-broken markup. What a page does not say ends in an empty field
and at most in a note, never in an error and never in a wrong value."""
import json
import time

import pytest

from conftest import ophir_figures
from local_web import local_web

SHOP = "https://shop.example.test/products/miku"
JAPANESE = "初音ミク 1/7スケール"


@pytest.fixture
def read(client, fake_fetch):
    """What the import makes of a page: read(html) -> the answer's JSON, which has to be a 200."""
    def read(html, content_type="text/html", url=SHOP):
        fake_fetch.pages[url] = (content_type, html if isinstance(html, bytes) else html.encode())
        answer = client.post("/api/figures/link-import", json={"url": url})
        assert answer.status_code == 200, answer.get_json()
        return answer.get_json()
    return read


def product(**values):
    """A page whose only statement is this JSON-LD product."""
    return f'<title>Miku</title><script type="application/ld+json">{json.dumps({"@type": "Product", "name": "Miku", **values})}</script>'


# ---- encodings -----------------------------------------------------------------------------------

@pytest.mark.parametrize("declared, encoding", [
    ('<meta charset="utf-8">', "utf-8"), ('<meta charset="Shift_JIS">', "shift_jis"), ("", "utf-8"),
    ('<meta http-equiv="Content-Type" content="text/html; charset=EUC-JP">', "euc-jp"), ('<meta charset="no-such-charset">', "utf-8"),
])
def test_a_page_is_read_in_the_encoding_it_names(read, declared, encoding):
    assert read(f"<html><head>{declared}<title>{JAPANESE}</title></head></html>".encode(encoding))["fields"]["name"] == JAPANESE


def test_broken_characters_do_not_stop_the_import(read):
    assert read(b"<title>Miku \xff\xfe 1/7</title>")["fields"]["scale"] == "1/7"


def test_a_page_is_read_in_the_encoding_the_server_names(client, monkeypatch):
    monkeypatch.setattr(ophir_figures.fetch, "public_address", lambda host: True)
    with local_web() as web:
        web.answers["/miku"] = 200, {"Content-Type": "text/html; charset=Shift_JIS"}, f"<title>{JAPANESE}</title>".encode("shift_jis")
        answer = client.post("/api/figures/link-import", json={"url": f"{web.base}/miku"}).get_json()
    assert answer["fields"]["name"] == JAPANESE


# ---- prices --------------------------------------------------------------------------------------

@pytest.mark.parametrize("offers, price, currency", [
    ({"price": "189.95", "priceCurrency": "EUR"}, 189.95, "EUR"),
    ({"@type": "AggregateOffer", "lowPrice": 150, "highPrice": 210, "priceCurrency": "usd"}, 150, "USD"),
    ({"priceSpecification": {"price": "1,299.00", "priceCurrency": "EUR"}}, 1299, "EUR"),
    ([{"price": "sold out"}, {"price": 120, "priceCurrency": "EUR"}], 120, "EUR"),
    ([{"@type": "Offer", "price": "19800", "priceCurrency": "JPY"}, {"@type": "Offer", "price": "16500", "priceCurrency": "JPY"}], 19800, "JPY"),
])
def test_what_a_shop_asks_for_it(read, offers, price, currency):
    result = read(product(offers=offers))
    assert result["offer"] == {"price": price, "currency": currency}
    assert (result["fields"]["msrp"], result["fields"]["msrp_currency"]) == (price, currency)


# As WooCommerce writes it, and as any page may: schema.org allows a list there.
PRICE_LIST = [{"@type": "UnitPriceSpecification", "price": "189.95", "priceCurrency": "EUR", "valueAddedTaxIncluded": True}]


def test_a_price_in_a_list_of_price_specifications(read):
    assert read(product(offers=[{"@type": "Offer", "priceSpecification": PRICE_LIST}]))["offer"] == {"price": 189.95, "currency": "EUR"}


def test_a_price_next_to_a_list_of_price_specifications(read):
    assert read(product(offers={"price": "189.95", "priceSpecification": PRICE_LIST}))["offer"]["price"] == 189.95


@pytest.mark.parametrize("offers", [None, [], {}, "https://shop.example.test/offer", {"price": None}, {"price": "auf Anfrage"}, [None, "x", 5]])
def test_no_price_is_no_price(read, offers):
    result = read(product(offers=offers))
    assert result["offer"] is None and "msrp" not in result["fields"]


@pytest.mark.parametrize("text, price, currency", [
    ("19,800 JPY (Tax included)", 19800, "JPY"), ("税込 16,500円", 16500, "JPY"), ("US$129.99", 129.99, "USD"), ("€ 189,95", 189.95, "EUR"),
    ("HK$1,080", 1080, "HKD"), ("£45", 45, "GBP"), ("1 299,00 €", 1299, "EUR"), ("ab 49,95 €*", 49.95, "EUR"),
])
def test_the_labelled_price_counts_before_the_shops(read, text, price, currency):
    page = f"<table><tr><th>Price</th><td>{text}</td></tr></table>" + product(offers={"price": 1, "priceCurrency": "CHF"})
    fields = read(page)["fields"]
    assert (fields["msrp"], fields["msrp_currency"]) == (price, currency)


def test_the_first_of_two_prices_counts_and_nothing_is_not_a_price(read):
    rows = "".join(f"<tr><th>Price</th><td>{text}</td></tr>" for text in ("19,800 JPY", "500 JPY (shipping)"))
    assert read(f"<title>Miku</title><table>{rows}</table>")["fields"]["msrp"] == 19800
    assert "msrp" not in read(product(offers={"price": "0.00", "priceCurrency": "EUR"}))["fields"]


def test_the_price_in_the_meta_tags(read):
    page = '<title>Miku</title><meta property="product:price:amount" content="89,90"><meta property="product:price:currency" content="eur">'
    assert read(page)["offer"] == {"price": 89.9, "currency": "EUR"}


# ---- names, sizes, dates -------------------------------------------------------------------------

@pytest.mark.parametrize("title, site, name", [
    ("Miku Racing Ver. | Solaris Japan", "Solaris Japan", "Miku Racing Ver."),
    ("Solaris Japan - Miku Racing Ver.", "Solaris Japan", "Miku Racing Ver."),
    ("Pre-order: Miku Racing Ver.", "", "Miku Racing Ver."), ("Kaufen Miku", "", "Miku"), ("Buyer's Miku", "", "Buyer's Miku"),
    ("Kotobukiya ARTFX J Rem", "Kotobukiya", "Kotobukiya ARTFX J Rem"),     # the shop's name is part of the figure's
    ("Miku &amp; Rin", "", "Miku & Rin"),
])
def test_the_name_without_what_the_shop_puts_around_it(read, title, site, name):
    assert read(f'<title>{title}</title><meta property="og:site_name" content="{site}">')["fields"]["name"] == name


@pytest.mark.parametrize("description, height", [
    ("Height approx. 255mm.", "255"), ("H=240mm (9.45in)", "240"), ("全高約235mm", "235"), ("Höhe: ca. 24 cm", "240"), ("Height 23.5 cm", "235"),
    ("Höhe ca. 23,5cm", "235"), ("Comes with a 100 mm stand", None), ("Box: 30 x 20 cm", None),
])
def test_the_height_in_millimetres(read, description, height):
    assert read(product(description=description))["fields"].get("height_mm") == height


@pytest.mark.parametrize("text, date", [
    ("2026-03-27", "2026-03-27"), ("2026/3/27 (Fri)", "2026-03-27"), ("03/27/2026 as Limited (Japan)", "2026-03-27"), ("27.03.2026", "2026-03-27"), ("2025年3月27日", "2025-03-27"), ("2025年3月", "2025-03"),
    ("Late August 2024", "2024-08"), ("Q4 2025", "2025"), ("May 2025 (Rerelease: Dec 2026)", "2025-05"), ("発売中", None), ("TBA", None),
])
def test_the_release_as_precise_as_the_page_says_it(read, text, date):
    assert read(f"<title>Miku</title><dl><dt>Release date:</dt><dd>{text}</dd></dl>")["fields"].get("release_date") == date


@pytest.mark.parametrize("name, line, category", [
    ("Nendoroid Doll Emilia", "Nendoroid", "Nendoroid"), ("FIGMA Rem", "figma", "figma"), ("Pop Up Parade L Rem", "POP UP PARADE L", "Non-Scale-Figur"),
    ("Pop Up Parade Rem", "POP UP PARADE", "Non-Scale-Figur"), ("ARTFX J Zoro 1/8", "ARTFX J", "Scale-Figur"), ("Luminasta Miku", "Luminasta", "Prize-Figur"),
    ("Rem 1/7", None, "Scale-Figur"), ("Rem Non-Scale", None, "Non-Scale-Figur"), ("Rem", None, None), ("Rem 2021/11/25", None, None),
])
def test_line_and_category_from_the_name(read, name, line, category):
    fields = read(f"<title>{name}</title>")["fields"]
    assert (fields.get("line"), fields.get("category")) == (line, category)


@pytest.mark.parametrize("value, companies", [
    ("Good Smile Company (As Distributor), Max Factory (As Manufacturer)", "Max Factory"), ("Alter", "Alter"),
    ("Alter (Planning, Sales), FuRyu", "Alter"),
])
def test_the_maker_among_the_companies(read, value, companies):
    assert read(f"<title>Miku</title><dl><dt>Companies</dt><dd>{value}</dd></dl>")["fields"]["manufacturer"] == companies


def test_a_franchise_with_a_slash_in_its_name(read):
    assert read("<title>Saber</title><dl><dt>Origin</dt><dd>Fate/Grand Order</dd></dl>")["fields"]["series"] == "Fate/Grand Order"


# ---- links and markup ----------------------------------------------------------------------------

@pytest.mark.parametrize("canonical, source", [
    ("/products/miku-racing", "https://shop.example.test/products/miku-racing"), ("https://shop.example.test/p/1", "https://shop.example.test/p/1"),
    ("javascript:alert(1)", SHOP), ("", SHOP),
])
def test_links_are_complete_and_lead_to_the_page(read, canonical, source):
    fields = read(f'<title>Miku</title><link rel="canonical" href="{canonical}"><meta property="og:image" content="../files/miku.jpg">')["fields"]
    assert fields["source_url"] == source and fields["image_url"] == "https://shop.example.test/files/miku.jpg"


@pytest.mark.parametrize("jsonld", [
    "{kaputt", "null", "[]", '"Product"', "[[{}]]", '{"@type": null}', '{"@type": "Product"}', '{"@type": ["Thing", "Product"], "name": ["Rem", "Ram"]}',
    '{"@graph": {"@type": "Product", "name": {"@value": "Rem"}}}', '{"@type": "Product", "name": 5, "brand": [], "image": {"url": [null, {"contentUrl": "/a.jpg"}]}}',
    '{"@type": "Product", "gtin13": 4580590123456, "releaseDate": 2025, "manufacturer": {"logo": "x"}, "description": {"name": null}}',
    '{"mainEntity": [{"item": {"@type": "product", "name": "Rem"}}]}',
])
def test_odd_product_data_never_stops_the_import(read, jsonld):
    result = read(f'<title>Titel</title><script type="application/ld+json">{jsonld}</script>')
    assert result["fields"]["name"] in ("Titel", "Rem", "5")


@pytest.mark.parametrize("kind", ["Product", "ProductGroup", "IndividualProduct", "ProductModel", ["Thing", "Product"]])
def test_every_kind_of_product_is_one(read, kind):
    assert read(product(**{"@type": kind, "name": "Rem", "gtin13": "4580590123456"}))["fields"]["jan"] == "4580590123456"


@pytest.mark.parametrize("number, jan", [("4 580590 123456", "4580590123456"), ("49012347", "49012347"), ("1234567", None), ("458059012345678", None), ("n/a", None)])
def test_a_jan_has_eight_to_fourteen_digits(read, number, jan):
    assert read(product(gtin13=number))["fields"].get("jan") == jan


def test_a_page_that_says_nothing_is_said_so(read):
    result = read("<html></html>")
    assert result["fields"] == {"source_url": SHOP} and result["duplicate"] is None
    assert [warning.split()[0] for warning in result["warnings"]] == ["Auf", "Kein", "Hersteller,"]


def test_what_is_not_understood_is_handed_on(read):
    rows = "".join(f"<tr><th>Zusatz {number}</th><td>Wert {number}</td></tr>" for number in range(40))
    result = read(f"<title>Miku</title><table><tr><th>Material</th><td>PVC</td></tr><tr><th>drei</th><td>Zellen</td><td>zählen nicht</td></tr>{rows}</table>")
    assert result["fields"]["material"] == "PVC" and result["unmapped"] == {f"Zusatz {number}": f"Wert {number}" for number in range(30)}


@pytest.mark.parametrize("snapshot", [
    {}, {"url": None, "title": 5, "meta": [], "jsonld": {}, "fields": "x"}, {"meta": {"og:title": None}, "fields": {"Origin": ["a"]}, "jsonld": [None, 1, []]},
    {"title": "x" * 100_000, "fields": {str(number): "y" * 1000 for number in range(1000)}, "meta": {str(number): "z" for number in range(1000)}},
])
def test_a_snapshot_of_any_shape_is_cut_down_to_size(client, snapshot):
    answer = client.post("/api/figures/link-import", json={"snapshot": snapshot})
    assert answer.status_code == 200 and len(answer.data) < 40_000


@pytest.mark.parametrize("blocks_before, name", [(29, "Rem"), (30, "Titel")])
def test_a_snapshot_has_thirty_blocks_of_data_at_most(client, blocks_before, name):
    snapshot = {"title": "Titel", "jsonld": [{}] * blocks_before + [{"@type": "Product", "name": "Rem"}]}
    assert client.post("/api/figures/link-import", json={"snapshot": snapshot}).get_json()["fields"]["name"] == name


# ---- large pages ---------------------------------------------------------------------------------

@pytest.mark.parametrize("html", [
    "<dl>" + "<dt></dt>" * 100_000, "<dl>" + "<dt>a</dt><dd>" * 50_000, "<div>" * 100_000 + "</p>" * 100_000,
    "<div class=data-field>" * 50_000, "<table><tr><td></td><td>" * 30_000, "<h1>" * 100_000,
    '<title>Miku</title><meta name="description" content="' + "a" * 1_000_000 + '">',
    f'<script type="application/ld+json">{json.dumps({"@type": ["Product", "Book"], "releaseDate": "a" * 1_000_000, "datePublished": "a" * 1_000_000, "author": ["(, " * 100_000]})}</script>',
], ids=["dt", "dt and dd", "end tags", "data fields", "rows", "headings", "description", "json-ld"])
def test_a_large_page_is_read_in_reasonable_time(read, html):
    started = time.monotonic()
    read(html)
    assert time.monotonic() - started < 10


def test_label_and_value_belong_together_wherever_they_stand():
    page = "<dl><dt>A<dd>1<dt>B</dt><dd>2</dd><dt>C</dt><dt>D</dt><dd>4</dd></dl><dt>E</dt> <dd>5</dd></p><table><tr><th>F</th><td>6<br>7</td></tr></table>"
    fields = ophir_figures.link_import.snapshot_from_html(page, SHOP)["fields"]
    assert {label: fields.get(label) for label in "BCDEF"} == {"B": "2", "C": None, "D": "4", "E": "5", "F": "6 7"}


@pytest.mark.parametrize("currency", ["EURO", "E", "<b>", 5, ["EUR"], None])
def test_a_currency_is_a_code_of_three_letters(currency):
    offer = ophir_figures.link_import.offer_of({"offers": {"price": 5, "priceCurrency": currency}})
    assert offer == {"price": 5, "currency": ""}
