# Wissensgraph aus Vorlesungs-PDFs

Lokales Tool: Vorlesungsunterlagen werden zu einem interaktiven, zoombaren
Wissensgraphen (D3.js) — mit Definitionen, Seitenreferenzen, Transferfragen
samt versteckter Musterlösung, Folien-Vorschaubildern und optionalen
Visualisierungen pro Konzept. Mehrere Fächer laufen als Tabs.

## Schnellstart

```bash
pip install -r requirements.txt
python server.py            # → http://localhost:8000
```

Dann ein Fach füllen — auf einem der drei Wege unten — und im Browser
erkunden. Jedes Fach ist eine Datei `data/<slug>.json` und erscheint als Tab.

## Weg A: Automatische Extraktion aus PDFs

```bash
# PDFs nach pdfs/ legen, dann:
python extract.py pdfs/*.pdf --fach "Thermodynamik"
```

| Modus (`--mode`) | Qualität | Voraussetzung |
|---|---|---|
| `llm` | hoch — semantische Konzepte, echte Relationen, Transferfragen + Musterlösungen, Formeln | `ANTHROPIC_API_KEY` als Umgebungsvariable |
| `heuristic` | solide — deutsche Definitions-/Relationsmuster, offline | keine |
| `auto` (Default) | nimmt `llm`, wenn ein API-Key da ist, sonst `heuristic` | — |

## Weg B: Über einen KI-Chat (ohne API-Key)

1. Prompt aus [`prompt_vorlage.md`](prompt_vorlage.md) kopieren, Vorlesungstext/PDF anhängen.
2. Antwort als `graph_data.json` speichern (Schema: [`graph_data.schema.json`](graph_data.schema.json), Beispiel: [`graph_data.beispiel.json`](graph_data.beispiel.json)).
3. Importieren:

```bash
python import_graph.py graph_data.json --fach "Energietechnik"
```

**Große Vorlesungen** passen nicht in einen Prompt → kapitelweise:

```bash
python import_graph.py kapitel1.json --fach "Energietechnik"
python import_graph.py kapitel2.json --fach "Energietechnik" --merge
python import_graph.py data/energietechnik.json --liste   # Konzeptnamen für den nächsten Prompt
```

Gleichnamige Konzepte werden beim `--merge` zusammengeführt (Seitenreferenzen
gesammelt, längste Definition gewinnt); Relationen dürfen auf Konzepte früherer
Kapitel zeigen. Die Promptbausteine dafür stehen in der Vorlage.

## Weg C: Manuell im GUI

**＋ Fach** → **＋ Konzept** → Formular ausfüllen. Alles Weitere unter
„Bedienung".

## Folienbilder zu den Quellen (lokal, ohne KI)

```bash
python render_pages.py <fach-id>        # z. B. render_pages.py energietechnik
```

Rendert per PyMuPDF genau die Seiten, die das Fach referenziert, nach
`data/assets/<fach>/`. Die Sidebar zeigt sie unter „📄 Quellen" als
Vorschaubilder (Klick = Großansicht). Die PDFs müssen in `pdfs/` liegen;
nach neuen Importen einfach erneut ausführen.
Hinweis: Das Paket heißt `pymupdf`, importiert wird es als `fitz`.

## Visualisierungen pro Konzept (optional)

Knoten können ein `visualization`-Feld tragen (selbstständiges SVG/HTML, z. B.
ein animierter Kreisprozess). Anzeige in einem **isolierten Sandbox-iframe** —
generierter Code hat keinen Zugriff auf Seite oder Server. Erzeugen: Miniprompt
pro Konzept aus der [`prompt_vorlage.md`](prompt_vorlage.md), Ergebnis im GUI
unter ✏️ Bearbeiten → „Visualisierung" einfügen (oder per `--merge` importieren).

## Bedienung im Frontend

| Aktion | Bedienung |
|---|---|
| Zoomen / Verschieben | Scrollen / Ziehen auf der Fläche |
| Konzept ansehen | Knoten anklicken → Sidebar (Definition, Transferfrage, Musterlösung als Spoiler, verknüpfte Konzepte, Quellen mit Folienbildern) |
| Übersichtsmodus | 🗂-Button oben: nur Themenfelder sichtbar (mit +N-Zähler); Klick auf ein Themenfeld klappt seine Konzepte auf/zu |
| Kantenbeschriftung | Knoten auswählen oder Kante mit der Maus überfahren |
| Suchen | Suchfeld oben; bei genau einem Treffer wird er ausgewählt |
| Fach wechseln / anlegen | Tab anklicken / **＋ Fach** |
| Fach umbenennen / löschen | Doppelklick auf aktiven Tab / ✕ am aktiven Tab |
| Konzept anlegen / bearbeiten / löschen | **＋ Konzept** / ✏️ Bearbeiten / 🗑 Löschen |
| Verbindung anlegen / löschen | „Neue Verbindung" in der Sidebar / ✕ neben dem Nachbarkonzept |

Jede Änderung wird sofort validiert und gespeichert (Status oben rechts).
**Achtung:** `extract.py`/`import_graph.py` ohne `--merge` überschreiben die
Fach-Datei komplett — GUI-Änderungen vorher sichern, wenn sie bleiben sollen.

## Datenarchitektur

```
wissensgraph/
├── extract.py               # Weg A: PDFs → data/<fach>.json
├── import_graph.py          # Weg B: graph_data.json importieren (--merge, --liste)
├── render_pages.py          # Folienbilder → data/assets/<fach>/
├── server.py                # Flask: Frontend + REST-API (nur 127.0.0.1)
├── prompt_vorlage.md        # Copy-Paste-Prompts für den KI-Chat
├── graph_data.schema.json   # formales Schema für Weg B
├── graph_data.beispiel.json # Beispieldatei für Weg B
├── pdfs/                    # Quell-PDFs
├── data/<fach>.json         # ein Fach = eine Datei (Single Source of Truth)
├── data/assets/<fach>/      # gerenderte Folienbilder + index.json
└── frontend/                # D3.js-Oberfläche (index.html, app.js, style.css)
```

### Internes Format `data/<fach>.json`

```jsonc
{
  "meta": {
    "subject": "Energietechnik",       // Anzeigename des Tabs
    "extractor": "llm | heuristic | chat-import | manuell",
    "sources": [{ "file": "v1.pdf", "pages": 42 }],
    "warnings": ["…"]
  },
  "nodes": [{
    "id": "entropie",                  // normalisierter Slug (Dedup-Schlüssel)
    "label": "Entropie",
    "definition": "Maß für … ΔS ≥ 0",  // enthält zentrale Formeln als Unicode
    "category": "Begriff",             // Themenfeld|Begriff|Methode|Theorie|Person|Formel|Sonstiges
                                       // Themenfeld = übergeordnetes Sammelkonzept (Big Picture)
    "sources": [{ "pdf": "v1.pdf", "page": 12 }],
    "transfer_question": "…",
    "transfer_answer": "…",            // Musterlösung (Spoiler im Frontend)
    "visualization": "<svg …>",        // optional, Sandbox-iframe
    "centrality": 0.34                 // Degree-Zentralität → Knotengröße
  }],
  "edges": [{ "source": "entropie", "target": "zweiter-hauptsatz",
              "relation": "ist Kernaussage von", "weight": 2 }]
}
```

Das Austauschformat für Weg B (`graph_data.json`) ist die vereinfachte,
KI-freundliche Variante davon — formal definiert in
[`graph_data.schema.json`](graph_data.schema.json). Kanten sind gerichtet
(gelesen: *from → type → to*); die Graphlogik (Dedup, Zentralität,
Rauschfilter) läuft über NetworkX.

## Fehlerbehandlung

- **PDFs**: verschlüsselte Dateien, defekte Einzelseiten und Scans ohne Text
  werden übersprungen und in `meta.warnings` gemeldet — nichts bricht den Lauf ab.
- **LLM**: API-Fehler werden pro Chunk behandelt; bei Totalausfall
  Heuristik-Fallback.
- **Chat-Import**: Validierung meldet alle Schemafehler gesammelt; Code-Zäune
  und BOM aus Copy-Paste werden toleriert; Relationen auf unbekannte Konzepte
  werden mit Hinweis übersprungen.
- **Speichern**: Server validiert jede GUI-Änderung (doppelte IDs, kaputte
  Kanten → HTTP 400 mit Details) und schreibt atomar über eine Temp-Datei.
- **Frontend**: fehlende/leere/beschädigte Fach-Dateien erscheinen als
  verständliche Meldung mit Handlungsanweisung.
