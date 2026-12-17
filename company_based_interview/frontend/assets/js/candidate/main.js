import { h } from "../lib/dom.js";
import { api } from "../lib/api.js";
import { store } from "../lib/store.js";
import { pageNav, notify } from "../lib/ui.js";
import { renderSetup } from "./setup.js";
import { renderRoom } from "./room.js";
import { stopStream } from "./devices.js";

const app = document.getElementById("app");
document.getElementById("nav").replaceChildren(pageNav("candidate"));
let teardown = () => {};

function swap(fn) {
  teardown();
  teardown = () => {};
  const out = fn();
  if (out && typeof out.then === "function") out.then((t) => t && (teardown = t));
  else if (typeof out === "function") teardown = out;
}

function showSetup(banner) {
  swap(() => {
    const holder = h("div");
    app.replaceChildren(banner || "", holder);
    return renderSetup(holder, { onStart: ({ session, name, company }) => {
      store.set("activeSession", JSON.stringify({ id: session.session_id, name, company, role: session.role }));
      showRoom({ session, name, company, resumeStarted: false });
    } });
  });
}

function showRoom(opts) {
  swap(() => {
    app.replaceChildren();
    const holder = h("div");
    app.append(holder);
    return renderRoom(holder, { ...opts, onExit: ({ finished, again }) => {
      if (finished) store.del("activeSession");
      if (again) showSetup();
    } });
  });
}

async function boot() {
  let saved = null;
  try {
    saved = JSON.parse(store.get("activeSession", "null"));
  } catch (_) {
    saved = null;
  }
  if (saved && saved.id) {
    try {
      const s = await api(`/interviews/${saved.id}`);
      if (s.status === "created" || s.status === "in_progress") {
        const banner = h("div", { class: "page", style: { paddingBottom: 0 } },
          h("div", { class: "card resume" },
            h("div", {}, h("b", {}, "You have an interview in progress"), h("div", { class: "muted small" }, `${s.role}${saved.company ? " at " + saved.company : ""}`)),
            h("div", { class: "row" },
              h("button", { class: "btn primary", type: "button", onclick: () => showRoom({ session: s, name: saved.name || "", company: saved.company || "", resumeStarted: s.status === "in_progress" }) }, "Continue interview"),
              h("button", { class: "btn", type: "button", onclick: () => { store.del("activeSession"); showSetup(); } }, "Discard"))));
        showSetup(banner);
        return;
      }
    } catch (_) {
      /* the saved interview no longer exists */
    }
    store.del("activeSession");
  }
  showSetup();
}

window.addEventListener("beforeunload", () => stopStream());
boot().catch((e) => notify(e.message, true));
