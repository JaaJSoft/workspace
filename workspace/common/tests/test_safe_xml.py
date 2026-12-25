from django.test import SimpleTestCase

from workspace.common.safe_xml import DtdRefused, XmlRefused, parse_xml

DTD = '<!DOCTYPE x [<!ENTITY a "expanded">]><x>&a;</x>'


class ParseXmlTests(SimpleTestCase):
    def test_reads_a_document(self):
        self.assertEqual(parse_xml(b"<x><y>z</y></x>").findtext("y"), "z")

    def test_refuses_a_dtd_whatever_the_encoding(self):
        for encoding in ("utf-8", "utf-16", "utf-16-le", "utf-16-be"):
            declared = encoding.removesuffix("-le").removesuffix("-be")
            document = f'<?xml version="1.0" encoding="{declared}"?>{DTD}'
            with self.subTest(encoding=encoding), self.assertRaises(DtdRefused):
                parse_xml(document.encode(encoding))

    def test_accepts_a_document_that_quotes_one(self):
        root = parse_xml(b"<x><![CDATA[<!DOCTYPE html>]]></x>")
        self.assertEqual(root.text, "<!DOCTYPE html>")

    def test_refuses_what_is_no_xml(self):
        for data in (
            b"",
            b"<x",
            b"plain",
            b'<?xml version="1.0" encoding="no-such"?><x/>',
        ):
            with self.subTest(data=data), self.assertRaises(XmlRefused):
                parse_xml(data)
