import io
import unittest

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, BooleanObject, DecodedStreamObject,
                           DictionaryObject, NameObject as Name, NumberObject)

from pdfanalyze import Report


def stream(writer, data, **fields):
    obj = DecodedStreamObject()
    obj.set_data(data)
    for k, v in fields.items():
        obj[Name("/" + k)] = v
    return writer._add_object(obj)


def analyze(writer):
    buf = io.BytesIO()
    writer.write(buf)
    lines = []
    code = Report(PdfReader(buf), lines.append).run()
    return code, "\n".join(lines)


class AnalysisTests(unittest.TestCase):
    def test_form_reuse_and_mask(self):
        writer = PdfWriter()
        page = writer.add_blank_page(200, 200)
        fields = dict(Subtype=Name("/Image"), Width=NumberObject(1), Height=NumberObject(1),
                      BitsPerComponent=NumberObject(8), ColorSpace=Name("/DeviceGray"))
        mask = stream(writer, b"\xff", **fields)
        image = stream(writer, b"\x80", SMask=mask, ImageMask=BooleanObject(False), **fields)
        resources = DictionaryObject({Name("/XObject"): DictionaryObject({Name("/I"): image})})
        form = stream(writer, b"/I Do", Subtype=Name("/Form"), Resources=resources,
                      BBox=ArrayObject(map(NumberObject, [0, 0, 1, 1])))
        page[Name("/Resources")] = DictionaryObject({
            Name("/XObject"): DictionaryObject({Name("/Figure"): form})})
        page[Name("/Contents")] = stream(writer, b"q 0 2 -4 0 10 5 cm /Figure Do Q /Figure Do")
        code, report = analyze(writer)
        self.assertEqual(code, 0, report)
        self.assertIn("2 raster placements | 1 format groups", report)
        self.assertIn("2 image objects", report)
        self.assertIn("box=[6.00, 5.00, 10.00, 7.00]", report)
        self.assertIn("effective PPI=36.0 x 18.0", report)
        self.assertIn("/DeviceGray | 8 bpc | mask=/SMask", report)
        self.assertIn("effective PPI=72.0 x 72.0", report)

    def test_inline_and_vector(self):
        writer = PdfWriter()
        page = writer.add_blank_page(90, 90)
        page[Name("/Contents")] = stream(writer, b"0 0 10 20 re f\n"
            b"BI /W 1 /H 1 /BPC 8 /CS /RGB /F /AHx ID ff0000> EI\n")
        writer.add_blank_page(90, 90)
        code, report = analyze(writer)
        self.assertEqual(code, 0, report)
        self.assertIn("PAGE 2", report)
        self.assertIn("inline BI/ID/EI | /ASCIIHexDecode", report)
        self.assertIn("1 raster placements | 1 format groups | 1 vector paints", report)
        self.assertIn("0 image objects", report)


if __name__ == "__main__":
    unittest.main()
