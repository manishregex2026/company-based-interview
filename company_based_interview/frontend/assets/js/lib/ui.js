// Toasts, confirm dialog, badges and small shared widgets.
import { h } from "./dom.js";
import { REC_LABEL, REC_TONE, scoreTone } from "./format.js";

let toastTimer = null;
export function notify(message, isError = false) {
  let el = document.getElementById("toast");
  if (!el) {
    el = h("div", { id: "toast", role: "status", "aria-live": "polite" });
    document.body.append(el);
  }
  el.textContent = message;
  el.className = "toast show" + (isError ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 5000);
}

export function confirmDialog({ title, message, confirmLabel = "Confirm", cancelLabel = "Cancel", danger = false }) {
  return new Promise((resolve) => {
    const dialog = h("dialog", { class: "dialog", "aria-labelledby": "dlg-title" });
    const close = (result) => {
      dialog.close();
      dialog.remove();
      resolve(result);
    };
    dialog.append(
      h("h2", { id: "dlg-title" }, title),
      h("p", { class: "muted" }, message),
      h("div", { class: "dialog-actions" },
        h("button", { class: "btn", type: "button", onclick: () => close(false) }, cancelLabel),
        h("button", { class: "btn " + (danger ? "danger-solid" : "primary"), type: "button", onclick: () => close(true) }, confirmLabel)),
    );
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      close(false);
    });
    document.body.append(dialog);
    dialog.showModal();
  });
}

export const badge = (text, tone = "") => h("span", { class: "badge " + tone }, text);
export const recBadge = (rec) => badge(REC_LABEL[rec] || rec || "n/a", REC_TONE[rec] || "");
export const scoreBadge = (s) => badge(s == null ? "n/a" : Number(s).toFixed(1), scoreTone(s));

export function spinner(text) {
  return h("div", { class: "loading", role: "status" }, h("span", { class: "spin", "aria-hidden": "true" }), h("span", {}, text));
}

export async function guarded(box, fn) {
  try {
    await fn();
  } catch (e) {
    box.replaceChildren(h("p", { class: "err" }, e.message));
  }
}

export function table(headers, rows) {
  return h("div", { class: "table-wrap" },
    h("table", {},
      h("thead", {}, h("tr", {}, headers.map((x) => h("th", {}, x)))),
      h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, c)))))));
}

export function pageNav(active) {
  const link = (href, label, key) => h("a", { href, class: key === active ? "active" : "", "aria-current": key === active ? "page" : false }, label);
  return h("header", { class: "topbar" },
    h("div", { class: "brand" }, h("span", { class: "logo", "aria-hidden": "true" }, "AI"), h("span", {}, "AI Interview"), h("span", { class: "dev" }, "dev mode, no login")),
    h("nav", { "aria-label": "Sections" }, link("./", "Candidate", "candidate"), link("./hr.html", "HR", "hr"), link("./admin.html", "Admin", "admin")));
}

export function promptDialog({ title, label, confirmLabel = "Submit", minLength = 3, initial = "" }) {
  return new Promise((resolve) => {
    const input = h("textarea", { id: "prompt-input", maxlength: "500" });
    input.value = initial;
    const error = h("p", { class: "err small" });
    const dialog = h("dialog", { class: "dialog" });
    const close = (v) => {
      dialog.close();
      dialog.remove();
      resolve(v);
    };
    dialog.append(
      h("h2", {}, title), h("label", { for: "prompt-input" }, label), input, error,
      h("div", { class: "dialog-actions" },
        h("button", { class: "btn", type: "button", onclick: () => close(null) }, "Cancel"),
        h("button", { class: "btn primary", type: "button", onclick: () => {
          const v = input.value.trim();
          if (v.length < minLength) {
            error.textContent = `Enter at least ${minLength} characters.`;
            return;
          }
          close(v);
        } }, confirmLabel)));
    dialog.addEventListener("cancel", (e) => {
      e.preventDefault();
      close(null);
    });
    document.body.append(dialog);
    dialog.showModal();
    input.focus();
  });
}

export function tabs(box, defs) {
  const names = Object.keys(defs);
  const content = h("div");
  const bar = h("div", { class: "tabs", role: "tablist" });
  const show = (name) => {
    [...bar.children].forEach((b) => b.classList.toggle("active", b.textContent === name));
    content.replaceChildren();
    defs[name](content);
  };
  names.forEach((n) => bar.append(h("button", { type: "button", role: "tab", onclick: () => show(n) }, n)));
  box.append(bar, content);
  show(names[0]);
}
