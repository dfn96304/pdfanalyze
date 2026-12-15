# pdfanalyze

Inspect a PDF page by page and compare how graphics are stored. Runs locally with Python 3.10+.

```sh
python -m pip install -r requirements.txt
python pdfanalyze.py document.pdf
python pdfanalyze.py document.pdf --graphics-only -o graphics.txt
python pdfanalyze.py document.pdf -o full.txt
python pdfanalyze.py document.pdf --extract-images "my images"
python pdfanalyze.py document.pdf --extract-text text --extract-vectors vectors
python pdfanalyze.py document.pdf -t out/text -v out/svg -x out/images -o report.txt
```

Omit `-o` for standard output. Report files use UTF-8 and must be new. Encrypted files may prompt for a password. Exit codes are 0 for completion, 1 for a partial report with warnings, and 2 for a fatal error. Reports can contain sensitive text and metadata.

## Extracting formatted text and vector graphics

Rerun `python -m pip install -r requirements.txt` when upgrading. Text and SVG export use PyMuPDF. All three extraction switches work independently or together. They create their folders and add numeric suffixes to avoid overwriting files. The report lists each output path. `--graphics-only` only changes the report, so explicit text extraction still works.

- **`-t FOLDER` or `--extract-text FOLDER`** writes `page-0001.txt` and `page-0001.html` for each page, starting at 1. Both use UTF-8. Open the HTML in a browser or inspect its source for block and line boundaries, `<strong>`, `<em>`, `<sup>`, and spans with the PDF font name in `data-font`, size in points, color and opacity. The browser uses generic font families. Formatting is inferred from font flags. Text flows in extraction order, which can differ from reading order in tables and columns. No OCR is performed on scans or outlined lettering.
- **`-v FOLDER` or `--extract-vectors FOLDER`** writes one page-sized `page-0001.svg` per page, including empty pages. The exporter removes SVG text and raster image elements while retaining paths, groups, transforms and clipping geometry. Lettering already converted to outlines remains. Complex transparency, masks, gradients and effects that depend on removed elements may look different. Each SVG keeps the page layout without guessing which paths form an individual figure.

## Extracting raster images

Use `-x FOLDER` or `--extract-images FOLDER` with either report mode. If upgrading, rerun `python -m pip install -r requirements.txt` to install Pillow. The folder is created automatically. Existing files are preserved by adding numeric suffixes.

Each image object is saved once as `image-OBJECT-GENERATION.ext`, including separate masks and unused images. Repeated placements point to the same file in the report. Inline images are numbered in encounter order, for example `inline-00001.png`. A vector-only PDF writes zero images. Paths and whole pages are never rasterized.

Ordinary JPEG streams are copied after removing any outer encoding. Other images are exported using pypdf and Pillow, so their file extensions can differ from their PDF encodings. For unsupported images the tool saves the encoded bytes as `.bin` and issues a warning. Use the report for the original filter chain.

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
