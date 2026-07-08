#!/usr/bin/env python3
"""Rendert die in einem Fach referenzierten PDF-Seiten als Vorschaubilder.

Die Knoten eines Fachs kennen ihre Seitenreferenzen (pdf + Seite). Dieses
Skript rendert genau diese Seiten als PNG nach data/assets/<fach>/ und legt
eine index.json an, ueber die das Frontend die Bilder den Quellen zuordnet.
Es braucht keine KI und keine API - alles laeuft lokal ueber PyMuPDF.

    python render_pages.py <fach-id>            # z.B. render_pages.py energietechnik
    python render_pages.py data/graph.json      # oder direkt die Datei
    python render_pages.py <fach-id> --force    # Bilder neu rendern

Die PDFs werden in --pdf-dir (Default: pdfs/) gesucht. Nach neuen Importen
oder geaenderten Seitenreferenzen einfach erneut ausfuehren.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import fitz  # PyMuPDF

from extract import slugify

log = logging.getLogger("render")


def resolve_pdfs(source_name: str, pdf_dir: Path) -> list[Path]:
    """Findet die PDF-Datei(en) zu einem Quellen-String.

    Exakter Dateiname gewinnt. Faellt das aus, werden alle PDFs aus pdf_dir
    gefunden, deren Name im Quellen-String vorkommt - das faengt kombinierte
    Angaben wie "a.pdf & b.pdf" ab.
    """
    exact = pdf_dir / source_name
    if exact.is_file():
        return [exact]
    return [f for f in sorted(pdf_dir.glob("*.pdf"))
            if f.name.lower() in source_name.lower()]


def open_pdf(path: Path, cache: dict, warnings: set[str]) -> "fitz.Document | None":
    if path in cache:
        return cache[path]
    try:
        doc = fitz.open(path)
        if doc.needs_pass and not doc.authenticate(""):
            warnings.add(f"{path.name}: verschluesselt, uebersprungen")
            doc = None
    except Exception as exc:
        warnings.add(f"{path.name}: nicht lesbar ({exc})")
        doc = None
    cache[path] = doc
    return doc


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Referenzierte PDF-Seiten als Bilder rendern")
    parser.add_argument("fach", help="Fach-ID (liest data/<id>.json) oder Pfad zu einer Graph-JSON")
    parser.add_argument("--pdf-dir", default="pdfs", help="Ordner mit den Quell-PDFs (Default: pdfs)")
    parser.add_argument("--zoom", type=float, default=2.0, help="Renderaufloesung (Default: 2.0)")
    parser.add_argument("--force", action="store_true", help="vorhandene Bilder neu rendern")
    args = parser.parse_args()

    path = Path(args.fach)
    if path.suffix != ".json":
        path = Path("data") / f"{args.fach}.json"
    if not path.is_file():
        log.error("Nicht gefunden: %s", path)
        return 1
    try:
        graph = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        log.error("%s ist keine gueltige JSON-Datei: %s", path, exc.msg)
        return 1

    fach_id = path.stem
    pdf_dir = Path(args.pdf_dir)
    out_dir = Path("data") / "assets" / fach_id
    out_dir.mkdir(parents=True, exist_ok=True)

    refs = sorted({
        (s["pdf"], s["page"])
        for n in graph.get("nodes", [])
        for s in n.get("sources", []) or []
        if isinstance(s, dict) and s.get("page", 0) > 0 and isinstance(s.get("pdf"), str)
    })
    if not refs:
        log.warning("Keine Seitenreferenzen in %s - nichts zu rendern.", path.name)
        return 0

    cache: dict = {}
    warnings: set[str] = set()
    index: dict[str, list[str]] = {}
    rendered = reused = 0

    for source_name, page in refs:
        pdf_files = resolve_pdfs(source_name, pdf_dir)
        if not pdf_files:
            warnings.add(f"'{source_name}' nicht in {pdf_dir}/ gefunden")
            continue
        files = []
        for pdf_path in pdf_files:
            doc = open_pdf(pdf_path, cache, warnings)
            if doc is None:
                continue
            if page > doc.page_count:
                warnings.add(f"{pdf_path.name}: Seite {page} existiert nicht "
                             f"(nur {doc.page_count} Seiten)")
                continue
            fname = f"{slugify(pdf_path.stem)}_p{page}.png"
            fpath = out_dir / fname
            if args.force or not fpath.is_file():
                try:
                    pix = doc[page - 1].get_pixmap(matrix=fitz.Matrix(args.zoom, args.zoom))
                    pix.save(fpath)
                    rendered += 1
                except Exception as exc:
                    warnings.add(f"{pdf_path.name} S.{page}: Rendern fehlgeschlagen ({exc})")
                    continue
            else:
                reused += 1
            files.append(fname)
        if files:
            index[f"{source_name}|{page}"] = files

    (out_dir / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")

    log.info("Fertig: %d Seiten gerendert, %d bereits vorhanden -> %s",
             rendered, reused, out_dir)
    for w in sorted(warnings):
        log.warning("Hinweis: %s", w)
    if not index:
        log.warning("Keine Bilder erzeugt. Liegen die referenzierten PDFs in %s/?", pdf_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
