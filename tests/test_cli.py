import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from pdfbuild import Builder

import pdf_link_checker
from pdf_link_checker import BROKEN, OK, SKIP, WARN, Result, check_uri, main


def fake_check(table):
    calls = []

    timeouts = []

    def check(uri, timeout=None):
        calls.append(uri)
        timeouts.append(timeout)
        answer = table.get(uri, Result(OK, "200 OK"))
        if isinstance(answer, Exception):
            raise answer
        return answer

    check.calls = calls
    check.timeouts = timeouts
    return check


class Cli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def pdf(self, builder, name="doc.pdf"):
        path = os.path.join(self.dir, name)
        builder.save(path)
        return path

    def run_main(self, args, table=None):
        check = fake_check(table or {})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(pdf_link_checker, "check_uri", check), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                code = main(args)
            except SystemExit as e:
                code = e.code
        self.timeouts = check.timeouts
        return code, out.getvalue(), err.getvalue(), check.calls

    def good(self):
        b = Builder(pages=2)
        b.named("sec.1", 2)
        b.goto(1, "sec.1")
        b.uri(1, "https://a.test/")
        b.uri(2, "https://a.test/")
        return b

    def test_all_ok_exits_zero_and_checks_each_target_once(self):
        code, out, _, calls = self.run_main([self.pdf(self.good())])
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["https://a.test/"])
        self.assertNotIn("https://a.test/", out)
        self.assertIn("3 links", out)
        self.assertIn("0 broken", out)

    def test_verbose_lists_ok_links(self):
        code, out, _, _ = self.run_main(["-v", self.pdf(self.good())])
        self.assertEqual(code, 0)
        self.assertIn("https://a.test/", out)
        self.assertIn("p. 1, 2", out)
        self.assertIn("sec.1", out)

    def test_broken_external_exits_one(self):
        code, out, _, _ = self.run_main(
            [self.pdf(self.good())],
            {"https://a.test/": Result(BROKEN, "404 Not Found")},
        )
        self.assertEqual(code, 1)
        self.assertRegex(out, r"BROKEN\s+https://a\.test/\s+404 Not Found")
        self.assertIn("p. 1, 2", out)
        self.assertIn("1 broken", out)

    def test_broken_internal_exits_one(self):
        b = self.good()
        b.goto(2, "sec.9")
        code, out, _, _ = self.run_main([self.pdf(b)])
        self.assertEqual(code, 1)
        self.assertRegex(out, r"BROKEN\s+internal: sec\.9")
        self.assertIn("p. 2", out)

    def test_warning_exits_zero_but_is_listed(self):
        table = {"https://a.test/": Result(WARN, "403 Forbidden")}
        code, out, _, _ = self.run_main([self.pdf(self.good())], table)
        self.assertEqual(code, 0)
        self.assertRegex(out, r"WARN\s+https://a\.test/")
        self.assertIn("1 warning", out)

    def test_strict_turns_warning_into_failure(self):
        table = {"https://a.test/": Result(WARN, "403 Forbidden")}
        code, _, _, _ = self.run_main(
            ["--strict", self.pdf(self.good())], table
        )
        self.assertEqual(code, 1)

    def test_offline_checks_internal_only(self):
        b = self.good()
        b.goto(2, "sec.9")
        code, out, _, calls = self.run_main(["-n", "-v", self.pdf(b)])
        self.assertEqual(calls, [])
        self.assertEqual(code, 1)
        self.assertRegex(out, r"SKIP\s+https://a\.test/")
        self.assertRegex(out, r"BROKEN\s+internal: sec\.9")

    def test_offline_all_internal_ok_exits_zero(self):
        code, _, _, calls = self.run_main(["-n", self.pdf(self.good())])
        self.assertEqual((code, calls), (0, []))

    def test_text_url_is_checked_and_labelled(self):
        b = Builder()
        b.text(1, ["see https://plain.test/x"])
        table = {"https://plain.test/x": Result(BROKEN, "404 Not Found")}
        code, out, _, calls = self.run_main([self.pdf(b)], table)
        self.assertEqual(code, 1)
        self.assertEqual(calls, ["https://plain.test/x"])
        self.assertIn("(text)", out)

    def test_unchecked_action_never_fails(self):
        from pypdf.generic import TextStringObject

        b = Builder()
        b.action(1, "/GoToR", F=TextStringObject("other.pdf"))
        code, out, _, _ = self.run_main(["-v", self.pdf(b)])
        self.assertEqual(code, 0)
        self.assertRegex(out, r"SKIP\s+.*GoToR")

    def test_timeout_option_reaches_the_check(self):
        self.run_main(["-t", "2.5", self.pdf(self.good())])
        self.assertEqual(self.timeouts, [2.5])
        self.run_main([self.pdf(self.good())])
        self.assertEqual(self.timeouts, [10.0])

    def test_zero_or_negative_option_values_are_usage_errors(self):
        path = self.pdf(self.good())
        for args in (["-t", "0"], ["-t", "-1"], ["-j", "0"], ["-j", "x"]):
            with self.subTest(args=args):
                code, _, err, calls = self.run_main(args + [path])
                self.assertEqual((code, calls), (2, []))
                self.assertIn("usage", err.lower())

    def test_jobs_option_sets_the_number_of_workers(self):
        real = pdf_link_checker.concurrent.futures.ThreadPoolExecutor
        with mock.patch.object(
            pdf_link_checker.concurrent.futures,
            "ThreadPoolExecutor",
            side_effect=real,
        ) as pool:
            self.run_main(["-j", "3", self.pdf(self.good())])
        self.assertEqual(pool.call_args.kwargs, {"max_workers": 3})

    def test_failing_check_is_reported_not_raised(self):
        table = {"https://a.test/": RuntimeError("boom")}
        code, out, _, _ = self.run_main([self.pdf(self.good())], table)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"BROKEN\s+https://a\.test/\s+check failed.*boom")

    def test_consecutive_pages_are_shown_as_a_range(self):
        b = Builder(pages=6)
        for page in (1, 2, 3, 4, 6):
            b.uri(page, "https://a.test/")
        code, out, _, _ = self.run_main(["-v", self.pdf(b)])
        self.assertIn("p. 1-4, 6\n", out)

    def test_summary_counts_what_was_not_checked(self):
        b = self.good()
        b.uri(1, "ftp://a.test/file")
        table = {"ftp://a.test/file": Result(SKIP, "ftp: not checked")}
        code, out, _, _ = self.run_main([self.pdf(b)], table)
        self.assertEqual(code, 0)
        self.assertIn(
            "4 links (2 unique external, 1 internal): "
            "0 warnings, 0 broken, 1 not checked\n",
            out,
        )
        self.assertNotIn("ftp://", out)

    def test_empty_uri_is_shown_as_such(self):
        b = Builder()
        b.uri(1, "")
        table = {"": Result(BROKEN, "empty URI")}
        code, out, _, _ = self.run_main([self.pdf(b)], table)
        self.assertEqual(code, 1)
        self.assertRegex(out, r"BROKEN\s+\(empty\)\s+empty URI")

    def test_encrypted_with_empty_user_password_is_read(self):
        b = self.good()
        b.goto(2, "sec.9")
        b.encrypt("")
        code, out, _, _ = self.run_main([self.pdf(b)])
        self.assertEqual(code, 1)
        self.assertIn("internal: sec.9", out)

    def test_encrypted_with_password_exits_two(self):
        b = self.good()
        b.encrypt("secret")
        code, out, err, calls = self.run_main([self.pdf(b)])
        self.assertEqual((code, calls), (2, []))
        self.assertIn("password", err)

    def test_missing_dnspython_is_mentioned(self):
        with mock.patch.object(pdf_link_checker, "dns", None):
            _, _, err, _ = self.run_main([self.pdf(self.good())])
            self.assertIn("dnspython", err)
            _, _, err, _ = self.run_main(["-n", self.pdf(self.good())])
            self.assertEqual(err, "")

    def test_control_characters_from_the_pdf_are_escaped(self):
        from pypdf.generic import TextStringObject

        b = Builder()
        evil = "https://a.test/\x1b[2J\x9b31m\u202egnp.exe"
        b.uri(1, evil)
        b.goto(1, "sec\r\nBROKEN  fake")
        b.action(1, "/Launch", F=TextStringObject("a\x07b"))
        table = {evil: Result(BROKEN, "404 \x1b]0;title\x07")}
        code, out, _, _ = self.run_main(["-v", self.pdf(b)], table)
        self.assertEqual(code, 1)
        for char in "\x1b\x9b\u202e\r\x07":
            self.assertNotIn(char, out)
        self.assertEqual(out.count("\n"), 5)  # file, three links, summary
        self.assertIn("https://a.test/\\x1b[2J\\x9b31m\\u202egnp.exe", out)
        self.assertIn("404 \\x1b]0;title\\x07", out)
        self.assertIn("internal: sec\\r\\nBROKEN  fake", out)

    def test_control_characters_in_warnings_are_escaped(self):
        path = os.path.join(self.dir, "no\x1b[31m.pdf")
        code, _, err, _ = self.run_main([path])
        self.assertEqual(code, 2)
        self.assertNotIn("\x1b", err)

    def test_missing_file_exits_two(self):
        code, _, err, _ = self.run_main([os.path.join(self.dir, "no.pdf")])
        self.assertEqual(code, 2)
        self.assertIn("no.pdf", err)

    def test_not_a_pdf_exits_two(self):
        path = os.path.join(self.dir, "junk.pdf")
        with open(path, "w") as f:
            f.write("this is not a PDF\n")
        code, _, err, _ = self.run_main([path])
        self.assertEqual(code, 2)
        self.assertIn("junk.pdf", err)

    def test_unreadable_file_does_not_hide_broken_links_elsewhere(self):
        table = {"https://a.test/": Result(BROKEN, "404 Not Found")}
        code, out, _, _ = self.run_main(
            [os.path.join(self.dir, "no.pdf"), self.pdf(self.good())], table
        )
        self.assertEqual(code, 2)
        self.assertIn("BROKEN", out)

    def test_no_arguments_is_usage_error(self):
        code, _, err, _ = self.run_main([])
        self.assertEqual(code, 2)
        self.assertIn("usage", err.lower())

    def test_two_files_share_one_check_per_target(self):
        a = self.pdf(self.good(), "a.pdf")
        b = self.pdf(self.good(), "b.pdf")
        code, out, _, calls = self.run_main([a, b])
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["https://a.test/"])
        self.assertIn("a.pdf", out)
        self.assertIn("b.pdf", out)


class CheckUri(unittest.TestCase):
    def test_dispatches_by_scheme(self):
        with mock.patch.object(
            pdf_link_checker, "check_http", return_value=Result(OK, "h")
        ) as http, mock.patch.object(
            pdf_link_checker, "check_mailto", return_value=Result(OK, "m")
        ) as mailto:
            self.assertEqual(check_uri("HTTPS://a.test/").detail, "h")
            self.assertEqual(check_uri("mailto:x@a.test").detail, "m")
            self.assertEqual(http.call_count, 1)
            self.assertEqual(mailto.call_count, 1)

    def test_www_without_scheme_is_checked_as_http(self):
        with mock.patch.object(
            pdf_link_checker, "check_http", return_value=Result(OK, "h")
        ) as http:
            check_uri("www.a.test/x")
            self.assertEqual(http.call_args[0][0], "http://www.a.test/x")

    def test_other_schemes_and_relative_uris_are_skipped(self):
        with mock.patch.object(pdf_link_checker, "check_http") as http, \
                mock.patch.object(pdf_link_checker, "check_mailto") as mailto:
            for uri in ("ftp://a.test/f", "tel:+358401234567", "other.pdf"):
                with self.subTest(uri=uri):
                    self.assertEqual(check_uri(uri).status, SKIP)
            self.assertEqual((http.call_count, mailto.call_count), (0, 0))

    def test_timeout_is_passed_on(self):
        with mock.patch.object(pdf_link_checker, "check_http") as http, \
                mock.patch.object(pdf_link_checker, "check_mailto") as mailto:
            check_uri("https://a.test/", timeout=3)
            check_uri("www.a.test", timeout=4)
            check_uri("mailto:x@a.test", timeout=5)
        self.assertEqual(
            [c.args[1:] for c in http.call_args_list], [(3,), (4,)]
        )
        self.assertEqual(mailto.call_args.kwargs, {"timeout": 5})

    def test_empty_uri_is_broken(self):
        r = check_uri("")
        self.assertEqual(r.status, BROKEN)
        self.assertIn("empty", r.detail)


class Interrupted(unittest.TestCase):
    def test_keyboard_interrupt_exits_130_without_traceback(self):
        with mock.patch.object(
            pdf_link_checker, "_run", side_effect=KeyboardInterrupt
        ):
            self.assertEqual(main(["x.pdf"]), 130)

    def test_closed_stdout_exits_one_without_traceback(self):
        import subprocess
        import sys

        b = Builder()
        b.goto_page(1, 1)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "doc.pdf")
            b.save(path)
            reader, writer = os.pipe()
            os.close(reader)
            try:
                p = subprocess.run(
                    [sys.executable, pdf_link_checker.__file__, "-n", path],
                    stdout=writer,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
            finally:
                os.close(writer)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stderr, b"")


if __name__ == "__main__":
    unittest.main()
