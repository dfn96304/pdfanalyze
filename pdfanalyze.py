"""Inspect PDF pages, compare graphic encodings and optionally export text, images and SVGs."""
import argparse
import getpass
import hashlib
import math
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import ExitStack
from html import escape
from pathlib import Path

from pypdf import PageObject, PdfReader
from pypdf.generic import (ArrayObject, ContentStream, DictionaryObject, IndirectObject,
                           NameObject, StreamObject)

IDENTITY = (1, 0, 0, 1, 0, 0)


def resolved(obj, key, default=None):
    return obj[key] if key in obj else default


CODECS = {
    "/DCTDecode": "JPEG", "/JPXDecode": "JPEG 2000", "/FlateDecode": "Deflate",
    "/CCITTFaxDecode": "CCITT fax", "/JBIG2Decode": "JBIG2",
    "/LZWDecode": "LZW", "/RunLengthDecode": "run length",
    "/ASCII85Decode": "ASCII85", "/ASCIIHexDecode": "ASCII hex",
}
ALIASES = dict(zip("DCT Fl CCF LZW RL A85 AHx".split(),
                   "DCTDecode FlateDecode CCITTFaxDecode LZWDecode RunLengthDecode ASCII85Decode ASCIIHexDecode".split()))


def ref(obj):
    r = obj if isinstance(obj, IndirectObject) else getattr(obj, "indirect_reference", None)
    return f"{r.idnum} {r.generation} R" if r else "direct"


def describe(value, depth=0):
    if depth > 5:
        return "..."
    if isinstance(value, (StreamObject, IndirectObject)):
        return ref(value)
    if isinstance(value, dict):
        return " ".join(f"{k}={describe(v, depth+1)}" for k, v in sorted(value.items())) or "{}"
    if isinstance(value, (list, tuple)):
        return "[" + " ".join(describe(v, depth+1) for v in value) + "]"
    if isinstance(value, bytes):
        return f"{len(value)} bytes, SHA256={hashlib.sha256(value).hexdigest()}"
    return str(value)


def filters(obj):
    names = obj.get("/Filter", obj.get("/F", []))
    if isinstance(names, IndirectObject):
        names = names.get_object()
    chain = []
    for name in names if isinstance(names, list) else [names]:
        name = "/" + ALIASES.get(str(name)[1:], str(name)[1:])
        chain.append(f"{name} ({CODECS.get(name, 'other')})")
    return " -> ".join(chain) or "unfiltered"


def point(matrix, x, y):
    a, b, c, d, e, f = matrix
    return a*x + c*y + e, b*x + d*y + f


def concat(parent, local):
    a, b, c, d, _, _ = parent
    x, y, u, v, tx, ty = local
    return (a*x+c*y, b*x+d*y, a*u+c*v, b*u+d*v, *point(parent, tx, ty))


def bounds(points):
    if not points:
        return "unknown"
    xs, ys = zip(*points)
    return f"[{min(xs):.2f}, {min(ys):.2f}, {max(xs):.2f}, {max(ys):.2f}]"


def color_space(name, resources):
    spaces = resolved(resources, "/ColorSpace", {})
    if name is None:
        return "unspecified"
    if isinstance(name, str) and name in spaces:
        name = spaces[name]
    if isinstance(name, list) and name[0] == "/ICCBased":
        profile = name[1].get_object()
        return f"ICCBased {ref(profile)} N={profile.get('/N')} alternate={profile.get('/Alternate')}"
    return {"/G": "/DeviceGray", "/RGB": "/DeviceRGB", "/CMYK": "/DeviceCMYK"}.get(
        str(name), describe(name))


def image_info(obj, resources, matrix, inline=None):
    def field(key, short, default=None):
        return resolved(obj, "/"+key, resolved(obj, "/"+short, default))

    w, h = field("Width", "W"), field("Height", "H")
    stencil = field("ImageMask", "IM", False) == True
    cs = "stencil" if stencil else color_space(field("ColorSpace", "CS"), resources)
    bits = field("BitsPerComponent", "BPC", 1 if stencil else "unspecified")
    masks = []
    details = []
    for key in ("/SMask", "/Mask"):
        if key in obj:
            mask = obj[key]
            if isinstance(mask, StreamObject):
                masks.append(key)
                details.append(f"{key} {ref(mask)} {mask.get('/Width')}x{mask.get('/Height')} "
                               f"{filters(mask)} {mask.get('/BitsPerComponent')} bpc "
                               f"{color_space(mask.get('/ColorSpace'), resources)}")
            else:
                masks.append(f"{key}={describe(mask)}")
    if "/SMaskInData" in obj:
        masks.append(f"SMaskInData={obj['/SMaskInData']}")
    method = "inline BI/ID/EI" if inline is not None else "Image XObject"
    signature = (f"{method} | {filters(obj)} | {cs} | {bits} bpc | "
                 f"mask={','.join(masks) or 'none'} | "
                 f"DecodeParms={describe(field('DecodeParms', 'DP', '-'))} | "
                 f"Decode={describe(field('Decode', 'D', 'default'))}")
    # pypdf 6 exposes decoded bytes via get_data(), encoded bytes via _data.
    raw = inline if inline is not None else obj._data
    a, b, c, d, _, _ = matrix
    sx, sy = math.hypot(a, b), math.hypot(c, d)
    dpi = f"{72*w/sx:.1f} x {72*h/sy:.1f}" if w and h and sx and sy else "unknown"
    box = bounds(point(matrix, x, y) for x in (0, 1) for y in (0, 1))
    details.extend([f"{w}x{h} px | box={box} | effective PPI={dpi} | matrix={describe(matrix)}",
                    f"interpolate={field('Interpolate', 'I', False)} | {len(raw)} encoded bytes "
                    f"| SHA256={hashlib.sha256(raw).hexdigest()}"])
    return signature, details


def fonts(resources, emit):
    for name, entry in resolved(resources, "/Font", {}).items():
        font = entry.get_object()
        face = font
        if "/DescendantFonts" in font:
            face = font["/DescendantFonts"][0].get_object()
        descriptor = resolved(face, "/FontDescriptor", {})
        files = [f"{k} {ref(descriptor[k])}" for k in ("/FontFile", "/FontFile2", "/FontFile3")
                 if k in descriptor]
        emit(f"  {name} ({ref(font)}) {font.get('/BaseFont')} {font.get('/Subtype')} "
             f"encoding={describe(font.get('/Encoding', 'default'))} "
             f"ToUnicode={'/ToUnicode' in font} embedded={', '.join(files) or 'no font file'}")


COLORS = {'g': '/DeviceGray', 'rg': '/DeviceRGB', 'k': '/DeviceCMYK'}


def image_file(obj, resources, inline):
    """Normalize inline abbreviations and decode a single image in its resource scope."""
    data = dict(obj)
    if inline is not None:
        keys = {"/W": "/Width", "/H": "/Height", "/BPC": "/BitsPerComponent",
                "/CS": "/ColorSpace", "/F": "/Filter", "/D": "/Decode",
                "/DP": "/DecodeParms", "/IM": "/ImageMask", "/I": "/Interpolate"}
        data = {NameObject(keys.get(k, k)): v for k, v in data.items()}
        if "/Filter" in data:
            def expand(name):
                return NameObject("/" + ALIASES.get(name[1:], name[1:]))
            names = data["/Filter"]
            data["/Filter"] = (ArrayObject(map(expand, names)) if isinstance(names, list)
                               else expand(names))
    data["__streamdata__"] = obj._data if inline is None else inline
    image = StreamObject.initialize_from_dictionary(data)
    image.indirect_reference = getattr(obj, "indirect_reference", None)
    image[NameObject("/Subtype")] = NameObject("/Image")
    cs = resolved(image, "/ColorSpace")
    if isinstance(cs, str):
        names = {"/G": "/DeviceGray", "/RGB": "/DeviceRGB", "/CMYK": "/DeviceCMYK"}
        spaces = resolved(resources, "/ColorSpace", {})
        image[NameObject("/ColorSpace")] = resolved(spaces, cs, NameObject(names.get(cs, cs)))

    # Keep ordinary JPEG bytes intact instead of re-encoding a lossy image.
    chain = resolved(image, "/Filter")
    last = chain[-1] if isinstance(chain, list) and chain else chain
    if last == "/DCTDecode" and not image.keys() & {"/SMask", "/Mask", "/Decode"}:
        return ".jpg", image.get_data()

    # Use the same public decoder for page, nested Form and inventory-only images.
    page = PageObject.create_blank_page(width=1, height=1)
    page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/I"): image})
    result = page.images["/I"]
    return Path(result.name).suffix, result.data


def save_new(folder, stem, suffix, payload):
    folder.mkdir(parents=True, exist_ok=True)
    version = 1
    while True:
        name = stem if version == 1 else f"{stem}-{version}"
        path = folder / (name + suffix)
        try:
            with path.open("xb") as file:
                file.write(payload)
            return path
        except FileExistsError:
            version += 1


def formatted_span(span):
    import pymupdf as pdf

    flags = span["flags"]
    text = escape(span["text"], quote=False)
    for flag, tag in ((pdf.TEXT_FONT_BOLD, "strong"), (pdf.TEXT_FONT_ITALIC, "em"),
                      (pdf.TEXT_FONT_SUPERSCRIPT, "sup")):
        if flags & flag:
            text = f"<{tag}>{text}</{tag}>"
    # Keep PDF font names as data, never inject them into a CSS expression.
    font = escape(span["font"], quote=True)
    family = "monospace" if flags & pdf.TEXT_FONT_MONOSPACED else (
        "serif" if flags & pdf.TEXT_FONT_SERIFED else "sans-serif")
    style = (f"font-family:{family};font-size:{span['size']:.3f}pt;"
             f"color:#{span['color']:06x};opacity:{span.get('alpha', 255)/255:.3f}")
    return f'<span data-font="{font}" style="{style}">{text}</span>'


def page_text(page):
    import pymupdf as pdf

    blocks = page.get_text("dict", flags=pdf.TEXTFLAGS_TEXT)["blocks"]
    html = ['<!doctype html><meta charset="utf-8">',
            f'<title>Page {page.number + 1}</title>',
            '<style>body{margin:2rem}p{white-space:pre-wrap}sup{font-size:inherit}</style>']
    plain = []
    for block in blocks:
        if block["type"] != 0:
            continue
        lines = []
        for line in block["lines"]:
            lines.append("".join(formatted_span(s) for s in line["spans"]))
            plain.append("".join(s["text"] for s in line["spans"]))
        html.append('<p dir="auto">' + "<br>".join(lines) + "</p>")
    return "\n".join(html), "".join(line + "\n" for line in plain)


def vector_svg(page):
    # Ask MuPDF to keep glyphs as text so we can remove them without
    # guessing which arbitrary paths represent lettering.
    ns = "http://www.w3.org/2000/svg"
    ET.register_namespace("", ns)
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    root = ET.fromstring(page.get_svg_image(text_as_path=False))
    removed = set()
    for parent in root.iter():
        for child in list(parent):
            if child.tag in {f"{{{ns}}}text", f"{{{ns}}}image"}:
                if "id" in child.attrib:
                    removed.add("#" + child.attrib["id"])
                parent.remove(child)
    for parent in root.iter():
        for child in list(parent):
            href = child.get("{http://www.w3.org/1999/xlink}href", child.get("href"))
            if href in removed:
                parent.remove(child)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


class Report:
    def __init__(self, reader, emit, graphics=False, extract=None):
        self.reader, self.emit, self.graphics = reader, emit, graphics
        self.extract = extract
        self.saved = {}
        self.inline_count = 0
        self.groups = defaultdict(list)
        self.paths = Counter()
        self.warnings = 0

    def warn(self, message):
        self.warnings += 1
        self.emit(f"  WARNING {message}")

    def export(self, obj, resources, tag, inline=None):
        if self.extract is None:
            return
        if inline is not None:
            self.inline_count += 1
            stem = f"inline-{self.inline_count:05d}"
        else:
            stem = "image-" + ref(obj).removesuffix(" R").replace(" ", "-")
        if stem not in self.saved:
            try:
                suffix, payload = image_file(obj, resources, inline)
                if not suffix or not payload:
                    raise ValueError("no image data returned")
            except Exception as exc:
                self.warn(f"{tag} could not decode image ({exc}), saving encoded stream")
                suffix, payload = ".bin", obj._data if inline is None else inline
            self.saved[stem] = save_new(self.extract, stem, suffix, payload)
        self.emit(f"      Extracted: {self.saved[stem]}")

    def walk(self, stream, resources, location, state, ancestors=()):
        emit = self.emit
        for key, item in resolved(resources, "/ExtGState", {}).items():
            emit(f"  Graphics state {key}: {describe(item.get_object())}")
        if not self.graphics:
            fonts(resources, emit)
        stack, points, segments = [], [], Counter()
        for index, (args, operator) in enumerate(stream.operations, 1):
            op = operator.decode("latin1")
            tag = f"{location} #{index}"
            low = op.lower()
            matrix = state["matrix"]
            try:
                if op == "q":
                    stack.append(state.copy())
                elif op == "Q":
                    state = stack.pop()
                elif op == "cm":
                    state["matrix"] = concat(matrix, args)
                elif op in ("w", "d", "gs", "J", "j"):
                    state[op] = describe(args)
                elif low in ("cs", "sc", "scn", *COLORS):
                    key = "stroke" if op.isupper() else "fill"
                    if low == "cs":
                        state[key] = color_space(args[0], resources)
                    else:
                        cs = COLORS.get(low, state[key].split(" values=")[0])
                        state[key] = cs + " values=" + describe(args)
                elif op in ("m", "l", "c", "v", "y", "h", "re"):
                    segments[op] += 1
                    if op == "re":
                        x, y, w, h = args
                        points.extend(point(matrix, i, j) for i in (x, x+w) for j in (y, y+h))
                    else:
                        points.extend(point(matrix, x, y) for x, y in zip(args[::2], args[1::2]))
                elif op in ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"):
                    if op != "n":
                        kind = "curved" if segments.keys() & {"c", "v", "y"} else (
                            "rectangle" if "re" in segments else "straight")
                        self.paths[location.split()[0], kind, op] += 1
                        style = " ".join(f"{k}={v}" for k, v in state.items() if k != "matrix")
                        emit(f"  {tag} VECTOR {kind} paint={op} box={bounds(points)} "
                             f"segments={dict(segments)} {style}")
                    points.clear()
                    segments.clear()
                elif op in ("W", "W*", "sh"):
                    emit(f"  {tag} {'shading' if op == 'sh' else 'clip'} {op} {describe(args)} "
                         f"box={bounds(points)}")
                elif op in ("Do", "INLINE IMAGE"):
                    inline = op == "INLINE IMAGE"
                    obj = args["settings"] if inline else resources["/XObject"][args[0]]
                    if not inline:
                        tag += f" {args[0]} ({ref(obj)})"
                    if not inline and obj.get("/Subtype") == "/Form":
                        transform = resolved(obj, "/Matrix", IDENTITY)
                        emit(f"  {tag} FORM bbox={obj.get('/BBox')} matrix={transform} {filters(obj)}")
                        if id(obj) in ancestors or len(ancestors) >= 48:
                            self.warn(f"{tag} recursive or deeply nested Form")
                            continue
                        child = dict(state, matrix=concat(matrix, transform))
                        self.walk(ContentStream(obj, self.reader), resolved(obj, "/Resources", resources),
                                  tag + " >", child, ancestors + (id(obj),))
                    elif inline or obj.get("/Subtype") == "/Image":
                        signature, details = image_info(obj, resources, matrix,
                                                        args["data"] if inline else None)
                        self.groups[signature].append(tag)
                        emit(f"  {tag} IMAGE {signature}")
                        for line in details:
                            emit("      " + line)
                        self.export(obj, resources, tag, args["data"] if inline else None)
                    else:
                        self.warn(f"{tag} unsupported XObject")
            except Exception as exc:
                self.warn(f"{tag} {op}: {exc}")

    def annotations(self, page, number):
        entries = resolved(page, "/Annots", [])
        self.emit(f"Annotations: {len(entries)}")
        for entry in entries:
            try:
                obj = entry.get_object()
                tag = f"p{number}/annotation {ref(obj)}"
                normal = resolved(resolved(obj, "/AP", {}), "/N")
                if normal is not None and not isinstance(normal, StreamObject):
                    normal = resolved(normal, obj.get("/AS"))
                self.emit(f"  {tag} {obj.get('/Subtype')} rect={obj.get('/Rect')} "
                          f"normal appearance={ref(normal) if normal is not None else 'unavailable'}")
                if isinstance(normal, StreamObject):
                    self.walk(ContentStream(normal, self.reader), resolved(normal, "/Resources", {}),
                              tag + " >", initial_state(1))
            except Exception as exc:
                self.warn(f"annotation {ref(entry)}: {exc}")

    def inventory(self):
        self.emit("\n=== IMAGE OBJECTS (including masks and unused resources) ===")
        reader = self.reader
        ids = {(n, g) for g, items in reader.xref.items() if g != 65535 for n in items
               if n and not reader.xref_free_entry.get(g, {}).get(n)}
        ids.update((n, 0) for n in reader.xref_objStm)
        total = 0
        for n, g in sorted(ids):
            try:
                obj = reader.get_object(IndirectObject(n, g, reader))
                if isinstance(obj, StreamObject) and obj.get("/Subtype") == "/Image":
                    total += 1
                    self.emit(f"  {ref(obj)} {filters(obj)} {describe(dict(obj))}")
                    self.export(obj, {}, ref(obj))
            except Exception as exc:
                self.warn(f"object {n} {g}: {exc}")
        self.emit(f"{total} image objects (inline data excluded)")

    def export_page(self, doc, number, text_folder, vector_folder):
        stem = f"page-{number:04d}"
        if text_folder is not None:
            try:
                html, plain = page_text(doc[number - 1])
                for suffix, content in ((".html", html), (".txt", plain)):
                    path = save_new(text_folder, stem, suffix, content.encode("utf-8"))
                    self.emit(f"  Extracted text: {path}")
            except Exception as exc:
                self.warn(f"page {number} text export: {exc}")
        if vector_folder is not None:
            try:
                svg = vector_svg(doc[number - 1])
                path = save_new(vector_folder, stem, ".svg", svg)
                self.emit(f"  Extracted vectors: {path}")
            except Exception as exc:
                self.warn(f"page {number} SVG export: {exc}")

    def run(self, doc=None, text_folder=None, vector_folder=None):
        r, emit = self.reader, self.emit
        if self.extract is not None:
            self.extract.mkdir(parents=True, exist_ok=True)
        emit(f"{r.pdf_header} | {len(r.pages)} pages | encrypted={r.is_encrypted}")
        emit("Graphic boxes: unrotated points [left, bottom, right, top], before clipping.")
        emit("Annotation graphics use local appearance coordinates. Text uses PDF user units.")
        emit("Vector boxes include control points, exclude stroke width. # = stream operation.")
        if not self.graphics:
            for k, v in (r.metadata or {}).items():
                emit(f"{k}: {v}")
        for i, page in enumerate(r.pages, 1):
            emit(f"\n=== PAGE {i} ({ref(page)}) | media={list(page.mediabox)} "
                 f"crop={list(page.cropbox)} rotation={page.rotation} unit={page.user_unit} ===")
            if not self.graphics:
                def span(text, cm, tm, font, size):
                    if text.strip():
                        transform = concat(cm, tm)
                        scale = math.hypot(*transform[2:4])
                        emit(f"  {(font or {}).get('/BaseFont', '?')} {size*scale:.2f} units "
                             f"at ({transform[4]:.1f}, {transform[5]:.1f}) {text!r}")
                emit("TEXT AND TYPE")
                try:
                    page.extract_text(visitor_text=span)
                except Exception as exc:
                    self.warn(f"text extraction: {exc}")
                emit("Fonts and graphics")
            try:
                stream = page.get_contents()
                if stream is not None:
                    self.walk(stream, resolved(page, "/Resources", {}), f"p{i}", initial_state(page.user_unit))
            except Exception as exc:
                self.warn(f"page {i}: {exc}")
            self.annotations(page, i)
            if doc is not None:
                self.export_page(doc, i, text_folder, vector_folder)
        self.inventory()
        emit("\n=== GRAPHICS COMPARISON ===")
        emit(f"{sum(map(len, self.groups.values()))} raster placements | "
             f"{len(self.groups)} format groups | {sum(self.paths.values())} vector paints")
        for n, (signature, tags) in enumerate(self.groups.items(), 1):
            emit(f"G{n} ({len(tags)}) {signature}")
            emit("  " + ", ".join(tags))
        for (page, kind, op), count in self.paths.items():
            emit(f"  {page} {kind} paint={op} x {count}")
        if self.extract is not None:
            emit(f"Extracted {len(self.saved)} raster files to {self.extract}")
        emit(f"Warnings: {self.warnings}")
        return int(bool(self.warnings))


def initial_state(unit):
    return dict(matrix=(unit, 0, 0, unit, 0, 0),
                fill="/DeviceGray values=[0]", stroke="/DeviceGray values=[0]", w=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--graphics-only", action="store_true", help="omit text, fonts and metadata")
    parser.add_argument("-x", "--extract-images", type=Path, metavar="FOLDER",
                        help="save embedded raster images and masks to FOLDER")
    parser.add_argument("-t", "--extract-text", type=Path, metavar="FOLDER",
                        help="save formatted HTML and plain UTF-8 text per page")
    parser.add_argument("-v", "--extract-vectors", type=Path, metavar="FOLDER",
                        help="save a vector-only SVG per page")
    parser.add_argument("-o", "--output", type=Path, help="write a new UTF-8 report")
    args = parser.parse_args()
    try:
        with ExitStack() as stack:
            source = stack.enter_context(args.pdf.open("rb"))
            reader = PdfReader(source)
            password = ""
            if reader.is_encrypted and not reader.decrypt(""):
                password = getpass.getpass("PDF password: ")
                if not reader.decrypt(password):
                    parser.error("incorrect password")
            doc = None
            if args.extract_text or args.extract_vectors:
                try:
                    import pymupdf
                except ImportError:
                    parser.error("Install PyMuPDF with python -m pip install -r requirements.txt")
                doc = stack.enter_context(pymupdf.open(str(args.pdf)))
                if doc.needs_pass and not doc.authenticate(password):
                    parser.error("could not unlock PDF for export")
            output = sys.stdout
            if args.output:
                output = stack.enter_context(args.output.open("x", encoding="utf-8"))
            elif hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="backslashreplace")
            report = Report(reader, lambda line: print(line, file=output), args.graphics_only,
                            args.extract_images)
            return report.run(doc, args.extract_text, args.extract_vectors)
    except Exception as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())

