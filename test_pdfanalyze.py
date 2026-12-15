import io
import unittest
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
import pymupdf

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


def analyze(writer, folder=None):
    buf = io.BytesIO()
    writer.write(buf)
    lines = []
    code = Report(PdfReader(buf), lines.append, extract=folder).run()
    return code, "\n".join(lines)


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "my images"

    def test_combined_exports(self):
        source = self.folder.parent / "mixed.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=200, height=300)
            page.insert_text((10, 30), "Bold <A> & B", fontname="hebi", fontsize=14,
                             color=(1, 0, 0))
            page.draw_rect((10, 50, 80, 90), color=(0, 0, 1))
            buf = io.BytesIO()
            Image.new("RGB", (4, 4), "red").save(buf, "PNG")
            page.insert_image((10, 120, 50, 160), stream=buf.getvalue())
            doc.new_page()
            doc.save(str(source))
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("pdfanalyze.py")), str(source),
             "--graphics-only", "-t", str(self.folder), "--extract-vectors", str(self.folder),
             "-x", str(self.folder)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        html = (self.folder / "page-0001.html").read_text(encoding="utf-8")
        self.assertIn("<em><strong>Bold &lt;A&gt; &amp; B</strong></em>", html)
        self.assertIn("color:#ff0000", html)
        self.assertIn("14.000pt", html)
        self.assertEqual((self.folder / "page-0001.txt").read_text(), "Bold <A> & B\n")
        svg = self.folder / "page-0001.svg"
        tags = {node.tag.split("}")[-1] for node in ET.parse(svg).iter()}
        self.assertIn("path", tags)
        self.assertFalse(tags & {"text", "tspan", "image"})
        self.assertNotIn("base64", svg.read_text())
        self.assertTrue(list(self.folder.glob("image-*.png")))
        for suffix in ("html", "svg", "txt"):
            self.assertTrue((self.folder / f"page-0002.{suffix}").exists())

    def test_form_reuse_and_mask(self):
        writer = PdfWriter()
        page = writer.add_blank_page(200, 200)
        fields = dict(Subtype=Name("/Image"), Width=NumberObject(1), Height=NumberObject(1),
                      BitsPerComponent=NumberObject(8), ColorSpace=Name("/DeviceGray"))
        mask = stream(writer, b"\x78", **fields)
        image = stream(writer, b"\x80", SMask=mask, ImageMask=BooleanObject(False), **fields)
        resources = DictionaryObject({Name("/XObject"): DictionaryObject({Name("/I"): image})})
        form = stream(writer, b"/I Do", Subtype=Name("/Form"), Resources=resources,
                      BBox=ArrayObject(map(NumberObject, [0, 0, 1, 1])))
        page[Name("/Resources")] = DictionaryObject({
            Name("/XObject"): DictionaryObject({Name("/Figure"): form})})
        page[Name("/Contents")] = stream(writer, b"q 0 2 -4 0 10 5 cm /Figure Do Q /Figure Do")
        code, report = analyze(writer, self.folder)
        self.assertEqual(code, 0, report)
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        with Image.open(self.folder / f"image-{image.idnum}-0.png") as im:
            self.assertEqual(im.convert("RGBA").getpixel((0, 0)), (128, 128, 128, 120))
        self.assertIn("Extracted 2 raster files", report)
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
        code, report = analyze(writer, self.folder)
        self.assertEqual(code, 0, report)
        with Image.open(self.folder / "inline-00001.png") as im:
            self.assertEqual(im.getpixel((0, 0)), (255, 0, 0))
        self.assertIn("PAGE 2", report)
        self.assertIn("inline BI/ID/EI | /ASCIIHexDecode", report)
        self.assertIn("1 raster placements | 1 format groups | 1 vector paints", report)
        self.assertIn("0 image objects", report)

    def test_inventory_jpeg_and_existing_files(self):
        writer = PdfWriter()
        writer.add_blank_page(10, 10)
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), "blue").save(buf, "JPEG")
        stream(writer, buf.getvalue(), Subtype=Name("/Image"), Filter=Name("/DCTDecode"),
               Width=NumberObject(4), Height=NumberObject(4), BitsPerComponent=NumberObject(8),
               ColorSpace=Name("/DeviceRGB"))
        for _ in range(2):
            code, report = analyze(writer, self.folder)
            self.assertEqual(code, 0, report)
        files = list(self.folder.glob("*.jpg"))
        self.assertEqual(len(files), 2)
        for path in files:
            self.assertEqual(path.read_bytes(), buf.getvalue())


if __name__ == "__main__":
    unittest.main()
