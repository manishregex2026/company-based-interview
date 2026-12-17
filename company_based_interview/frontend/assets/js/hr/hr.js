import { h } from "../lib/dom.js";
import { api } from "../lib/api.js";
import { fmtDate } from "../lib/format.js";
import { notify, guarded, table, scoreBadge, recBadge, pageNav, spinner } from "../lib/ui.js";
import { renderReport } from "../shared/report-view.js";

document.getElementById("nav").replaceChildren(pageNav("hr"));
const listBox = h("div", { class: "card" });
const detailBox = h("div", { style: { marginTop: "1rem" } });
document.getElementById("app").append(h("div", { class: "page" }, h("h1", {}, "Interview reports"), listBox, detailBox));

async function open(id) {
  detailBox.replaceChildren(spinner("Loading report..."));
  try {
    detailBox.replaceChildren(renderReport(await api(`/interviews/${id}/report`), { heading: "Report " + id.slice(0, 8) }));
    detailBox.scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    detailBox.replaceChildren();
    notify(e.message, true);
  }
}

guarded(listBox, async () => {
  const rows = await api("/interviews/reports/list?limit=100");
  listBox.replaceChildren(rows.length ? table(["Interview", "Score", "Recommendation", "Summary", "Created", ""], rows.map((r) => [
    r.session_id.slice(0, 8), scoreBadge(r.overall_score), recBadge(r.recommendation), r.summary || "", fmtDate(r.created_at),
    h("button", { class: "btn sm", type: "button", onclick: () => open(r.session_id) }, "View"),
  ])) : h("p", { class: "muted" }, "No reports yet. Finish an interview first."));
});
