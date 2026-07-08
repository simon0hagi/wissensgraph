# Promptvorlage: Wissensgraph per KI-Chat erstellen

Alternative zum API-Weg: Kopiere den Text deiner Vorlesungs-PDF (oder lade die PDF
im Chat hoch) und schicke den folgenden Prompt an eine KI deiner Wahl
(Claude, ChatGPT, …). Speichere die Antwort als `graph_data.json` und importiere sie:

```bash
python import_graph.py graph_data.json
python server.py
```

---

## Prompt (ab hier kopieren)

Du bist ein Experte für Wissensmodellierung. Analysiere die folgenden
Vorlesungsunterlagen und extrahiere daraus einen Wissensgraphen.

**Aufgabe:**

1. Identifiziere die 10–30 wichtigsten Konzepte (nur fachlich relevante, keine
   Kapitelüberschriften oder Beispiele).
2. Ergänze zusätzlich 3–7 **übergeordnete Sammelkonzepte** (Kategorie
   `Themenfeld`), die das Big Picture strukturieren — die großen Themenblöcke
   bzw. Leitideen des Stoffs (z. B. „Energiewandlung", „Netzstabilität").
   Ihre Definition beschreibt in 1–2 Sätzen, was das Themenfeld umfasst und
   warum es zentral ist. Verbinde **jedes Detail-Konzept mit mindestens einem
   Themenfeld** (Relation z. B. „gehört zu") und verknüpfe die Themenfelder
   untereinander, wo es einen echten Zusammenhang gibt. Transferfragen zu
   Themenfeldern sind Synthesefragen, die mehrere Detail-Konzepte verknüpfen.
3. Schreibe zu jedem Konzept eine präzise Definition in eigenen Worten
   (1–3 Sätze, deutsch) und notiere die Seitenzahl(en), auf denen es behandelt wird.
4. Formuliere zu jedem Konzept eine anspruchsvolle **offene Transferfrage**, die
   die Anwendung des Konzepts auf eine neue Situation verlangt — keine reine
   Wissensabfrage. Ergänze zu jeder Frage eine **Musterlösung**
   (`transfer_answer`, 2–5 Sätze): eine fachlich fundierte Beispielantwort bzw.
   die zentralen Punkte, die eine gute Antwort enthalten muss — daran soll man
   die eigene Antwort verifizieren können.
5. Bestimme die logischen Beziehungen zwischen den Konzepten als gerichtete
   Kanten mit kurzem deutschen Prädikat (z. B. „ist Teil von", „basiert auf",
   „führt zu", „steht im Gegensatz zu").

**Ausgabeformat:** Antworte ausschließlich mit einem JSON-Objekt nach exakt
diesem Schema — kein Erklärtext davor oder danach:

```json
{
  "source": "dateiname_der_vorlesung.pdf",
  "concepts": [
    {
      "name": "Entropie",
      "definition": "Maß für die Unordnung eines Systems; sie nimmt in einem abgeschlossenen System niemals ab.",
      "category": "Begriff",
      "pages": [12, 14],
      "transfer_question": "Ein aufgeräumtes Kinderzimmer wird ohne Zutun unordentlich — wo hinkt diese Alltags-Analogie zur physikalischen Entropie, und wo trägt sie?",
      "transfer_answer": "Die Analogie trägt insofern, als beide Systeme ohne gezielte Energiezufuhr in wahrscheinlichere (ungeordnetere) Makrozustände übergehen. Sie hinkt, weil das Kinderzimmer kein abgeschlossenes System ist und die Unordnung durch Handelnde entsteht, nicht durch thermische Mikrozustände; physikalische Entropie ist zudem präzise als Zustandsgröße definiert und nicht subjektiv."
    }
  ],
  "relations": [
    { "from": "Entropie", "to": "Zweiter Hauptsatz", "type": "ist Kernaussage von", "weight": 2 }
  ]
}
```

**Regeln:**

- `name` ist eindeutig; `from`/`to` in `relations` müssen **exakt** einem
  `concepts[].name` entsprechen.
- `category` ist eine von: `Themenfeld`, `Begriff`, `Methode`, `Theorie`, `Person`, `Formel`, `Sonstiges`.
- `pages` sind die Seitenzahlen im Dokument; wenn unbekannt, Feld weglassen.
- `transfer_answer` ist Pflichtbestandteil deiner Antwort: ohne Musterlösung
  lässt sich die Transferfrage nicht verifizieren.
- **Formeln:** Konzepte der Kategorie `Formel` müssen die Formel selbst
  explizit in der Definition enthalten. Auch bei anderen Konzepten: Wo eine
  zentrale Gleichung existiert, gib sie an. Nutze Unicode-Notation, die als
  reiner Text lesbar ist (z. B. `η = 1 − T_kalt/T_heiß`, `ΔS ≥ 0`,
  `P = U·I·cos φ`) — kein LaTeX. Verwende mathematische Notation generell
  überall dort, wo sie das Verständnis schärft, auch in Definitionen und
  Musterlösungen.
- `weight` (optional, ≥ 1) drückt die Stärke der Beziehung aus.
- Die Beziehung wird gelesen als: *from* → *type* → *to*.

**Hier die Vorlesungsunterlagen:**

[HIER DEN TEXT DER VORLESUNG EINFÜGEN ODER PDF ANHÄNGEN]

---

## Große Vorlesungen: kapitelweise importieren (--merge)

Wenn das Skript/die Folien zu groß für einen Prompt sind, teile sie in Kapitel
(z. B. je 15–25 Seiten) und wiederhole den Prompt **pro Kapitel**. Die Ergebnisse
mischst du nacheinander in dasselbe Fach:

```bash
python import_graph.py kapitel1.json --fach "Energietechnik"
python import_graph.py kapitel2.json --fach "Energietechnik" --merge
python import_graph.py kapitel3.json --fach "Energietechnik" --merge
```

Gleichnamige Konzepte werden automatisch zusammengeführt (Seitenreferenzen
gesammelt, längste Definition gewinnt). Damit die KI auch **kapitelübergreifende
Beziehungen** knüpft, hänge ab Kapitel 2 diesen Absatz an den Prompt — die
Namensliste liefert dir:

```bash
python import_graph.py data/energietechnik.json --liste
```

> Folgende Konzepte wurden aus früheren Kapiteln bereits extrahiert:
> [LISTE HIER EINFÜGEN].
> Nimm sie NICHT erneut in `concepts` auf, aber verwende sie als `from`/`to`
> in `relations`, wo neue Konzepte mit ihnen zusammenhängen. Hänge neue
> Detail-Konzepte bevorzugt an bereits existierende Themenfelder aus dieser
> Liste; lege nur dann ein neues Themenfeld an, wenn wirklich ein neuer
> Themenblock beginnt.

*(Relationen auf diese bekannten Namen funktionieren beim `--merge`-Import,
weil die Konzepte im Fach bereits existieren.)*

---

## Visualisierung zu einem einzelnen Konzept nachrüsten

Visualisierungen fordert man am besten **pro Konzept in einem eigenen, kleinen
Prompt** an — das hält das Kontextfenster winzig. Vorlage:

> Erzeuge eine kompakte, selbstständige Visualisierung (SVG, oder HTML mit
> Inline-JavaScript für Animation/Interaktion) zum folgenden Konzept:
>
> **Konzept:** [NAME]
> **Definition:** [DEFINITION AUS DER SIDEBAR]
>
> Regeln: maximal ~250 Zeilen; keine externen Ressourcen (keine CDNs, Bilder,
> Fonts); dunkler Hintergrund `#10141c`, helle Schrift `#e6ebf4`; Breite
> flexibel (100 %), Höhe ≤ 240 px; deutsche Beschriftungen.
> Antworte **nur** mit dem Markup, ohne Erklärtext.

Die Antwort fügst du im Tool ein: Konzept anklicken → **✏️ Bearbeiten** →
Feld „Visualisierung (SVG/HTML)“ → Speichern. Sie wird in einem isolierten
Sandbox-iframe gerendert. Alternativ als `visualization`-Feld in der
graph_data.json mitliefern und per `--merge` importieren.
