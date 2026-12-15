# pdfanalyze

Inspect a PDF page by page and compare how graphics are stored. Runs locally with Python 3.10+.

```sh
python -m pip install -r requirements.txt
python pdfanalyze.py document.pdf
python pdfanalyze.py document.pdf --graphics-only -o graphics.txt
python pdfanalyze.py document.pdf -o full.txt
```

Omit `-o` for standard output. Report files use UTF-8 and must be new. Encrypted files may prompt for a password. Exit codes are 0 for completion, 1 for a partial report with warnings, and 2 for a fatal error. Reports can contain sensitive text and metadata.

## Comparing two graphics

Start at **GRAPHICS COMPARISON** at the end. Each raster group lists its placements. Find the corresponding page and operation number in the detailed report. For example, `p2 #18 /Figure (9 0 R) > #4 /Im1 (12 0 R)` means page 2 invokes a reusable Form XObject containing a draw of image object 12. Repeated references to 12 0 R share the same object. Inline images live directly in the content stream between BI, ID and EI.

- **Filter chain** gives decoding order. ASCII85 followed by DCT means text wrapping around JPEG. JPX indicates JPEG 2000. Flate is Deflate compression of samples, sometimes with a predictor in DecodeParms. It does not establish that the source was a PNG. A PDF may discard the original filename, container and editing history.
- **Format groups** compare embedding method, filters, color space (including ICC profile references), bits per component, mask type and decode settings. Inspect individual mask details, dimensions, interpolation and effective pixels per inch separately. SHA256 compares encoded payloads as parsed after decryption. Matching bytes can render differently with different dictionaries or graphics states.
- **IMAGE OBJECTS** inventories indirect image streams including masks, unused resources and images in other appearances. Counts can differ from placements. Inline data has no separate object.
- **VECTOR** means PDF path commands. A logo or outlined word can contain dozens of paints. Compare boxes, colors, stroke width (`w`), dash pattern (`d`) and graphics state (`gs`). S/s stroke, f/F/f* fill and B/b variants do both. The star selects even-odd filling. Segments include moves (m), lines (l), cubic curves (c, v, y), rectangles (re) and closes (h). Form XObjects can contain both paths and raster images.

## Coverage and limits

The default report includes metadata, page boxes, extracted text runs with approximate positions and sizes, font resources, graphics in stream order, and annotations with selected normal appearances. Page graphic coordinates are in points before page rotation, usually measured from the lower left. Annotation paths and PPI use local appearance space before fitting to the annotation rectangle.

This is a structural inspection, not a rendering or OCR pass. Text extraction order and coordinates can be approximate. No visibility testing, logical figure segmentation, or traversal of pattern tiles, Type 3 glyph programs and transparency mask groups. Graphics state entries are reported as operands, without fully evaluating inheritance or compositing. Shadings and clips are flagged. Large streams and complex forms can require significant memory and generate long reports.

Run the in-memory regression tests with `python -m unittest -v`.
