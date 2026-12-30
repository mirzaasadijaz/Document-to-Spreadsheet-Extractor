import { api, ask, download, h, icon, money, plural, toast, when } from "./dom.js";
import { reviewView } from "./review.js";

const STATUS = {
  queued: ["Queued", "active"], processing: ["Processing", "active"], needs_review: ["Needs review", "needs_review"],
  approved: ["Approved", "approved"], rejected: ["Rejected", "rejected"],
  unsupported: ["Unsupported", "problem"], failed: ["Failed", "problem"],
};
const STAGES = { queued: [0, "Waiting in the queue"], reading: [1, "Reading the PDF"], extracting: [2, "Extracting fields"], validating: [3, "Checking the values"] };
const ACTIONS = {
  uploaded: "Uploaded", extracted: "Fields extracted", unsupported: "Not supported", failed: "Processing failed", edited: "Edited",
  approved: "Approved", rejected: "Rejected", reopened: "Reopened", reprocessed: "Sent for reprocessing", exported: "Exported",
  deleted: "Document deleted", file_expired: "Original PDF removed after the retention period",
};

const app = document.getElementById("app");
export const state = { meta: null, data: null };
let main, leave = null, guard = null, refreshTimer = null, currentHash = location.hash;

// ---------- shared pieces
export const status = (s) => h("span", { class: "status" }, h("i", { class: `c-${STATUS[s][1]}` }), STATUS[s][0]);
const actionLabel = (a) => ACTIONS[a] || a;
export const eventLine = (e) => [actionLabel(e.action), e.detail ? h("span", { class: "muted" }, ` – ${e.detail}`) : null];

function flags(d) {
  if (!["needs_review", "approved", "rejected"].includes(d.status)) return h("span", { class: "flag ok" }, "–");
  if (!d.errors && !d.warnings) return h("span", { class: "flag ok" }, "None");
  return h("span", { class: "flags" },
    d.errors ? h("span", { class: "flag error" }, icon("error", 15), plural(d.errors, "error")) : null,
    d.warnings ? h("span", { class: "flag warning" }, icon("warning", 15), plural(d.warnings, "warning")) : null);
}

const go = (id) => { location.hash = `#/documents/${id}`; };

function documentTable(documents, compact = false) {
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Document"), h("th", {}, "Invoice"), compact ? null : h("th", {}, "Date"), h("th", { class: "r" }, "Total"), h("th", {}, "Issues"), compact ? null : h("th", {}, "Status"))),
    h("tbody", {}, documents.map((d) => h("tr", { class: "link", onclick: (e) => { if (!e.target.closest("a")) go(d.id); } },
      h("td", {}, h("div", { class: "doc" }, h("a", { href: `#/documents/${d.id}` }, d.supplier_name || d.filename), h("span", {}, d.supplier_name ? d.filename : d.error_message || ""))),
      h("td", { class: "nowrap" }, d.invoice_number || "–"),
      compact ? null : h("td", { class: "nowrap" }, d.invoice_date || "–"),
      h("td", { class: "r num nowrap" }, money(d.total_amount, d.currency)),
      h("td", {}, flags(d)),
      compact ? null : h("td", {}, status(d.status)))))));
}

function head(title, text, ...actions) {
  return h("div", { class: "head" }, h("div", {}, h("h1", {}, title), text ? h("p", {}, text) : null), h("div", { class: "row" }, actions));
}

function empty(title, text, ...actions) {
  return h("div", { class: "empty" }, h("h2", {}, title), h("p", {}, text), actions.length ? h("div", { class: "row" }, actions) : null);
}

async function loadSamples(event) {
  const button = event.currentTarget;
  button.disabled = true;
  const label = button.textContent;
  button.textContent = "Adding samples…";
  try {
    const { ids } = await api("POST", "/api/samples");
    toast(ids.length ? `${plural(ids.length, "sample invoice")} added.` : "The sample invoices are already loaded.");
    if (ids.length) location.hash = "#/upload";
    await refresh();
  } catch (error) {
    toast(error.message, true);
  }
  button.disabled = false;
  button.textContent = label;
}
const sampleButton = (primary) => state.meta.samples > state.data.documents.filter((d) => d.is_sample).length ? h("button", { class: `btn${primary ? " primary" : ""}`, type: "button", onclick: loadSamples }, `Load ${state.meta.samples} sample invoices`) : null;

// ---------- dashboard
function dashboard() {
  const { documents, counts, approved_totals: totals } = state.data;
  if (!documents.length) {
    return [head("Dashboard"), h("div", { class: "panel start" },
      h("div", {}, h("h2", {}, "Turn invoice PDFs into spreadsheet rows you can trust"),
        h("p", {}, "Start with the fictional sample invoices, or upload your own digital PDFs."),
        h("div", { class: "row" }, sampleButton(true), h("a", { class: "btn", href: "#/upload" }, "Upload PDFs"))),
      h("ol", { class: "steps" },
        h("li", {}, h("strong", {}, "Extract"), h("span", {}, "Fields and line items are read from each PDF.")),
        h("li", {}, h("strong", {}, "Check"), h("span", {}, "Totals, tax, dates and duplicates are verified with fixed rules.")),
        h("li", {}, h("strong", {}, "Review"), h("span", {}, "You correct and approve each record beside the original.")),
        h("li", {}, h("strong", {}, "Export"), h("span", {}, "Approved records go to Excel or CSV."))))];
  }
  const active = counts.queued + counts.processing, problems = counts.failed + counts.unsupported;
  const waiting = documents.filter((d) => d.status === "needs_review").sort((a, b) => b.errors - a.errors || b.warnings - a.warnings);
  const withErrors = waiting.filter((d) => d.errors).length;
  const tile = (href, label, value, hint) => h("a", { class: "tile", href }, h("div", { class: "label" }, label), h("div", { class: "value" }, value), h("div", { class: "hint" }, hint));
  const parts = [["needs_review", "Needs review", counts.needs_review], ["approved", "Approved", counts.approved], ["rejected", "Rejected", counts.rejected],
    ["problem", "Failed or unsupported", problems], ["active", "In progress", active]].filter((p) => p[2]);
  return [
    head("Dashboard", null, sampleButton(false), h("a", { class: "btn primary", href: "#/upload" }, icon("upload", 16), "Upload PDFs")),
    h("div", { class: "stack" },
      h("div", { class: "tiles" },
        tile("#/documents?show=needs_review", "Waiting for review", counts.needs_review, withErrors ? `${withErrors} with errors` : "No errors found"),
        tile("#/documents?show=approved", "Approved", counts.approved, counts.approved ? "Ready to export" : "None yet"),
        tile("#/upload", "In progress", active, active ? "Being processed now" : "Queue is empty"),
        tile("#/documents?show=problems", "Failed or unsupported", problems, problems ? (problems > 1 ? "Need attention" : "Needs attention") : "Nothing failed")),
      h("div", { class: "split" },
        h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Review next"), waiting.length > 6 ? h("a", { href: "#/documents?show=needs_review" }, `See all ${waiting.length}`) : null),
          waiting.length ? documentTable(waiting.slice(0, 6), true) : empty("Nothing to review", counts.approved ? "Approved records are ready in the export center." : "New documents appear here once they are processed.",
            counts.approved ? h("a", { class: "btn primary", href: "#/export" }, "Go to export") : null)),
        h("div", { class: "stack" },
          h("section", { class: "panel" }, h("header", {}, h("h2", {}, plural(documents.length, "document"))), h("div", { class: "body" },
            h("div", { class: "bar", "aria-hidden": "true" }, parts.map(([key, label, n]) => { const s = h("span", { class: `c-${key}`, title: `${label}: ${n}` }); s.style.flex = n; return s; })),
            h("ul", { class: "parts" }, parts.map(([key, label, n]) => h("li", {}, h("span", { class: `swatch c-${key}` }), label, h("span", { class: "num" }, n)))))),
          h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Approved value")), h("div", { class: "body" },
            totals.length ? h("ul", { class: "parts", }, totals.map((t) => h("li", {}, plural(t.count, "invoice"), h("span", { class: "num" }, money(t.total, t.currency)))))
              : h("p", { class: "muted" }, "Totals per currency appear after you approve a record.")))))),
  ];
}

// ---------- upload and queue
const uploads = []; // files sent from this page: {name, state, message}

async function sendFiles(files) {
  const limits = state.meta.limits;
  let chosen = [...files];
  if (!chosen.length) return;
  if (chosen.length > limits.max_files_per_upload) {
    toast(`Only the first ${limits.max_files_per_upload} files were added. That is the limit for one upload.`, true);
    chosen = chosen.slice(0, limits.max_files_per_upload);
  }
  const entries = chosen.map((file) => ({ file, name: file.name, state: "sending" }));
  uploads.unshift(...entries);
  render(true);
  const pending = [...entries];
  const worker = async () => {
    for (let entry; (entry = pending.shift()); ) {
      try {
        if (entry.file.size > limits.max_file_mb * 1024 * 1024) throw new Error(`This file is larger than ${limits.max_file_mb} MB.`);
        const form = new FormData();
        form.append("files", entry.file);
        const { results } = await api("POST", "/api/documents", form);
        if (results[0].error) throw new Error(results[0].error.message);
        uploads.splice(uploads.indexOf(entry), 1); // it is in the queue now
      } catch (error) {
        entry.state = "refused";
        entry.message = error.message;
      }
      delete entry.file;
      await refresh(true);
    }
  };
  await Promise.all([worker(), worker()]);
}

function queueItem(d) {
  const active = d.status === "queued" || d.status === "processing";
  const [step, label] = STAGES[d.stage || "queued"];
  return h("li", {},
    h("a", { class: "name", href: `#/documents/${d.id}` }, d.filename), status(d.status),
    active ? h("div", { class: "meter", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 4, "aria-valuenow": step + 1, "aria-label": label },
      [0, 1, 2, 3].map((n) => h("i", { class: n < step ? "on" : n === step ? "now" : "" }))) : null,
    h("div", { class: `msg${d.error_message ? " bad" : ""}` }, active ? label : d.error_message
      || [plural(d.page_count, "page"), ` read in ${(d.processing_ms / 1000).toFixed(1)} s`, d.errors ? `, ${plural(d.errors, "error")}` : "", d.warnings ? `, ${plural(d.warnings, "warning")}` : ""].join("")));
}

function upload() {
  const limits = state.meta.limits;
  const picker = h("input", { type: "file", accept: "application/pdf,.pdf", multiple: true, class: "sr", tabindex: -1, "aria-label": "PDF files", onchange: (e) => { sendFiles(e.target.files); e.target.value = ""; } });
  const drop = h("div", { class: "drop", ondragover: (e) => { e.preventDefault(); drop.classList.add("over"); }, ondragleave: () => drop.classList.remove("over"),
    ondrop: (e) => { e.preventDefault(); drop.classList.remove("over"); sendFiles(e.dataTransfer.files); } },
    icon("upload", 34), h("h2", {}, "Drop invoice PDFs here"),
    h("p", { class: "muted" }, `Up to ${limits.max_files_per_upload} files at a time, ${limits.max_file_mb} MB and ${limits.max_pages} pages each. Digital PDFs only, not scans.`),
    h("button", { class: "btn primary", type: "button", onclick: () => picker.click() }, "Choose files"), picker);
  const { documents } = state.data;
  const recent = documents.slice(0, 25);
  const active = documents.filter((d) => d.status === "queued" || d.status === "processing").length;
  return [
    head("Upload", state.meta.simulated ? null : `Text from each PDF is sent to the ${state.meta.provider === "anthropic" ? "Anthropic" : "OpenAI"} API for extraction.`, sampleButton(false)),
    h("div", { class: "stack" }, drop,
      h("section", { class: "panel" },
        h("header", {}, h("h2", {}, "Processing queue"), h("span", { class: "muted small" }, active ? `${active} in progress` : documents.length ? "All done" : "")),
        uploads.length || recent.length ? h("ul", { class: "queue" },
          uploads.map((u) => h("li", {}, h("span", { class: "name" }, u.name),
            u.state === "sending" ? h("span", { class: "muted small" }, "Uploading and checking…") : h("button", { class: "btn quiet icon", type: "button", "aria-label": `Dismiss ${u.name}`, onclick: () => { uploads.splice(uploads.indexOf(u), 1); render(true); } }, icon("close", 16)),
            u.message ? h("div", { class: "msg bad" }, `Not added: ${u.message}`) : null)),
          recent.map(queueItem)) : empty("The queue is empty", "Files you add show their progress here.")),
      h("p", { class: "muted small" }, `Original PDFs are removed ${plural(limits.retention_hours, "hour")} after upload. Extracted records stay until you delete them.`)),
  ];
}

// ---------- document list
const FILTERS = { all: ["All", () => true], needs_review: ["Needs review", (d) => d.status === "needs_review"], approved: ["Approved", (d) => d.status === "approved"],
  rejected: ["Rejected", (d) => d.status === "rejected"], problems: ["Failed or unsupported", (d) => ["failed", "unsupported"].includes(d.status)] };
let search = "";

function documentsPage(_, query) {
  const show = FILTERS[query.get("show")] ? query.get("show") : "all";
  const { documents } = state.data;
  const holder = h("section", { class: "panel" });
  const fill = () => {
    const needle = search.trim().toLowerCase();
    const found = documents.filter((d) => FILTERS[show][1](d) && (!needle || [d.filename, d.supplier_name, d.invoice_number].some((v) => v?.toLowerCase().includes(needle))));
    holder.replaceChildren(found.length ? documentTable(found)
      : documents.length ? empty("No matching documents", "Try another filter or search term.")
        : empty("No documents yet", "Upload invoices or load the samples to get started.", h("a", { class: "btn primary", href: "#/upload" }, "Upload PDFs"), sampleButton(false)));
  };
  fill();
  const removeAll = async () => {
    if (!(await ask({ title: `Delete all ${documents.length} documents?`, text: "This removes every PDF and every extracted record. It cannot be undone.", confirm: "Delete everything", danger: true }))) return;
    try { await api("DELETE", "/api/documents"); toast("All documents deleted."); } catch (error) { toast(error.message, true); }
    refresh();
  };
  return [
    head("Documents", null, documents.length ? h("button", { class: "btn danger", type: "button", onclick: removeAll }, "Delete all") : null),
    h("div", { class: "toolbar" },
      h("div", { class: "tabs", role: "group", "aria-label": "Filter by status" }, Object.entries(FILTERS).map(([key, [label, test]]) =>
        h("button", { type: "button", "aria-pressed": String(key === show), onclick: () => { location.hash = `#/documents?show=${key}`; } }, label, h("span", { class: "num" }, documents.filter(test).length)))),
      h("input", { type: "search", class: "search", id: "search", placeholder: "Search supplier, number or file", "aria-label": "Search documents", value: search, oninput: (e) => { search = e.target.value; fill(); } })),
    holder,
  ];
}

// ---------- export
const chosen = { format: "xlsx", unapproved: false, skip: new Set() };

function exportPage() {
  const eligible = state.data.documents.filter((d) => d.status === "approved" || (chosen.unapproved && ["needs_review", "rejected"].includes(d.status)));
  const picked = eligible.filter((d) => !chosen.skip.has(d.id));
  const waiting = state.data.counts.needs_review;
  const choice = (value, title, text) => h("label", { class: "choice" },
    h("input", { type: "radio", name: "format", checked: chosen.format === value, onchange: () => { chosen.format = value; } }), h("strong", {}, title), h("span", {}, text));
  const run = async (event) => {
    event.currentTarget.disabled = true;
    const [format, sheet] = chosen.format.split(":");
    const query = new URLSearchParams({ format, include_unapproved: chosen.unapproved });
    if (sheet) query.set("sheet", sheet);
    if (picked.length < eligible.length) picked.forEach((d) => query.append("document", d.id));
    try { toast(`Saved ${await download(`/api/export?${query}`)}`); } catch (error) { toast(error.message, true); }
    render(true);
  };
  const toggle = (id, on) => { on ? chosen.skip.delete(id) : chosen.skip.add(id); render(true); };
  return [
    head("Export", "Only approved records are exported, unless you choose otherwise."),
    h("div", { class: "split" },
      h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Records"), h("span", { class: "muted small" }, `${picked.length} of ${eligible.length} selected`)),
        eligible.length ? h("div", { class: "scroll" }, h("table", {},
          h("thead", {}, h("tr", {}, h("th", {}, h("input", { type: "checkbox", "aria-label": "Select all records", checked: picked.length === eligible.length, indeterminate: picked.length > 0 && picked.length < eligible.length,
            onchange: (e) => { eligible.forEach((d) => (e.target.checked ? chosen.skip.delete(d.id) : chosen.skip.add(d.id))); render(true); } })), h("th", {}, "Supplier"), h("th", {}, "Invoice"), h("th", { class: "r" }, "Total"), h("th", {}, "Status"))),
          h("tbody", {}, eligible.map((d) => h("tr", {},
            h("td", {}, h("input", { type: "checkbox", "aria-label": `Include ${d.invoice_number || d.filename}`, checked: !chosen.skip.has(d.id), onchange: (e) => toggle(d.id, e.target.checked) })),
            h("td", {}, h("a", { href: `#/documents/${d.id}` }, d.supplier_name || d.filename)), h("td", { class: "nowrap" }, d.invoice_number || "–"),
            h("td", { class: "r num nowrap" }, money(d.total_amount, d.currency)), h("td", {}, status(d.status)))))))
          : empty("No approved records yet", waiting ? `${plural(waiting, "record")} ${waiting === 1 ? "is" : "are"} waiting for review.` : "Upload and approve invoices first.",
            h("a", { class: "btn primary", href: waiting ? "#/documents?show=needs_review" : "#/upload" }, waiting ? "Review records" : "Upload PDFs"))),
      h("section", { class: "panel" }, h("header", {}, h("h2", {}, "Format")), h("div", { class: "body stack" },
        h("div", { class: "choices", role: "radiogroup", "aria-label": "Export format" },
          choice("xlsx", "Excel workbook", "Three sheets: summaries, line items and validation report"),
          choice("csv:summary", "CSV: invoice summaries", "One row per invoice"),
          choice("csv:line_items", "CSV: line items", "One row per invoice line"),
          choice("csv:validation", "CSV: validation report", "One row per issue")),
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: chosen.unapproved, onchange: (e) => { chosen.unapproved = e.target.checked; render(true); } }), "Include records that are not approved"),
        chosen.unapproved ? h("p", { class: "note" }, "Unapproved values may be wrong. The Status column marks them in the file.") : null,
        h("button", { class: "btn primary", type: "button", disabled: !picked.length, onclick: run }, icon("download", 16), picked.length ? `Export ${plural(picked.length, "record")}` : "Export")))),
  ];
}

// ---------- history
async function history() {
  const { events } = await api("GET", "/api/events");
  return [
    head("History", "Every upload, edit, decision and export. Deleting a document also removes its name from this list."),
    h("section", { class: "panel" }, events.length ? h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", {}, "Time"), h("th", {}, "Action"), h("th", {}, "Document"))),
      h("tbody", {}, events.map((e) => h("tr", {}, h("td", { class: "nowrap muted" }, when(e.at)), h("td", {}, eventLine(e)),
        h("td", {}, e.document_id ? h("a", { href: `#/documents/${e.document_id}` }, e.filename) : "–")))))) : empty("No activity yet", "Actions appear here as you work.")),
  ];
}

// ---------- frame and routing
const NAV = [["#/", "Dashboard", "home"], ["#/upload", "Upload", "upload"], ["#/documents", "Documents", "docs"], ["#/export", "Export", "table"], ["#/history", "History", "clock"]];
const nav = h("nav", { class: "nav", "aria-label": "Main" });

function drawNav() {
  const path = location.hash.split("?")[0] || "#/";
  nav.replaceChildren(...NAV.map(([href, label, glyph]) => {
    const here = href === "#/" ? path === "#/" : path.startsWith(href);
    const count = href === "#/documents" && state.data?.counts.needs_review;
    return h("a", { href, "aria-current": here ? "page" : null }, icon(glyph), label, count ? h("span", { class: "count", title: "Waiting for review" }, count) : null);
  }));
}

function frame() {
  main = h("main", { id: "main", tabindex: -1 });
  const { simulated, engine, login_required: login } = state.meta;
  app.replaceChildren(h("div", { class: "frame" }, h("div", { class: "side" },
    h("a", { class: "brand", href: "#/" }, h("img", { src: "/static/icon.svg", alt: "" }), "DocExtract"), nav,
    h("div", { class: "engine" }, h("strong", {}, h("span", { class: `dot${simulated ? "" : " live"}` }), simulated ? "Demo mode" : "Live AI"),
      h("p", {}, simulated ? "Fields come from a rule-based parser. No AI model is used." : engine.replace("Live AI: ", "Model: "))),
    login ? h("button", { class: "signout", type: "button", onclick: async () => { await api("DELETE", "/api/session"); location.reload(); } }, "Sign out") : null), main));
}

const ROUTES = { "": dashboard, upload, documents: documentsPage, export: exportPage, history };
let lastSnapshot = "", renderId = 0;

async function render(force = false) {
  const [path, queryText] = location.hash.replace(/^#\/?/, "").split("?");
  const [page, id] = path.split("/");
  const mine = ++renderId;
  drawNav();
  if (page === "documents" && id) {
    if (leave?.id === id && !force) return;
    leave?.close();
    main.className = "wide";
    main.replaceChildren(h("div", { class: "review" }, h("div", { class: "viewer" }, h("div", { class: "page wait skeleton" })), h("div", { class: "record" })));
    leave = await reviewView(main, id, { refresh, setGuard: (g) => { guard = g; }, reload: () => render(true) }).catch((error) => {
      main.className = "";
      main.replaceChildren(h("div", { class: "panel" }, empty("This document cannot be shown", error.message, h("a", { class: "btn primary", href: "#/documents" }, "Back to documents"))));
      return null;
    });
    return;
  }
  leave?.close();
  leave = null;
  main.className = "";
  try {
    const content = await (ROUTES[page] || dashboard)(id, new URLSearchParams(queryText));
    if (mine !== renderId) return;
    const focus = document.activeElement?.id;
    main.replaceChildren(...content.filter(Boolean));
    if (focus === "search") document.getElementById("search")?.focus();
  } catch (error) {
    if (mine === renderId) main.replaceChildren(h("div", { class: "panel" }, empty("This page could not be loaded", error.message, h("button", { class: "btn primary", type: "button", onclick: () => render(true) }, "Try again"))));
  }
}

export async function refresh(force = false) {
  clearTimeout(refreshTimer);
  let delay = 8000;
  try {
    state.data = await api("GET", "/api/documents");
    if (state.data.counts.queued + state.data.counts.processing) delay = 700;
    const snapshot = JSON.stringify(state.data);
    if (snapshot !== lastSnapshot || force) {
      lastSnapshot = snapshot;
      if (leave) drawNav();
      else await render();
    }
  } catch (error) {
    if (error.status === 401) return;
    if (!state.data) main.replaceChildren(h("div", { class: "panel" }, empty("DocExtract is not responding", error.message, h("button", { class: "btn primary", type: "button", onclick: () => refresh(true) }, "Try again"))));
  }
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(refresh, delay);
}

window.addEventListener("hashchange", async () => {
  if (location.hash === currentHash) return;
  if (guard?.()) {
    const target = location.hash;
    window.history.replaceState(null, "", currentHash);
    if (!(await ask({ title: "Leave without saving?", text: "Your changes to this record will be lost.", confirm: "Discard changes", danger: true }))) return;
    guard = null;
    location.hash = target;
    return;
  }
  guard = null;
  currentHash = location.hash;
  await render();
  window.scrollTo(0, 0);
  main.focus({ preventScroll: true });
});
window.addEventListener("beforeunload", (e) => { if (guard?.()) e.preventDefault(); });
window.addEventListener("signed-out", () => login());
// A file dropped beside the drop zone must not replace the app.
for (const type of ["dragover", "drop"]) window.addEventListener(type, (e) => e.preventDefault());

function login() {
  clearTimeout(refreshTimer);
  const field = h("input", { type: "password", id: "token", autocomplete: "current-password", required: true });
  const message = h("p", { class: "bad", role: "alert" });
  app.replaceChildren(h("div", { class: "login" }, h("form", { onsubmit: async (e) => {
    e.preventDefault();
    try { await api("POST", "/api/session", { token: field.value }); await start(); } catch (error) { message.textContent = error.message; field.select(); }
  } }, h("img", { src: "/static/icon.svg", alt: "" }), h("h1", {}, "Sign in to DocExtract"), h("label", { for: "token" }, "Access token"), field, message, h("button", { class: "btn primary" }, "Sign in"))));
  field.focus();
}

async function start() {
  try {
    const session = await api("GET", "/api/session");
    if (!session.signed_in) return login();
    state.meta = await api("GET", "/api/meta");
  } catch (error) {
    app.replaceChildren(empty("DocExtract is not responding", error.message, h("button", { class: "btn primary", type: "button", onclick: start }, "Try again")));
    return;
  }
  frame();
  main.replaceChildren(...[60, 110, 320].map((height) => { const el = h("div", { class: "skeleton" }); el.style.height = `${height}px`; el.style.marginBottom = "20px"; return el; }));
  await refresh(true);
}
start();
