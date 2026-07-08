#!/usr/bin/env python3
"""Importiert eine per KI-Chat (oder von Hand) erstellte graph_data.json.

Alternative zum API-Weg: Vorlesungstext in einen beliebigen KI-Chat kopieren
(Promptvorlage: prompt_vorlage.md), die gelieferte JSON als graph_data.json
speichern und importieren:

    python import_graph.py graph_data.json
    python server.py

Das Schema ist in graph_data.schema.json definiert. Der Importer validiert
die Datei, meldet alle Probleme gesammelt und konvertiert nach data/graph.json.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from extract import TRANSFER_TEMPLATES, ConceptStore, build_graph_json, slugify

log = logging.getLogger("import")

VALID_CATEGORIES = {"Themenfeld", "Begriff", "Methode", "Theorie", "Person", "Formel", "Sonstiges"}


def validate(data: object) -> list[str]:
    """Prueft die Struktur und liefert ALLE Fehler gesammelt (statt beim ersten abzubrechen)."""
    errors: list[str] = []

    if not isinstance(data, dict):
        return ["Wurzelelement muss ein JSON-Objekt sein: { \"concepts\": [...], \"relations\": [...] }"]

    concepts = data.get("concepts")
    if not isinstance(concepts, list) or not concepts:
        errors.append("'concepts' fehlt oder ist keine nicht-leere Liste.")
        concepts = []

    seen_names: set[str] = set()
    for i, c in enumerate(concepts):
        where = f"concepts[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{where}: muss ein Objekt sein.")
            continue
        name = c.get("name")
        if not isinstance(name, str) or not (2 <= len(name.strip()) <= 80):
            errors.append(f"{where}: 'name' fehlt oder hat keine Laenge zwischen 2 und 80 Zeichen.")
        else:
            slug = slugify(name)
            if slug in seen_names:
                errors.append(f"{where}: Konzeptname '{name}' kommt (in Variation) doppelt vor.")
            seen_names.add(slug)
        if not isinstance(c.get("definition"), str) or len(c.get("definition", "").strip()) < 10:
            errors.append(f"{where} ('{c.get('name', '?')}'): 'definition' fehlt oder ist kuerzer als 10 Zeichen.")
        if "transfer_answer" in c and (
                not isinstance(c["transfer_answer"], str) or len(c["transfer_answer"].strip()) < 20):
            errors.append(f"{where} ('{c.get('name', '?')}'): 'transfer_answer' muss ein String "
                          "mit mindestens 20 Zeichen sein (oder weggelassen werden).")
        if "visualization" in c and not isinstance(c["visualization"], str):
            errors.append(f"{where} ('{c.get('name', '?')}'): 'visualization' muss ein String sein "
                          "(SVG- oder HTML-Markup).")
        if "category" in c and c["category"] not in VALID_CATEGORIES:
            errors.append(f"{where}: unbekannte category '{c['category']}' "
                          f"(erlaubt: {', '.join(sorted(VALID_CATEGORIES))}).")
        for j, p in enumerate(c.get("pages", []) or []):
            if isinstance(p, int):
                if p < 1:
                    errors.append(f"{where}.pages[{j}]: Seitenzahl muss >= 1 sein.")
            elif isinstance(p, dict):
                if not isinstance(p.get("pdf"), str) or not isinstance(p.get("page"), int) or p["page"] < 1:
                    errors.append(f"{where}.pages[{j}]: Objekt braucht 'pdf' (String) und 'page' (Zahl >= 1).")
            else:
                errors.append(f"{where}.pages[{j}]: muss Zahl oder {{pdf, page}}-Objekt sein.")

    relations = data.get("relations")
    if relations is None:
        errors.append("'relations' fehlt (leere Liste [] ist erlaubt).")
        relations = []
    elif not isinstance(relations, list):
        errors.append("'relations' muss eine Liste sein.")
        relations = []

    for i, r in enumerate(relations):
        where = f"relations[{i}]"
        if not isinstance(r, dict):
            errors.append(f"{where}: muss ein Objekt sein.")
            continue
        for field in ("from", "to", "type"):
            if not isinstance(r.get(field), str) or not r[field].strip():
                errors.append(f"{where}: '{field}' fehlt oder ist leer.")
        if "weight" in r and (not isinstance(r["weight"], int) or r["weight"] < 1):
            errors.append(f"{where}: 'weight' muss eine ganze Zahl >= 1 sein.")

    return errors


def seed_from_existing(store: ConceptStore, existing: dict) -> None:
    """Laedt einen bestehenden Graphen (internes Format) in den Store,
    damit ein --merge-Import darauf aufbauen kann (Dedup ueber Slugs)."""
    for n in existing.get("nodes", []):
        cid = n.get("id")
        if not cid:
            continue
        store.concepts[cid] = {
            "id": cid,
            "label": n.get("label", cid),
            "definition": n.get("definition", ""),
            "category": n.get("category", "Begriff"),
            "sources": list(n.get("sources") or []),
            "transfer_question": n.get("transfer_question", ""),
            "transfer_answer": n.get("transfer_answer", ""),
            **({"visualization": n["visualization"]} if n.get("visualization") else {}),
        }
    for e in existing.get("edges", []):
        if e.get("source") and e.get("target") and e.get("relation"):
            store.relations[(e["source"], e["target"], e["relation"])] = int(e.get("weight", 1))


def convert(data: dict, warnings: list[str], store: ConceptStore | None = None) -> ConceptStore:
    store = store or ConceptStore()
    default_pdf = data.get("source") or "unbekannte Quelle"

    for i, c in enumerate(data["concepts"]):
        pages = c.get("pages") or []
        refs = [
            {"pdf": default_pdf, "page": p} if isinstance(p, int)
            else {"pdf": p["pdf"], "page": p["page"]}
            for p in pages
        ] or [{"pdf": default_pdf, "page": 0}]  # page 0 = keine Angabe

        first = refs[0]
        cid = store.add_concept(
            c["name"], c["definition"], c.get("category", "Begriff"),
            first["pdf"], first["page"], c.get("transfer_question", ""),
            c.get("transfer_answer", ""),
        )
        if cid:
            # Bei --merge existieren evtl. schon Referenzen - zusammenfuehren statt ersetzen
            merged = store.concepts[cid]["sources"]
            for ref in refs:
                if ref not in merged and ref.get("page", 0) > 0:
                    merged.append(ref)
            # Platzhalter ohne Seitenangabe entfernen, sobald echte Referenzen da sind
            real = [r for r in merged if r.get("page", 0) > 0]
            store.concepts[cid]["sources"] = real if real else merged[:1]
            if c.get("visualization"):
                store.concepts[cid]["visualization"] = c["visualization"]
        else:
            warnings.append(f"Konzept '{c['name']}' konnte nicht uebernommen werden (Name unbrauchbar).")

    known = set(store.concepts)
    for r in data.get("relations", []):
        s, t = slugify(r["from"]), slugify(r["to"])
        missing = [name for name, slug in ((r["from"], s), (r["to"], t)) if slug not in known]
        if missing:
            warnings.append(
                f"Relation '{r['from']}' -> '{r['to']}' uebersprungen: "
                f"unbekannte(s) Konzept(e): {', '.join(missing)} "
                "(from/to muessen exakt einem concepts[].name entsprechen)."
            )
            continue
        store.add_relation(r["from"], r["to"], r["type"], int(r.get("weight", 1)))

    for i, c in enumerate(store.concepts.values()):
        if not c["transfer_question"]:
            c["transfer_question"] = TRANSFER_TEMPLATES[i % len(TRANSFER_TEMPLATES)].format(label=c["label"])

    return store


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="graph_data.json -> data/graph.json")
    parser.add_argument("input", help="Pfad zur graph_data.json (Schema: graph_data.schema.json); "
                                      "bei --liste: die Fach-Datei aus data/")
    parser.add_argument("-o", "--output", default="data/graph.json")
    parser.add_argument("--fach", help="Fach-/Modulname: speichert nach data/<slug>.json "
                                       "und erscheint als eigener Tab im Frontend")
    parser.add_argument("--merge", action="store_true",
                        help="in ein bestehendes Fach einmischen statt es zu ersetzen - "
                             "fuer kapitelweisen Import grosser Vorlesungen")
    parser.add_argument("--liste", action="store_true",
                        help="nur die Konzeptnamen eines Fachs ausgeben (zum Einfuegen "
                             "in den Prompt des naechsten Kapitels)")
    args = parser.parse_args()

    path = Path(args.input)
    if not path.is_file():
        log.error("Datei nicht gefunden: %s", path)
        return 1

    if args.liste:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            names = [n["label"] for n in existing.get("nodes", [])]
        except (json.JSONDecodeError, KeyError, TypeError):
            log.error("%s ist keine gueltige Fach-Datei.", path)
            return 1
        print(", ".join(names))
        return 0

    raw = path.read_text(encoding="utf-8-sig")  # utf-8-sig: toleriert BOM aus Copy-Paste
    # KI-Chats verpacken JSON gern in ```json ... ``` - das tolerieren wir
    stripped = raw.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.rsplit("```", 1)[0]

    try:
        data = json.loads(stripped)
    except json.JSONDecodeError as exc:
        log.error("Kein gueltiges JSON (Zeile %d, Spalte %d): %s", exc.lineno, exc.colno, exc.msg)
        log.error("Tipp: Nur die JSON-Ausgabe des Chats speichern, ohne Erklaertext davor/danach.")
        return 1

    errors = validate(data)
    if errors:
        log.error("Die Datei entspricht nicht dem Schema (graph_data.schema.json):")
        for e in errors:
            log.error("  - %s", e)
        return 1

    out = Path(args.output)
    # --fach lenkt den Default um; ein explizites -o hat weiter Vorrang
    if args.fach and args.output == "data/graph.json":
        slug = slugify(args.fach) or "fach"
        out = Path("data") / f"{slug}.json"

    warnings: list[str] = []
    store = ConceptStore()
    existing_meta: dict = {}

    if args.merge and out.is_file():
        try:
            existing = json.loads(out.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.error("%s ist beschaedigt - --merge nicht moeglich.", out)
            return 1
        seed_from_existing(store, existing)
        existing_meta = existing.get("meta") if isinstance(existing.get("meta"), dict) else {}
        log.info("Merge-Basis: %d bestehende Konzepte aus %s",
                 len(store.concepts), out.name)
    elif args.merge:
        log.info("--merge: %s existiert noch nicht, lege neu an.", out)

    store = convert(data, warnings, store)

    new_source = {"file": data.get("source", path.name), "pages": None}
    merged_sources = [s for s in existing_meta.get("sources", []) if isinstance(s, dict)]
    if new_source["file"] not in {s.get("file") for s in merged_sources}:
        merged_sources.append(new_source)

    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extractor": "chat-import",
        "sources": merged_sources,
        "warnings": warnings,
    }
    if args.fach:
        meta["subject"] = args.fach.strip()
    elif existing_meta.get("subject"):
        meta["subject"] = existing_meta["subject"]
    result = build_graph_json(store, meta)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    log.info("Importiert: %d Konzepte, %d Beziehungen -> %s",
             len(result["nodes"]), len(result["edges"]), out)
    for w in warnings:
        log.warning("Hinweis: %s", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
