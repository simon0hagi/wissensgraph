#!/usr/bin/env python3
"""Lokaler Server fuer den Wissensgraphen.

    python server.py            # http://localhost:8000
    python server.py --port 8080
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend"
DATA_DIR = BASE_DIR / "data"

# Jedes Fach/Modul ist eine eigene Datei data/<id>.json.
# Strikte ID-Validierung verhindert Path-Traversal ueber die URL.
SUBJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,60}$")


def subject_path(subject_id: str) -> Path | None:
    if not SUBJECT_ID_RE.match(subject_id):
        return None
    return DATA_DIR / f"{subject_id}.json"

app = Flask(__name__, static_folder=None)


@app.get("/")
def index():
    return send_from_directory(FRONTEND_DIR, "index.html")


@app.get("/<path:filename>")
def static_files(filename: str):
    # send_from_directory verhindert Path-Traversal ausserhalb von frontend/
    return send_from_directory(FRONTEND_DIR, filename)


@app.get("/assets/<subject_id>/<path:filename>")
def assets(subject_id: str, filename: str):
    """Gerenderte Seitenbilder (data/assets/<fach>/) ausliefern."""
    if not SUBJECT_ID_RE.match(subject_id):
        return jsonify({"error": "Ungueltige Fach-ID."}), 400
    # send_from_directory verhindert Path-Traversal ueber filename
    return send_from_directory(DATA_DIR / "assets" / subject_id, filename)


@app.get("/api/subjects")
def subjects():
    """Listet alle Faecher (= data/*.json) mit Namen und Groesse."""
    entries = []
    if DATA_DIR.is_dir():
        for f in DATA_DIR.glob("*.json"):
            if not SUBJECT_ID_RE.match(f.stem):
                continue
            entry = {"id": f.stem}
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
                entry["name"] = meta.get("subject") or f.stem
                entry["nodes"] = len(d.get("nodes") or [])
                entry["edges"] = len(d.get("edges") or [])
            except (json.JSONDecodeError, OSError):
                entry["name"] = f.stem
                entry["error"] = "Datei beschaedigt"
            entries.append(entry)
    entries.sort(key=lambda e: e["name"].lower())
    return jsonify(entries)


@app.get("/api/graph/<subject_id>")
def graph(subject_id: str):
    path = subject_path(subject_id)
    if path is None:
        return jsonify({"error": "Ungueltige Fach-ID."}), 400
    if not path.is_file():
        return jsonify({
            "error": f"Fach '{subject_id}' existiert nicht.",
            "hint": "Import: python extract.py pdfs/*.pdf --fach \"Name\" "
                    "oder python import_graph.py graph_data.json --fach \"Name\"",
        }), 404
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return jsonify({
            "error": f"{path.name} ist beschaedigt",
            "hint": "Extraktion/Import fuer dieses Fach erneut ausfuehren.",
        }), 500
    return jsonify(data)


ALLOWED_NODE_KEYS = {"id", "label", "definition", "category", "sources",
                     "transfer_question", "transfer_answer", "visualization", "centrality"}
ALLOWED_EDGE_KEYS = {"source", "target", "relation", "weight"}


def validate_graph(data: dict) -> list[str]:
    """Prueft vom Frontend gespeicherte Graphdaten, bevor sie auf die Platte gehen."""
    errors: list[str] = []
    nodes = data.get("nodes")
    edges = data.get("edges")
    if not isinstance(nodes, list):
        errors.append("'nodes' muss eine Liste sein.")
        nodes = []
    if not isinstance(edges, list):
        errors.append("'edges' muss eine Liste sein.")
        edges = []

    ids: set[str] = set()
    for i, n in enumerate(nodes):
        if not isinstance(n, dict):
            errors.append(f"nodes[{i}]: muss ein Objekt sein.")
            continue
        nid = n.get("id")
        if not isinstance(nid, str) or not nid.strip():
            errors.append(f"nodes[{i}]: 'id' fehlt oder ist leer.")
        elif nid in ids:
            errors.append(f"nodes[{i}]: doppelte id '{nid}'.")
        else:
            ids.add(nid)
        if not isinstance(n.get("label"), str) or not n["label"].strip():
            errors.append(f"nodes[{i}]: 'label' fehlt oder ist leer.")
        for key in ("definition", "category", "transfer_question", "transfer_answer", "visualization"):
            if key in n and not isinstance(n[key], str):
                errors.append(f"nodes[{i}]: '{key}' muss ein String sein.")
        for j, s in enumerate(n.get("sources", []) or []):
            if (not isinstance(s, dict) or not isinstance(s.get("pdf"), str)
                    or not isinstance(s.get("page"), int) or s["page"] < 0):
                errors.append(f"nodes[{i}].sources[{j}]: braucht 'pdf' (String) und 'page' (Zahl >= 0).")

    for i, e in enumerate(edges):
        if not isinstance(e, dict):
            errors.append(f"edges[{i}]: muss ein Objekt sein.")
            continue
        for end in ("source", "target"):
            if e.get(end) not in ids:
                errors.append(f"edges[{i}]: '{end}' verweist auf unbekannten Knoten '{e.get(end)}'.")
        if not isinstance(e.get("relation"), str) or not e["relation"].strip():
            errors.append(f"edges[{i}]: 'relation' fehlt oder ist leer.")
        if "weight" in e and (not isinstance(e["weight"], int) or e["weight"] < 1):
            errors.append(f"edges[{i}]: 'weight' muss eine ganze Zahl >= 1 sein.")

    return errors


@app.post("/api/graph/<subject_id>")
def save_graph(subject_id: str):
    """Speichert ein Fach; existiert die Datei nicht, wird das Fach neu angelegt."""
    path = subject_path(subject_id)
    if path is None:
        return jsonify({"error": "Ungueltige Fach-ID."}), 400

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request-Body muss ein JSON-Objekt sein."}), 400

    errors = validate_graph(data)
    if errors:
        return jsonify({"error": "Ungueltige Graphdaten.", "details": errors}), 400

    # Nur bekannte Felder uebernehmen (keine D3-Simulationsreste wie x/y/vx)
    clean = {
        "meta": data.get("meta") if isinstance(data.get("meta"), dict) else {},
        "nodes": [{k: v for k, v in n.items() if k in ALLOWED_NODE_KEYS} for n in data["nodes"]],
        "edges": [{k: v for k, v in e.items() if k in ALLOWED_EDGE_KEYS} for e in data["edges"]],
    }
    clean["meta"]["edited_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Atomar schreiben: erst Temp-Datei, dann ersetzen - kein kaputtes JSON bei Absturz
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return jsonify({"ok": True, "nodes": len(clean["nodes"]), "edges": len(clean["edges"])})


@app.delete("/api/graph/<subject_id>")
def delete_graph(subject_id: str):
    path = subject_path(subject_id)
    if path is None:
        return jsonify({"error": "Ungueltige Fach-ID."}), 400
    if not path.is_file():
        return jsonify({"error": f"Fach '{subject_id}' existiert nicht."}), 404
    path.unlink()
    return jsonify({"ok": True})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    print(f"Wissensgraph laeuft auf http://localhost:{args.port}")
    # Nur lokal binden - das Tool ist nicht fuer den Netzwerkzugriff gedacht
    app.run(host="127.0.0.1", port=args.port, debug=False)
