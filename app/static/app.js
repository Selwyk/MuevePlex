// Plex Mover — frontend sin dependencias
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const fmtBytes = (n) => {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i >= 3 ? 1 : 0).replace(".", ",")} ${u[i]}`;
};
const fmtDate = (t) => t ? new Date(t * 1000).toLocaleDateString("es-ES", { day: "2-digit", month: "short", year: "numeric" }) : "";
const fmtDur = (s) => {
  if (!isFinite(s) || s <= 0) return "";
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
};
const seasonName = (s) => s.index === 0 ? "Especiales" : (s.index != null ? `Temporada ${s.index}` : s.title);
const stateLabel = { watched: "Vista", partial: "A medias", unwatched: "Sin ver" };
const CHECK = `<svg viewBox="0 0 24 24" width="12" height="12"><path d="m5 12 5 5 9-10" fill="none" stroke="#1b1405" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const ICON_DIR = `<svg viewBox="0 0 24 24" width="18" height="18"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" fill="currentColor" opacity=".9"/></svg>`;
const ICON_FILE = `<svg viewBox="0 0 24 24" width="18" height="18"><path d="M6 3h8l4 4v14H6z" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M14 3v4h4" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`;
const ICON_VIDEO = `<svg viewBox="0 0 24 24" width="18" height="18"><rect x="3" y="5" width="18" height="14" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="m10 9 5 3-5 3z" fill="currentColor"/></svg>`;
const VIDEO_RE = /\.(mkv|mp4|avi|m4v|mov|wmv|ts|m2ts|mpg|mpeg|webm|flv|iso|vob)$/i;

// ------------------------------------------------------------------ API
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* nada */ }
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "bad" ? 7000 : 3500);
}

// ------------------------------------------------------------------ estado
const S = {
  sections: [],
  src: null, dst: null, dstLoc: 0,
  items: [], dstItems: [],
  ratings: {},          // key -> {imdb, rt, tmdb}
  ratingsAsked: new Set(),
  filter: { q: "", state: "all", sort: "title" },
  sel: new Map(),       // key -> {key, kind, label, sub, size}
  limit: 150,
  tab: "sel",
  diskPath: "",
  jobs: [],
  currentJob: null,
};
const LS = "plexmover.v1";
function savePrefs() {
  try { localStorage.setItem(LS, JSON.stringify({ src: S.src, dst: S.dst, dstLoc: S.dstLoc, filter: S.filter })); } catch { /* sin almacenamiento */ }
}
function loadPrefs() {
  try { return JSON.parse(localStorage.getItem(LS) || "{}"); } catch { return {}; }
}
const sec = (k) => S.sections.find((s) => s.key === k);

// ------------------------------------------------------------------ arranque
async function init() {
  const prefs = loadPrefs();
  Object.assign(S.filter, prefs.filter || {});
  $("#q").value = S.filter.q;
  $("#sort").value = S.filter.sort;
  $$("#stateSeg button").forEach((b) => b.classList.toggle("on", b.dataset.v === S.filter.state));

  api("/api/status").then((st) => {
    const c = $("#conn");
    c.className = `conn ${st.plex ? (st.all_ok ? "ok" : "warn") : "bad"}`;
    c.querySelector("span").textContent = st.plex ? `${st.server || "Plex"}` : "Plex no responde";
    const lines = (st.servers || []).map((x) => x.ok ? `${x.name}: Plex ${x.version || ""}` : `${x.name}: no responde (${x.error})`);
    c.title = `${lines.join("\n")}\nTMDb: ${st.tmdb ? "sí" : "no"} · OMDb: ${st.omdb ? "sí" : "no"}`;
    if (st.plex && !st.all_ok) toast(`Un servidor Plex no responde: ${st.error}`, "bad");
    if (!st.tmdb && !st.omdb) toast("Sin claves de TMDb/OMDb: solo se mostrarán las notas que tenga Plex");
  }).catch(() => {});

  try {
    S.sections = await api("/api/sections");
  } catch (e) {
    $("#list").innerHTML = `<div class="empty"><b>No se pudo conectar con Plex.</b><br>${esc(e.message)}</div>`;
    return;
  }
  fillSelects(prefs);
  bind();
  refreshJobs();
  if (S.src) loadSource();
  if (S.dst) loadDest();
}

function fillSelects(prefs) {
  $("#src").innerHTML = `<option value="">Elige biblioteca…</option>` + groupedOptions(S.sections.filter((s) => !s.folder));
  S.src = sec(prefs.src) && !sec(prefs.src).folder ? prefs.src : null;
  $("#src").value = S.src || "";
  S.dst = sec(prefs.dst) ? prefs.dst : null;
  S.dstLoc = prefs.dstLoc || 0;
  fillDst();
}

// Opciones agrupadas por servidor Plex; las carpetas sin Plex (DEST_FOLDERS) van al final
function groupedOptions(list, disabledKey = null) {
  const kind = (s) => s.folder ? "Carpeta" : s.type === "movie" ? "Películas" : "Series";
  const opt = (s) => `<option value="${s.key}" ${s.key === disabledKey ? "disabled" : ""}>${esc(s.folder ? s.title : s.label || s.title)} · ${kind(s)}</option>`;
  const groups = new Map();
  for (const s of list) {
    const g = s.folder ? "Carpetas (sin Plex)" : s.server || "Plex";
    if (!groups.has(g)) groups.set(g, []);
    groups.get(g).push(s);
  }
  if (groups.size === 1 && !list.some((s) => s.folder)) return list.map(opt).join("");
  return [...groups].map(([g, xs]) => `<optgroup label="${esc(g)}">${xs.map(opt).join("")}</optgroup>`).join("");
}

function fillDst() {
  const src = sec(S.src);
  const cands = S.sections.filter((s) => s.folder || !src || (s.type === src.type));
  $("#dst").innerHTML = `<option value="">Elige destino…</option>` + groupedOptions(cands, S.src);
  if (!cands.some((s) => s.key === S.dst) || S.dst === S.src) S.dst = null;
  $("#dst").value = S.dst || "";
  const d = sec(S.dst);
  const locSel = $("#dstLoc");
  if (d && d.locations.length > 1) {
    locSel.hidden = false;
    locSel.innerHTML = d.locations.map((p, i) => `<option value="${i}">${esc(p)}${d.accessible[i] ? "" : " (no accesible)"}</option>`).join("");
    if (S.dstLoc >= d.locations.length) S.dstLoc = 0;
    locSel.value = String(S.dstLoc);
  } else {
    locSel.hidden = true;
    S.dstLoc = 0;
  }
  updatePlanBtn();
}

// ------------------------------------------------------------------ eventos
function bind() {
  $("#src").addEventListener("change", (e) => {
    if (S.sel.size && !confirm("Cambiar de biblioteca de origen vacía la selección. ¿Continuar?")) {
      e.target.value = S.src; return;
    }
    S.src = e.target.value || null;
    S.sel.clear();
    fillDst(); savePrefs(); renderSel(); loadSource();
    if (!S.dst) clearDest();
  });
  $("#dst").addEventListener("change", (e) => {
    S.dst = e.target.value || null; S.dstLoc = 0; S.diskPath = "";
    fillDst(); savePrefs(); loadDest();
  });
  $("#dstLoc").addEventListener("change", (e) => {
    S.dstLoc = +e.target.value; S.diskPath = ""; savePrefs(); renderDisk();
  });
  let qT;
  $("#q").addEventListener("input", (e) => {
    clearTimeout(qT);
    qT = setTimeout(() => { S.filter.q = e.target.value; S.limit = 150; savePrefs(); renderList(); }, 120);
  });
  $("#stateSeg").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    S.filter.state = b.dataset.v; S.limit = 150;
    $$("#stateSeg button").forEach((x) => x.classList.toggle("on", x === b));
    savePrefs(); renderList();
  });
  $("#sort").addEventListener("change", (e) => { S.filter.sort = e.target.value; savePrefs(); renderList(); });
  $("#reload").addEventListener("click", () => { loadSource(true); if (S.dst) loadDest(true); });

  $("#list").addEventListener("click", onListClick);
  $(".tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    S.tab = b.dataset.tab;
    $$(".tabs button").forEach((x) => x.classList.toggle("on", x === b));
    $$(".tab").forEach((t) => { t.hidden = t.id !== `tab-${S.tab}`; });
    if (S.tab === "ddisk") renderDisk();
    if (S.tab === "dplex") renderDestPlex();
  });
  $("#selList").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rm]"); if (!b) return;
    S.sel.delete(b.dataset.rm); renderSel(); syncChecks();
  });
  $("#clearSel").addEventListener("click", () => { S.sel.clear(); renderSel(); syncChecks(); });
  $("#planBtn").addEventListener("click", makePlan);
  $("#dq").addEventListener("input", renderDestPlex);
  $("#crumbs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-p]"); if (!b) return;
    S.diskPath = b.dataset.p; renderDisk();
  });
  $("#diskList").addEventListener("click", (e) => {
    const r = e.target.closest(".drow.dir"); if (!r) return;
    S.diskPath = r.dataset.p; renderDisk();
  });

  $("#queueBtn").addEventListener("click", () => openDrawer(true));
  $("#drawerClose").addEventListener("click", () => openDrawer(false));
  $("#scrim").addEventListener("click", () => openDrawer(false));
  $("#jobs").addEventListener("click", onJobsClick);
  $("#modal").addEventListener("click", onModalClick);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { if (!$("#modal").hidden) closeModal(); else openDrawer(false); }
  });
}

// ------------------------------------------------------------------ origen
async function loadSource(force = false) {
  const list = $("#list");
  const s = sec(S.src);
  $("#srcTitle").textContent = s ? s.title : "Origen";
  $("#srcCount").textContent = "";
  if (!s) { list.innerHTML = `<div class="empty">Elige una biblioteca de origen.</div>`; return; }
  list.innerHTML = Array.from({ length: 8 }, () => `<div class="skeleton"></div>`).join("");
  $("#reload").classList.add("spin");
  try {
    const data = await api(`/api/sections/${S.src}/items${force ? "?refresh=1" : ""}`);
    S.items = data.items;
    for (const it of S.items) if (!S.ratings[it.key]) S.ratings[it.key] = { ...it.ratings };
    S.limit = 150;
    renderList();
  } catch (e) {
    list.innerHTML = `<div class="empty"><b>Error cargando la biblioteca.</b><br>${esc(e.message)}</div>`;
  } finally {
    $("#reload").classList.remove("spin");
  }
}

function matchesState(st) { return S.filter.state === "all" || S.filter.state === st; }

function filtered() {
  const q = S.filter.q.trim().toLowerCase();
  let out = [];
  for (const it of S.items) {
    if (q && !(it.title || "").toLowerCase().includes(q)) continue;
    if (it.kind === "movie") {
      if (matchesState(it.state)) out.push(it);
    } else {
      const seasons = it.seasons.filter((s) => matchesState(s.state));
      if (seasons.length) out.push({ ...it, _seasons: seasons });
    }
  }
  const r = (it, k) => S.ratings[it.key]?.[k] ?? -1;
  const sorters = {
    title: (a, b) => (a.title || "").localeCompare(b.title || "", "es", { sensitivity: "base" }),
    added: (a, b) => (b.addedAt || 0) - (a.addedAt || 0),
    year: (a, b) => (b.year || 0) - (a.year || 0),
    imdb: (a, b) => r(b, "imdb") - r(a, "imdb"),
    rt: (a, b) => r(b, "rt") - r(a, "rt"),
    tmdb: (a, b) => r(b, "tmdb") - r(a, "tmdb"),
    size: (a, b) => (b.size || 0) - (a.size || 0),
  };
  out.sort(sorters[S.filter.sort] || sorters.title);
  return out;
}

function ratingsHtml(key) {
  const r = S.ratings[key] || {};
  const loading = !S.ratingsAsked.has(key) && !(r.imdb != null && r.rt != null && r.tmdb != null);
  const pill = (cls, label, v, fmt) => {
    const has = v != null;
    return `<span class="rp ${cls} ${has ? "" : loading ? "loading" : "none"}"><b>${label}</b><span>${has ? fmt(v) : "—"}</span></span>`;
  };
  return pill("imdb", "IMDb", r.imdb, (v) => v.toFixed(1).replace(".", ",")) +
    pill("rt", "RT", r.rt, (v) => `${v}%`) +
    pill("tmdb", "TMDb", r.tmdb, (v) => v.toFixed(1).replace(".", ","));
}

const thumbUrl = (u, w = 88, h = 132) => u ? `/api/thumb?u=${encodeURIComponent(u)}&w=${w}&h=${h}&s=${encodeURIComponent(S.src || "")}` : "";

function renderList() {
  const list = $("#list");
  const rows = filtered();
  const isShow = sec(S.src)?.type === "show";
  const unit = isShow
    ? `${rows.length} series · ${rows.reduce((n, r) => n + r._seasons.length, 0)} temporadas`
    : `${rows.length} películas`;
  $("#srcCount").textContent = unit;
  if (!rows.length) {
    list.innerHTML = `<div class="empty">Nada coincide con los filtros.</div>`;
    return;
  }
  const html = rows.slice(0, S.limit).map((it) => it.kind === "movie" ? movieRow(it) : showCard(it)).join("");
  const more = rows.length > S.limit ? `<button class="btn ghost more" data-more>Mostrar más (${rows.length - S.limit})</button>` : "";
  list.innerHTML = html + more;
  observeRatings();
}

function movieRow(it) {
  const on = S.sel.has(it.key);
  return `<div class="row ${on ? "sel" : ""}" data-key="${it.key}" data-rk="${it.key}" data-kind="movie">
    <span class="check">${CHECK}</span>
    <div class="poster" style="background-image:url('${thumbUrl(it.thumb)}')"></div>
    <div class="ttl"><div class="t" title="${esc(it.title)}">${esc(it.title)}</div>
      <div class="s">${it.year || ""}<span class="state ${it.state}">${stateLabel[it.state]}</span>${it.files > 1 ? `<span>${it.files} ficheros</span>` : ""}</div></div>
    <div class="ratings">${ratingsHtml(it.key)}</div>
    <div class="size">${fmtBytes(it.size)}</div>
  </div>`;
}

function showCard(it) {
  const seasons = it._seasons;
  const nSel = seasons.filter((s) => S.sel.has(s.key)).length;
  const headCls = nSel === 0 ? "" : nSel === seasons.length ? "on" : "mixed";
  const size = seasons.reduce((n, s) => n + s.size, 0);
  return `<div class="show" data-rk="${it.key}" data-show="${it.key}">
    <div class="show-head" data-toggle-show="${it.key}">
      <span class="check ${headCls}">${CHECK}</span>
      <div class="poster big" style="background-image:url('${thumbUrl(it.thumb, 104, 156)}')"></div>
      <div class="ttl"><div class="t" title="${esc(it.title)}">${esc(it.title)}</div>
        <div class="s">${it.year || ""}<span>${it.seasons.length} temporada${it.seasons.length === 1 ? "" : "s"}</span></div></div>
      <div class="ratings">${ratingsHtml(it.key)}</div>
      <div class="size">${fmtBytes(size)}</div>
    </div>
    <div class="seasons">${seasons.map((s) => seasonRow(it, s)).join("")}</div>
  </div>`;
}

function seasonRow(show, s) {
  const on = S.sel.has(s.key);
  const pct = s.leafCount ? Math.round((s.viewed / s.leafCount) * 100) : 0;
  return `<div class="season ${on ? "sel" : ""}" data-key="${s.key}" data-kind="season" data-show-key="${show.key}">
    <span class="check">${CHECK}</span>
    <span class="sn">${esc(seasonName(s))}</span>
    <span class="prog"><span class="bar"><i class="${pct === 100 ? "full" : ""}" style="width:${pct}%"></i></span>${s.viewed}/${s.leafCount} vistos</span>
    <span class="eps">${s.files} fich.</span>
    <span class="size">${fmtBytes(s.size)}</span>
  </div>`;
}

function findSeason(showKey, key) {
  const show = S.items.find((x) => x.key === showKey);
  return [show, show?.seasons.find((s) => s.key === key)];
}

function toggleSel(entry, force) {
  const on = force ?? !S.sel.has(entry.key);
  if (on) S.sel.set(entry.key, entry); else S.sel.delete(entry.key);
}

function onListClick(e) {
  if (e.target.closest("[data-more]")) { S.limit += 300; renderList(); return; }
  const season = e.target.closest(".season");
  if (season) {
    const [show, s] = findSeason(season.dataset.showKey, season.dataset.key);
    toggleSel({ key: s.key, kind: "season", label: show.title, sub: seasonName(s), size: s.size });
    renderSel(); syncChecks(); return;
  }
  const head = e.target.closest("[data-toggle-show]");
  if (head) {
    const showKey = head.dataset.toggleShow;
    const show = S.items.find((x) => x.key === showKey);
    const visible = show.seasons.filter((s) => matchesState(s.state));
    const allOn = visible.every((s) => S.sel.has(s.key));
    visible.forEach((s) => toggleSel({ key: s.key, kind: "season", label: show.title, sub: seasonName(s), size: s.size }, !allOn));
    renderSel(); syncChecks(); return;
  }
  const row = e.target.closest(".row");
  if (row) {
    const it = S.items.find((x) => x.key === row.dataset.key);
    toggleSel({ key: it.key, kind: "movie", label: it.title, sub: it.year ? String(it.year) : "", size: it.size });
    renderSel(); syncChecks();
  }
}

function syncChecks() {
  $$("#list .row, #list .season").forEach((el) => el.classList.toggle("sel", S.sel.has(el.dataset.key)));
  $$("#list .show").forEach((card) => {
    const seasons = $$(".season", card);
    const n = seasons.filter((x) => S.sel.has(x.dataset.key)).length;
    const c = $(".show-head .check", card);
    c.classList.toggle("on", n > 0 && n === seasons.length);
    c.classList.toggle("mixed", n > 0 && n < seasons.length);
  });
  if (S.tab === "dplex") renderDestPlex();
}

// ------------------------------------------------------------------ puntuaciones (perezosas)
let ratingsObs, ratingsQueue = new Set(), ratingsTimer;
function observeRatings() {
  ratingsObs?.disconnect();
  ratingsObs = new IntersectionObserver((entries) => {
    for (const en of entries) {
      if (!en.isIntersecting) continue;
      const k = en.target.dataset.rk;
      ratingsObs.unobserve(en.target);
      const r = S.ratings[k] || {};
      if (S.ratingsAsked.has(k) || (r.imdb != null && r.rt != null && r.tmdb != null)) continue;
      ratingsQueue.add(k);
    }
    clearTimeout(ratingsTimer);
    ratingsTimer = setTimeout(flushRatings, 250);
  }, { root: $("#list"), rootMargin: "300px" });
  $$("#list [data-rk]").forEach((el) => ratingsObs.observe(el));
}

async function flushRatings() {
  const keys = [...ratingsQueue].slice(0, 40);
  if (!keys.length) return;
  keys.forEach((k) => { ratingsQueue.delete(k); S.ratingsAsked.add(k); });
  const section = S.src;
  try {
    const res = await api("/api/ratings", { method: "POST", body: { section, keys } });
    if (section !== S.src) return;
    Object.entries(res).forEach(([k, v]) => { S.ratings[k] = { ...S.ratings[k], ...v }; });
  } catch { /* se queda sin nota */ }
  keys.forEach((k) => $$(`#list [data-rk="${k}"] .ratings`).forEach((el) => { el.innerHTML = ratingsHtml(k); }));
  if (ratingsQueue.size) flushRatings();
}

// ------------------------------------------------------------------ selección
function renderSel() {
  const items = [...S.sel.values()];
  $("#selCount").textContent = items.length;
  const total = items.reduce((n, x) => n + (x.size || 0), 0);
  $("#selTotal").textContent = fmtBytes(total);
  if (!items.length) {
    $("#selList").innerHTML = `<div class="empty">Marca películas o temporadas en la lista de la izquierda.</div>`;
  } else {
    items.sort((a, b) => (a.label + a.sub).localeCompare(b.label + b.sub, "es", { numeric: true }));
    $("#selList").innerHTML = items.map((x) => `<div class="sel-item">
      <div><div class="t" title="${esc(x.label)}">${esc(x.label)}</div><div class="s">${esc(x.sub)}</div></div>
      <span class="size">${fmtBytes(x.size)}</span>
      <button class="icon-btn" data-rm="${x.key}" title="Quitar"><svg viewBox="0 0 24 24" width="14" height="14"><path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg></button>
    </div>`).join("");
  }
  updatePlanBtn();
}

function updatePlanBtn() {
  const b = $("#planBtn");
  b.disabled = !S.sel.size || !S.src || !S.dst || S.src === S.dst;
  b.title = !S.dst ? "Elige un destino" : "";
}

// ------------------------------------------------------------------ destino
function clearDest() {
  S.dstItems = [];
  $("#dplexList").innerHTML = `<div class="empty">Elige un destino.</div>`;
  $("#diskList").innerHTML = `<div class="empty">Elige un destino.</div>`;
  $("#crumbs").innerHTML = "";
}

async function loadDest(force = false) {
  if (!S.dst) { clearDest(); return; }
  if (sec(S.dst)?.folder) {
    S.dstItems = [];
    $("#dplexList").innerHTML = `<div class="empty">Este destino es una carpeta sin Plex: mira su contenido en «Destino en disco».<br>El Plex que la tenga como biblioteca verá lo que muevas en su próximo escaneo.</div>`;
    if (S.tab === "ddisk") renderDisk();
    return;
  }
  $("#dplexList").innerHTML = Array.from({ length: 6 }, () => `<div class="skeleton" style="height:44px"></div>`).join("");
  try {
    const data = await api(`/api/sections/${S.dst}/items${force ? "?refresh=1" : ""}`);
    S.dstItems = data.items;
  } catch (e) {
    S.dstItems = [];
    $("#dplexList").innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  renderDestPlex();
  if (S.tab === "ddisk") renderDisk();
}

function renderDestPlex() {
  if (!S.dst) return clearDest();
  if (sec(S.dst)?.folder) return;
  const q = $("#dq").value.trim().toLowerCase();
  const selTitles = new Set([...S.sel.values()].map((x) => x.label.toLowerCase()));
  const selSeason = new Set([...S.sel.values()].filter((x) => x.kind === "season").map((x) => `${x.label.toLowerCase()}|${x.sub}`));
  const rows = S.dstItems.filter((it) => !q || (it.title || "").toLowerCase().includes(q));
  if (!rows.length) { $("#dplexList").innerHTML = `<div class="empty">${S.dstItems.length ? "Sin resultados." : "La biblioteca de destino está vacía."}</div>`; return; }
  $("#dplexList").innerHTML = rows.slice(0, 400).map((it) => {
    const hit = selTitles.has((it.title || "").toLowerCase());
    if (it.kind === "movie") {
      return `<div class="drow ${hit ? "hl" : ""}" title="${hit ? "Coincide con algo que tienes seleccionado" : ""}">${ICON_VIDEO}<span class="nm">${esc(it.title)} <span class="muted">${it.year || ""}</span></span><span class="meta">${fmtBytes(it.size)}</span></div>`;
    }
    const chips = it.seasons.map((s) => {
      const h = selSeason.has(`${(it.title || "").toLowerCase()}|${seasonName(s)}`);
      return `<span class="chip ${h ? "hit" : ""}" title="${esc(seasonName(s))}: ${s.files} ficheros, ${fmtBytes(s.size)}">${s.index === 0 ? "Esp." : `T${s.index}`}</span>`;
    }).join("");
    return `<div class="dgroup"><div class="t">${esc(it.title)} <span class="muted small">${it.year || ""} · ${fmtBytes(it.size)}</span></div><div class="chips">${chips}</div></div>`;
  }).join("");
}

async function renderDisk() {
  if (!S.dst) return clearDest();
  const d = sec(S.dst);
  const parts = S.diskPath ? S.diskPath.split("/") : [];
  const root = d.locations[S.dstLoc] || d.locations[0];
  $("#crumbs").innerHTML = `<button data-p="" title="${esc(root)}">${esc(root.split("/").pop() || root)}</button>` +
    parts.map((p, i) => `<span class="sep">/</span><button data-p="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</button>`).join("");
  $("#diskList").innerHTML = `<div class="skeleton" style="height:36px"></div><div class="skeleton" style="height:36px"></div>`;
  try {
    const res = await api(`/api/browse?section=${S.dst}&loc=${S.dstLoc}&path=${encodeURIComponent(S.diskPath)}`);
    if (!res.entries.length) { $("#diskList").innerHTML = `<div class="empty">Carpeta vacía.</div><div class="dnote">${esc(res.root)}/${esc(res.path)}</div>`; return; }
    const dirs = res.entries.filter((e) => e.dir).length;
    const files = res.entries.length - dirs;
    const bytes = res.entries.reduce((n, e) => n + (e.size || 0), 0);
    $("#diskList").innerHTML = res.entries.map((e) => {
      const p = res.path ? `${res.path}/${e.name}` : e.name;
      if (e.dir) return `<div class="drow dir" data-p="${esc(p)}">${ICON_DIR}<span class="nm" title="${esc(e.name)}">${esc(e.name)}</span><span class="meta">${e.count ?? "?"} elem. · ${fmtDate(e.mtime)}</span></div>`;
      return `<div class="drow">${VIDEO_RE.test(e.name) ? ICON_VIDEO : ICON_FILE}<span class="nm" title="${esc(e.name)}">${esc(e.name)}</span><span class="meta">${fmtBytes(e.size)} · ${fmtDate(e.mtime)}</span></div>`;
    }).join("") + `<div class="dnote">${dirs} carpetas · ${files} ficheros${files ? ` · ${fmtBytes(bytes)}` : ""}</div>`;
  } catch (e) {
    $("#diskList").innerHTML = `<div class="empty"><b>No se puede leer la carpeta.</b><br>${esc(e.message)}</div>`;
  }
}

// ------------------------------------------------------------------ plan y conflictos
async function makePlan() {
  const b = $("#planBtn");
  b.disabled = true; b.textContent = "Comprobando…";
  try {
    const selection = [...S.sel.values()].map((x) => ({ key: x.key, kind: x.kind }));
    const job = await api("/api/plan", { method: "POST", body: { src: S.src, dst: S.dst, dst_location: S.dstLoc, selection } });
    openModal(job);
  } catch (e) {
    toast(e.message, "bad");
  } finally {
    b.textContent = "Comprobar y mover"; updatePlanBtn();
  }
}

function openModal(job) {
  S.currentJob = job;
  $("#modal").hidden = false;
  renderModal();
}
function closeModal() { $("#modal").hidden = true; S.currentJob = null; }

const statusText = {
  blocked: "Bloqueado", needs_decision: "Pendiente de decidir", ready: "Listo", queued: "En cola", running: "Moviendo",
  done: "Terminado", done_with_errors: "Terminado con avisos", failed: "Error", cancelled: "Cancelado",
};

function renderModal() {
  const j = S.currentJob;
  const st = j.stats || {};
  const editable = ["needs_decision", "ready"].includes(j.status);
  $("#modalTitle").textContent = editable || j.status === "blocked" ? "Revisión antes de mover" : `Movimiento · ${statusText[j.status] || j.status}`;
  $("#modalRoute").innerHTML = `${esc(j.src_title)} → ${esc(j.dst_title)} <span class="muted">· ${esc(j.dst_root)}</span>`;

  const space = (st.space || []).map((s) => `${fmtBytes(s.free)} libres`).join(" · ");
  let html = `<div class="stats">
    <div class="stat"><div class="k">Elementos</div><div class="v">${st.items ?? 0}</div><div class="d">${st.files ?? 0} ficheros</div></div>
    <div class="stat"><div class="k">Tamaño</div><div class="v">${fmtBytes(st.bytes)}</div><div class="d">en total</div></div>
    <div class="stat"><div class="k">Instantáneo</div><div class="v">${fmtBytes(st.same_device_bytes)}</div><div class="d">mismo disco: solo se renombra</div></div>
    <div class="stat"><div class="k">A copiar</div><div class="v">${fmtBytes(st.copy_bytes)}</div><div class="d">${space || "entre discos, en el servidor"}</div></div>
  </div>`;

  if (j.errors?.length) {
    html += `<div class="callout bad"><h4>No se puede mover así</h4><ul>${j.errors.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></div>`;
  }
  const exists = j.conflicts.filter((c) => c.kind === "exists");
  const dups = j.conflicts.filter((c) => c.kind === "duplicate");
  if (editable && !j.conflicts.length) {
    html += `<div class="callout ok"><h4>Sin conflictos</h4>Ninguno de los ${st.files} ficheros existe en el destino y nada de lo seleccionado está ya en esa biblioteca.</div>`;
  }
  if (dups.length) {
    html += `<div class="section-h"><h4>Ya están en la biblioteca de destino (${dups.length})</h4>
      ${editable ? `<div class="bulk"><span class="muted small">A todos:</span><button class="btn sm ghost" data-bulk="duplicate:skip">No mover</button><button class="btn sm ghost" data-bulk="duplicate:proceed">Mover igualmente</button></div>` : ""}</div>`;
    html += dups.map((c) => conflictCard(c, editable)).join("");
  }
  if (exists.length) {
    html += `<div class="section-h"><h4>Ficheros que ya existen en destino (${exists.length})</h4>
      ${editable ? `<div class="bulk"><span class="muted small">A todos:</span><button class="btn sm ghost" data-bulk="exists:skip">Saltar</button><button class="btn sm ghost" data-bulk="exists:rename">Mantener ambos</button><button class="btn sm danger" data-bulk="exists:overwrite">Sobrescribir</button></div>` : ""}</div>`;
    html += exists.map((c) => conflictCard(c, editable)).join("");
  }

  const ops = j.ops || [];
  const failed = ops.filter((o) => o.status === "failed");
  if (failed.length && !editable) {
    html += `<div class="callout warn"><h4>${failed.length} fichero${failed.length > 1 ? "s" : ""} no se movieron</h4><ul>${failed.slice(0, 8).map((o) => `<li><span class="muted">${esc(o.src.split("/").pop())}:</span> ${esc(o.error)}</li>`).join("")}</ul></div>`;
  }
  html += `<details class="files" ${!editable && !j.errors?.length ? "open" : ""}><summary>Ver los ${ops.length} ficheros</summary><div class="oplist">${ops.map((o) => `
    <div class="op"><span class="dot ${o.status}"></span><span class="p" title="${esc(o.src)} → ${esc(o.final_dst || o.dst)}">&lrm;${esc(o.final_dst || o.dst)}&lrm;</span>
    <span>${o.same_device ? `<span class="tagline fast">instantáneo</span>` : `<span class="tagline">copia</span>`} <span class="muted">${fmtBytes(o.size)}</span></span>
    ${o.error ? `<span class="e">${esc(o.error)}</span>` : ""}</div>`).join("")}</div></details>`;
  $("#modalBody").innerHTML = html;

  const pending = j.conflicts.filter((c) => !c.decision).length;
  let foot;
  if (j.status === "blocked") {
    foot = `<span class="note">Corrige lo indicado y vuelve a comprobar.</span><span class="spacer"></span><button class="btn" data-discard>Cerrar</button>`;
  } else if (editable) {
    foot = `<span class="note">${pending ? `Faltan <b>${pending}</b> decisiones. No se moverá nada hasta que las tomes.` : "Todo decidido. El movimiento se hará en el servidor."}</span>
      <span class="spacer"></span><button class="btn ghost" data-discard>Descartar</button>
      <button class="btn primary" data-start ${pending ? "disabled" : ""}>Mover ${st.files} fichero${st.files === 1 ? "" : "s"}</button>`;
  } else {
    foot = `<span class="spacer"></span><button class="btn" data-close>Cerrar</button>`;
  }
  $("#modalFoot").innerHTML = foot;
}

function conflictCard(c, editable) {
  const d = c.detail || {};
  let body, opts;
  if (c.kind === "exists") {
    const sameSize = d.src_size === d.dst_size;
    const rel = d.dst.split("/").slice(-2).join("/");
    body = `<div class="kind">El fichero ya existe</div><div class="t">${esc(c.item_label)}</div>
      <div class="path" title="${esc(d.dst)}">${esc(rel)}</div>
      <div class="cmp"><span>Origen: <b>${fmtBytes(d.src_size)}</b> · ${fmtDate(d.src_mtime)}</span><span>Destino: <b>${fmtBytes(d.dst_size)}</b> · ${fmtDate(d.dst_mtime)}</span>
      <span class="${sameSize ? "eq" : "df"}">${sameSize ? "Mismo tamaño: probablemente idénticos" : d.src_size > d.dst_size ? "El de origen es más grande" : "El de destino es más grande"}</span></div>`;
    opts = [["skip", "Saltar"], ["rename", "Mantener ambos"], ["overwrite", "Sobrescribir"]];
  } else {
    body = `<div class="kind">Ya está en la biblioteca de destino</div><div class="t">${esc(c.item_label)}</div>
      <div class="cmp"><span>En destino: <b>${esc(d.dest_title || "")}${d.dest_season ? ` · ${esc(d.dest_season)}` : ""}</b></span>
      ${d.dest_files != null ? `<span>${d.dest_files} ficheros · ${fmtBytes(d.dest_size)}</span>` : ""}</div>
      <div class="cmp">Los ficheros con el mismo nombre se tratan aparte; aquí decides si quieres tenerlo duplicado en Plex.</div>`;
    opts = [["skip", "No mover"], ["proceed", "Mover igualmente"]];
  }
  const choice = editable
    ? `<div class="choice" data-cid="${c.id}">${opts.map(([v, l]) => `<button data-d="${v}" class="${c.decision === v ? "on" : ""}">${l}</button>`).join("")}</div>`
    : `<span class="tagline">${esc((opts.find(([v]) => v === c.decision) || [, "—"])[1])}</span>`;
  return `<div class="conf ${c.decision ? "decided" : "pending"}"><div>${body}</div>${choice}</div>`;
}

async function sendDecisions(decisions) {
  try {
    S.currentJob = await api(`/api/jobs/${S.currentJob.id}/decisions`, { method: "POST", body: { decisions } });
    const scroll = $("#modalBody").scrollTop;
    renderModal();
    $("#modalBody").scrollTop = scroll;
  } catch (e) { toast(e.message, "bad"); }
}

async function onModalClick(e) {
  if (e.target === $("#modal") || e.target.closest("[data-close]")) { closeModal(); return; }
  const ch = e.target.closest(".choice button");
  if (ch) { sendDecisions({ [ch.parentElement.dataset.cid]: ch.dataset.d }); return; }
  const bulk = e.target.closest("[data-bulk]");
  if (bulk) {
    const [kind, dec] = bulk.dataset.bulk.split(":");
    if (dec === "overwrite" && !confirm("¿Sobrescribir TODOS los ficheros que ya existen en destino? Se perderán las versiones de destino.")) return;
    const decisions = {};
    S.currentJob.conflicts.filter((c) => c.kind === kind).forEach((c) => { decisions[c.id] = dec; });
    sendDecisions(decisions);
    return;
  }
  if (e.target.closest("[data-discard]")) {
    const j = S.currentJob;
    await api(`/api/jobs/${j.id}`, { method: "DELETE" }).catch(() => {});
    closeModal(); refreshJobs(); return;
  }
  if (e.target.closest("[data-start]")) {
    const j = S.currentJob;
    const overwrites = j.conflicts.filter((c) => c.decision === "overwrite").length;
    if (overwrites && !confirm(`Vas a sobrescribir ${overwrites} fichero${overwrites > 1 ? "s" : ""} en destino. ¿Seguro?`)) return;
    try {
      await api(`/api/jobs/${j.id}/start`, { method: "POST" });
      closeModal();
      S.sel.clear(); renderSel(); syncChecks();
      toast("Movimiento en cola. Se ejecuta en el servidor.", "ok");
      await refreshJobs();
      openDrawer(true);
    } catch (err) { toast(err.message, "bad"); }
  }
}

// ------------------------------------------------------------------ cola
let jobsTimer;
const wasActive = new Set();
async function refreshJobs() {
  clearTimeout(jobsTimer);
  try {
    S.jobs = await api("/api/jobs");
  } catch { /* reintento */ }
  const active = S.jobs.filter((j) => ["queued", "running"].includes(j.status));
  // Al terminar un trabajo, recargar listados
  for (const id of [...wasActive]) {
    const j = S.jobs.find((x) => x.id === id);
    if (j && !["queued", "running"].includes(j.status)) {
      wasActive.delete(id);
      toast(`${j.src_title} → ${j.dst_title}: ${statusText[j.status].toLowerCase()}`, j.status === "done" ? "ok" : "bad");
      if (j.src_section === S.src || j.dst_section === S.src) loadSource(true);
      if (S.dst && (j.dst_section === S.dst || j.src_section === S.dst)) loadDest(true);
    }
  }
  active.forEach((j) => wasActive.add(j.id));
  const badge = $("#queueBadge");
  badge.hidden = !active.length;
  badge.textContent = active.length;
  if ($("#drawer").classList.contains("open")) renderJobs();
  jobsTimer = setTimeout(refreshJobs, active.length ? 1500 : 10000);
}

function renderJobs() {
  const shown = S.jobs.filter((j) => j.status !== "blocked");
  if (!shown.length) { $("#jobs").innerHTML = `<div class="empty">Todavía no hay movimientos.</div>`; return; }
  $("#jobs").innerHTML = shown.map((j) => {
    const pct = j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100) : (j.status === "done" ? 100 : 0);
    const labels = (j.items || []).map((i) => i.label);
    const itemsTxt = labels.slice(0, 3).join(", ") + (labels.length > 3 ? ` y ${labels.length - 3} más` : "");
    const eta = j.status === "running" && j.speed > 0 ? fmtDur((j.total_bytes - j.done_bytes) / j.speed) : "";
    const c = j.counts || {};
    let meta;
    if (j.status === "running") meta = `<span>${fmtBytes(j.done_bytes)} de ${fmtBytes(j.total_bytes)} · ${pct.toFixed(0)}%</span><span>${j.speed ? `${fmtBytes(j.speed)}/s` : ""}${eta ? ` · quedan ${eta}` : ""}</span>`;
    else if (["done", "done_with_errors", "cancelled", "failed"].includes(j.status)) meta = `<span>${c.done || 0} movidos${c.skipped ? ` · ${c.skipped} saltados` : ""}${c.failed ? ` · ${c.failed} con error` : ""}</span><span>${fmtDate(j.finished_at)} ${j.finished_at ? new Date(j.finished_at * 1000).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" }) : ""}</span>`;
    else meta = `<span>${fmtBytes(j.total_bytes)} · ${(j.stats || {}).files || 0} ficheros</span><span></span>`;
    const actions = [];
    if (["needs_decision", "ready"].includes(j.status)) actions.push(`<button class="btn sm primary" data-open="${j.id}">Revisar</button>`);
    else actions.push(`<button class="btn sm ghost" data-open="${j.id}">Detalle</button>`);
    if (["queued", "running", "needs_decision", "ready"].includes(j.status)) actions.push(`<button class="btn sm danger" data-cancel="${j.id}">${j.status === "running" ? "Detener" : "Cancelar"}</button>`);
    else actions.push(`<button class="btn sm ghost" data-forget="${j.id}">Quitar</button>`);
    return `<div class="job ${j.status}">
      <div class="job-top"><div class="job-route">${esc(j.src_title)}<span>→</span>${esc(j.dst_title)}</div><span class="pill ${j.status}">${statusText[j.status] || j.status}${j.cancel_requested && j.status === "running" ? " · deteniendo" : ""}</span></div>
      <div class="job-items">${esc(itemsTxt)}</div>
      ${["running", "queued", "done", "done_with_errors", "cancelled"].includes(j.status) ? `<div class="job-prog"><i style="width:${pct}%"></i></div>` : ""}
      <div class="job-meta">${meta}</div>
      ${j.current_file && j.status === "running" ? `<div class="job-cur" title="${esc(j.current_file)}">&lrm;${esc(j.current_file)}&lrm;</div>` : ""}
      ${j.message ? `<div class="callout bad" style="margin:8px 0 0">${esc(j.message)}</div>` : ""}
      <div class="job-actions">${actions.join("")}</div>
    </div>`;
  }).join("");
}

async function onJobsClick(e) {
  const open = e.target.closest("[data-open]");
  if (open) {
    try { openModal(await api(`/api/jobs/${open.dataset.open}`)); } catch (err) { toast(err.message, "bad"); }
    return;
  }
  const cancel = e.target.closest("[data-cancel]");
  if (cancel) {
    if (!confirm("¿Detener este movimiento? Lo ya movido se queda en destino; el fichero a medias se descarta.")) return;
    await api(`/api/jobs/${cancel.dataset.cancel}/cancel`, { method: "POST" }).catch((err) => toast(err.message, "bad"));
    refreshJobs(); return;
  }
  const forget = e.target.closest("[data-forget]");
  if (forget) {
    await api(`/api/jobs/${forget.dataset.forget}`, { method: "DELETE" }).catch((err) => toast(err.message, "bad"));
    refreshJobs();
  }
}

function openDrawer(open) {
  $("#drawer").classList.toggle("open", open);
  $("#drawer").setAttribute("aria-hidden", String(!open));
  $("#scrim").hidden = !open;
  if (open) renderJobs();
}

renderSel();
init();
