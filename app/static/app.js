"use strict";
const PAGE = 100;
const $ = (s) => document.querySelector(s);
const main = $("#main");
let status = {};

const CHECKS = [
  ["no_collection", "No collection"], ["no_label", "No labels"], ["no_genre", "No genres"],
  ["unmatched", "Unmatched"], ["gaps", "Any missing details"], ["no_poster", "No poster"],
  ["no_summary", "No summary"], ["no_rating", "No content rating"], ["no_year", "No year"],
  ["multi_file", "Multiple files"], ["versions", "Multiple versions"], ["split", "Split into parts"],
  ["locked", "Has locked fields"],
];

// Builds elements with textContent only, so nothing from Plex is ever parsed as HTML.
function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(9).filter((k) => k !== null && k !== undefined && k !== false).map((k) => (k instanceof Node ? k : String(k))));
  return el;
}

async function api(path, method = "GET", body) {
  const res = await fetch("/api/" + path, {
    method, headers: body ? { "Content-Type": "application/json" } : {}, body: body && JSON.stringify(body),
  });
  if (res.status === 401) { location.reload(); return new Promise(() => {}); } // reloading makes the browser ask for the login
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (${res.status})`);
  return data;
}

const link = (page, params = {}) => {
  const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v !== null && v !== undefined)).toString();
  return `#/${page}${q ? "?" + q : ""}`;
};
const route = () => {
  const [page, q] = location.hash.replace(/^#\//, "").split("?");
  return { page: page || "overview", params: Object.fromEntries(new URLSearchParams(q || "")) };
};
const count = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
const when = (t) => (t ? new Date(t.replace(" ", "T")).toLocaleString() : "Never");
const note = (text, bad) => h("div", { class: "note" + (bad ? " bad" : ""), role: bad ? "alert" : null }, text);
const table = (heads, rows) => h("div", { class: "scroll" }, h("table", {},
  h("thead", {}, h("tr", {}, heads.map((t) => (t instanceof Node ? t : h("th", { scope: "col" }, t))))),
  h("tbody", {}, rows)));
const num = (text) => h("th", { scope: "col", class: "num" }, text);
const plexLink = (key) => status.machine_id
  ? `https://app.plex.tv/desktop/#!/server/${encodeURIComponent(status.machine_id)}/details?key=${encodeURIComponent("/library/metadata/" + key)}` : null;
const title = (i) => {
  const url = plexLink(i.key);
  return url ? h("a", { href: url, target: "_blank", rel: "noreferrer", title: "Open in Plex" }, i.title) : i.title;
};

const pages = {
  async overview() {
    const libs = await api("overview");
    if (!libs.length) return [h("h1", {}, "Overview"), welcome()];
    const cols = [["no_collection", "No collection"], ["no_label", "No labels"], ["no_genre", "No genres"],
      ["unmatched", "Unmatched"], ["gaps", "Missing details"], ["multi_file", "Multiple files"], ["locked", "Locked fields"]];
    const cell = (n, lib, check) => h("td", { class: "num" }, n
      ? h("a", { href: link("library", { library: lib, check }) }, n.toLocaleString()) : h("span", { class: "zero" }, "0"));
    const sum = (k) => libs.reduce((t, l) => t + l[k], 0);
    const rows = libs.map((l) => h("tr", {},
      h("td", {}, h("a", { href: link("library", { library: l.key }) }, l.title), l.error && h("div", { class: "none" }, "Last scan failed: " + l.error)),
      h("td", { class: "num" }, l.total.toLocaleString()), cols.map(([k]) => cell(l[k], l.key, k)),
      h("td", { class: "muted" }, when(l.scanned_at))));
    if (libs.length > 1) rows.push(h("tr", {}, h("td", {}, h("strong", {}, "All libraries")),
      h("td", { class: "num" }, sum("total").toLocaleString()), cols.map(([k]) => cell(sum(k), "", k)), h("td")));
    return [h("h1", {}, "Overview"), h("p", { class: "muted" }, "Select a number to see those titles."),
      table(["Library", num("Titles"), ...cols.map(([, t]) => num(t)), "Last scan"], rows)];
  },

  async library(p) {
    const offset = Math.max(0, (Number(p.page) || 1) - 1) * PAGE;
    const { page, view, ...filters } = p;
    const query = new URLSearchParams(filters).toString();
    const [libs, data, colls] = await Promise.all([
      api("libraries"), api(`items?${query}&limit=${PAGE}&offset=${offset}`), p.collection ? api("collections") : []]);
    const go = (changes) => { location.hash = link("library", { ...p, page: "", ...changes }); };
    const select = (name, label, first, options) => {
      const el = h("select", { "aria-label": label, onchange: (e) => go({ [name]: e.target.value }) },
        h("option", { value: "" }, first), options.map(([v, t]) => h("option", { value: v }, t)));
      el.value = p[name] || "";
      return el;
    };
    const chip = (name, text) => p[name] && h("button", { type: "button", title: "Remove this filter", onclick: () => go({ [name]: "" }) }, text + " ✕");
    const current = libs.find((l) => String(l.key) === p.library && l.enabled && l.available);
    const collection = colls.find((c) => String(c.key) === p.collection);
    const poster = view === "posters";
    const last = Math.max(1, Math.ceil(data.total / PAGE)), now = offset / PAGE + 1;
    const sorter = (key, text) => {
      const on = (p.sort || "title") === key, desc = p.desc === "true";
      return h("th", { scope: "col", "aria-sort": on ? (desc ? "descending" : "ascending") : null },
        h("button", { type: "button", onclick: () => go({ sort: key, desc: on && !desc ? "true" : "" }) }, text + (on ? (desc ? " ▼" : " ▲") : "")));
    };
    const tags = (list, kind) => list.length
      ? h("div", { class: "tags" }, list.map((t) => h("a", { class: "tag", href: link("library", { [kind]: t }) }, t))) : h("span", { class: "none" }, "None");
    const issues = (i) => [["unmatched", "Unmatched"], ["no_poster", "No poster"], ["no_summary", "No summary"], ["no_rating", "No content rating"], ["no_year", "No year"]]
      .filter(([k]) => i[k]).map(([, t]) => h("span", { class: "tag warn" }, t))
      .concat(i.versions > 1 ? h("span", { class: "tag warn" }, `${i.versions} versions`) : [],
        i.parts > 1 ? h("span", { class: "tag warn" }, `Split into ${i.parts} parts`) : [])
      .concat(i.lock.length ? h("span", { class: "tag" }, "Locked: " + i.lock.join(", ")) : []);
    const inCollections = (i) => i.collections.length ? h("div", { class: "tags" }, i.collections.map((c) =>
      h("a", { class: "tag", href: link("library", { collection: c.key }) }, c.title + (c.smart ? " (smart)" : "")))) : h("span", { class: "none" }, "None");
    const list = !data.total ? note(libs.some((l) => l.scanned_at) ? "No titles match these filters." : "Nothing scanned yet. Choose your libraries in Settings, then scan.")
      : poster ? h("div", { class: "posters" }, data.items.map((i) => h("div", { class: "poster" },
        h("div", { class: "art" }, i.no_poster ? "No poster" : h("img", { src: "/api/poster/" + i.key, alt: "", loading: "lazy", onerror: (e) => e.target.replaceWith("No poster") })),
        h("span", { class: "name", title: i.title }, title(i)), h("div", { class: "muted" }, i.year || "No year"), inCollections(i))))
      : table([sorter("title", "Title"), sorter("year", "Year"), sorter("library", "Library"), "Collections", "Labels", "Genres", "Issues", sorter("path", "Path")],
        data.items.map((i) => h("tr", {}, h("td", {}, title(i)), h("td", {}, i.year || ""), h("td", {}, i.library), h("td", {}, inCollections(i)),
          h("td", {}, tags(i.label, "label")), h("td", {}, tags(i.genre, "genre")), h("td", {}, h("div", { class: "tags" }, issues(i))), h("td", { class: "path" }, i.path))));
    return [h("h1", {}, "Library"), h("div", { class: "muted" }, count(data.total, "title")),
      h("div", { class: "bar" },
        libraryPicker("library", p, libs),
        select("check", "Show", "All titles", CHECKS),
        chip("q", `Search: ${p.q}`), chip("collection", `Collection: ${collection ? collection.title : p.collection}`),
        chip("label", `Label: ${p.label}`), chip("genre", `Genre: ${p.genre}`),
        current && h("button", { type: "button", class: "end", disabled: status.scan.running, title: "Last scan: " + when(current.scanned_at),
          onclick: async (e) => { e.target.disabled = true; await startScan(current.key); if (!status.scan.running) e.target.disabled = false; } }, "Scan " + current.title),
        h("button", { type: "button", class: current ? null : "end", onclick: () => go({ view: poster ? "" : "posters" }) }, poster ? "Table view" : "Poster view"),
        h("a", { class: "button", href: "/api/items.csv?" + query, download: "collatarr.csv" }, "Export CSV")),
      list,
      last > 1 && h("div", { class: "bar" },
        h("button", { type: "button", disabled: now <= 1, onclick: () => go({ page: now - 1 }) }, "Previous"),
        `Page ${now} of ${last}`,
        h("button", { type: "button", disabled: now >= last, onclick: () => go({ page: now + 1 }) }, "Next"))];
  },

  async collections(p) {
    const [all, every] = await Promise.all([api("collections"), api("libraries")]);
    const tests = { empty: (c) => !c.size, single: (c) => c.size === 1, manual: (c) => !c.smart, smart: (c) => c.smart };
    const rows = all.filter((c) => (!p.library || String(c.library_key) === p.library) && (!tests[p.show] || tests[p.show](c)));
    const pick = h("select", { "aria-label": "Show", onchange: (e) => { location.hash = link("collections", { ...p, show: e.target.value }); } },
      [["", "All collections"], ["manual", "Manual"], ["smart", "Smart"], ["single", "One title only"], ["empty", "Empty"]].map(([v, t]) => h("option", { value: v }, t)));
    pick.value = p.show || "";
    return [h("h1", {}, "Collections"), h("div", { class: "muted" }, count(rows.length, "collection")),
      h("div", { class: "bar" }, libraryPicker("collections", p, every), pick),
      rows.length ? table(["Collection", "Library", "Type", num("Titles")], rows.map((c) => h("tr", {},
        h("td", {}, h("a", { href: link("library", { collection: c.key }) }, c.title)), h("td", {}, c.library),
        h("td", {}, c.smart ? "Smart" : "Manual"), h("td", { class: "num" }, c.size.toLocaleString())))) : note("No collections to show.")];
  },

  labels: (p) => tagPage("label", "Labels", p),
  genres: (p) => tagPage("genre", "Genres", p),

  async incomplete(p) {
    const head = h("h1", {}, "Incomplete film series");
    if (!status.tmdb) return [head, note("This page needs a free TMDB API key. Add one in Settings, then scan.")];
    const [rows, every] = await Promise.all([api("incomplete" + (p.library ? "?library=" + encodeURIComponent(p.library) : "")), api("libraries")]);
    const radarr = status.radarr ? radarrButtons(rows) : { bar: h("a", { class: "button", href: "#/settings" }, "Connect Radarr to add films"), film: () => null, series: () => null };
    return [head, h("p", { class: "muted" }, "Series come from TMDB, so names can differ from your Plex collections. These are the ones where you own some of the released films but not all of them. Unreleased films aren't counted. Choosing a library shows series with a film in it, and films in your other scanned libraries still count as owned."),
      h("div", { class: "muted" }, `${rows.length.toLocaleString()} series`),
      h("div", { class: "bar" }, libraryPicker("incomplete", p, every.filter((l) => l.type === "movie" && l.incomplete)), h("a", { class: "button", href: "#/settings" }, "Choose libraries"), radarr.bar),
      rows.length ? table(["Series", num("Owned"), "You have", "Missing"], rows.map((r) => h("tr", {},
        h("td", {}, h("a", { href: "https://www.themoviedb.org/collection/" + r.id, target: "_blank", rel: "noreferrer" }, r.name)),
        h("td", { class: "num" }, `${r.owned} of ${r.total}`),
        h("td", {}, r.have.map((i) => h("div", {}, title(i), h("span", { class: "muted" }, ` ${i.year ? `(${i.year}) ` : ""}in ${i.library}`)))),
        h("td", {}, r.missing.map((m) => h("div", { class: "film" }, outside("https://www.themoviedb.org/movie/" + m.id, `${m.title} (${m.date.slice(0, 4)})`), radarr.film(m))), radarr.series(r)))))
        : note("No incomplete series found. If you haven't scanned since adding the key, scan now."),
      h("p", { class: "muted" }, "This product uses the TMDB API but is not endorsed or certified by TMDB.")];
  },

  async settings() {
    const [libs, saved] = await Promise.all([api("libraries"), api("settings")]);
    const act = (work) => async (e) => {
      e.preventDefault();
      const buttons = main.querySelectorAll("button, input");
      buttons.forEach((b) => (b.disabled = true));
      try {
        const done = await work(e);
        await render();
        if (typeof done === "string") main.querySelector("#result").textContent = done;
      } catch (err) { await render(); main.prepend(note(err.message, true)); }
    };
    const id = h("input", { type: "number", min: "1", required: true, id: "libid", placeholder: "e.g. 5" });
    return [h("h1", {}, "Settings"),
      saved.leftover.length > 0 && note(`Your settings are stored in Collatarr now. You can remove these from your compose file: ${saved.leftover.join(", ")}.`),
      ...plexForm(saved.plex),
      h("h2", {}, "Libraries"), h("p", { class: "muted" }, "Only libraries that are switched on are scanned and reported. Photo libraries aren't supported."),
      h("p", { class: "muted" }, "Incomplete page: clear this for movie libraries whose series you don't want listed there. Their films still count as owned."),
      libs.length ? table(["Include", "Incomplete page", "Library", "Type", "Plex ID", num("Titles"), "Last scan"], libs.map((l) => h("tr", {},
        h("td", {}, h("input", { type: "checkbox", "aria-label": "Include " + l.title, checked: !!l.enabled, disabled: !l.available, onchange: act(() => api("libraries/" + l.key, "PUT", { enabled: !l.enabled })) })),
        h("td", {}, l.type === "movie" && h("input", { type: "checkbox", "aria-label": `Use ${l.title} on the Incomplete page`, checked: !!l.incomplete, disabled: !l.available || !l.enabled,
          onchange: act(async () => { await api("libraries/" + l.key, "PUT", { incomplete: !l.incomplete }); return l.incomplete ? `${l.title} no longer adds series to the Incomplete page.` : `${l.title} is back on the Incomplete page. Scan it to look up any new films.`; }) })),
        h("td", {}, l.title, !l.available && h("div", { class: "none" }, "No longer in Plex")),
        h("td", {}, { movie: "Movies", show: "TV", artist: "Music" }[l.type] + (l.manual ? ", added by ID" : "")),
        h("td", {}, l.key), h("td", { class: "num" }, l.items.toLocaleString()), h("td", { class: "muted" }, when(l.scanned_at)))))
        : note(status.configured ? "No libraries yet. Discover them from Plex to start." : "Your libraries will appear here once you add your Plex server."),
      h("div", { class: "bar" }, h("button", { type: "button", class: libs.length || !status.configured ? null : "primary", disabled: !status.configured, onclick: act(async () => {
          const had = new Set(libs.map((l) => l.key));
          const added = (await api("libraries/discover", "POST")).filter((l) => !had.has(l.key)).length;
          return added ? `Found ${count(added, "new library").replace("librarys", "libraries")}. Choose which to include, then scan.` : "Library list is up to date. No new libraries.";
        }) }, libs.length ? "Refresh library list" : "Discover libraries"),
        libs.length > 0 && h("button", { type: "button", class: "primary", disabled: !libs.some((l) => l.enabled && l.available) || status.scan.running, onclick: () => startScan() }, "Scan selected libraries"),
        h("span", { id: "result", role: "status", class: "muted" })),
      h("h2", {}, "Add a library by ID"),
      h("p", { class: "muted" }, "Use this if a library doesn't show up above. In Plex Web, open the library and look for source= in the address bar."),
      h("form", { class: "bar", onsubmit: act(() => api("libraries", "POST", { key: Number(id.value) })) }, h("label", { for: "libid" }, "Plex library ID"), id, h("button", {}, "Add library")),
      ...tmdbForm(saved.tmdb), ...(await radarrForm(saved.radarr)), ...scheduleForm(saved.schedule), ...loginForm(saved.login),
      h("p", { class: "muted" }, `Collatarr ${status.version}. It only reads from Plex and can't change your libraries.`)];
  },
};

// A settings form. send() saves and returns the message to show; if it fails, what was typed stays put.
function saveForm(name, button, primary, rows, send, extra) {
  const said = h("span", { id: name + "-said", role: "status", class: "muted" });
  const run = (work) => async (e) => {
    e.preventDefault();
    const buttons = form.querySelectorAll("button");
    buttons.forEach((b) => (b.disabled = true));
    said.className = "muted";
    said.textContent = "Saving";
    try {
      const text = await work();
      await poll();
      await render();
      const spot = document.getElementById(name + "-said");
      if (spot) spot.textContent = text;
    } catch (err) {
      said.className = "none";
      said.textContent = err.message;
      buttons.forEach((b) => (b.disabled = false));
    }
  };
  const form = h("form", { class: "fields", onsubmit: run(send) }, rows,
    h("div", { class: "bar wide" }, h("button", { class: primary ? "primary" : null }, button),
      extra && h("button", { type: "button", onclick: run(extra.send) }, extra.label), said));
  return form;
}
const field = (id, label, props) => {
  const input = h("input", { id, type: "text", autocomplete: "off", spellcheck: "false", ...props });
  return { input, row: [h("label", { for: id }, label), input] };
};
const outside = (href, text) => h("a", { href, target: "_blank", rel: "noreferrer" }, text);

function plexForm(server) {
  const url = field("plexurl", "Server address", { inputmode: "url", required: true, placeholder: "http://192.168.1.50:32400", value: server.url });
  const token = field("plextoken", "Token", { type: "password", autocomplete: "new-password", placeholder: server.has_token ? "Saved. Leave blank to keep it" : "Paste your Plex token" });
  const verify = h("input", { type: "checkbox", checked: server.verify });
  return [h("h2", {}, "Plex server"),
    h("p", { class: "muted" }, "Use your server's LAN address, not localhost. ", outside("https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/", "How to find your token")),
    saveForm("plex", "Test and save", !server.has_token, [url.row, token.row, h("label", { class: "switch wide" }, verify, "Check the HTTPS certificate")], async () => {
      const done = await api("settings/plex", "PUT", { url: url.input.value, token: token.input.value, verify: verify.checked });
      return "Connected and saved." + (done.switched ? " This is a different server, so the old scan results were cleared." : "");
    })];
}

function tmdbForm(tmdb) {
  const key = field("tmdbkey", "API key", { type: "password", autocomplete: "new-password", required: true, placeholder: tmdb.has_key ? "Saved. Paste a new one to replace it" : "Paste your TMDB key" });
  return [h("h2", {}, "TMDB"),
    h("p", { class: "muted" }, "Optional. A free key turns on the Incomplete page. Your films' TMDB IDs are sent to TMDB to look up each series. ", outside("https://www.themoviedb.org/settings/api", "Get a key")),
    saveForm("tmdb", "Test and save", false, key.row, async () => {
      await api("settings/tmdb", "PUT", { key: key.input.value });
      return "Key works and is saved. Scan to fill in the Incomplete page.";
    }, tmdb.has_key && { label: "Remove key", send: async () => { await api("settings/tmdb", "PUT", { key: "" }); return "Key removed."; } })];
}

async function radarrForm(radarr) {
  const url = field("radarrurl", "Server address", { inputmode: "url", required: true, placeholder: "http://192.168.1.50:7878", value: radarr.url });
  const key = field("radarrkey", "API key", { type: "password", autocomplete: "new-password", placeholder: radarr.has_key ? "Saved. Leave blank to keep it" : "From Radarr: Settings > General" });
  const search = h("input", { type: "checkbox", checked: radarr.search });
  let options, trouble;
  if (radarr.has_key) try { options = await api("radarr/options"); } catch (err) { trouble = err.message; }
  const picks = options && addPickers(options, radarr);
  return [h("h2", {}, "Radarr"),
    h("p", { class: "muted" }, "Optional. Puts an Add button next to each missing film on the Incomplete page. Collatarr only adds films. It never changes or deletes anything in Radarr."),
    trouble && note(trouble, true),
    saveForm("radarr", "Test and save", false, [url.row, key.row,
      picks && [h("label", { for: "radarrroot" }, "Add to folder"), picks.root, h("label", { for: "radarrquality" }, "Quality"), picks.quality],
      h("label", { class: "switch wide" }, search, "Search for the film as soon as it's added")], async () => {
      const done = await api("settings/radarr", "PUT", { url: url.input.value, key: key.input.value, search: search.checked,
        root: picks ? picks.root.value : radarr.root, quality: Number(picks ? picks.quality.value : radarr.quality) });
      addTo = null;
      return done.ready ? "Connected and saved." : "Connected. Now choose a folder and quality, then save again.";
    }, radarr.has_key && { label: "Disconnect", send: async () => { await api("settings/radarr", "DELETE"); addTo = null; return "Radarr is disconnected."; } })];
}

function addPickers(options, chosen) {
  const pick = (id, label, first, list, value) => {
    const el = h("select", { id, "aria-label": label }, h("option", { value: "" }, first), list.map(([v, t]) => h("option", { value: v }, t)));
    el.value = list.some(([v]) => String(v) === String(value)) ? String(value) : "";
    return el;
  };
  return { root: pick("radarrroot", "Add to folder", "Choose a folder", options.roots.map((r) => [r, r]), chosen.root),
    quality: pick("radarrquality", "Quality", "Choose a quality", options.profiles.map((q) => [q.id, q.name]), chosen.quality) };
}

// The Add buttons on the Incomplete page. Radarr is asked after the page shows, so a slow Radarr doesn't hold it up.
let addTo = null; // the folder and quality picked on the page, kept until a reload
function radarrButtons(rows) {
  const bar = h("span", { class: "bar end", role: "status" }, h("span", { class: "muted" }, "Checking Radarr"));
  const spots = new Map(), groups = [], state = new Map(); // film id -> "", "working", "added", "listed", "have" or "error: ..."
  let picks;
  const film = (m) => { const el = h("span", { class: "spot" }); spots.set(m.id, [...(spots.get(m.id) || []), { el, m }]); return el; };
  const series = (r) => { const el = h("div", {}); groups.push({ el, r }); return el; };
  const ready = () => picks.root.value && picks.quality.value;
  const waiting = (list) => list.filter((m) => !state.get(m.id) || state.get(m.id).startsWith("error"));
  const add = async (films) => {
    for (const m of films) {
      state.set(m.id, "working"); draw();
      try {
        const done = await api("radarr/movies/" + m.id, "PUT", { root: picks.root.value, quality: Number(picks.quality.value) });
        state.set(m.id, done.added ? "added" : "listed");
      } catch (err) { state.set(m.id, "error: " + err.message); draw(); return; }
      draw();
    }
  };
  const draw = () => {
    const busy = [...state.values()].includes("working");
    for (const list of spots.values()) for (const { el, m } of list) {
      const s = state.get(m.id) || "";
      const said = { working: "Adding", added: "Added to Radarr", listed: "In Radarr", have: "Downloaded in Radarr" }[s];
      el.replaceChildren(...(said ? [h("span", { class: "muted" }, said)] : [
        h("button", { type: "button", class: "small", disabled: busy || !ready(), "aria-label": `Add ${m.title} to Radarr`, title: ready() ? null : "Choose a folder and quality first", onclick: () => add([m]) }, "Add"),
        s ? h("span", { class: "none", role: "alert" }, s.slice(7)) : ""]));
    }
    for (const { el, r } of groups) {
      const left = waiting(r.missing);
      const all = h("button", { type: "button", class: "small", disabled: busy || !ready(), onclick: () => {
        if (all.dataset.sure) return add(left);
        all.dataset.sure = "1";
        all.textContent = `Add ${left.length} films to Radarr?`;
        setTimeout(() => { delete all.dataset.sure; all.textContent = `Add all ${left.length}`; }, 4000);
      } }, `Add all ${left.length}`);
      el.replaceChildren(...(left.length > 1 ? [all] : []));
    }
  };
  (async () => {
    try {
      const [options, movies] = await Promise.all([api("radarr/options"), api("radarr/movies")]);
      picks = addPickers(options, addTo || options);
      for (const el of [picks.root, picks.quality]) el.addEventListener("change", () => { addTo = { root: picks.root.value, quality: picks.quality.value }; draw(); });
      for (const r of rows) for (const m of r.missing) if (m.id in movies) state.set(m.id, movies[m.id] ? "have" : "listed");
      bar.replaceChildren("Add to", picks.root, picks.quality);
      draw();
    } catch (err) { bar.replaceChildren(h("span", { class: "none" }, err.message)); }
  })();
  return { bar, film, series };
}

function scheduleForm(schedule) {
  const choices = [[0, "Off"], [6, "Every 6 hours"], [12, "Every 12 hours"], [24, "Every day"], [168, "Every week"]];
  if (!choices.some(([v]) => v === schedule.hours)) choices.push([schedule.hours, `Every ${schedule.hours} hours`]);
  const pick = h("select", { id: "every" }, choices.map(([v, t]) => h("option", { value: v }, t)));
  pick.value = String(schedule.hours);
  return [h("h2", {}, "Automatic scans"), saveForm("schedule", "Save", false, [h("label", { for: "every" }, "Scan"), pick], async () => {
    await api("settings/schedule", "PUT", { hours: Number(pick.value) });
    return Number(pick.value) ? "Saved. Time is counted from the last scan." : "Automatic scans are off.";
  })];
}

function loginForm(login) {
  const user = field("loginuser", "Username", { required: true, autocomplete: "username", value: login.username || "admin" });
  const pass = field("loginpass", login.enabled ? "New password" : "Password", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
  return [h("h2", {}, "Login"),
    h("p", { class: "muted" }, login.enabled ? "A login is required." : "Off. Anyone on your network can open Collatarr.", " Your browser asks you to sign in again after a change."),
    saveForm("login", login.enabled ? "Change login" : "Turn on login", false, [user.row, pass.row], async () => {
      await api("settings/login", "PUT", { enabled: true, username: user.input.value, password: pass.input.value });
      return "Login saved.";
    }, login.enabled && { label: "Turn off login", send: async () => { await api("settings/login", "PUT", { enabled: false }); return "Login is off."; } })];
}

function welcome() {
  return h("div", { class: "note" }, status.configured
    ? ["Nothing scanned yet. ", h("a", { href: "#/settings" }, "Choose your libraries"), ", then scan them."]
    : ["Plex isn't set up yet. ", h("a", { href: "#/settings" }, "Add your Plex server"), " to start."]);
}

// The one library dropdown, shared by every page that can be narrowed to a library.
function libraryPicker(page, p, every) {
  const el = h("select", { "aria-label": "Library", onchange: (e) => { location.hash = link(page, { ...p, page: "", library: e.target.value }); } },
    h("option", { value: "" }, "All libraries"),
    every.filter((l) => l.enabled && l.available).map((l) => h("option", { value: l.key }, l.title)));
  el.value = p.library || "";
  return el;
}

async function tagPage(kind, name, p) {
  const [all, every] = await Promise.all([api("tags/" + kind), api("libraries")]);
  const only = p.library || "";
  const rows = all.map((r) => {
    const libraries = r.libraries.filter((l) => !only || String(l.key) === only);
    return { tag: r.tag, libraries, size: libraries.reduce((t, l) => t + l.size, 0) };
  }).filter((r) => r.size);
  return [h("h1", {}, name), h("div", { class: "muted" }, count(rows.length, kind)),
    h("div", { class: "bar" }, libraryPicker(kind + "s", p, every), h("a", { class: "button", href: link("library", { check: "no_" + kind, library: only }) }, `Show titles with no ${kind}s`)),
    rows.length ? table([name.slice(0, -1), "Libraries", num("Titles")], rows.map((r) => h("tr", {},
      h("td", {}, h("a", { href: link("library", { [kind]: r.tag, library: only }) }, r.tag)),
      h("td", {}, h("div", { class: "tags" }, r.libraries.map((l) =>
        h("a", { class: "tag", href: link("library", { [kind]: r.tag, library: l.key }) }, `${l.title} (${l.size.toLocaleString()})`)))),
      h("td", { class: "num" }, r.size.toLocaleString())))) : note(`No ${kind}s found.`)];
}

let turn = 0;
async function render() {
  const mine = ++turn, { page, params } = route();
  document.querySelectorAll("nav a").forEach((a) => a.getAttribute("href") === "#/" + page ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current"));
  $("#search input").value = params.q || "";
  $("#scan").hidden = page === "settings"; // Settings has its own scan button
  let out;
  try { out = await (pages[page] || pages.overview)(params); } catch (err) { out = [note(err.message, true)]; }
  if (mine === turn) main.replaceChildren(...out.filter(Boolean));
}

let polling;
async function poll() {
  clearTimeout(polling);
  const before = status.scan && status.scan.running;
  try { status = await api("status"); } catch { polling = setTimeout(poll, 5000); return; }
  const s = status.scan;
  $("#scan").disabled = s.running || !status.configured;
  $("#progress").textContent = s.running ? s.step + (s.total ? ` (${s.done.toLocaleString()} of ${s.total.toLocaleString()})` : "") : "";
  if (before && !s.running) {
    await render();
    if (!s.errors.length && $("#result")) $("#result").replaceChildren("Scan finished. ", h("a", { href: "#/overview" }, "See the results"));
    if (s.errors.length) main.prepend(note("Scan problems: " + s.errors.join(" "), true));
  }
  polling = setTimeout(poll, s.running ? 1000 : 15000);
}

async function startScan(library) {
  try { await api("scan" + (library ? "?library=" + library : ""), "POST"); status.scan = { running: true }; await poll(); } catch (err) { main.prepend(note(err.message, true)); }
}
$("#scan").addEventListener("click", () => startScan());
$("#search").addEventListener("submit", (e) => { e.preventDefault(); location.hash = link("library", { q: e.target.q.value.trim() }); });
addEventListener("hashchange", () => { scrollTo(0, 0); render(); });
poll().then(render);
