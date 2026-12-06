import unittest

from pdfbuild import Builder

from pdf_link_checker import BROKEN, OK, check_internal, extract_links


def check_all(builder):
    reader = builder.reader()
    return [check_internal(reader, l.dest) for l in extract_links(reader)]


class Internal(unittest.TestCase):
    def test_named_destination_in_name_tree(self):
        b = Builder(pages=2)
        b.named("section.1", 2)
        b.goto(1, "section.1")
        (r,) = check_all(b)
        self.assertEqual(r.status, OK)

    def test_named_destination_in_dests_dictionary(self):
        from pypdf.generic import NameObject

        b = Builder(pages=2)
        b.old_style_named("old", 2)
        b.goto(1, NameObject("/old"))
        (r,) = check_all(b)
        self.assertEqual(r.status, OK)

    def test_missing_named_destination(self):
        b = Builder(pages=2)
        b.named("section.1", 2)
        b.goto(1, "section.9")
        (r,) = check_all(b)
        self.assertEqual(r.status, BROKEN)
        self.assertIn("no such destination", r.detail)

    def test_missing_named_destination_without_any_names(self):
        b = Builder()
        b.direct_dest(1, "nowhere")
        (r,) = check_all(b)
        self.assertEqual(r.status, BROKEN)

    def test_explicit_destination_to_existing_page(self):
        b = Builder(pages=2)
        b.goto_page(1, 2)
        (r,) = check_all(b)
        self.assertEqual(r.status, OK)

    def test_explicit_destination_to_non_page_object(self):
        b = Builder()
        b.goto(1, b.explicit(b.dangling_ref()))
        (r,) = check_all(b)
        self.assertEqual(r.status, BROKEN)
        self.assertIn("not a page", r.detail)

    def test_named_destination_pointing_at_non_page_object(self):
        b = Builder()
        root = b.writer._root_object
        from pypdf.generic import DictionaryObject, NameObject

        root[NameObject("/Dests")] = DictionaryObject(
            {NameObject("/bad"): b.explicit(b.dangling_ref())}
        )
        b.goto(1, NameObject("/bad"))
        (r,) = check_all(b)
        self.assertEqual(r.status, BROKEN)
        self.assertIn("not a page", r.detail)

    def test_malformed_sibling_does_not_hide_good_destination(self):
        from pypdf.generic import NumberObject

        b = Builder(pages=2)
        b.tree_named(
            [("bad", NumberObject(7)), ("good", b.explicit(b.page_ref(2)))]
        )
        b.goto(1, "good")
        b.goto(1, "bad")
        good, bad = check_all(b)
        self.assertEqual((good.status, good.detail), (OK, "page 2"))
        self.assertEqual(bad.status, BROKEN)

    def test_byte_string_name(self):
        from pypdf.generic import ByteStringObject

        key = b"stra\xc3\x9fe"
        b = Builder(pages=2)
        b.tree_named([(key, b.explicit(b.page_ref(2)))])
        b.goto(1, ByteStringObject(key))
        b.goto(1, ByteStringObject(b"stra\xc3\x9fen"))
        found, missing = check_all(b)
        self.assertEqual(found.status, OK)
        self.assertEqual(missing.status, BROKEN)

    def test_name_tree_is_searched_when_dests_dictionary_exists(self):
        from pypdf.generic import NameObject

        b = Builder(pages=2)
        b.old_style_named("old", 2)
        b.tree_named([("tree", b.explicit(b.page_ref(2)))])
        b.goto(1, "tree")
        b.goto(1, NameObject("/old"))
        self.assertEqual([r.status for r in check_all(b)], [OK, OK])

    def test_name_tree_with_kids(self):
        b = Builder(pages=2)
        b.tree_named([("deep", b.explicit(b.page_ref(2)))], kids=True)
        b.goto(1, "deep")
        b.goto(1, "shallow")
        self.assertEqual([r.status for r in check_all(b)], [OK, BROKEN])

    def test_named_destination_wrapped_in_dictionary(self):
        from pypdf.generic import DictionaryObject, NameObject

        b = Builder(pages=2)
        wrapped = DictionaryObject(
            {NameObject("/D"): b.explicit(b.page_ref(2))}
        )
        b.tree_named([("wrapped", wrapped)])
        b.goto(1, "wrapped")
        (r,) = check_all(b)
        self.assertEqual((r.status, r.detail), (OK, "page 2"))

    def test_same_label_links_keep_their_own_results(self):
        # Two explicit destinations that cannot be labelled apart.
        b = Builder()
        b.goto(1, b.explicit(b.dangling_ref()))
        b.goto(1, b.explicit(b.dangling_ref()))
        reader = b.reader()
        links = extract_links(reader)
        self.assertEqual(len({l for l in links}), 2)

    def test_empty_destination_array(self):
        from pypdf.generic import ArrayObject

        b = Builder()
        b.goto(1, ArrayObject())
        b.action(1, "/GoTo")
        for r in check_all(b):
            self.assertEqual(
                (r.status, r.detail), (BROKEN, "malformed destination")
            )


if __name__ == "__main__":
    unittest.main()
