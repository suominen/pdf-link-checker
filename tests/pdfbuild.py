"""Build small PDF fixtures in memory for the tests."""

import io

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    TextStringObject,
)


def _name_dict(mapping):
    return DictionaryObject({NameObject(k): v for k, v in mapping.items()})


def _rect():
    return ArrayObject([FloatObject(v) for v in (10, 10, 100, 30)])


def _link(extra):
    entries = {
        "/Type": NameObject("/Annot"),
        "/Subtype": NameObject("/Link"),
        "/Rect": _rect(),
    }
    entries.update(extra)
    return _name_dict(entries)


class Builder:
    """Collects pages and annotations, then yields a PdfReader."""

    def __init__(self, pages=1):
        self.writer = PdfWriter()
        self.pages = [
            self.writer.add_blank_page(612, 792) for _ in range(pages)
        ]

    def _annotate(self, page, annot):
        target = self.pages[page - 1]
        if "/Annots" not in target:
            target[NameObject("/Annots")] = ArrayObject()
        target["/Annots"].append(self.writer._add_object(annot))

    def _action(self, page, action):
        self._annotate(page, _link({"/A": _name_dict(action)}))

    def page_ref(self, page):
        return self.pages[page - 1].indirect_reference

    def uri(self, page, uri):
        self._action(
            page, {"/S": NameObject("/URI"), "/URI": TextStringObject(uri)}
        )

    def goto(self, page, dest):
        """dest: a name (str) or an explicit destination array."""
        if type(dest) is str:  # not a NameObject, which is a str too
            dest = TextStringObject(dest)
        self._action(page, {"/S": NameObject("/GoTo"), "/D": dest})

    def goto_page(self, page, to_page):
        self.goto(page, self.explicit(self.page_ref(to_page)))

    def direct_dest(self, page, dest):
        if type(dest) is str:  # not a NameObject, which is a str too
            dest = TextStringObject(dest)
        self._annotate(page, _link({"/Dest": dest}))

    def action(self, page, kind, **entries):
        action = {"/S": NameObject(kind)}
        action.update({"/" + k: v for k, v in entries.items()})
        self._action(page, action)

    def non_link_annotation(self, page):
        self._annotate(
            page,
            _name_dict(
                {
                    "/Type": NameObject("/Annot"),
                    "/Subtype": NameObject("/Widget"),
                    "/Rect": _rect(),
                    "/A": _name_dict(
                        {
                            "/S": NameObject("/URI"),
                            "/URI": TextStringObject("https://widget.test/"),
                        }
                    ),
                }
            ),
        )

    @staticmethod
    def explicit(ref):
        return ArrayObject([ref, NameObject("/Fit")])

    def dangling_ref(self):
        """A reference to an object that is not a page."""
        return self.writer._add_object(
            _name_dict({"/Type": NameObject("/NotAPage")})
        )

    def named(self, name, page):
        """Named destination in the name tree (what hyperref writes)."""
        self.writer.add_named_destination(name, page_number=page - 1)

    def old_style_named(self, name, page):
        """Named destination in the catalog's /Dests dictionary."""
        root = self.writer._root_object
        if "/Dests" not in root:
            root[NameObject("/Dests")] = DictionaryObject()
        root["/Dests"][NameObject("/" + name)] = self.explicit(
            self.page_ref(page)
        )

    def tree_named(self, entries, kids=False):
        """Hand-built name tree from (key, value) pairs; a bytes key is
        written as a byte string.  With kids, the pairs go in a child
        node instead of the root."""
        names = ArrayObject()
        for key, value in entries:
            if isinstance(key, bytes):
                key = ByteStringObject(key)
            else:
                key = TextStringObject(key)
            names.extend([key, value])
        leaf = _name_dict({"/Names": names})
        if kids:
            leaf = _name_dict(
                {"/Kids": ArrayObject([self.writer._add_object(leaf)])}
            )
        self.writer._root_object[NameObject("/Names")] = _name_dict(
            {"/Dests": leaf}
        )

    def text(self, page, lines):
        target = self.pages[page - 1]
        font = _name_dict(
            {
                "/Type": NameObject("/Font"),
                "/Subtype": NameObject("/Type1"),
                "/BaseFont": NameObject("/Helvetica"),
            }
        )
        target[NameObject("/Resources")] = _name_dict(
            {"/Font": _name_dict({"/F1": font})}
        )
        ops = ["BT", "/F1 10 Tf", "72 720 Td"]
        for line in lines:
            escaped = (
                line.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            ops.append("(%s) Tj" % escaped)
            ops.append("0 -14 Td")
        ops.append("ET")
        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1"))
        target[NameObject("/Contents")] = self.writer._add_object(stream)

    def encrypt(self, user_password):
        self.writer.encrypt(user_password, "owner", algorithm="RC4-128")

    def data(self):
        buf = io.BytesIO()
        self.writer.write(buf)
        return buf.getvalue()

    def reader(self):
        return PdfReader(io.BytesIO(self.data()))

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.data())
