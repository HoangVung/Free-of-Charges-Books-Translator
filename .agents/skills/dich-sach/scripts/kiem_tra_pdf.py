"""Read-only comparison of a merged Vietnamese PDF with its approved single pages."""
import argparse
import csv
import hashlib
import json
import sys
import unicodedata
from pathlib import Path

import pymupdf as pdf


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_pdf(doc, expected=None):
    if not doc.is_pdf or doc.needs_pass or doc.is_repaired or not len(doc):
        raise ValueError(f"Cannot verify PDF: {doc.name}")
    if expected is not None and len(doc) != expected:
        raise ValueError(f"{doc.name}: expected {expected} pages, found {len(doc)}")


def check_png(folder, row):
    from PIL import Image

    name = row["vietnamese"]
    path = folder / name
    if not name or path.name != name or path.resolve().parent != folder.resolve():
        raise ValueError(f"Invalid PNG name: {name!r}")
    if sha256(path) != row["vietnamese_sha256"].lower():
        raise ValueError(f"PNG checksum mismatch: {name}")
    with Image.open(path) as image:
        if image.format != "PNG":
            raise ValueError(f"Expected PNG: {name}")
        image.verify()


def read_rows(path, numbers):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if [int(r["page"]) for r in rows] != list(numbers):
        raise ValueError("CSV page numbers must match the requested range in order")
    for key in ("source", "vietnamese"):
        if len({r[key].strip().casefold() for r in rows if r[key].strip()}) != len(rows):
            raise ValueError(f"Missing or duplicate name in CSV column {key}")
    return rows


def compare(part, page):
    if part.rect != page.rect or part.rotation != page.rotation:
        raise ValueError("Page dimensions or rotation changed")
    a, b = (unicodedata.normalize("NFC", p.get_text()) for p in (part, page))
    if a != b:
        raise ValueError("Text mismatch")
    zoom = min(1.0, 2400 / max(part.rect.width, part.rect.height))
    matrix = pdf.Matrix(zoom, zoom)
    if part.get_pixmap(matrix=matrix, annots=False).digest != page.get_pixmap(
        matrix=matrix, annots=False
    ).digest:
        raise ValueError("Rendered page mismatch")
    return bool(b.strip())


def verify(args):
    if args.source:
        with pdf.open(args.source) as source:
            check_pdf(source)
            count = len(source)
    else:
        count = args.count
    end = count if args.last is None else args.last
    if not 1 <= args.first <= end <= count:
        raise ValueError(f"Invalid source page range {args.first}..{end} for {count} pages")
    numbers = range(args.first, end + 1)
    rows = read_rows(args.manifest, numbers) if args.manifest else None
    links = text_pages = 0
    with pdf.open(args.final) as doc:
        check_pdf(doc, len(numbers))
        toc = doc.get_toc(simple=False)
        for item in toc:
            if item[3].get("kind") == pdf.LINK_GOTO and not 1 <= item[2] <= len(doc):
                raise ValueError(f"Invalid bookmark destination: {item[1]}")
        for index, n in enumerate(numbers):
            try:
                page = doc[index]
                with pdf.open(args.parts / f"{n:04d}.pdf") as part:
                    check_pdf(part, 1)
                    text_pages += compare(part[0], page)
                for link in page.get_links():
                    if link["kind"] == pdf.LINK_GOTO:
                        if not 0 <= link.get("page", -1) < len(doc):
                            raise ValueError("Invalid internal link destination")
                        links += 1
                if rows is not None:
                    check_png(args.images, rows[index])
            except Exception as error:
                raise ValueError(f"Source page {n}, output page {index + 1}: {error}") from error
            if (index + 1) % 100 == 0:
                print(f"Checked {index + 1}/{len(numbers)}", file=sys.stderr, flush=True)
                pdf.TOOLS.store_shrink(80)
    return dict(first=args.first, last=end, source_pages=count, checked_pages=len(numbers),
                pages_with_text=text_pages, bookmarks=len(toc), internal_links=links,
                checked_pngs=len(numbers) if rows is not None else 0,
                sha256=sha256(args.final), source_sha256=sha256(args.source) if args.source else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("final", type=Path, help="Merged PDF to verify")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path, help="Original PDF")
    source.add_argument("--count", type=int, help="Total number of original images for image input")
    parser.add_argument("--parts", required=True, type=Path, help="Folder of 0001.pdf, 0002.pdf, ...")
    parser.add_argument("--first", type=int, default=1, help="First original page (1-based)")
    parser.add_argument("--last", type=int, help="Last original page (inclusive)")
    parser.add_argument("--manifest", type=Path, help="CSV for the given range, requires --images")
    parser.add_argument("--images", type=Path, help="Vietnamese PNG folder, requires --manifest")
    args = parser.parse_args()
    if bool(args.images) != bool(args.manifest):
        parser.error("--images and --manifest must be provided together")
    try:
        print(json.dumps(verify(args), ensure_ascii=True))
    except Exception as error:
        parser.exit(1, f"Verification failed: {error}\n")


if __name__ == "__main__":
    main()
