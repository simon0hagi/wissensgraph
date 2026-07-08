/* Wissensgraph-Frontend: laedt /api/graph, rendert einen zoombaren, klickbaren
   Force-Directed-Graphen (D3.js) und erlaubt Live-Bearbeitung, die per
   POST /api/graph zurueck in data/graph.json gespeichert wird. */

"use strict";

const svg = d3.select("#graph");
const messageEl = document.getElementById("message");
const statsEl = document.getElementById("stats");
const saveStatusEl = document.getElementById("save-status");

const CATEGORIES = ["Themenfeld", "Begriff", "Methode", "Theorie", "Person", "Formel", "Sonstiges"];
const CATEGORY_COLORS = d3.scaleOrdinal(
  CATEGORIES,
  ["#e8d44d", "#5aa9e6", "#7fc97f", "#e6a85a", "#d78fd0", "#e65a6a", "#9aa5b8"]
);

// ---------------------------------------------------------------------------
// Zustand: `graph` sind die sauberen Daten (Kanten als id-Strings) - die
// Simulation arbeitet immer auf Kopien. `positions` haelt das Layout ueber
// Re-Renders nach Bearbeitungen stabil.
// ---------------------------------------------------------------------------
let graph = null;
let selectedId = null;
const positions = new Map();

// Faecher/Module: jedes ist eine eigene Datei auf dem Server (data/<id>.json)
let subjects = [];
let currentSubject = null;

// Gerenderte Folienbilder des aktuellen Fachs: "pdf|seite" -> [dateiname, ...]
// (erzeugt von render_pages.py, liegt unter /assets/<fach>/index.json)
let assetIndex = {};

// Uebersichtsmodus: nur Themenfelder sichtbar, Klick klappt deren Konzepte auf/zu.
// Reiner View-Zustand - wird nicht gespeichert.
let overviewMode = true;
const expandedThemes = new Set();

// Vom aktuellen Render gesetzte Referenzen (fuer Suche, Auswahl, Fokus)
let nodeSel = null, linkSel = null, linkLabelSel = null, zoomBehavior = null, simNodes = [];

function showMessage(text) {
  messageEl.textContent = text;
  messageEl.classList.remove("hidden");
}

function slugifyJs(label) {
  return label.trim().toLowerCase()
    .replaceAll("ä", "ae").replaceAll("ö", "oe").replaceAll("ü", "ue").replaceAll("ß", "ss")
    .normalize("NFKD").replace(/[̀-ͯ]/g, "")
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "")
    .slice(0, 80);
}

function radius(d) { return 6 + 26 * Math.sqrt(d.centrality ?? 0); }

/* Anzeige-Label: redundanten "Themenfeld:"-Praefix weglassen (Farbe/Badge
   zeigen die Kategorie) und lange Namen in max. 3 Zeilen umbrechen, damit
   sie nicht einzeilig quer durch den Graphen laufen. */
const LABEL_LINE_CHARS = 16;

function labelLines(d) {
  const text = (d.label || "").replace(/^Themenfeld:\s*/i, "").trim();
  const words = text.split(/\s+/);
  const lines = [];
  let line = "";
  for (const w of words) {
    if (line && (line + " " + w).length > LABEL_LINE_CHARS) {
      lines.push(line);
      line = w;
    } else {
      line = line ? line + " " + w : w;
    }
    if (lines.length === 3) break;
  }
  if (lines.length < 3 && line) lines.push(line);
  else if (line) lines[2] = lines[2].slice(0, LABEL_LINE_CHARS - 1) + "…";
  return lines;
}

function neighborsOf(id) {
  const out = [];
  graph.edges.forEach((e, idx) => {
    if (e.source === id) out.push({ other: e.target, relation: e.relation, idx });
    else if (e.target === id) out.push({ other: e.source, relation: e.relation, idx });
  });
  return out;
}

function nodeById(id) { return graph.nodes.find(n => n.id === id); }

/* Themenfeld-Struktur: welche Detail-Konzepte haengen an welchem Themenfeld? */
function themeMembership() {
  const themeIds = new Set(graph.nodes.filter(n => n.category === "Themenfeld").map(n => n.id));
  const members = new Map();   // themenfeldId -> Set(detailIds)
  const attached = new Set();  // alle Detail-Konzepte, die an einem Themenfeld haengen
  const add = (t, m) => {
    if (!members.has(t)) members.set(t, new Set());
    members.get(t).add(m);
    attached.add(m);
  };
  for (const e of graph.edges) {
    const st = themeIds.has(e.source), tt = themeIds.has(e.target);
    if (st && !tt) add(e.source, e.target);
    else if (tt && !st) add(e.target, e.source);
  }
  return { themeIds, members, attached };
}

/* Aktuell sichtbare Knoten: ohne Uebersichtsmodus alle; sonst Themenfelder,
   nicht zugeordnete Konzepte und die Mitglieder aufgeklappter Themenfelder. */
function visibleNodeSet() {
  const { themeIds, members, attached } = themeMembership();
  if (!overviewMode || themeIds.size === 0) return new Set(graph.nodes.map(n => n.id));
  const vis = new Set();
  for (const n of graph.nodes) {
    if (themeIds.has(n.id) || !attached.has(n.id)) vis.add(n.id);
  }
  for (const t of expandedThemes) {
    for (const m of members.get(t) ?? []) vis.add(m);
  }
  return vis;
}

/* Klappt bei Bedarf die Themenfelder auf, zu denen ein Knoten gehoert.
   Liefert true, wenn sich die Sichtbarkeit geaendert hat (dann neu rendern). */
function ensureVisible(id) {
  if (visibleNodeSet().has(id)) return false;
  const { members } = themeMembership();
  for (const [theme, ms] of members) {
    if (ms.has(id)) expandedThemes.add(theme);
  }
  return true;
}

// ---------------------------------------------------------------------------
// Persistenz: nach jeder Bearbeitung Zentralitaet neu berechnen und speichern
// ---------------------------------------------------------------------------

let saveTimer = null;
function setSaveStatus(text, ok) {
  saveStatusEl.textContent = text;
  saveStatusEl.className = ok ? "ok" : "err";
  clearTimeout(saveTimer);
  if (ok) saveTimer = setTimeout(() => { saveStatusEl.textContent = ""; }, 2500);
}

async function persist() {
  const degree = new Map(graph.nodes.map(n => [n.id, 0]));
  for (const e of graph.edges) {
    degree.set(e.source, degree.get(e.source) + 1);
    degree.set(e.target, degree.get(e.target) + 1);
  }
  const denom = Math.max(1, graph.nodes.length - 1);
  for (const n of graph.nodes) n.centrality = +(degree.get(n.id) / denom).toFixed(4);

  if (!currentSubject) return;
  setSaveStatus("Speichern …", true);
  try {
    const res = await fetch(`/api/graph/${currentSubject}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(graph),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error((body.details || [body.error || res.statusText]).join("; "));
    }
    setSaveStatus("Gespeichert ✓", true);
    // Tab-Tooltip (Konzept-/Kantenzahl) aktuell halten
    const entry = subjects.find(s => s.id === currentSubject);
    if (entry) {
      entry.nodes = graph.nodes.length;
      entry.edges = graph.edges.length;
      renderTabs();
    }
  } catch (err) {
    setSaveStatus(`⚠ Nicht gespeichert: ${err.message}`, false);
  }
}

/* Nach einer Bearbeitung: speichern + neu rendern, Auswahl beibehalten. */
function mutate(reselectId = null) {
  persist();
  render(reselectId);
}

// ---------------------------------------------------------------------------
// Faecher (Tabs) & Laden
// ---------------------------------------------------------------------------

async function loadSubjects(preferId = null) {
  try {
    subjects = await (await fetch("/api/subjects")).json();
  } catch (err) {
    showMessage("⚠ Fächerliste konnte nicht geladen werden.\nLäuft der Server (python server.py)?");
    return;
  }
  const hash = decodeURIComponent(location.hash.slice(1));
  const pick =
    (preferId && subjects.some(s => s.id === preferId) && preferId) ||
    (subjects.some(s => s.id === hash) && hash) ||
    subjects[0]?.id || null;

  if (!pick) {
    currentSubject = null;
    graph = null;
    renderTabs();
    svg.selectAll("*").remove();
    statsEl.textContent = "";
    showMessage("Noch kein Fach vorhanden.\nLege mit „＋ Fach“ oben eines an — oder importiere:\npython extract.py pdfs/*.pdf --fach \"Mein Fach\"");
    return;
  }
  await switchSubject(pick);
}

async function switchSubject(id) {
  currentSubject = id;
  location.hash = id;
  selectedId = null;
  positions.clear();
  expandedThemes.clear();
  renderTabs();
  await loadGraph();
}

function renderTabs() {
  const nav = document.getElementById("tabs");
  const tabs = subjects.map(s => {
    const b = document.createElement("button");
    b.className = "tab" + (s.id === currentSubject ? " active" : "");
    b.textContent = s.error ? `⚠ ${s.name}` : s.name;
    b.title = s.error
      ? s.error
      : `${s.nodes} Konzepte · ${s.edges} Beziehungen — Doppelklick: umbenennen`;
    b.addEventListener("click", () => { if (s.id !== currentSubject) switchSubject(s.id); });
    b.addEventListener("dblclick", () => startRename(s, b));
    if (s.id === currentSubject) {
      const x = document.createElement("span");
      x.className = "tab-close";
      x.textContent = "✕";
      x.title = "Fach löschen";
      x.addEventListener("click", (e) => { e.stopPropagation(); deleteSubject(s); });
      b.appendChild(x);
    }
    return b;
  });
  const add = document.createElement("button");
  add.className = "tab tab-new";
  add.textContent = "＋ Fach";
  add.title = "Neues Fach/Modul anlegen";
  add.addEventListener("click", newSubject);
  nav.replaceChildren(...tabs, add);
}

async function newSubject() {
  const name = prompt("Name des neuen Fachs/Moduls:");
  if (!name || !name.trim()) return;
  const base = slugifyJs(name) || "fach";
  let id = base, i = 2;
  while (subjects.some(s => s.id === id)) id = `${base}-${i++}`;
  currentSubject = id;
  selectedId = null;
  positions.clear();
  graph = { meta: { subject: name.trim(), extractor: "manuell" }, nodes: [], edges: [] };
  await persist();
  await loadSubjects(id);
}

/* Umbenennen direkt im Tab: Doppelklick verwandelt den Tab in ein Eingabefeld.
   Enter/Klick daneben speichert, Escape bricht ab. */
function startRename(s, tabButton) {
  if (s.id !== currentSubject || !graph) return;  // nur das geladene Fach
  const input = document.createElement("input");
  input.className = "tab-rename";
  input.value = s.name;
  input.maxLength = 60;
  input.addEventListener("click", (e) => e.stopPropagation());

  let done = false;
  const finish = async (commit) => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    // Nochmal pruefen, dass das Fach noch geladen ist - sonst wuerde der Name
    // in einen inzwischen gewechselten Graphen geschrieben
    if (commit && name && name !== s.name && s.id === currentSubject && graph) {
      graph.meta.subject = name;
      s.name = name;
      await persist();
    }
    renderTabs();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") finish(true);
    else if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));

  tabButton.replaceChildren(input);
  input.focus();
  input.select();
}

async function deleteSubject(s) {
  if (!confirm(`Fach „${s.name}“ mit ${s.nodes ?? "?"} Konzepten endgültig löschen?`)) return;
  try {
    const res = await fetch(`/api/graph/${s.id}`, { method: "DELETE" });
    if (!res.ok) throw new Error((await res.json()).error || res.statusText);
  } catch (err) {
    setSaveStatus(`⚠ Löschen fehlgeschlagen: ${err.message}`, false);
    return;
  }
  currentSubject = null;
  await loadSubjects();
}

async function loadGraph() {
  let payload;
  try {
    const res = await fetch(`/api/graph/${currentSubject}`);
    payload = await res.json();
    if (!res.ok) {
      showMessage(`⚠ ${payload.error}\n${payload.hint || ""}`);
      graph = null;
      svg.selectAll("*").remove();
      return;
    }
  } catch (err) {
    showMessage("⚠ Graphdaten konnten nicht geladen werden.\nLäuft der Server (python server.py)?");
    return;
  }
  // Folienbilder-Index laden (existiert nur, wenn render_pages.py lief)
  assetIndex = {};
  try {
    const res = await fetch(`/assets/${currentSubject}/index.json`);
    if (res.ok) assetIndex = await res.json();
  } catch (err) { /* keine Bilder vorhanden - kein Fehler */ }

  graph = { meta: payload.meta || {}, nodes: payload.nodes || [], edges: payload.edges || [] };
  if (!graph.nodes.length) {
    showMessage("Dieses Fach ist noch leer.\nLege mit „＋ Konzept“ oben los — oder importiere mit\npython extract.py pdfs/*.pdf --fach \"Name\"");
  }
  render(null);
}

// ---------------------------------------------------------------------------
// Rendern
// ---------------------------------------------------------------------------

function render(reselectId) {
  svg.selectAll("*").remove();
  if (!graph.nodes.length) {
    statsEl.textContent = `0 Konzepte · 0 Beziehungen`;
    clearSelection();
    return;
  }
  messageEl.classList.add("hidden");

  // Sichtbarkeit (Uebersichtsmodus) und ausgeblendete Mitglieder pro Themenfeld
  const vis = visibleNodeSet();
  const { members } = themeMembership();
  const hiddenCount = new Map();
  for (const [theme, ms] of members) {
    hiddenCount.set(theme, [...ms].filter(m => !vis.has(m)).length);
  }

  // Kopien fuer die Simulation; gemerkte Positionen wiederverwenden
  const nodes = graph.nodes
    .filter(d => vis.has(d.id))
    .map(d => ({ ...d, ...(positions.get(d.id) || {}) }));
  const nodeMap = new Map(nodes.map(d => [d.id, d]));
  // Umgebrochene Label vorberechnen; die breiteste Zeile geht in die Kollision
  for (const d of nodes) {
    d._lines = labelLines(d);
    d._labelW = Math.max(...d._lines.map(l => l.length), 0) * 6.4; // ~11px-Font
  }
  const links = graph.edges
    .filter(e => nodeMap.has(e.source) && nodeMap.has(e.target))
    .map(d => ({ ...d }));
  simNodes = nodes;

  const filtered = nodes.length < graph.nodes.length;
  statsEl.textContent =
    `${nodes.length}${filtered ? ` von ${graph.nodes.length}` : ""} Konzepte` +
    ` · ${links.length}${filtered ? ` von ${graph.edges.length}` : ""} Beziehungen` +
    ` · Modus: ${graph.meta?.extractor ?? "?"}`;

  const width = svg.node().clientWidth;
  const height = svg.node().clientHeight;
  const container = svg.append("g");

  zoomBehavior = d3.zoom()
    .scaleExtent([0.15, 6])
    .on("zoom", (event) => container.attr("transform", event.transform));
  svg.call(zoomBehavior);

  const isHub = (end) => (typeof end === "object" ? end : nodeMap.get(end))?.category === "Themenfeld";
  const simulation = d3.forceSimulation(nodes)
    .force("link", d3.forceLink(links).id(d => d.id)
      // Naben-Kanten (Themenfeld) etwas laenger: dort haengen viele Labels
      .distance(d => (isHub(d.source) || isHub(d.target) ? 95 : 65) + 30 / (d.weight || 1)))
    .force("charge", d3.forceManyBody().strength(-360))
    .force("center", d3.forceCenter(width / 2, height / 2))
    // Sanfter Zug zur Mitte haelt auch unverbundene Teilgraphen im Blickfeld
    .force("x", d3.forceX(width / 2).strength(0.07))
    .force("y", d3.forceY(height / 2).strength(0.09))
    // Kollision beruecksichtigt neben dem Kreis auch die Label-Breite
    // (halbe Zeile, gedeckelt, damit das Layout nicht explodiert)
    .force("collision", d3.forceCollide()
      .radius(d => Math.max(radius(d) + 12, Math.min(62, d._labelW / 2 + 6))));
  if (positions.size) simulation.alpha(0.4);  // sanfter Neustart nach Bearbeitungen

  const link = container.append("g").selectAll("line")
    .data(links).join("line")
    .attr("class", "link")
    .attr("stroke-width", d => Math.min(1 + (d.weight || 1), 5));

  // Unsichtbare, breite Hover-Zonen: Label einer Kante erscheint beim Ueberfahren
  const linkHit = container.append("g").selectAll("line")
    .data(links).join("line")
    .attr("class", "link-hit")
    .on("mouseenter", (event, d) => linkLabel.filter(l => l === d).classed("visible", true))
    .on("mouseleave", () => syncLabelVisibility());
  linkHit.append("title").text(d => `${nodeMap.get(d.source.id ?? d.source)?.label ?? ""} — ${d.relation} → ${nodeMap.get(d.target.id ?? d.target)?.label ?? ""}`);

  const node = container.append("g").selectAll("g")
    .data(nodes).join("g")
    .attr("class", "node")
    .call(d3.drag()
      .on("start", (event, d) => {
        if (!event.active) simulation.alphaTarget(0.3).restart();
        d.fx = d.x; d.fy = d.y;
      })
      .on("drag", (event, d) => { d.fx = event.x; d.fy = event.y; })
      .on("end", (event, d) => {
        if (!event.active) simulation.alphaTarget(0);
        d.fx = null; d.fy = null;
      }));

  node.append("circle")
    .attr("r", radius)
    .attr("fill", d => CATEGORY_COLORS(d.category || "Sonstiges"));

  // Zaehler im Themenfeld-Kreis: wie viele Konzepte sind eingeklappt?
  node.filter(d => (hiddenCount.get(d.id) || 0) > 0)
    .append("text")
    .attr("class", "hub-count")
    .attr("text-anchor", "middle")
    .attr("dy", 4)
    .text(d => `+${hiddenCount.get(d.id)}`);

  // Mehrzeilige Labels: Zeilen von unten nach oben ueber dem Kreis stapeln
  node.append("text")
    .attr("text-anchor", "middle")
    .each(function (d) {
      const lineHeight = 12;
      const startY = -radius(d) - 7 - (d._lines.length - 1) * lineHeight;
      d._lines.forEach((line, i) => {
        d3.select(this).append("tspan")
          .attr("x", 0)
          .attr("y", startY + i * lineHeight)
          .text(line);
      });
    });

  // Kantenlabels ZULETZT anhaengen -> sie liegen ueber den Knoten und werden
  // dank Halo auch dann lesbar, wenn eine kurze Kante unter einem Kreis endet
  const linkLabel = container.append("g").selectAll("text")
    .data(links).join("text")
    .attr("class", "link-label")
    .attr("text-anchor", "middle")
    .attr("y", -5)
    .text(d => d.relation)
    .each(function (d) {
      d._fullText = d.relation;
      d._fullWidth = this.getComputedTextLength();
      d._shownText = d.relation;
    });

  nodeSel = node; linkSel = link; linkLabelSel = linkLabel;

  node.on("click", (event, d) => {
    event.stopPropagation();
    // Themenfeld im Uebersichtsmodus: Klick klappt die Mitglieder auf/zu
    if (overviewMode && d.category === "Themenfeld" && (members.get(d.id)?.size || 0) > 0) {
      if (expandedThemes.has(d.id)) expandedThemes.delete(d.id);
      else expandedThemes.add(d.id);
      selectedId = d.id;
      render(d.id);
      return;
    }
    selectNode(d.id);
  });
  svg.on("click", () => clearSelection());

  function syncLabelVisibility() {
    linkLabel.classed("visible", l =>
      selectedId !== null && (l.source.id === selectedId || l.target.id === selectedId));
  }
  render.syncLabelVisibility = syncLabelVisibility;

  simulation.on("tick", () => {
    link
      .attr("x1", d => d.source.x).attr("y1", d => d.source.y)
      .attr("x2", d => d.target.x).attr("y2", d => d.target.y);
    linkHit
      .attr("x1", d => d.source.x).attr("y1", d => d.source.y)
      .attr("x2", d => d.target.x).attr("y2", d => d.target.y);

    linkLabel.each(function (d) {
      const dx = d.target.x - d.source.x, dy = d.target.y - d.source.y;
      const dist = Math.hypot(dx, dy);
      const mx = (d.source.x + d.target.x) / 2, my = (d.source.y + d.target.y) / 2;
      let angle = Math.atan2(dy, dx) * 180 / Math.PI;
      if (angle > 90 || angle < -90) angle += 180;
      this.setAttribute("transform", `translate(${mx},${my}) rotate(${angle})`);

      // Passt das Label nicht zwischen die beiden Kreise, mit "…" kuerzen
      const avail = dist - radius(d.source) - radius(d.target) - 10;
      let text = d._fullText;
      if (avail < d._fullWidth) {
        const keep = Math.floor(d._fullText.length * (avail / d._fullWidth)) - 1;
        text = keep >= 3 ? d._fullText.slice(0, keep) + "…" : "…";
      }
      if (text !== d._shownText) {
        d._shownText = text;
        this.textContent = text;
      }
    });

    node.attr("transform", d => `translate(${d.x},${d.y})`);
    for (const d of nodes) positions.set(d.id, { x: d.x, y: d.y });
  });

  const usedCategories = [...new Set(nodes.map(n => n.category || "Sonstiges"))];
  document.getElementById("legend").replaceChildren(...usedCategories.map(c => {
    const div = document.createElement("div");
    div.className = "item";
    const dot = document.createElement("span");
    dot.className = "dot";
    dot.style.background = CATEGORY_COLORS(c);
    div.append(dot, document.createTextNode(c));
    return div;
  }));

  if (reselectId && nodeMap.has(reselectId)) selectNode(reselectId);
  else if (selectedId && nodeMap.has(selectedId)) selectNode(selectedId);
  else clearSelection();
}

// ---------------------------------------------------------------------------
// Auswahl & Sidebar (Ansichtsmodus)
// ---------------------------------------------------------------------------

function selectNode(id) {
  const d = nodeById(id);
  if (!d) return;
  selectedId = id;
  exitEditMode();

  const neighbors = neighborsOf(id);
  const connected = new Set([id, ...neighbors.map(n => n.other)]);
  nodeSel.classed("selected", n => n.id === id);
  nodeSel.classed("dimmed", n => !connected.has(n.id));
  linkSel.classed("dimmed", l => l.source.id !== id && l.target.id !== id);
  render.syncLabelVisibility?.();

  document.getElementById("sidebar-empty").classList.add("hidden");
  document.getElementById("sidebar-content").classList.remove("hidden");

  const cat = document.getElementById("node-category");
  cat.textContent = d.category || "Sonstiges";
  cat.style.background = CATEGORY_COLORS(d.category || "Sonstiges");
  document.getElementById("node-title").textContent = d.label;
  document.getElementById("node-definition").textContent =
    d.definition || "Keine Definition vorhanden.";
  document.getElementById("node-question").textContent = d.transfer_question || "—";

  // Visualisierung: KI-/nutzergeneriertes Markup nur im Sandbox-iframe rendern
  // (allow-scripts ohne allow-same-origin: kein Zugriff auf Seite oder Server)
  const vizBox = document.getElementById("node-viz");
  const vizFrame = document.getElementById("viz-frame");
  if (d.visualization) {
    vizBox.classList.remove("hidden");
    vizFrame.srcdoc =
      `<style>html,body{margin:0;background:#10141c;color:#e6ebf4;` +
      `font-family:system-ui,sans-serif}svg,canvas,img{max-width:100%}</style>` +
      d.visualization;
  } else {
    vizBox.classList.add("hidden");
    vizFrame.srcdoc = "";
  }

  // Musterloesung: eingeklappter Spoiler, damit man erst selbst nachdenkt
  const answerBox = document.getElementById("answer-box");
  const noAnswer = document.getElementById("no-answer");
  if (d.transfer_answer) {
    answerBox.classList.remove("hidden");
    noAnswer.classList.add("hidden");
    answerBox.open = false;
    document.getElementById("node-answer").textContent = d.transfer_answer;
  } else {
    answerBox.classList.add("hidden");
    noAnswer.classList.remove("hidden");
  }

  // Quellen: eingeklappt am Ende der Sidebar, Seiten pro PDF gruppiert
  const sourcesBox = document.getElementById("sources-box");
  sourcesBox.open = false;  // bei jedem Knotenwechsel wieder zuklappen
  const byPdf = new Map();
  for (const s of d.sources || []) {
    if (!byPdf.has(s.pdf)) byPdf.set(s.pdf, []);
    if (s.page > 0) byPdf.get(s.pdf).push(s.page);
  }
  const srcList = document.getElementById("node-sources");
  srcList.replaceChildren(...[...byPdf.entries()].map(([pdf, pages]) => {
    const li = document.createElement("li");
    const uniq = [...new Set(pages)].sort((a, b) => a - b);
    li.textContent = uniq.length
      ? `${pdf} — Seite${uniq.length > 1 ? "n" : ""} ${uniq.join(", ")}`
      : `${pdf} — ohne Seitenangabe`;

    // Gerenderte Folien als anklickbare Vorschaubilder (falls vorhanden)
    const thumbs = document.createElement("div");
    thumbs.className = "thumb-row";
    for (const page of uniq) {
      for (const file of assetIndex[`${pdf}|${page}`] || []) {
        const fig = document.createElement("figure");
        fig.className = "thumb";
        const img = document.createElement("img");
        img.src = `/assets/${currentSubject}/${file}`;
        img.loading = "lazy";
        img.alt = `Seite ${page}`;
        img.addEventListener("click", () => openLightbox(img.src));
        const cap = document.createElement("figcaption");
        cap.textContent = `S. ${page}`;
        fig.append(img, cap);
        thumbs.appendChild(fig);
      }
    }
    if (thumbs.children.length) li.appendChild(thumbs);
    return li;
  }));
  const refCount = (d.sources || []).length;
  document.getElementById("sources-summary").textContent =
    refCount ? `📄 Quellen (${refCount} Seitenreferenz${refCount > 1 ? "en" : ""})` : "📄 Quellen";
  if (!srcList.children.length) {
    const li = document.createElement("li");
    li.textContent = "Keine Seitenreferenz vorhanden.";
    srcList.appendChild(li);
  }

  const nbList = document.getElementById("node-neighbors");
  nbList.replaceChildren(...neighbors.map(nb => {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.textContent = nodeById(nb.other)?.label ?? nb.other;
    a.addEventListener("click", () => {
      // Verstecktes Nachbar-Konzept? Erst sein Themenfeld aufklappen.
      if (ensureVisible(nb.other)) render(nb.other);
      else selectNode(nb.other);
      focusNode(nb.other);
    });
    const rel = document.createElement("span");
    rel.className = "rel";
    rel.textContent = ` (${nb.relation}) `;
    const del = document.createElement("button");
    del.className = "mini danger";
    del.textContent = "✕";
    del.title = "Diese Verbindung löschen";
    del.addEventListener("click", () => {
      graph.edges.splice(nb.idx, 1);
      mutate(id);
    });
    li.append(a, rel, del);
    return li;
  }));
  if (!nbList.children.length) {
    const li = document.createElement("li");
    li.textContent = "Keine Verknüpfungen.";
    nbList.appendChild(li);
  }

  // Ziel-Auswahl fuer neue Verbindungen fuellen
  const relTarget = document.getElementById("rel-target");
  relTarget.replaceChildren(...graph.nodes
    .filter(n => n.id !== id)
    .sort((a, b) => a.label.localeCompare(b.label, "de"))
    .map(n => new Option(n.label, n.id)));
}

function clearSelection() {
  selectedId = null;
  exitEditMode();
  nodeSel?.classed("selected", false).classed("dimmed", false);
  linkSel?.classed("dimmed", false);
  render.syncLabelVisibility?.();
  document.getElementById("sidebar-content").classList.add("hidden");
  document.getElementById("sidebar-empty").classList.remove("hidden");
}

function focusNode(id) {
  const d = simNodes.find(n => n.id === id);
  if (!d || !zoomBehavior) return;
  const width = svg.node().clientWidth, height = svg.node().clientHeight;
  svg.transition().duration(600).call(
    zoomBehavior.transform,
    d3.zoomIdentity.translate(width / 2, height / 2).scale(1.8).translate(-d.x, -d.y)
  );
}

// ---------------------------------------------------------------------------
// Bearbeitungsmodus
// ---------------------------------------------------------------------------

function enterEditMode() {
  const d = nodeById(selectedId);
  if (!d) return;
  document.getElementById("node-view").classList.add("hidden");
  document.getElementById("node-edit").classList.remove("hidden");
  document.getElementById("edit-label").value = d.label;
  document.getElementById("edit-category").value = d.category || "Begriff";
  document.getElementById("edit-definition").value = d.definition || "";
  document.getElementById("edit-question").value = d.transfer_question || "";
  document.getElementById("edit-answer").value = d.transfer_answer || "";
  document.getElementById("edit-viz").value = d.visualization || "";
  document.getElementById("edit-sources").value = (d.sources || [])
    .filter(s => s.page > 0)
    .map(s => `${s.pdf}:${s.page}`).join(", ");
}

function exitEditMode() {
  document.getElementById("node-view").classList.remove("hidden");
  document.getElementById("node-edit").classList.add("hidden");
}

function parseSources(text) {
  const sources = [];
  for (const part of text.split(/[,;]/).map(s => s.trim()).filter(Boolean)) {
    const idx = part.lastIndexOf(":");
    const pdf = idx > 0 ? part.slice(0, idx).trim() : part;
    const page = idx > 0 ? Number(part.slice(idx + 1).trim()) : NaN;
    if (!pdf || !Number.isInteger(page) || page < 1) {
      return { error: `Quelle „${part}“ nicht lesbar — erwartet: datei.pdf:12` };
    }
    sources.push({ pdf, page });
  }
  return { sources };
}

function saveEdit() {
  const d = nodeById(selectedId);
  if (!d) return;
  const label = document.getElementById("edit-label").value.trim();
  if (label.length < 2) { alert("Der Name braucht mindestens 2 Zeichen."); return; }
  const parsed = parseSources(document.getElementById("edit-sources").value);
  if (parsed.error) { alert(parsed.error); return; }

  d.label = label;
  d.category = document.getElementById("edit-category").value;
  d.definition = document.getElementById("edit-definition").value.trim();
  d.transfer_question = document.getElementById("edit-question").value.trim();
  d.transfer_answer = document.getElementById("edit-answer").value.trim();
  d.visualization = document.getElementById("edit-viz").value.trim();
  d.sources = parsed.sources;
  mutate(selectedId);
}

function addNode() {
  if (!graph) { alert("Bitte zuerst ein Fach anlegen (＋ Fach)."); return; }
  const base = slugifyJs("Neues Konzept");
  let id = base, i = 2;
  while (nodeById(id)) id = `${base}-${i++}`;
  graph.nodes.push({
    id, label: "Neues Konzept", definition: "", category: "Begriff",
    sources: [], transfer_question: "", transfer_answer: "", centrality: 0,
  });
  messageEl.classList.add("hidden");
  mutate(id);
  enterEditMode();
  document.getElementById("edit-label").focus();
  document.getElementById("edit-label").select();
}

function deleteNode() {
  const d = nodeById(selectedId);
  if (!d) return;
  const nEdges = neighborsOf(d.id).length;
  if (!confirm(`Konzept „${d.label}“ und ${nEdges} Verbindung(en) löschen?`)) return;
  graph.edges = graph.edges.filter(e => e.source !== d.id && e.target !== d.id);
  graph.nodes = graph.nodes.filter(n => n.id !== d.id);
  positions.delete(d.id);
  selectedId = null;
  mutate(null);
}

function addRelation() {
  const target = document.getElementById("rel-target").value;
  const relation = document.getElementById("rel-type").value.trim();
  if (!target) { alert("Kein Zielkonzept ausgewählt."); return; }
  if (!relation) { alert("Bitte eine Beziehung angeben, z. B. „basiert auf“."); return; }
  const dup = graph.edges.some(e =>
    (e.source === selectedId && e.target === target) ||
    (e.source === target && e.target === selectedId));
  if (dup && !confirm("Zwischen diesen Konzepten existiert schon eine Verbindung. Trotzdem hinzufügen?")) return;
  graph.edges.push({ source: selectedId, target, relation, weight: 1 });
  document.getElementById("rel-type").value = "";
  mutate(selectedId);
}

// ---------------------------------------------------------------------------
// Statische Event-Bindings & Start
// ---------------------------------------------------------------------------

document.getElementById("edit-category").replaceChildren(
  ...CATEGORIES.map(c => new Option(c, c)));

document.getElementById("btn-add-node").addEventListener("click", addNode);
document.getElementById("btn-edit").addEventListener("click", enterEditMode);
document.getElementById("btn-cancel").addEventListener("click", exitEditMode);
document.getElementById("btn-save").addEventListener("click", saveEdit);
document.getElementById("btn-delete").addEventListener("click", deleteNode);
document.getElementById("btn-rel-add").addEventListener("click", addRelation);
document.getElementById("rel-type").addEventListener("keydown", (e) => {
  if (e.key === "Enter") addRelation();
});

document.getElementById("btn-overview").addEventListener("click", () => {
  overviewMode = !overviewMode;
  document.getElementById("btn-overview").classList.toggle("active", overviewMode);
  if (graph) render(selectedId);
});

document.getElementById("search").addEventListener("input", (e) => {
  if (!nodeSel) return;
  const q = e.target.value.trim().toLowerCase();
  if (!q) { nodeSel.classed("dimmed", false); linkSel.classed("dimmed", false); return; }
  const matches = new Set(graph.nodes.filter(n => n.label.toLowerCase().includes(q)).map(n => n.id));
  // Treffer in eingeklappten Themenfeldern erst sichtbar machen
  let expanded = false;
  for (const id of matches) if (ensureVisible(id)) expanded = true;
  if (expanded) render(selectedId);
  nodeSel.classed("dimmed", n => !matches.has(n.id));
  linkSel.classed("dimmed", l => !matches.has(l.source.id) && !matches.has(l.target.id));
  if (matches.size === 1) selectNode([...matches][0]);
});

// Lightbox: Folienbild in gross, Klick irgendwo schliesst
function openLightbox(src) {
  document.getElementById("lightbox-img").src = src;
  document.getElementById("lightbox").classList.remove("hidden");
}
document.getElementById("lightbox").addEventListener("click", () => {
  document.getElementById("lightbox").classList.add("hidden");
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") document.getElementById("lightbox").classList.add("hidden");
});

window.addEventListener("hashchange", () => {
  const hash = decodeURIComponent(location.hash.slice(1));
  if (hash && hash !== currentSubject && subjects.some(s => s.id === hash)) switchSubject(hash);
});

loadSubjects();
