import unittest
from unittest import mock

from pdf_link_checker import BROKEN, OK, WARN, check_mailto


def resolver(table, calls=None):
    def lookup(domain):
        if calls is not None:
            calls.append(domain)
        answer = table[domain]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return lookup


class Mailto(unittest.TestCase):
    def test_domain_with_mx(self):
        r = check_mailto("mailto:info@a.test", resolver({"a.test": "mx"}))
        self.assertEqual(r.status, OK)

    def test_domain_with_address_only(self):
        r = check_mailto("mailto:info@a.test", resolver({"a.test": "addr"}))
        self.assertEqual(r.status, OK)
        self.assertIn("no MX", r.detail)

    def test_unknown_domain(self):
        r = check_mailto("mailto:info@a.test", resolver({"a.test": "none"}))
        self.assertEqual(r.status, BROKEN)

    def test_null_mx(self):
        r = check_mailto("mailto:info@a.test", resolver({"a.test": "nullmx"}))
        self.assertEqual(r.status, BROKEN)
        self.assertIn("accepts no mail", r.detail)

    def test_lookup_failure(self):
        r = check_mailto(
            "mailto:info@a.test", resolver({"a.test": LookupError("servfail")})
        )
        self.assertEqual(r.status, BROKEN)
        self.assertIn("DNS", r.detail)

    def test_bad_syntax_is_broken_without_lookup(self):
        for uri in (
            "mailto:nobody",
            "mailto://x@a.test",
            "mailto:@a.test",
            "mailto:a b@a.test",
            "mailto:x@nodot",
            "mailto:x@a..test",
        ):
            with self.subTest(uri=uri):
                calls = []
                r = check_mailto(uri, resolver({}, calls))
                self.assertEqual(r.status, BROKEN)
                self.assertEqual(calls, [])

    def test_no_recipient_is_a_warning(self):
        for uri in ("mailto:", "mailto:?subject=Hello"):
            with self.subTest(uri=uri):
                r = check_mailto(uri, resolver({}))
                self.assertEqual(r.status, WARN)
                self.assertIn("no recipient", r.detail)

    def test_fragment_is_ignored(self):
        calls = []
        r = check_mailto(
            "mailto:info@a.test#frag", resolver({"a.test": "mx"}, calls)
        )
        self.assertEqual(r.status, OK)
        self.assertEqual(calls, ["a.test"])

    def test_headers_are_ignored(self):
        calls = []
        r = check_mailto(
            "mailto:info@a.test?subject=Hi%20there&body=x@y",
            resolver({"a.test": "mx"}, calls),
        )
        self.assertEqual(r.status, OK)
        self.assertEqual(calls, ["a.test"])

    def test_percent_encoded_address(self):
        calls = []
        check_mailto("mailto:info%40a.test", resolver({"a.test": "mx"}, calls))
        self.assertEqual(calls, ["a.test"])

    def test_scheme_is_case_insensitive(self):
        r = check_mailto("MAILTO:info@A.Test", resolver({"a.test": "mx"}))
        self.assertEqual(r.status, OK)

    def test_all_recipients_are_checked(self):
        table = {d: "mx" for d in ("a.test", "b.test", "c.test", "d.test")}
        calls = []
        uri = (
            "mailto:x@a.test,y@b.test,z@a.test"
            "?cc=p@c.test&subject=Hi&BCC=q@d.test,r@b.test"
        )
        self.assertEqual(check_mailto(uri, resolver(table, calls)).status, OK)
        self.assertEqual(calls, ["a.test", "b.test", "c.test", "d.test"])

    def test_one_bad_recipient_breaks_the_link(self):
        for header in ("", "?cc=", "?bcc="):
            with self.subTest(header=header):
                table = {"a.test": "mx", "b.test": "none"}
                uri = "mailto:x@a.test" + (header or ",") + "y@b.test"
                r = check_mailto(uri, resolver(table))
                self.assertEqual(r.status, BROKEN)
                self.assertIn("b.test", r.detail)

    def test_trailing_dot_on_domain(self):
        calls = []
        check_mailto("mailto:x@a.test.", resolver({"a.test": "mx"}, calls))
        self.assertEqual(calls, ["a.test"])

    def test_to_header_recipient(self):
        calls = []
        r = check_mailto(
            "mailto:?to=x%40a.test", resolver({"a.test": "mx"}, calls)
        )
        self.assertEqual(r.status, OK)
        self.assertEqual(calls, ["a.test"])


class Answer:
    def __init__(self, exchange):
        self.exchange = exchange


class DomainStatus(unittest.TestCase):
    """mail_domain_status against canned DNS answers."""

    def status(self, answers):
        import dns.resolver

        import pdf_link_checker

        asked = []

        def resolve(domain, rdtype, lifetime=None):
            asked.append((domain, rdtype, lifetime))
            answer = answers.get(rdtype, dns.resolver.NoAnswer())
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(dns.resolver, "resolve", resolve):
            result = pdf_link_checker.mail_domain_status("a.test", 3)
        self.asked = asked
        return result

    def test_mx(self):
        self.assertEqual(self.status({"MX": [Answer("mail.a.test.")]}), "mx")
        self.assertEqual(self.asked, [("a.test", "MX", 3)])

    def test_null_mx(self):
        self.assertEqual(self.status({"MX": [Answer(".")]}), "nullmx")

    def test_address_record_only(self):
        self.assertEqual(self.status({"A": ["192.0.2.1"]}), "addr")
        self.assertEqual(self.status({"AAAA": ["2001:db8::1"]}), "addr")

    def test_nothing_at_all(self):
        self.assertEqual(self.status({}), "none")
        self.assertEqual([a[1] for a in self.asked], ["MX", "A", "AAAA"])

    def test_nxdomain(self):
        import dns.resolver

        nx = dns.resolver.NXDOMAIN()
        self.assertEqual(self.status({"MX": nx, "A": nx, "AAAA": nx}), "none")

    def test_resolver_failure_is_lookup_error(self):
        import dns.exception
        import dns.resolver

        for failure in (dns.exception.Timeout(), dns.resolver.NoNameservers()):
            with self.subTest(failure=type(failure).__name__):
                with self.assertRaises(LookupError):
                    self.status({"MX": failure})

    def test_without_dnspython(self):
        import socket

        import pdf_link_checker

        def lookup(outcome):
            with mock.patch.object(pdf_link_checker, "dns", None), \
                    mock.patch.object(
                        socket, "getaddrinfo", side_effect=outcome
                    ):
                return pdf_link_checker.mail_domain_status("a.test")

        self.assertEqual(lookup([[("addr",)]]), "unverified")
        self.assertEqual(
            lookup(socket.gaierror(socket.EAI_NONAME, "unknown")), "none"
        )
        with self.assertRaises(LookupError):
            lookup(socket.gaierror(socket.EAI_AGAIN, "try again"))

    def test_unverified_domain_is_ok_with_a_note(self):
        r = check_mailto("mailto:x@a.test", resolver({"a.test": "unverified"}))
        self.assertEqual(r.status, OK)
        self.assertIn("MX not checked", r.detail)


if __name__ == "__main__":
    unittest.main()
