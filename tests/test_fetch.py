"""Requests to addresses a user typed in (fetch.py), over a real socket to a server on 127.0.0.1:
nothing inside the network is ever asked, and whatever a site answers ends in a page or in a message."""
import gzip
import socket
import threading

import pytest

from conftest import ophir_figures, png_bytes, query
from local_web import local_web

FetchError = ophir_figures.fetch.FetchError
PAGE = b'<html><head><meta property="og:title" content="Neue Figur"></head></html>'
HTML = {"Content-Type": "text/html; charset=utf-8"}


@pytest.fixture
def shop(monkeypatch):
    """The local server, taken for a public site under its address 127.0.0.1; every other name,
    localhost included, stands for a host inside the network."""
    monkeypatch.setattr(ophir_figures.fetch, "public_address", lambda host: host == "127.0.0.1")
    with local_web() as web:
        yield web


def redirect(to, status=302):
    return status, {"Location": to}, b""


def fetch(url, max_bytes=100_000):
    return ophir_figures.fetch.fetch(url, max_bytes)


# ---- which addresses are asked -------------------------------------------------------------------

# 192.175.48.1 is a public address that belongs to no site (AS112, a sink for stray lookups).
@pytest.mark.parametrize("addresses, public", [
    (["192.175.48.1"], True),
    (["192.175.48.1", "10.0.0.5"], False),
    (["::ffff:10.0.0.5"], False),
    (["fe80::1%eth0"], False),
    (["100.64.0.1"], False),
    (["224.0.0.1"], False),
    (["0.0.0.0"], False),
    ([], False),
])
def test_a_name_counts_as_public_only_if_all_its_addresses_are(monkeypatch, addresses, public):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, "", (address, 0)) for address in addresses])
    assert ophir_figures.fetch.public_address("shop.example.test") is public


@pytest.mark.parametrize("link", ["ftp://shop.example/figur", "javascript:alert(1)", "shop.example/figur", "https://", ""])
def test_only_web_links_are_fetched(monkeypatch, link):
    monkeypatch.setattr(ophir_figures.fetch, "public_address", lambda host: True)
    with pytest.raises(FetchError, match="Nur http- und https-Links"):
        ophir_figures.fetch.check_url(link)


def test_a_name_that_does_not_exist_is_a_message(monkeypatch):
    def unknown(*args, **kwargs):
        raise socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    with pytest.raises(FetchError, match="Name unbekannt"):
        ophir_figures.fetch.check_url("https://shop.example.test/figur")


@pytest.mark.parametrize("target", ["http://localhost:{port}/intern", "//localhost:{port}/intern", "file:///etc/hostname", "ftp://127.0.0.1/x"])
def test_a_redirect_is_checked_before_it_is_followed(shop, target):
    shop.answers["/figur"] = redirect(target.format(port=shop.base.rsplit(":", 1)[1]))
    shop.answers["/intern"] = 200, HTML, PAGE
    with pytest.raises(FetchError):
        fetch(f"{shop.base}/figur")
    assert shop.paths() == ["/figur"]


@pytest.mark.parametrize("way", ["link", "redirect"])
def test_an_address_two_parsers_read_differently_does_not_reach_an_internal_host(shop, client, monkeypatch, way):
    monkeypatch.setattr(ophir_figures.fetch, "public_address", lambda host: host == "shop.example.test" or (way == "redirect" and host == "127.0.0.1"))
    with local_web() as internal:
        hidden = f"{internal.base}\\@shop.example.test/"
        shop.answers["/figur"] = redirect(hidden)
        answer = client.post("/api/figures/link-import", json={"url": hidden if way == "link" else f"{shop.base}/figur"})
        assert internal.seen == []
        assert answer.status_code == 422


def test_the_connection_goes_to_the_address_that_was_checked(shop, monkeypatch):
    """The name is looked up once for the connection, and only a public answer is connected to."""
    port = int(shop.base.rsplit(":", 1)[1])
    lookup, asked, answers = socket.getaddrinfo, [], ["127.0.0.1"]

    def names(host, *args, **kwargs):
        if host != "shop.example.test":
            return lookup(host, *args, **kwargs)
        asked.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in answers]
    monkeypatch.setattr(socket, "getaddrinfo", names)
    monkeypatch.setattr(ophir_figures.fetch, "public_address", lambda host: host in ("shop.example.test", "127.0.0.1"))
    monkeypatch.setenv("no_proxy", "*")
    hosts = []
    shop.answers["/a"] = lambda handler: hosts.append(handler.headers["Host"]) or (200, HTML, PAGE)
    assert fetch(f"http://shop.example.test:{port}/a")[2] == PAGE
    assert (asked, hosts) == (["shop.example.test"], [f"shop.example.test:{port}"])
    for answers in (["127.0.0.2"], ["127.0.0.1", "127.0.0.2"], []):
        with pytest.raises(FetchError, match="lokalen Netz"):
            fetch(f"http://shop.example.test:{port}/a")
    assert len(hosts) == 1


# ---- what a site may answer ----------------------------------------------------------------------

def test_redirects_are_followed_to_the_page(shop):
    shop.answers["/a"] = redirect("b?x=1", 301)
    shop.answers["/b"] = redirect(f"{shop.base}/shop/c", 307)
    shop.answers["/shop/c"] = 200, {"Content-Type": "Text/HTML; charset=utf-8"}, PAGE
    assert fetch(f"  {shop.base}/a ") == (f"{shop.base}/shop/c", "text/html; charset=utf-8", PAGE)
    assert shop.paths() == ["/a", "/b?x=1", "/shop/c"]


def test_a_site_that_keeps_redirecting_is_given_up(shop):
    for number in range(20):
        shop.answers[f"/{number}"] = redirect(f"/{number + 1}")
    with pytest.raises(FetchError, match="Zu viele Weiterleitungen"):
        fetch(f"{shop.base}/0")
    assert len(shop.seen) == ophir_figures.fetch.MAX_REDIRECTS + 1


def test_a_redirect_to_nowhere_is_a_message(shop):
    shop.answers["/figur"] = 302, {}, b""
    with pytest.raises(FetchError, match="ins Leere"):
        fetch(f"{shop.base}/figur")


@pytest.mark.parametrize("status, blocked", [(401, True), (403, True), (429, True), (503, True), (404, False), (410, False), (500, False)])
def test_a_refusal_says_whether_the_browser_is_the_way_to_go(shop, client, status, blocked):
    shop.answers["/figur"] = status, HTML, PAGE
    answer = client.post("/api/figures/link-import", json={"url": f"{shop.base}/figur"})
    assert (answer.status_code, answer.get_json()["blocked"]) == (422, blocked)
    assert ("Lesezeichen" in answer.get_json()["error"]) is blocked


@pytest.mark.parametrize("size, fits", [(100_000, True), (100_001, False)])
def test_the_size_limit_is_exact(shop, size, fits):
    shop.answers["/bild"] = 200, {}, b"x" * size
    if fits:
        assert len(fetch(f"{shop.base}/bild")[2]) == size
    else:
        with pytest.raises(FetchError, match="zu groß"):
            fetch(f"{shop.base}/bild")


def test_a_page_that_never_ends_is_dropped_on_the_way(shop):
    """No length in the answer, and the server just goes on: it is cut off, not read to its end."""
    sent, cut_off = [], threading.Event()

    def endless(handler):
        handler.send_response(200)
        handler.end_headers()
        try:
            for _ in range(1000):
                handler.wfile.write(b"x" * 65536)
                sent.append(1)
        except OSError:
            cut_off.set()
    shop.answers["/figur"] = endless
    with pytest.raises(FetchError, match="zu groß"):
        fetch(f"{shop.base}/figur")
    assert cut_off.wait(10) and len(sent) < 1000


def test_a_packed_page_counts_with_its_real_size(shop):
    packed = gzip.compress(b"x" * 5_000_000)
    assert len(packed) < 100_000
    shop.answers["/figur"] = 200, {"Content-Encoding": "gzip"}, packed
    with pytest.raises(FetchError, match="zu groß"):
        fetch(f"{shop.base}/figur")


def test_a_site_that_never_answers_is_a_message(shop, monkeypatch):
    monkeypatch.setattr(ophir_figures.fetch, "TIMEOUT_SECONDS", 0.2)
    done = threading.Event()
    shop.answers["/figur"] = lambda handler: done.wait(10) and None
    try:
        with pytest.raises(FetchError, match=r"antwortet nicht \(ReadTimeout\)"):
            fetch(f"{shop.base}/figur")
    finally:
        done.set()


def test_a_site_that_is_down_is_a_message(shop):
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        with pytest.raises(FetchError, match="antwortet nicht"):
            fetch(f"http://127.0.0.1:{unused.getsockname()[1]}/")


def cut_short(handler):
    """Announces a whole page and hangs up in the middle of it."""
    handler.send_response(200)
    handler.send_header("Content-Type", "text/html")
    handler.send_header("Content-Length", "50000")
    handler.end_headers()
    handler.wfile.write(PAGE)


def test_a_picture_cut_off_on_the_way_does_not_keep_the_figure_from_being_created(shop, client):
    shop.answers["/bild.png"] = cut_short
    answer = client.post("/api/figures", json={"name": "Neue Figur", "image_url": f"{shop.base}/bild.png"})
    assert answer.status_code == 201 and answer.get_json()["image_error"]
    assert query("SELECT name FROM figures WHERE name='Neue Figur'")


@pytest.mark.parametrize("way", ["link", "redirect"])
def test_an_unreadable_address_is_a_message(shop, client, way):
    shop.answers["/figur"] = redirect("http://[kaputt")
    answer = client.post("/api/figures/link-import", json={"url": "http://[kaputt" if way == "link" else f"{shop.base}/figur"})
    assert answer.status_code == 422 and answer.get_json()["error"]


def test_a_deeply_nested_page_is_read_like_any_other(shop, client):
    shop.answers["/figur"] = 200, HTML, PAGE + b"<div>" * 5000
    answer = client.post("/api/figures/link-import", json={"url": f"{shop.base}/figur"})
    assert answer.status_code == 200 and answer.get_json()["fields"]["name"] == "Neue Figur"


# ---- the page and its picture --------------------------------------------------------------------

def test_a_linked_picture_arrives_with_the_figure(shop, client):
    shop.answers["/figur"] = redirect("/shop/figur")
    shop.answers["/shop/figur"] = 200, HTML, PAGE.replace(b"</head>", b'<meta property="og:image" content="bilder/1.png"></head>')
    shop.answers["/shop/bilder/1.png"] = 200, {"Content-Type": "image/png"}, png_bytes()
    fields = client.post("/api/figures/link-import", json={"url": f"{shop.base}/figur"}).get_json()["fields"]
    assert fields["image_url"] == f"{shop.base}/shop/bilder/1.png", "relative to where the page really is"
    created = client.post("/api/figures", json={"name": fields["name"], "image_url": fields["image_url"]}).get_json()
    assert client.get(f"/images/figures/{created['id']}").data == png_bytes()
