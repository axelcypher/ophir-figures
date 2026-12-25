"""A web server on 127.0.0.1 that answers what a test tells it to: a shop, a picture host, a sign-in
provider. Real requests over a real socket, but none that leaves this machine."""
import contextlib
import http.server
import threading


class LocalWeb:
    """answers[path] = (status, headers, body), or a function that gets the request handler and
    returns such an answer -- or None once it has answered itself. seen: what was asked for, as
    (method, path with its query, headers, body)."""

    def __init__(self, port):
        self.base, self.answers, self.seen = f"http://127.0.0.1:{port}", {}, []

    def paths(self):
        return [path for _, path, _, _ in self.seen]


@contextlib.contextmanager
def local_web():
    class Handler(http.server.BaseHTTPRequestHandler):
        def answer(self):
            self.body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
            web.seen.append((self.command, self.path, dict(self.headers), self.body))
            answer = web.answers.get(self.path.split("?")[0], (404, {}, b""))
            answer = answer(self) if callable(answer) else answer
            if answer is None:
                return
            status, headers, body = answer
            self.send_response(status)
            for name, value in {"Content-Length": str(len(body)), **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    web = LocalWeb(server.server_address[1])
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield web
    finally:
        server.shutdown()
        server.server_close()
