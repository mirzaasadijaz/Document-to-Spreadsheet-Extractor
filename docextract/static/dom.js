// Small DOM helpers. All text goes in as text nodes, never as HTML, because file
// names and invoice values come from untrusted documents.

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") el.className = value;
    else if (name.startsWith("on")) el.addEventListener(name.slice(2), value);
    else if (["value", "checked", "disabled", "indeterminate"].includes(name)) el[name] = value;
    else el.setAttribute(name, value === true ? "" : value);
  }
  el.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

const ICONS = {
  home: "M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
  upload: "M12 16V4M7 9l5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3",
  docs: "M6 3h8l5 5v13H6zM14 3v5h5M9 13h7M9 17h7",
  table: "M4 5h16v14H4zM4 10h16M4 14.5h16M10 5v14",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3.5 2",
  error: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7.5v5.5M12 16.4v.1",
  warning: "M12 4L2.8 20h18.4zM12 10v4.5M12 17.2v.1",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5.5M12 7.6v.1",
  check: "M4.5 12.5l5 5 10-11",
  back: "M15 5l-7 7 7 7",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14",
  plus: "M12 5v14M5 12h14",
  close: "M6 6l12 12M18 6L6 18",
  download: "M12 4v12M7 11l5 5 5-5M4 20h16",
  redo: "M20 11a8 8 0 1 0-2 6M20 4v7h-7",
};

export function icon(name, size = 18) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const attrs = { viewBox: "0 0 24 24", width: size, height: size, fill: "none", stroke: "currentColor",
    "stroke-width": 1.8, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

export function toast(message, bad = false) {
  const el = h("div", { class: `toast${bad ? " bad" : ""}` }, message);
  document.getElementById("toasts").append(el);
  setTimeout(() => el.remove(), bad ? 7000 : 3500);
}

// Resolves to false when cancelled, else true, or the text typed in when `input` is set.
export function ask({ title, text, confirm, danger, input }) {
  return new Promise((resolve) => {
    const area = input ? h("textarea", { "aria-label": input, placeholder: input, maxlength: 300 }) : null;
    let result = false;
    const dialog = h("dialog", { "aria-labelledby": "ask-title", onclose: () => { dialog.remove(); resolve(result); } },
      h("h2", { id: "ask-title" }, title), h("p", {}, text), area,
      h("div", { class: "row" },
        h("button", { class: "btn", type: "button", onclick: () => dialog.close() }, "Cancel"),
        h("button", { class: `btn ${danger ? "danger solid" : "primary"}`, type: "button",
          onclick: () => { result = area ? { text: area.value } : true; dialog.close(); } }, confirm)));
    document.body.append(dialog);
    dialog.showModal();
  });
}

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.error?.message || "The server gave an unexpected answer. Try again.");
    this.status = status;
    this.code = body?.error?.code;
    this.fields = body?.error?.fields || {};
  }
}

export async function api(method, path, body) {
  const options = { method, headers: { "X-DocExtract": "1" } };
  if (body instanceof FormData) options.body = body;
  else if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers["Content-Type"] = "application/json";
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError(0, { error: { message: "The server cannot be reached. Check that DocExtract is running." } });
  }
  if (!response.ok) {
    const error = new ApiError(response.status, await response.json().catch(() => null));
    if (response.status === 401 && error.code === "login_required") window.dispatchEvent(new Event("signed-out"));
    throw error;
  }
  return (response.headers.get("content-type") || "").includes("application/json") ? response.json() : response;
}

export async function download(path) {
  const response = await api("GET", path);
  const name = /filename="([^"]+)"/.exec(response.headers.get("content-disposition") || "")?.[1] || "export";
  const url = URL.createObjectURL(await response.blob());
  const link = h("a", { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  return name;
}

// ---------- formatting
export function money(value, currency) {
  if (value === null || value === undefined || value === "") return "–";
  const text = String(value);
  const places = text.includes(".") ? Math.min(Math.max(text.split(".")[1].length, 2), 6) : (["JPY", "KRW", "VND", "CLP", "ISK"].includes(currency) ? 0 : 2);
  const number = Number(text).toLocaleString("en-US", { minimumFractionDigits: places, maximumFractionDigits: places });
  return currency ? `${number} ${currency}` : number;
}
export const when = (iso) => new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
