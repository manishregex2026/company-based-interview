import { h } from "../lib/dom.js";
import { api, sendJson } from "../lib/api.js";
import { store } from "../lib/store.js";
import { fmtDate, fmtLpa } from "../lib/format.js";
import { notify, confirmDialog, promptDialog, guarded, table, badge, tabs, pageNav } from "../lib/ui.js";

document.getElementById("nav").replaceChildren(pageNav("admin"));
const root = document.getElementById("app");

const kpi = (label, value) => h("div", { class: "kpi" }, h("b", {}, String(value)), h("span", {}, label));

function questionsTab(body, ctx) {
  const state = { status: "", level: "", role_code: "", search: "", limit: 25, offset: 0 };
  const summary = h("div", { class: "kpis" });
  const filters = h("div", { class: "toolbar" });
  const list = h("div");
  const pager = h("div", { class: "row", style: { marginTop: ".75rem" } });
  body.append(summary, filters, list, pager);

  const field = (label, el) => h("div", {}, h("label", {}, label), el);
  const select = (key, options) => {
    const el = h("select", { onchange: (e) => (state[key] = e.target.value) }, options.map(([v, t]) => h("option", { value: v }, t)));
    return field(key.replace("_", " "), el);
  };

  async function loadSummary() {
    const s = await api("/questions/summary?company_id=" + ctx.companyId);
    summary.replaceChildren(kpi("total", s.total), ...Object.entries(s.by_status || {}).map(([k, v]) => kpi(k, v)), ...Object.entries(s.by_level || {}).map(([k, v]) => kpi(k, v)));
  }
  async function loadList() {
    const qs = new URLSearchParams({ limit: state.limit, offset: state.offset, company_id: ctx.companyId });
    ["status", "level", "role_code", "search"].forEach((k) => state[k] && qs.set(k, state[k]));
    const page = await api("/questions?" + qs);
    const act = async (fn) => {
      try {
        await fn();
        await refresh();
      } catch (e) {
        notify(e.message, true);
      }
    };
  const levelCell = (q, act) => {
    const pick = h("select", { class: "level-pick", "aria-label": "Question level" },
      [["", "No level"], ...[1, 2, 3, 4, 5, 6].map((n) => [String(n), "L" + n])].map(([v, t]) => h("option", { value: v }, t)));
    pick.value = q.level == null ? "" : String(q.level);
    pick.addEventListener("change", () => act(() => sendJson(`/questions/${q.id}`, { level: pick.value === "" ? null : Number(pick.value) }, "PATCH")));
    return pick;
  };
    const rows = page.items.map((q) => [
      h("div", { class: "q-text" }, q.question_text),
      q.domain || "",
      levelCell(q, act),
      badge(q.status, q.status === "approved" ? "good" : q.status === "rejected" ? "bad" : "warn"),
      (q.roles || []).join(", "),
      h("div", { class: "row" },
        q.status !== "approved" ? h("button", { class: "btn sm", type: "button", onclick: () => act(() => api(`/questions/${q.id}/approve`, { method: "POST" })) }, "Approve") : null,
        q.status !== "rejected" ? h("button", { class: "btn sm danger", type: "button", onclick: async () => {
          const reason = await promptDialog({ title: "Reject question", label: "Reason", confirmLabel: "Reject" });
          if (reason) act(() => sendJson(`/questions/${q.id}/reject`, { reason }));
        } }, "Reject") : null),
    ]);
    list.replaceChildren(rows.length ? table(["Question", "Domain", "Level", "Status", "Roles", ""], rows) : h("p", { class: "muted" }, "No questions match these filters."));
    const from = page.total ? state.offset + 1 : 0;
    const to = Math.min(state.offset + state.limit, page.total);
    pager.replaceChildren(
      h("button", { class: "btn sm", type: "button", disabled: state.offset === 0, onclick: () => { state.offset = Math.max(0, state.offset - state.limit); refresh().catch((e) => notify(e.message, true)); } }, "Previous"),
      h("span", { class: "muted" }, `${from}-${to} of ${page.total}`),
      h("button", { class: "btn sm", type: "button", disabled: to >= page.total, onclick: () => { state.offset += state.limit; refresh().catch((e) => notify(e.message, true)); } }, "Next"));
  }
  const refresh = () => Promise.all([loadSummary(), loadList()]);

  guarded(body, async () => {
    const roles = await api("/roles?active_only=false&company_id=" + ctx.companyId);
    const search = h("input", { placeholder: "Search text", oninput: (e) => (state.search = e.target.value) });
    filters.append(
      select("status", [["", "Any"], ["pending", "Pending"], ["approved", "Approved"], ["rejected", "Rejected"]]),
      select("level", [["", "Any"], ["1", "L1"], ["2", "L2"], ["3", "L3"], ["4", "L4"], ["5", "L5"], ["6", "L6"], ["none", "No level"]]),
      select("role_code", [["", "Any role"], ...roles.map((r) => [r.code, r.name])]),
      field("search", search),
      h("button", { class: "btn primary", type: "button", onclick: () => { state.offset = 0; refresh().catch((e) => notify(e.message, true)); } }, "Apply"),
      h("button", { class: "btn", type: "button", onclick: async () => {
        const scope = state.role_code ? `role ${state.role_code}` : "all roles";
        if (!(await confirmDialog({ title: "Approve all pending?", message: `Approve every pending question for ${scope}.`, confirmLabel: "Approve all" }))) return;
        try {
          const payload = { all_pending: true };
          if (state.role_code) payload.role_code = state.role_code;
          const res = await sendJson("/questions/bulk-approve?company_id=" + ctx.companyId, payload);
          notify(`Approved ${res.approved} questions`);
          await refresh();
        } catch (e) {
          notify(e.message, true);
        }
      } }, "Approve all pending"),
      h("button", { class: "btn", type: "button", onclick: async (e) => {
        const ok = await confirmDialog({
          title: "Detect levels with AI?",
          message: "The AI will give a level (L1 to L6) to every question of this company that has no level yet. This may take a minute.",
          confirmLabel: "Detect levels",
        });
        if (!ok) return;
        e.target.disabled = true;
        try {
          const res = await sendJson("/questions/classify-levels?company_id=" + ctx.companyId, {});
          const parts = Object.entries(res.by_level).map(([l, n]) => `L${l}: ${n}`).join(", ");
          notify(`Checked ${res.checked} questions, set ${res.classified} levels. ${parts}`);
          await refresh();
        } catch (err) {
          notify(err.message, true);
        } finally {
          e.target.disabled = false;
        }
      } }, "Detect levels with AI"));
    await refresh();
  });
}

function rolesTab(body, ctx) {
  guarded(body, async () => {
    const roles = await api("/roles?active_only=false&company_id=" + ctx.companyId);
    const num = (value, label, width = "4.5rem") => h("input", {
      type: "number", min: "0", step: "0.5", value: value ?? "", "aria-label": label, style: { width },
    });
    const val = (input) => (input.value === "" ? null : Number(input.value));
    body.append(h("p", { class: "muted small" },
      "Company package decides the question levels first. If it is empty, the company experience decides. "
      + "If both are empty, the candidate enters a package, an experience, or both."));
    body.append(roles.length ? table(["Role", "Code", "Package from-to (LPA)", "Experience from-to (years)", "Approved / pending / rejected", "", "Active"], roles.map((r) => {
      const pmin = num(r.ctc_min_lpa, `${r.name} package from`);
      const pmax = num(r.ctc_max_lpa, `${r.name} package to`);
      const emin = num(r.experience_min_years, `${r.name} experience from`, "4rem");
      const emax = num(r.experience_max_years, `${r.name} experience to`, "4rem");
      const save = h("button", { type: "button", onclick: async () => {
        try {
          await sendJson(`/roles/${r.id}`, {
            ctc_min_lpa: val(pmin), ctc_max_lpa: val(pmax),
            experience_min_years: val(emin), experience_max_years: val(emax),
          }, "PATCH");
          notify("Role saved");
        } catch (err) {
          notify(err.message, true);
        }
      } }, "Save");
      return [
        r.name, r.code || "",
        h("span", {}, pmin, " - ", pmax),
        h("span", {}, emin, " - ", emax),
        `${r.questions_approved} / ${r.questions_pending} / ${r.questions_rejected}`,
        save,
        h("input", { type: "checkbox", "aria-label": `${r.name} active`, checked: r.is_active, style: { width: "auto" }, onchange: async (e) => {
          try {
            await sendJson(`/roles/${r.id}`, { is_active: e.target.checked }, "PATCH");
            notify("Role updated");
          } catch (err) {
            e.target.checked = !e.target.checked;
            notify(err.message, true);
          }
        } }),
      ];
    })) : h("p", { class: "muted" }, "No roles yet. Upload and import a PDF in the Documents tab."));
  });
}

function documentsTab(body, ctx) {
  const fileInput = h("input", { type: "file", accept: "application/pdf,.pdf", "aria-label": "PDF file" });
  const listBox = h("div");
  async function load() {
    const docs = await api("/documents?company_id=" + ctx.companyId);
    listBox.replaceChildren(docs.length ? table(["File", "Pages", "Size", "Status", "Uploaded", ""], docs.map((d) => [
      d.original_filename, d.page_count ?? "", `${Math.round(d.file_size_bytes / 1024)} KB`, badge(d.status), fmtDate(d.created_at),
      h("button", { class: "btn sm", type: "button", onclick: async (e) => {
        e.target.disabled = true;
        try {
          const r = await api(`/documents/${d.id}/import`, { method: "POST" });
          notify(`Imported: ${r.questions_added} new questions, ${r.questions_existing} already existed, ${r.roles_created} new roles, ${r.levels_classified || 0} levels set by AI`);
          await load();
        } catch (err) {
          notify(err.message, true);
        } finally {
          e.target.disabled = false;
        }
      } }, "Import questions"),
    ])) : h("p", { class: "muted" }, "No documents uploaded yet."));
  }
  body.append(
    h("div", { class: "card" }, h("div", { class: "row" }, fileInput, h("button", { class: "btn primary", type: "button", onclick: async () => {
      if (!fileInput.files.length) return notify("Choose a PDF first", true);
      const form = new FormData();
      form.append("file", fileInput.files[0]);
      form.append("company_id", ctx.companyId);
      try {
        await api("/documents/upload", { method: "POST", body: form });
        notify("Uploaded. Press Import questions to read it.");
        fileInput.value = "";
        await load();
      } catch (e) {
        notify(e.message, true);
      }
    } }, "Upload PDF"))),
    listBox);
  guarded(listBox, load);
}

const statCard = (value, label) => h("div", { class: "kpi" }, h("b", {}, String(value)), h("span", {}, label));

const companyStats = (c) => h("div", { class: "kpis", style: { marginBottom: "1rem" } },
  statCard(c.roles_total ?? c.roles, c.roles_total != null && c.roles_total !== c.roles ? `Roles (${c.roles} active)` : "Roles"),
  statCard(c.questions_total, "Questions"),
  statCard(c.questions_approved, "Approved"),
  statCard(c.questions_pending, "Pending review"),
  statCard(c.documents ?? 0, "PDFs uploaded"),
  statCard(c.interviews ?? 0, "Interviews taken"),
  c.created_at ? statCard(new Date(c.created_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }), "Added") : null);

const fetchCompanies = () => api("/companies?active_only=false");

// Same rule as the server: names that differ only by case, spaces or punctuation are the same company.
const companyKey = (name) => String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

const companyCount = (list) => {
  const active = list.filter((c) => c.is_active).length;
  return h("div", { class: "summary-line" },
    h("span", {}, h("b", {}, String(list.length)), list.length === 1 ? "company" : "companies"),
    h("span", {}, h("b", {}, String(active)), "active"),
    h("span", {}, h("b", {}, String(list.length - active)), "inactive"));
};

root.append(h("div", { class: "page" }, (() => {
  const bar = h("div", { class: "card" });
  const body = h("div");
  const state = { companies: [], companyId: store.get("companyId", "") };

  const renderTabs = () => {
    body.replaceChildren();
    if (!state.companyId) return body.append(h("p", { class: "muted" }, "Add a company first, then upload its PDF."));
    const ctx = { companyId: state.companyId };
    tabs(body, { Questions: (b) => questionsTab(b, ctx), Roles: (b) => rolesTab(b, ctx), Documents: (b) => documentsTab(b, ctx) });
  };
  const renderBar = () => {
    const sel = h("select", { id: "company", onchange: (e) => { state.companyId = e.target.value; store.set("companyId", state.companyId); renderBar(); renderTabs(); } },
      state.companies.map((c) => h("option", { value: c.id, selected: c.id === state.companyId }, c.is_active ? `${c.name} · ${c.roles_total ?? c.roles} roles` : `${c.name} · ${c.roles_total ?? c.roles} roles (inactive)`)));
    const nameInput = h("input", { placeholder: "New company name", "aria-label": "New company name" });
    const cur = state.companies.find((c) => c.id === state.companyId);
    bar.replaceChildren(companyCount(state.companies), cur ? companyStats(cur) : null, h("div", { class: "toolbar", style: { margin: 0 } },
      h("div", {}, h("label", { for: "company" }, "Company"), sel),
      h("div", {}, nameInput),
      h("button", { class: "btn", type: "button", onclick: async () => {
        const name = nameInput.value.trim();
        if (!name) return notify("Enter a company name", true);
        const same = state.companies.find((c) => companyKey(c.name) === companyKey(name));
        if (same) return notify(`A company named ${same.name} already exists. Use a different name.`, true);
        try {
          const created = await sendJson("/companies", { name });
          state.companies = await fetchCompanies();
          state.companyId = created.id;
          store.set("companyId", created.id);
          renderBar();
          renderTabs();
          notify(`Company ${created.name} added`);
        } catch (e) {
          notify(e.message, true);
        }
      } }, "Add company"),
      cur ? h("button", { class: "btn", type: "button", onclick: async () => {
        const typed = await promptDialog({ title: "Rename company", label: `New name for ${cur.name}`, confirmLabel: "Rename", minLength: 1, initial: cur.name });
        if (typed === null || typed === cur.name) return;
        try {
          const updated = await sendJson(`/companies/${cur.id}`, { name: typed }, "PATCH");
          state.companies = await fetchCompanies();
          renderBar();
          notify(`Renamed to ${updated.name}`);
        } catch (e) {
          notify(e.message, true);
        }
      } }, "Rename") : null,
      cur ? h("button", { class: "btn", type: "button", onclick: async () => {
        if (cur.is_active) {
          const ok = await confirmDialog({
            title: `Deactivate ${cur.name}?`,
            message: "Candidates and HR will no longer see this company. Its roles, questions and reports are kept, and you can activate it again.",
            confirmLabel: "Deactivate",
            danger: true,
          });
          if (!ok) return;
        }
        try {
          await sendJson(`/companies/${cur.id}`, { is_active: !cur.is_active }, "PATCH");
          state.companies = await fetchCompanies();
          renderBar();
          notify(cur.is_active ? `${cur.name} deactivated` : `${cur.name} activated`);
        } catch (e) {
          notify(e.message, true);
        }
      } }, cur.is_active ? "Deactivate" : "Activate") : null,
      cur ? h("button", { class: "btn danger", type: "button", onclick: async () => {
        const ok = await confirmDialog({
          title: `Delete ${cur.name}?`,
          message: "This permanently deletes the company with all its roles, questions, uploaded PDFs, interviews and reports. It cannot be undone.",
          confirmLabel: "Continue",
          danger: true,
        });
        if (!ok) return;
        const typed = await promptDialog({ title: "Confirm delete", label: `Type the company name (${cur.name}) to delete it`, confirmLabel: "Delete company", minLength: 1 });
        if (typed === null) return;
        try {
          const res = await api(`/companies/${cur.id}?confirm_name=${encodeURIComponent(typed)}`, { method: "DELETE" });
          notify(`Deleted ${res.deleted}: ${res.questions} questions, ${res.roles} roles, ${res.documents} PDFs, ${res.interviews} interviews`);
          state.companies = await fetchCompanies();
          state.companyId = state.companies.length ? state.companies[0].id : "";
          store.set("companyId", state.companyId);
          renderBar();
          renderTabs();
        } catch (e) {
          notify(e.message, true);
        }
      } }, "Delete company") : null));
  };
  guarded(bar, async () => {
    state.companies = await fetchCompanies();
    if (!state.companies.some((c) => c.id === state.companyId)) state.companyId = state.companies.length ? state.companies[0].id : "";
    renderBar();
    renderTabs();
  });
  return [h("h1", {}, "Admin"), bar, body];
})()));
