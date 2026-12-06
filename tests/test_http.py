import http.server
import socket
import ssl
import threading
import unittest
import urllib.error
from unittest import mock

from pdf_link_checker import BROKEN, OK, WARN, check_http

PATIENT = 10  # for requests that are answered at once
IMPATIENT = 0.3  # for requests the server sits on


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, location=None):
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def stall(self):
        """Say nothing until the test is over, then hang up."""
        self.release.wait(60)
        self.close_connection = True

    def route(self):
        server, path, head = self.server, self.path, self.command == "HEAD"
        self.release = server.release
        with server.lock:
            server.seen.append((self.command, path))
            server.auth.append(self.headers.get("Authorization"))
            visit = sum(1 for _, seen in server.seen if seen == path)
        if path == "/ok":
            self.reply(200)
        elif path == "/head405":
            self.reply(405 if head else 200)
        elif path == "/head404":
            self.reply(404 if head else 200)
        elif path == "/moved":
            self.reply(301, "/ok")
        elif path == "/moved308":
            self.reply(308, "/ok")
        elif path == "/found":
            self.reply(302, "/ok")
        elif path == "/loop":
            self.reply(302, "/loop")
        elif path == "/to-ftp":
            self.reply(302, "ftp://127.0.0.1:1/x")
        elif path == "/odd":
            self.reply(999)
        elif path == "/forbidden":
            self.reply(403)
        elif path == "/login":
            self.reply(401)
        elif path == "/busy":
            self.reply(429)
        elif path == "/error":
            self.reply(500)
        elif path == "/slow":
            self.stall()
        elif path == "/flaky":
            if visit <= 2:
                self.stall()
            else:
                self.reply(200)
        else:
            self.reply(404)

    do_GET = do_HEAD = route


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request, client_address):
        pass


class HttpServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # A proxy from the environment would take the requests elsewhere.
        cls.no_proxy = mock.patch("urllib.request.getproxies", return_value={})
        cls.no_proxy.start()
        cls.server = Server(("127.0.0.1", 0), Handler)
        cls.server.lock = threading.Lock()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.no_proxy.stop()

    def setUp(self):
        # Fresh per test: a stalled handler from an earlier test keeps
        # the objects it started with and cannot write into these.
        self.server.seen = []
        self.server.auth = []
        self.server.release = threading.Event()
        self.addCleanup(self.server.release.set)

    def check(self, path, timeout=PATIENT):
        return check_http(self.base + path, timeout=timeout)

    def test_ok_uses_head_only(self):
        r = self.check("/ok")
        self.assertEqual((r.status, r.detail), (OK, "200 OK"))
        self.assertEqual(self.server.seen, [("HEAD", "/ok")])

    def test_not_found(self):
        r = self.check("/missing")
        self.assertEqual((r.status, r.detail), (BROKEN, "404 Not Found"))

    def test_head_rejected_falls_back_to_get(self):
        r = self.check("/head405")
        self.assertEqual(r.status, OK)
        self.assertEqual(
            self.server.seen, [("HEAD", "/head405"), ("GET", "/head405")]
        )

    def test_head_404_but_get_200_is_ok(self):
        self.assertEqual(self.check("/head404").status, OK)

    def test_permanent_redirect_is_ok_and_noted(self):
        for path in ("/moved", "/moved308"):
            with self.subTest(path=path):
                r = self.check(path)
                self.assertEqual(r.status, OK)
                self.assertEqual(
                    r.detail,
                    "200 OK, moved permanently to %s/ok" % self.base,
                )

    def test_temporary_redirect_is_ok_and_not_noted(self):
        r = self.check("/found")
        self.assertEqual((r.status, r.detail), (OK, "200 OK"))

    def test_redirect_note_does_not_leak_from_head_into_get(self):
        # HEAD is redirected permanently, then refused; the GET that
        # follows is answered directly and has nothing to note.
        codes = iter([301, 405, 200])

        class Scripted(Handler):
            def route(self):
                code = next(codes)
                self.reply(code, "/second" if code == 301 else None)

            do_GET = do_HEAD = route

        server = Server(("127.0.0.1", 0), Scripted)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            r = check_http(
                "http://127.0.0.1:%d/first" % server.server_address[1],
                timeout=PATIENT,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        self.assertEqual((r.status, r.detail), (OK, "200 OK"))

    def test_redirect_loop_is_broken(self):
        r = self.check("/loop")
        self.assertEqual(r.status, BROKEN)
        self.assertIn("redirect", r.detail)

    def test_redirect_to_another_scheme_is_not_followed(self):
        r = self.check("/to-ftp")
        self.assertEqual(r.status, BROKEN)
        self.assertIn("redirects to ftp", r.detail)

    def test_userinfo_is_sent_as_credentials_not_as_host(self):
        url = self.base.replace("//", "//user:pw@") + "/ok"
        self.assertEqual(check_http(url, timeout=PATIENT).status, OK)
        self.assertEqual(self.server.seen, [("HEAD", "/ok")])
        self.assertEqual(self.server.auth, ["Basic dXNlcjpwdw=="])

    def test_credentials_are_not_passed_on_by_a_redirect(self):
        url = self.base.replace("//", "//user:pw@") + "/found"
        self.assertEqual(check_http(url, timeout=PATIENT).status, OK)
        self.assertEqual(self.server.auth, ["Basic dXNlcjpwdw==", None])

    def test_refusing_statuses_are_warnings(self):
        for path, code in (
            ("/forbidden", "403"),
            ("/login", "401"),
            ("/busy", "429"),
            ("/odd", "999"),
        ):
            with self.subTest(path=path):
                r = self.check(path)
                self.assertEqual(r.status, WARN)
                self.assertIn(code, r.detail)

    def test_server_error_is_broken(self):
        r = self.check("/error")
        self.assertEqual(r.status, BROKEN)
        self.assertIn("500", r.detail)

    def test_timeout_is_broken_after_one_retry(self):
        r = self.check("/slow", timeout=IMPATIENT)
        self.assertEqual((r.status, r.detail), (BROKEN, "timed out"))
        self.assertEqual(
            self.server.seen,
            [("HEAD", "/slow"), ("GET", "/slow"), ("GET", "/slow")],
        )

    def test_timeout_is_retried(self):
        # HEAD and the first GET get no answer; the retried GET does.
        # Only the first two requests depend on the short timeout, and
        # those are never answered, so a slow machine cannot fail this
        # unless the third answer takes longer than IMPATIENT.
        self.assertEqual(self.check("/flaky", timeout=IMPATIENT).status, OK)
        self.assertEqual(
            self.server.seen,
            [("HEAD", "/flaky"), ("GET", "/flaky"), ("GET", "/flaky")],
        )

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        r = check_http("http://127.0.0.1:%d/" % port, timeout=PATIENT)
        self.assertEqual((r.status, r.detail), (BROKEN, "connection refused"))


class FakeOpener(unittest.TestCase):
    """Failures that cannot be produced against a local server."""

    def failing(self, exc):
        calls = []

        def opener(request, timeout):
            calls.append(request.get_method())
            raise exc

        return opener, calls

    def test_dns_failure_is_broken_and_not_retried(self):
        opener, calls = self.failing(
            urllib.error.URLError(socket.gaierror(-2, "Name not known"))
        )
        r = check_http("http://nowhere.invalid/", opener=opener)
        self.assertEqual(r.status, BROKEN)
        self.assertIn("DNS", r.detail)
        self.assertEqual(calls, ["HEAD"])

    def test_tls_failure_is_broken(self):
        opener, _ = self.failing(
            urllib.error.URLError(
                ssl.SSLCertVerificationError(1, "certificate has expired")
            )
        )
        r = check_http("https://expired.invalid/", opener=opener)
        self.assertEqual(r.status, BROKEN)
        self.assertIn("TLS", r.detail)

    def test_connection_reset_is_retried_then_broken(self):
        opener, calls = self.failing(ConnectionResetError(104, "reset"))
        r = check_http("http://reset.invalid/", opener=opener)
        self.assertEqual(r.status, BROKEN)
        self.assertEqual(calls, ["HEAD", "GET", "GET"])

    def test_sends_generic_user_agent(self):
        seen = {}

        def opener(request, timeout):
            seen.update(request.header_items())
            raise urllib.error.URLError(socket.gaierror(-2, "x"))

        check_http("http://nowhere.invalid/", opener=opener)
        self.assertTrue(seen["User-agent"].startswith("pdf-link-checker/"))

    def test_malformed_url_is_broken_without_a_request(self):
        def opener(request, timeout):
            raise AssertionError("request made for %s" % request.full_url)

        for url in ("http://", "http://[::1/", "http://a.test:port/"):
            with self.subTest(url=url):
                r = check_http(url, opener=opener)
                self.assertEqual((r.status, r.detail), (BROKEN, "invalid URL"))

    def test_fragment_is_not_part_of_the_request(self):
        urls = []

        def opener(request, timeout):
            urls.append(request.full_url)
            raise urllib.error.URLError(socket.gaierror(-2, "x"))

        check_http("http://a.test/doc#part", opener=opener)
        self.assertEqual(urls, ["http://a.test/doc"])

    def test_bad_response_is_retried_then_broken(self):
        import http.client

        opener, calls = self.failing(http.client.BadStatusLine("junk"))
        r = check_http("http://junk.invalid/", opener=opener)
        self.assertEqual((r.status, r.detail), (BROKEN, "bad HTTP response"))
        self.assertEqual(calls, ["HEAD", "GET", "GET"])

    def test_idn_host_with_userinfo_and_port(self):
        urls = []

        def opener(request, timeout):
            urls.append(request.full_url)
            raise urllib.error.URLError(socket.gaierror(-2, "x"))

        check_http("http://me@b\u00fccher.test:8080/x", opener=opener)
        self.assertEqual(urls, ["http://xn--bcher-kva.test:8080/x"])

    def test_non_ascii_path_is_percent_encoded(self):
        urls = []

        def opener(request, timeout):
            urls.append(request.full_url)
            raise urllib.error.URLError(socket.gaierror(-2, "x"))

        check_http("http://a.test/café?q=ä", opener=opener)
        self.assertEqual(urls, ["http://a.test/caf%C3%A9?q=%C3%A4"])


if __name__ == "__main__":
    unittest.main()
