import { api, ask, download, h, icon, plural, toast, when } from "./dom.js";
import { eventLine, state, status } from "./app.js";

const DETAILS = [["invoice_number", "Invoice number"], ["currency", "Currency"], ["supplier_name", "Supplier", "full"], ["supplier_address", "Supplier address", "full"],
  ["customer_name", "Customer", "full"], ["invoice_date", "Invoice date"], ["due_date", "Due date"]];
const AMOUNTS = [["subtotal", "Subtotal"], ["discount", "Discount"], ["shipping", "Shipping"], ["tax_rate", "Tax rate %"], ["tax", "Tax"], ["total_amount", "Total"]];
const LINE = [["description", "Description"], ["quantity", "Quantity"], ["unit_price", "Unit price"], ["line_total", "Line total"]];
const RANK = { error: 0, warning: 1, info: 2 };

export async function reviewView(main, id, { refresh, setGuard, reload }) {
  let doc = await api("GET", `/api/documents/${id}`);
  let draft = null, saved = "", timer = null, closed = false, fieldErrors = {};
  const viewer = h("div", { class: "viewer", tabindex: 0, "aria-label": "Original document" });
  const panel = h("div", { class: "record" });
  const spot = h("div", { class: "spot" });
  const pages = [];

  const dirty = () => draft !== null && JSON.stringify(draft) !== saved;
  setGuard(dirty);

  // ---------- document preview
  function drawViewer() {
    viewer.replaceChildren();
    pages.length = 0;
    if (!doc.file_present) {
      viewer.append(h("div", { class: "gone" }, h("h2", {}, "Original removed"), h("p", { class: "muted" }, "The PDF was deleted after the retention period. The extracted record is still here.")));
      return;
    }
    for (let n = 0; n < doc.page_count; n++) {
      const holder = h("div", { class: "page wait" });
      const image = h("img", { alt: `Page ${n + 1} of ${doc.filename}`, loading: n > 1 ? "lazy" : "eager",
        onload: () => holder.classList.remove("wait"),
        onerror: () => { holder.classList.remove("wait"); holder.replaceChildren(h("p", { class: "gone" }, `Page ${n + 1} could not be displayed.`)); } });
      image.src = `/api/documents/${id}/pages/${n}.png`;
      holder.append(image);
      pages.push(holder);
      viewer.append(holder);
    }
  }

  function highlight(path) {
    const box = doc.evidence[path];
    if (!box || !pages[box.page]) return spot.remove();
    const pad = 0.004;
    spot.style.left = `${(box.x0 - pad) * 100}%`;
    spot.style.top = `${(box.y0 - pad) * 100}%`;
    spot.style.width = `${(box.x1 - box.x0 + 2 * pad) * 100}%`;
    spot.style.height = `${(box.y1 - box.y0 + 2 * pad) * 100}%`;
    pages[box.page].append(spot);
    const page = pages[box.page], top = page.offsetTop + box.y0 * page.offsetHeight;
    if (top < viewer.scrollTop + 40 || top > viewer.scrollTop + viewer.clientHeight - 80) viewer.scrollTo({ top: top - viewer.clientHeight / 3, behavior: "smooth" });
  }

  // ---------- fields
  const issueFor = (path) => doc.issues.filter((i) => i.field === path && i.severity !== "info").sort((a, b) => RANK[a.severity] - RANK[b.severity])[0];

  function input(path, label, value, set, numeric) {
    const bad = fieldErrors[path];
    const el = h("input", { type: path.endsWith("_date") ? "date" : "text", id: `f-${path}`, class: numeric ? "num" : null, inputmode: numeric ? "decimal" : null,
      value: value ?? "", placeholder: "Not found", "aria-label": label, "aria-invalid": bad ? "true" : null, autocomplete: "off",
      onfocus: () => highlight(path), oninput: (e) => { set(e.target.value.trim() === "" ? null : e.target.value); drawFooter(); } });
    return el;
  }

  function field([name, label, size], numeric) {
    const problem = fieldErrors[name] ? "error" : issueFor(name)?.severity;
    return h("div", { class: ["field", size, problem && `has-${problem}`].filter(Boolean).join(" ") },
      h("label", { for: `f-${name}` }, label, doc.edited.includes(name) ? h("span", { class: "edited" }, "Edited") : null),
      input(name, label, draft[name], (v) => { draft[name] = v; }, numeric),
      fieldErrors[name] ? h("div", { class: "bad" }, fieldErrors[name]) : null);
  }

  function lineTable() {
    const change = (action) => { action(); drawPanel(); };
    return h("div", { class: "lines scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, LINE.map(([name, label]) => h("th", { class: name === "description" ? null : "r" }, label)), h("th", {}, h("span", { class: "sr" }, "Remove")))),
      h("tbody", {}, draft.line_items.map((item, n) => h("tr", {},
        LINE.map(([name, label]) => {
          const path = `line_items.${n}.${name}`;
          const problem = fieldErrors[path] ? "error" : issueFor(path)?.severity;
          return h("td", { class: problem ? `has-${problem}` : null, title: fieldErrors[path] || null }, input(path, `Line ${n + 1} ${label.toLowerCase()}`, item[name], (v) => { item[name] = v; }, name !== "description"));
        }),
        h("td", {}, h("button", { class: "btn quiet icon", type: "button", "aria-label": `Remove line ${n + 1}`, onclick: () => change(() => draft.line_items.splice(n, 1)) }, icon("trash", 15))))))));
  }

  // ---------- issues
  function issueList() {
    const shown = [...doc.issues];
    if (!shown.some((i) => i.severity !== "info")) {
      shown.unshift(null);
    }
    return shown.map((issue) => {
      if (!issue) return h("li", {}, h("div", { class: "clear" }, icon("check", 17), "All checks passed. Compare the values with the document, then approve."));
      const target = issue.field && document.getElementById.bind(document, `f-${issue.field}`);
      const content = [icon(issue.severity), h("span", {}, h("span", { class: "sr" }, `${issue.severity}: `), issue.message),
        issue.expected ? h("span", { class: "calc" }, "Expected ", h("span", { class: "num" }, issue.expected), ", found ", h("span", { class: "num" }, issue.found)) : null,
        issue.related_id ? h("span", { class: "calc" }, h("a", { href: `#/documents/${issue.related_id}`, onclick: (e) => e.stopPropagation() }, "Open the earlier record")) : null];
      // A link inside a button is not valid, so issues with a link are plain blocks.
      return h("li", {}, target && !issue.related_id
        ? h("button", { class: `issue ${issue.severity}`, type: "button", onclick: () => target()?.focus() }, content)
        : h("div", { class: `issue ${issue.severity}` }, content));
    });
  }

  // ---------- actions
  async function run(action, message) {
    try {
      const next = await action();
      if (next?.id) doc = next;
      fieldErrors = {};
      adopt();
      drawPanel();
      if (message) toast(message);
      refresh();
      return true;
    } catch (error) {
      if (error.code === "invalid") {
        fieldErrors = Object.fromEntries(Object.entries(error.fields).map(([k, v]) => [k, v]));
        drawPanel();
        document.querySelector("[aria-invalid]")?.focus();
        toast("Some values are not valid. Check the marked fields.", true);
      } else toast(error.message, true);
      return false;
    }
  }
  const clean = () => ({ ...draft, line_items: draft.line_items.filter((i) => LINE.some(([name]) => i[name] !== null)) });
  const save = (message = "Changes saved. The checks ran again.") => run(() => api("PUT", `/api/documents/${id}/invoice`, clean()), message);

  async function approve() {
    if (dirty() && !(await save(null))) return;
    const errors = doc.issues.filter((i) => i.severity === "error");
    if (errors.length && !(await ask({ title: `Approve with ${plural(errors.length, "error")}?`, text: `${errors[0].message}${errors.length > 1 ? ` And ${errors.length - 1} more.` : ""} The error stays in the validation report.`, confirm: "Approve anyway" }))) return;
    await run(() => api("POST", `/api/documents/${id}/approve`, { accept_errors: errors.length > 0 }), "Approved. The record can now be exported.");
  }
  async function reject() {
    const answer = await ask({ title: "Reject this record?", text: "Rejected records are not exported. You can reopen it later.", confirm: "Reject", danger: true, input: "Reason (optional)" });
    if (answer) { draft = JSON.parse(saved); await run(() => api("POST", `/api/documents/${id}/reject`, { reason: answer.text }), "Rejected."); }
  }
  async function reprocess() {
    if (doc.invoice && !(await ask({ title: "Process this document again?", text: "The fields are extracted from the PDF again. Your edits and decision are replaced.", confirm: "Process again" }))) return;
    draft = null;
    if (await run(() => api("POST", `/api/documents/${id}/reprocess`))) reload();
  }
  async function remove() {
    if (!(await ask({ title: "Delete this document?", text: "The PDF and its extracted record are removed. This cannot be undone.", confirm: "Delete", danger: true }))) return;
    try { await api("DELETE", `/api/documents/${id}`); } catch (error) { return toast(error.message, true); }
    draft = null;
    toast("Document deleted.");
    location.hash = "#/documents";
  }
  const exportOne = async () => {
    try { toast(`Saved ${await download(`/api/export?format=xlsx&document=${id}`)}`); } catch (error) { toast(error.message, true); }
  };

  // ---------- panel
  const footer = h("footer", {});
  function drawFooter() {
    const busy = ["queued", "processing"].includes(doc.status);
    const button = (label, action, kind = "", glyph) => h("button", { class: `btn ${kind}`, type: "button", onclick: action }, glyph ? icon(glyph, 16) : null, label);
    const small = [doc.file_present && !busy ? h("button", { class: "btn quiet icon", type: "button", title: "Process again", "aria-label": "Process again", onclick: reprocess }, icon("redo", 17)) : null,
      h("button", { class: "btn quiet icon danger", type: "button", title: "Delete document", "aria-label": "Delete document", onclick: remove }, icon("trash", 17))];
    if (!draft) return footer.replaceChildren(...small.filter(Boolean));
    const changed = dirty();
    const next = !changed && doc.status !== "needs_review" && state.data?.documents.filter((d) => d.status === "needs_review" && d.id !== id).at(-1);
    footer.replaceChildren(...[...small, h("span", { class: "grow" }),
      changed ? button("Save changes", () => save()) : null,
      doc.status === "approved" && !changed ? button("Export to Excel", exportOne, "", "download") : null,
      doc.status !== "needs_review" && !changed ? button("Reopen", () => run(() => api("POST", `/api/documents/${id}/reopen`), "Reopened for review.")) : null,
      doc.status === "needs_review" ? button("Reject", reject, "danger") : null,
      next ? h("a", { class: "btn primary", href: `#/documents/${next.id}` }, "Review next") : null,
      doc.status === "needs_review" || changed ? button(changed ? "Save and approve" : "Approve", approve, "primary", "check") : null].filter(Boolean));
  }

  function drawPanel() {
    const active = document.activeElement?.id, top = panel.querySelector(".content")?.scrollTop || 0;
    const header = h("header", {}, h("a", { class: "back", href: "#/documents" }, icon("back", 14), "Documents"),
      h("h1", {}, doc.supplier_name || doc.filename),
      h("div", { class: "meta" }, status(doc.status), h("span", {}, doc.filename),
        doc.engine ? h("span", { class: `tag${doc.simulated ? "" : " live"}` }, doc.simulated ? "Demo extraction, no AI" : doc.engine) : null));
    let content;
    if (draft) {
      const real = doc.issues.filter((i) => i.severity !== "info").length;
      content = [
        doc.note ? h("p", { class: "note" }, doc.status === "rejected" ? `Rejected: ${doc.note}` : doc.note) : null,
        h("section", {}, h("h2", {}, real ? plural(real, "issue") : "Checks"), h("ul", { class: "issues" }, issueList())),
        h("section", {}, h("h2", {}, "Details"), h("div", { class: "fields" }, DETAILS.map((f) => field(f)))),
        h("section", {}, h("h2", {}, "Line items"), draft.line_items.length ? lineTable() : h("p", { class: "muted small" }, "No line items."),
          h("button", { class: "btn quiet", type: "button", onclick: () => { draft.line_items.push({ description: null, quantity: null, unit_price: null, line_total: null }); drawPanel(); document.getElementById(`f-line_items.${draft.line_items.length - 1}.description`)?.focus(); } }, icon("plus", 15), "Add line")),
        h("section", {}, h("h2", {}, "Amounts"), h("div", { class: "amounts" }, AMOUNTS.map((f) => field(f, true))),
          h("p", { class: "after" }, h("label", { class: "check small" }, h("input", { type: "checkbox", checked: draft.tax_inclusive, onchange: (e) => { draft.tax_inclusive = e.target.checked; drawFooter(); } }), "Prices already include tax"))),
        h("section", {}, h("h2", {}, "Activity"), h("ul", { class: "log" }, doc.events.map((e) => h("li", {}, h("span", {}, when(e.at)), h("span", {}, eventLine(e)))))),
      ];
    } else if (["queued", "processing"].includes(doc.status)) {
      content = [h("div", { class: "empty" }, h("h2", {}, "Processing"), h("p", {}, "The extracted fields appear here in a moment."))];
    } else {
      content = [h("div", { class: "empty" }, h("h2", {}, doc.status === "unsupported" ? "This document is not supported" : "This document could not be processed"), h("p", {}, doc.error_message),
        doc.status === "failed" && doc.file_present ? h("div", { class: "row" }, h("button", { class: "btn primary", type: "button", onclick: reprocess }, "Try again")) : null)];
    }
    drawFooter();
    panel.replaceChildren(header, h("div", { class: "content" }, content.filter(Boolean)), footer);
    panel.querySelector(".content").scrollTop = top;
    if (active?.startsWith("f-")) document.getElementById(active)?.focus({ preventScroll: true });
  }

  function adopt() {
    draft = doc.invoice ? structuredClone(doc.invoice) : null;
    saved = JSON.stringify(draft);
  }

  async function poll() {
    if (closed || !["queued", "processing"].includes(doc.status)) return;
    try {
      doc = await api("GET", `/api/documents/${id}`);
      if (closed) return;
      if (!["queued", "processing"].includes(doc.status)) { adopt(); drawPanel(); refresh(); }
    } catch { /* the next poll tries again */ }
    timer = setTimeout(poll, 700);
  }

  adopt();
  drawViewer();
  drawPanel();
  main.replaceChildren(h("div", { class: "review" }, viewer, panel));
  poll();
  return { id, close: () => { closed = true; clearTimeout(timer); setGuard(null); } };
}
