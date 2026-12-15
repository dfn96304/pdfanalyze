"""Inspect PDF page content and compare graphic encodings without exporting images."""
import argparse
import getpass
import hashlib
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

from pypdf import PdfReader
from pypdf.generic import ContentStream, IndirectObject, StreamObject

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


class Report:
    def __init__(self, reader, emit, graphics=False):
        self.reader, self.emit, self.graphics = reader, emit, graphics
        self.groups = defaultdict(list)
        self.paths = Counter()
        self.warnings = 0

    def warn(self, message):
        self.warnings += 1
        self.emit(f"  WARNING {message}")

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
            except Exception as exc:
                self.warn(f"object {n} {g}: {exc}")
        self.emit(f"{total} image objects (inline data excluded)")

    def run(self):
        r, emit = self.reader, self.emit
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
        self.inventory()
        emit("\n=== GRAPHICS COMPARISON ===")
        emit(f"{sum(map(len, self.groups.values()))} raster placements | "
             f"{len(self.groups)} format groups | {sum(self.paths.values())} vector paints")
        for n, (signature, tags) in enumerate(self.groups.items(), 1):
            emit(f"G{n} ({len(tags)}) {signature}")
            emit("  " + ", ".join(tags))
        for (page, kind, op), count in self.paths.items():
            emit(f"  {page} {kind} paint={op} x {count}")
        emit(f"Warnings: {self.warnings}")
        return int(bool(self.warnings))


def initial_state(unit):
    return dict(matrix=(unit, 0, 0, unit, 0, 0),
                fill="/DeviceGray values=[0]", stroke="/DeviceGray values=[0]", w=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--graphics-only", action="store_true", help="omit text, fonts and metadata")
    parser.add_argument("-o", "--output", type=Path, help="write a new UTF-8 report")
    args = parser.parse_args()
    try:
        with args.pdf.open("rb") as source:
            reader = PdfReader(source)
            if reader.is_encrypted and not reader.decrypt(""):
                if not reader.decrypt(getpass.getpass("PDF password: ")):
                    parser.error("incorrect password")
            if args.output:
                with args.output.open("x", encoding="utf-8") as file:
                    return Report(reader, lambda line: print(line, file=file), args.graphics_only).run()
            if hasattr(sys.stdout, "reconfigure"):
                sys.stdout.reconfigure(errors="backslashreplace")
            return Report(reader, print, args.graphics_only).run()
    except Exception as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())

