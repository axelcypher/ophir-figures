"""Fetching what a user pasted a link to: a product page (link_import.py) or a picture (images.py).

The server makes these requests on a user's behalf, so they are kept to the public internet:
only http(s), only hosts that resolve to public addresses (no loopback, private network,
link-local or the like -- the app must not become a way to look into the network it runs in),
every redirect checked the same way, a size limit and a timeout. The address is checked where the
connection is made, so what is checked is what is connected to.
"""

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NameResolutionError

USER_AGENT = "Mozilla/5.0 (compatible; OphirFigures/1.0; +https://github.com/axelcypher/ophir-figures)"
TIMEOUT_SECONDS = 15
MAX_REDIRECTS = 5
UNREADABLE_URL = "Die Adresse ist nicht lesbar."
LOCAL_ADDRESS = "Adressen im lokalen Netz werden nicht abgerufen."


class FetchError(Exception):
    """A fetch that did not bring a usable answer; the message is shown to the user (German).
    `blocked`: the site refused an automatic request (bot protection, throttling), so reading the
    page in the user's own browser (the bookmarklet) is the way to go."""

    def __init__(self, message, blocked=False):
        super().__init__(message)
        self.blocked = blocked


def public_address(host):
    """Whether every address the host resolves to is a public one."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        raise FetchError("Die Adresse ist nicht erreichbar (Name unbekannt).")
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if not address.is_global or address.is_multicast:
            return False
    return bool(infos)


def check_url(url):
    try:
        parsed = urlparse(str(url or "").strip())
        host = parsed.hostname
    except ValueError:
        raise FetchError(UNREADABLE_URL)
    if parsed.scheme not in ("http", "https") or not host:
        raise FetchError("Nur http- und https-Links können abgerufen werden.")
    if "\\" in parsed.geturl():
        raise FetchError(UNREADABLE_URL)
    # The host as requests will ask for it, so the address checked is the address fetched.
    try:
        host = urlparse(requests.Request("GET", parsed.geturl()).prepare().url).hostname
    except (requests.RequestException, ValueError):
        raise FetchError(UNREADABLE_URL)
    if not public_address(host):
        raise FetchError(LOCAL_ADDRESS)
    return parsed.geturl()


class PublicConnection:
    """Mixed into urllib3's connections: looks the host up once and connects to the addresses found,
    all of which have to be public. Host header, server name and certificate stay the host's."""

    def _new_conn(self):
        name = self._dns_host
        try:
            found = socket.getaddrinfo(name.strip("[]"), self.port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError) as error:
            raise NameResolutionError(self.host, self, error) from error
        addresses = list(dict.fromkeys(info[4][0] for info in found))
        if not addresses or not all(public_address(address) for address in addresses):
            raise FetchError(LOCAL_ADDRESS)
        try:
            for number, address in enumerate(addresses, 1):
                self._dns_host = address
                try:
                    return super()._new_conn()
                except Exception:
                    if number == len(addresses):
                        raise
        finally:
            self._dns_host = name


class PublicHTTPConnection(PublicConnection, HTTPConnection):
    pass


class PublicHTTPSConnection(PublicConnection, HTTPSConnection):
    pass


class PublicHTTPPool(HTTPConnectionPool):
    ConnectionCls = PublicHTTPConnection


class PublicHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = PublicHTTPSConnection


class PublicAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": PublicHTTPPool, "https": PublicHTTPSPool}


class PublicSession(requests.Session):
    """A session that connects to public addresses only. (Through a proxy set in the environment,
    the proxy makes the connection.) One per fetch: sites get no cookies of an earlier one."""

    def __init__(self):
        super().__init__()
        self.mount("http://", PublicAdapter())
        self.mount("https://", PublicAdapter())


def fetch(url, max_bytes, accept="*/*", session=None):
    """(final url, content type as sent, with its charset if any, body bytes). Raises FetchError."""
    http = session or PublicSession()
    current = check_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        try:
            response = http.get(current, headers={"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "de,en;q=0.8,ja;q=0.6"},
                                timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True)
        except (requests.RequestException, ValueError) as error:
            raise FetchError(f"Die Seite antwortet nicht ({type(error).__name__}).")
        try:
            if response.is_redirect or response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise FetchError("Die Seite leitet ins Leere weiter.")
                try:
                    target = urljoin(current, location)
                except ValueError:
                    raise FetchError(UNREADABLE_URL)
                current = check_url(target)
                continue
            if response.status_code == 429:
                raise FetchError("Die Seite bremst automatische Abrufe gerade aus (429). Versuch es später noch einmal, "
                                 "oder öffne sie im Browser und nutze das Lesezeichen „Zu Ophir Figures“.", blocked=True)
            if response.status_code in (401, 403, 503):
                raise FetchError("Die Seite lässt keinen automatischen Abruf zu (Schutz vor Bots). "
                                 "Öffne sie im Browser und nutze das Lesezeichen „Zu Ophir Figures“ oder trage die Daten von Hand ein.", blocked=True)
            if response.status_code >= 400:
                raise FetchError(f"Die Seite antwortet mit Fehler {response.status_code}.")
            body = bytearray()
            try:
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise FetchError("Die Antwort ist zu groß.")
            except requests.RequestException as error:
                raise FetchError(f"Die Antwort ist unterwegs abgebrochen ({type(error).__name__}).")
            return current, (response.headers.get("Content-Type") or "").strip().lower(), bytes(body)
        finally:
            response.close()
    raise FetchError("Zu viele Weiterleitungen.")
