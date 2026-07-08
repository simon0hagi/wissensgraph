#!/usr/bin/env python3
"""Extrahiert Konzepte und Beziehungen aus Vorlesungs-PDFs in data/graph.json.

Nutzung:
    python extract.py pdfs/*.pdf
    python extract.py pdfs/vorlesung.pdf --mode heuristic -o data/graph.json

Modi:
    auto       LLM falls ANTHROPIC_API_KEY auflösbar, sonst Heuristik (Default)
    llm        Claude-API (Konzepte, Relationen, Transferfragen semantisch)
    heuristic  Regex-Muster fuer deutsche Definitions-/Relationssaetze, offline
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import re
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

log = logging.getLogger("extract")

# ---------------------------------------------------------------------------
# PDF-Parsing
# ---------------------------------------------------------------------------


def read_pdf(path: Path, warnings: list[str]) -> list[tuple[int, str]]:
    """Liest ein PDF und liefert [(seitenzahl_1basiert, text), ...].

    Faengt verschluesselte PDFs, defekte Seiten und leere (gescannte) Seiten ab.
    """
    try:
        reader = PdfReader(str(path))
    except (PdfReadError, OSError, ValueError) as exc:
        warnings.append(f"{path.name}: PDF nicht lesbar ({exc})")
        return []

    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                warnings.append(f"{path.name}: verschluesselt, uebersprungen")
                return []
        except Exception:
            warnings.append(f"{path.name}: Entschluesselung fehlgeschlagen, uebersprungen")
            return []

    pages: list[tuple[int, str]] = []
    empty = 0
    for i, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # einzelne defekte Seite darf den Lauf nicht abbrechen
            warnings.append(f"{path.name} S.{i}: Textextraktion fehlgeschlagen ({exc})")
            continue
        text = re.sub(r"[ \t]+", " ", text).strip()
        if len(text) < 20:
            empty += 1
            continue
        pages.append((i, text))

    if empty:
        warnings.append(
            f"{path.name}: {empty} Seite(n) ohne verwertbaren Text "
            "(vermutlich gescannt - OCR wird nicht unterstuetzt)"
        )
    return pages


# ---------------------------------------------------------------------------
# Gemeinsame Datenstrukturen
# ---------------------------------------------------------------------------


def slugify(label: str) -> str:
    """Normalisiert ein Label zu einer stabilen Knoten-ID (dedupliziert Varianten)."""
    s = unicodedata.normalize("NFKD", label.strip().lower())
    s = s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:80]


class ConceptStore:
    """Sammelt Konzepte/Relationen aus allen Quellen und dedupliziert per Slug."""

    def __init__(self) -> None:
        self.concepts: dict[str, dict] = {}
        self.relations: dict[tuple[str, str, str], int] = defaultdict(int)

    def add_concept(self, label: str, definition: str, category: str,
                    pdf: str, page: int, transfer_question: str = "",
                    transfer_answer: str = "") -> str | None:
        label = label.strip().strip(".:;,")
        if not (2 <= len(label) <= 80):
            return None
        cid = slugify(label)
        if not cid:
            return None
        c = self.concepts.setdefault(cid, {
            "id": cid, "label": label, "definition": "", "category": category,
            "sources": [], "transfer_question": transfer_question,
            "transfer_answer": transfer_answer,
        })
        # laengste Definition gewinnt; Seitenreferenzen werden gesammelt
        if len(definition) > len(c["definition"]):
            c["definition"] = definition.strip()
        if transfer_question and not c["transfer_question"]:
            c["transfer_question"] = transfer_question
        if transfer_answer and not c["transfer_answer"]:
            c["transfer_answer"] = transfer_answer
        ref = {"pdf": pdf, "page": page}
        if ref not in c["sources"]:
            c["sources"].append(ref)
        return cid

    def add_relation(self, source: str, target: str, relation: str, weight: int = 1) -> None:
        s, t = slugify(source), slugify(target)
        if s and t and s != t and s in self.concepts and t in self.concepts:
            self.relations[(s, t, relation.strip())] += weight


# ---------------------------------------------------------------------------
# Modus 1: Heuristische Extraktion (offline)
# ---------------------------------------------------------------------------

# Deutsche Definitionsmuster: Gruppe 1 = Begriff, Gruppe 2 = Definitionstext
TERM = r"([A-ZÄÖÜ][\wäöüß\-]{2,40}(?:\s+[A-ZÄÖÜa-zäöüß][\wäöüß\-]{2,40}){0,3})"
DEFINITION_PATTERNS = [
    re.compile(rf"\bUnter\s+(?:der\s+|dem\s+|einer?\s+)?{TERM}\s+versteht\s+man\s+(.{{20,400}}?[.!?])"),
    re.compile(rf"\bAls\s+{TERM}\s+bezeichnet\s+man\s+(.{{20,400}}?[.!?])"),
    re.compile(rf"\b{TERM}\s+bezeichnet\s+(.{{20,400}}?[.!?])"),
    re.compile(rf"\b{TERM}\s+ist\s+(?:ein|eine|der|die|das)\s+(.{{15,400}}?[.!?])"),
    re.compile(rf"\b{TERM}\s+sind\s+(.{{15,400}}?[.!?])"),
    re.compile(rf"\bDefinition\s*[:\-–]?\s*{TERM}\s*[:\-–]\s*(.{{15,400}}?(?:[.!?]|$))"),
    re.compile(rf"\b{TERM}\s*[:=]\s*(.{{20,300}}?(?:[.!?]|$))"),
]

# Relationsmuster: (regex, kanonischer Relationsname)
RELATION_PATTERNS = [
    (re.compile(rf"{TERM}\s+besteht\s+aus\s+{TERM}"), "besteht aus"),
    (re.compile(rf"{TERM}\s+ist\s+Teil\s+(?:von|der|des)\s+{TERM}"), "ist Teil von"),
    (re.compile(rf"{TERM}\s+basiert\s+auf\s+{TERM}"), "basiert auf"),
    (re.compile(rf"{TERM}\s+fuehrt\s+zu\s+{TERM}"), "führt zu"),
    (re.compile(rf"{TERM}\s+führt\s+zu\s+{TERM}"), "führt zu"),
    (re.compile(rf"{TERM}\s+beeinflusst\s+{TERM}"), "beeinflusst"),
    (re.compile(rf"{TERM}\s+ben(?:oe|ö)tigt\s+{TERM}"), "benötigt"),
    (re.compile(rf"{TERM}\s+ist\s+(?:ein|eine)\s+(?:Form|Art|Spezialfall)\s+(?:von|der|des)\s+{TERM}"), "ist Spezialfall von"),
]

STOPWORD_TERMS = {
    "kapitel", "abbildung", "tabelle", "beispiel", "seite", "folie", "inhalt",
    "zusammenfassung", "literatur", "uebung", "aufgabe", "vorlesung", "es", "das",
    "dies", "diese", "dieser", "dabei", "hier", "man", "wir", "sie",
    "als", "unter", "der", "die", "ein", "eine", "im", "in", "bei",
}

LEADING_ARTICLES = re.compile(
    r"^(?:der|die|das|den|dem|des|ein|eine|einem|einer|eines|als|unter)\s+",
    re.IGNORECASE,
)


def clean_term(label: str) -> str:
    """Bereinigt Roh-Treffer: fuehrende Artikel weg, doppelte Phrasen zusammenfassen."""
    label = LEADING_ARTICLES.sub("", label.strip())
    # "Maschinelles Lernen Maschinelles Lernen" (Ueberschrift + Satzanfang) -> einmal
    label = re.sub(r"^(.{3,}?)\s+\1$", r"\1", label, flags=re.IGNORECASE)
    return label.strip()


def to_sentences(text: str) -> list[str]:
    """Zerlegt PDF-Text robust in Saetze.

    PDF-Extraktion liefert harte Zeilenumbrueche mitten im Satz und Ueberschriften
    ohne Satzzeichen. Zeilen werden gepuffert, bis ein Satzende erreicht ist;
    kurze alleinstehende Zeilen ohne Satzzeichen gelten als Ueberschrift.
    """
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    blocks: list[str] = []
    buf = ""
    for line in lines:
        starting = not buf
        buf = f"{buf} {line}".strip()
        if re.search(r"[.!?:]$", line):
            blocks.append(buf)
            buf = ""
        elif starting and len(line) < 50:
            blocks.append(buf)  # vermutlich Ueberschrift/Stichpunkt
            buf = ""
    if buf:
        blocks.append(buf)

    sentences: list[str] = []
    for block in blocks:
        sentences.extend(s for s in re.split(r"(?<=[.!?])\s+", block) if s)
    return sentences

TRANSFER_TEMPLATES = [
    "Wie würden Sie das Konzept „{label}“ auf ein konkretes Problem aus Ihrem Alltag oder Studium anwenden?",
    "Erklären Sie „{label}“ einer fachfremden Person – welche Analogie würden Sie wählen und wo bricht sie zusammen?",
    "Was würde sich ändern, wenn „{label}“ nicht gelten bzw. nicht existieren würde? Denken Sie ein Gegenbeispiel durch.",
    "In welchem Verhältnis steht „{label}“ zu den benachbarten Konzepten im Graphen – und wo sehen Sie Widersprüche?",
    "Konstruieren Sie eine Prüfungsaufgabe, die „{label}“ mit einem anderen Thema der Vorlesung kombiniert.",
]


def heuristic_extract(pages: list[tuple[int, str]], pdf_name: str, store: ConceptStore) -> None:
    page_concepts: dict[int, set[str]] = defaultdict(set)

    for page_no, text in pages:
        for sentence in to_sentences(text):
            for pattern in DEFINITION_PATTERNS:
                m = pattern.search(sentence)
                if not m:
                    continue
                term, definition = clean_term(m.group(1)), m.group(2)
                if not term or term.split()[0].lower() in STOPWORD_TERMS:
                    continue
                cid = store.add_concept(term, definition, "Begriff", pdf_name, page_no)
                if cid:
                    page_concepts[page_no].add(cid)
                break  # pro Satz nur die erste (spezifischste) Definition

            for pattern, relation in RELATION_PATTERNS:
                for m in pattern.finditer(sentence):
                    store.add_relation(clean_term(m.group(1)), clean_term(m.group(2)), relation)

    # Kookkurrenz: Konzepte, die auf derselben Seite definiert werden, verbinden
    for _page, cids in page_concepts.items():
        cid_list = sorted(cids)
        for i, a in enumerate(cid_list):
            for b in cid_list[i + 1:]:
                key_fwd = [k for k in store.relations if k[0] == a and k[1] == b]
                key_bwd = [k for k in store.relations if k[0] == b and k[1] == a]
                if not key_fwd and not key_bwd:
                    store.relations[(a, b, "hängt zusammen mit")] += 1

    # Transferfragen aus Vorlagen (rotierend, damit nicht alle gleich klingen)
    for i, c in enumerate(store.concepts.values()):
        if not c["transfer_question"]:
            c["transfer_question"] = TRANSFER_TEMPLATES[i % len(TRANSFER_TEMPLATES)].format(label=c["label"])


# ---------------------------------------------------------------------------
# Modus 2: LLM-Extraktion (Claude-API)
# ---------------------------------------------------------------------------

LLM_MODEL = "claude-opus-4-8"
CHUNK_CHAR_BUDGET = 24_000  # ~ mehrere Folienseiten pro API-Aufruf

EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "concepts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "definition": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["Themenfeld", "Begriff", "Methode", "Theorie",
                                 "Person", "Formel", "Sonstiges"],
                    },
                    "page": {"type": "integer"},
                    "transfer_question": {"type": "string"},
                    "transfer_answer": {"type": "string"},
                },
                "required": ["name", "definition", "category", "page",
                             "transfer_question", "transfer_answer"],
                "additionalProperties": False,
            },
        },
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "target": {"type": "string"},
                    "relation": {"type": "string"},
                },
                "required": ["source", "target", "relation"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["concepts", "relations"],
    "additionalProperties": False,
}

LLM_SYSTEM = """Du bist ein Experte fuer Wissensmodellierung. Du erhaeltst Auszuege aus einem \
Vorlesungs-PDF mit Seitenmarkierungen der Form [Seite N].

Extrahiere:
0. Zuerst 2-5 uebergeordnete Sammelkonzepte (Kategorie "Themenfeld"): die grossen
   Themenbloecke bzw. Leitideen des Auszugs, die das Big Picture strukturieren.
   Definition: 1-2 Saetze, was das Themenfeld umfasst und warum es zentral ist.
   Verbinde jedes Detail-Konzept per Relation (z.B. "gehoert zu") mit mindestens
   einem Themenfeld; verwende in spaeteren Auszuegen dieselben Themenfeld-Namen
   wieder, statt Varianten zu erfinden. Transferfragen zu Themenfeldern sind
   Synthesefragen ueber mehrere Detail-Konzepte hinweg.
1. Die wichtigsten Konzepte/Definitionen (10-25 pro Auszug, nur fachlich relevante).
   Fuer jedes Konzept: praezise Definition in eigenen Worten (1-3 Saetze, deutsch),
   Kategorie, die Seitenzahl der [Seite N]-Markierung, unter der es behandelt wird,
   und eine anspruchsvolle offene Transferfrage, die Anwendung/Uebertragung des
   Konzepts auf neue Situationen verlangt (keine reine Wissensabfrage).
   Zu jeder Transferfrage ausserdem eine Musterloesung (transfer_answer, 2-5 Saetze):
   eine fachlich fundierte Beispielantwort, an der Lernende ihre eigene Antwort
   verifizieren koennen. Bei offenen Fragen die zentralen Punkte nennen, die eine
   gute Antwort enthalten muss.
2. Logische Beziehungen zwischen diesen Konzepten (relation als kurzes deutsches
   Praedikat, z.B. "ist Teil von", "basiert auf", "steht im Gegensatz zu").
   source/target muessen exakt den Konzeptnamen aus Punkt 1 entsprechen.

Formeln: Konzepte der Kategorie "Formel" muessen die Formel selbst explizit in
der Definition enthalten; auch bei anderen Konzepten zentrale Gleichungen
angeben. Unicode-Notation verwenden, die als reiner Text lesbar ist
(z.B. eta = 1 - T_kalt/T_heiss, Delta-S >= 0), kein LaTeX. Mathematische
Notation generell ueberall einsetzen, wo sie das Verstaendnis schaerft -
auch in Musterloesungen."""


def _resolve_api_key_available() -> bool:
    """Prueft, ob der Anthropic-Client Credentials aufloesen kann (nur Env, kein Hardcoding)."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def _chunk_pages(pages: list[tuple[int, str]]) -> list[str]:
    chunks, current, size = [], [], 0
    for page_no, text in pages:
        block = f"[Seite {page_no}]\n{text}\n"
        if size + len(block) > CHUNK_CHAR_BUDGET and current:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(block)
        size += len(block)
    if current:
        chunks.append("".join(current))
    return chunks


def llm_extract(pages: list[tuple[int, str]], pdf_name: str,
                store: ConceptStore, warnings: list[str]) -> bool:
    """Extrahiert per Claude-API. Gibt False zurueck, wenn komplett fehlgeschlagen."""
    import anthropic  # optionale Abhaengigkeit, nur hier importiert

    client = anthropic.Anthropic()  # liest ANTHROPIC_API_KEY aus der Umgebung
    chunks = _chunk_pages(pages)
    ok_chunks = 0

    for idx, chunk in enumerate(chunks, start=1):
        log.info("  LLM-Chunk %d/%d (%d Zeichen) ...", idx, len(chunks), len(chunk))
        try:
            response = client.messages.create(
                model=LLM_MODEL,
                max_tokens=16000,
                system=LLM_SYSTEM,
                output_config={"format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
                messages=[{"role": "user", "content": chunk}],
            )
        except anthropic.RateLimitError:
            warnings.append(f"{pdf_name} Chunk {idx}: Rate-Limit erreicht, Chunk uebersprungen")
            continue
        except anthropic.APIConnectionError:
            warnings.append(f"{pdf_name} Chunk {idx}: keine Verbindung zur API")
            continue
        except anthropic.APIStatusError as exc:
            warnings.append(f"{pdf_name} Chunk {idx}: API-Fehler {exc.status_code}")
            continue

        if response.stop_reason == "refusal":
            warnings.append(f"{pdf_name} Chunk {idx}: von der API abgelehnt")
            continue
        if response.stop_reason == "max_tokens":
            warnings.append(f"{pdf_name} Chunk {idx}: Antwort abgeschnitten, Chunk verworfen")
            continue

        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            warnings.append(f"{pdf_name} Chunk {idx}: ungueltiges JSON in der Antwort")
            continue

        for c in data.get("concepts", []):
            store.add_concept(
                c["name"], c["definition"], c.get("category", "Begriff"),
                pdf_name, int(c.get("page", 0)) or 1, c.get("transfer_question", ""),
                c.get("transfer_answer", ""),
            )
        for r in data.get("relations", []):
            store.add_relation(r["source"], r["target"], r.get("relation", "hängt zusammen mit"))
        ok_chunks += 1

    return ok_chunks > 0


# ---------------------------------------------------------------------------
# Graphlogik (NetworkX) und Export
# ---------------------------------------------------------------------------


def build_graph_json(store: ConceptStore, meta: dict) -> dict:
    # DiGraph, damit die Richtung von Relationen ("basiert auf") erhalten bleibt
    g = nx.DiGraph()
    for cid, c in store.concepts.items():
        g.add_node(cid, **c)
    for (s, t, relation), weight in store.relations.items():
        if g.has_edge(s, t):
            g[s][t]["weight"] += weight
        elif g.has_edge(t, s) and g[t][s]["relation"] == relation:
            g[t][s]["weight"] += weight  # symmetrische Kookkurrenz nicht doppeln
        else:
            g.add_edge(s, t, relation=relation, weight=weight)

    # Isolierte Ein-Quellen-Knoten ohne Definition sind meist Extraktionsrauschen
    noise = [n for n in g.nodes
             if g.degree(n) == 0 and len(g.nodes[n]["definition"]) < 25]
    g.remove_nodes_from(noise)

    centrality = nx.degree_centrality(g) if g.number_of_nodes() > 1 else {n: 0.5 for n in g.nodes}

    nodes = []
    for n in g.nodes:
        node = dict(g.nodes[n])
        node["centrality"] = round(centrality.get(n, 0.0), 4)
        nodes.append(node)
    nodes.sort(key=lambda x: -x["centrality"])

    edges = [
        {"source": s, "target": t, "relation": d["relation"], "weight": d["weight"]}
        for s, t, d in g.edges(data=True)
    ]
    return {"meta": meta, "nodes": nodes, "edges": edges}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="PDFs -> Wissensgraph (graph.json)")
    parser.add_argument("pdfs", nargs="+", help="PDF-Dateien oder Glob-Muster")
    parser.add_argument("-o", "--output", default="data/graph.json")
    parser.add_argument("--mode", choices=["auto", "llm", "heuristic"], default="auto")
    parser.add_argument("--fach", help="Fach-/Modulname: speichert nach data/<slug>.json "
                                       "und erscheint als eigener Tab im Frontend")
    args = parser.parse_args()

    # Windows-Shells expandieren Globs nicht selbst
    pdf_paths: list[Path] = []
    for pattern in args.pdfs:
        matches = [Path(p) for p in glob.glob(pattern)]
        pdf_paths.extend(matches if matches else [Path(pattern)])
    pdf_paths = [p for p in dict.fromkeys(pdf_paths)]  # Duplikate raus, Reihenfolge stabil

    missing = [p for p in pdf_paths if not p.is_file()]
    if missing:
        log.error("Nicht gefunden: %s", ", ".join(str(p) for p in missing))
        return 1
    if not pdf_paths:
        log.error("Keine PDF-Dateien angegeben.")
        return 1

    mode = args.mode
    if mode == "auto":
        mode = "llm" if _resolve_api_key_available() else "heuristic"
        log.info("Modus 'auto' -> '%s'", mode)
    if mode == "llm":
        try:
            import anthropic  # noqa: F401
        except ImportError:
            log.warning("Paket 'anthropic' fehlt (pip install anthropic) -> Heuristik")
            mode = "heuristic"
        else:
            if not _resolve_api_key_available():
                log.warning("Kein ANTHROPIC_API_KEY in der Umgebung -> Heuristik")
                mode = "heuristic"

    warnings: list[str] = []
    store = ConceptStore()
    sources_meta = []

    for path in pdf_paths:
        log.info("Lese %s ...", path.name)
        pages = read_pdf(path, warnings)
        sources_meta.append({"file": path.name, "pages": len(pages)})
        if not pages:
            continue
        if mode == "llm":
            if not llm_extract(pages, path.name, store, warnings):
                warnings.append(f"{path.name}: LLM-Extraktion fehlgeschlagen -> Heuristik-Fallback")
                heuristic_extract(pages, path.name, store)
        else:
            heuristic_extract(pages, path.name, store)

    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extractor": mode,
        "sources": sources_meta,
        "warnings": warnings,
    }
    if args.fach:
        meta["subject"] = args.fach.strip()
    result = build_graph_json(store, meta)

    out = Path(args.output)
    # --fach lenkt den Default um; ein explizites -o hat weiter Vorrang
    if args.fach and args.output == "data/graph.json":
        slug = slugify(args.fach) or "fach"
        out = Path("data") / f"{slug}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    log.info("Fertig: %d Konzepte, %d Beziehungen -> %s",
             len(result["nodes"]), len(result["edges"]), out)
    for w in warnings:
        log.warning("Hinweis: %s", w)
    if not result["nodes"]:
        log.warning("Keine Konzepte gefunden. Enthalten die PDFs durchsuchbaren Text "
                    "(kein Scan)? Fuer bessere Ergebnisse: --mode llm mit ANTHROPIC_API_KEY.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
