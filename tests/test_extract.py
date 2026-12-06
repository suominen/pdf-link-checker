import unittest

from pdfbuild import Builder
from pypdf.generic import TextStringObject

from pdf_link_checker import extract_links, text_urls


def summary(links):
    return sorted((l.kind, l.target, l.page, l.source) for l in links)


class ExtractAnnotations(unittest.TestCase):
    def test_no_links(self):
        self.assertEqual(extract_links(Builder().reader()), [])

    def test_uri_links_with_page_numbers(self):
        b = Builder(pages=2)
        b.uri(1, "https://a.test/x")
        b.uri(2, "mailto:info@a.test")
        self.assertEqual(
            summary(extract_links(b.reader())),
            [
                ("uri", "https://a.test/x", 1, "annot"),
                ("uri", "mailto:info@a.test", 2, "annot"),
            ],
        )

    def test_same_uri_on_two_pages_is_two_links(self):
        b = Builder(pages=2)
        b.uri(1, "https://a.test/")
        b.uri(2, "https://a.test/")
        links = extract_links(b.reader())
        self.assertEqual([l.page for l in links], [1, 2])

    def test_uri_surrounding_whitespace_is_stripped(self):
        b = Builder()
        b.uri(1, " https://a.test/x\n")
        self.assertEqual(extract_links(b.reader())[0].target, "https://a.test/x")

    def test_goto_named(self):
        b = Builder(pages=2)
        b.named("section.1", 2)
        b.goto(1, "section.1")
        (link,) = extract_links(b.reader())
        self.assertEqual(
            (link.kind, link.target, link.page), ("internal", "section.1", 1)
        )
        self.assertEqual(link.dest, "section.1")

    def test_goto_explicit_is_labelled_with_target_page(self):
        b = Builder(pages=3)
        b.goto_page(1, 3)
        (link,) = extract_links(b.reader())
        self.assertEqual((link.kind, link.target), ("internal", "page 3"))

    def test_direct_dest_entry(self):
        b = Builder(pages=2)
        b.named("fig.1", 2)
        b.direct_dest(1, "fig.1")
        (link,) = extract_links(b.reader())
        self.assertEqual((link.kind, link.target), ("internal", "fig.1"))

    def test_other_actions_are_kept_as_unchecked(self):
        b = Builder()
        b.action(1, "/GoToR", F=TextStringObject("other.pdf"))
        b.action(1, "/Launch", F=TextStringObject("prog.exe"))
        links = extract_links(b.reader())
        self.assertEqual([l.kind for l in links], ["other", "other"])
        self.assertIn("GoToR", links[0].target)
        self.assertIn("other.pdf", links[0].target)
        self.assertIn("Launch", links[1].target)

    def test_goto_without_destination(self):
        b = Builder()
        b.action(1, "/GoTo")
        (link,) = extract_links(b.reader())
        self.assertEqual(
            (link.kind, link.target), ("internal", "malformed destination")
        )

    def test_empty_uri_is_kept(self):
        b = Builder()
        b.uri(1, "")
        (link,) = extract_links(b.reader())
        self.assertEqual((link.kind, link.target), ("uri", ""))

    def test_non_link_annotations_are_ignored(self):
        b = Builder()
        b.non_link_annotation(1)
        self.assertEqual(extract_links(b.reader()), [])


class ExtractTextUrls(unittest.TestCase):
    def targets(self, lines, uris=()):
        b = Builder()
        b.text(1, lines)
        for u in uris:
            b.uri(1, u)
        return [
            l.target for l in extract_links(b.reader()) if l.source == "text"
        ]

    def test_plain_text_url_is_found(self):
        b = Builder(pages=2)
        b.text(2, ["See https://plain.test/doc for details"])
        (link,) = extract_links(b.reader())
        self.assertEqual(
            (link.kind, link.target, link.page, link.source),
            ("uri", "https://plain.test/doc", 2, "text"),
        )

    def test_trailing_punctuation_is_trimmed(self):
        self.assertEqual(
            self.targets(
                [
                    "Read http://a.test/x.",
                    "(see https://b.test/y)",
                    "or https://c.test/z, maybe",
                ]
            ),
            ["http://a.test/x", "https://b.test/y", "https://c.test/z"],
        )

    def test_balanced_parenthesis_is_kept(self):
        self.assertEqual(
            self.targets(["https://w.test/wiki/PDF_(format) is fine"]),
            ["https://w.test/wiki/PDF_(format)"],
        )

    def test_www_without_scheme(self):
        self.assertEqual(
            self.targets(["Visit www.plain.test/info today"]),
            ["www.plain.test/info"],
        )

    def test_text_matching_annotation_is_not_duplicated(self):
        self.assertEqual(
            self.targets(["https://a.test/x"], uris=["https://a.test/x"]), []
        )

    def test_wrapped_link_text_is_prefix_of_annotation(self):
        self.assertEqual(
            self.targets(
                ["https://a.test/long/", "path/file.html"],
                uris=["https://a.test/long/path/file.html"],
            ),
            [],
        )

    def test_www_text_covered_by_https_annotation(self):
        self.assertEqual(
            self.targets(["www.a.test"], uris=["https://www.a.test/"]), []
        )

    def test_annotation_on_another_page_does_not_cover(self):
        b = Builder(pages=2)
        b.uri(1, "https://a.test/x")
        b.text(2, ["https://a.test/x"])
        links = extract_links(b.reader())
        self.assertEqual(
            sorted((l.page, l.source) for l in links),
            [(1, "annot"), (2, "text")],
        )

    def test_different_text_url_is_kept_next_to_annotation(self):
        self.assertEqual(
            self.targets(
                ["https://a.test/x and https://other.test/"],
                uris=["https://a.test/x"],
            ),
            ["https://other.test/"],
        )

    def test_typographic_trailers_are_trimmed(self):
        text = (
            "\u201chttps://a.test/a\u201d \u00abhttps://a.test/b\u00bb "
            "https://a.test/c\u00b9 https://a.test/d\u2026 "
            "https://a.test/e\u2019s https://a.test/caf\u00e9"
        )
        self.assertEqual(
            text_urls(text),
            [
                "https://a.test/a",
                "https://a.test/b",
                "https://a.test/c",
                "https://a.test/d",
                "https://a.test/e",
                "https://a.test/caf\u00e9",
            ],
        )

    def test_trailing_slash_does_not_make_text_a_separate_link(self):
        self.assertEqual(
            self.targets(["https://a.test/"], uris=["https://a.test"]), []
        )
        self.assertEqual(
            self.targets(["https://a.test/x"], uris=["https://a.test/x/"]), []
        )

    def test_annotation_match_ignores_case_of_scheme_and_host(self):
        self.assertEqual(
            self.targets(["HTTPS://A.Test/x"], uris=["https://a.test/x"]), []
        )

    def test_bare_scheme_is_not_a_url(self):
        self.assertEqual(self.targets(["write http:// first"]), [])

    def test_same_text_url_twice_on_a_page_is_one_link(self):
        self.assertEqual(
            self.targets(["https://a.test/x", "https://a.test/x"]),
            ["https://a.test/x"],
        )


if __name__ == "__main__":
    unittest.main()
