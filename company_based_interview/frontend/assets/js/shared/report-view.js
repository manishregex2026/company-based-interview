// Candidate report rendering, shared by the candidate screen and the HR page.
import { h } from "../lib/dom.js";
import { fmtDate, scoreTone } from "../lib/format.js";
import { recBadge, scoreBadge } from "../lib/ui.js";

const list = (items, cls) =>
  items && items.length ? h("ul", { class: cls }, items.map((x) => h("li", {}, x))) : h("p", { class: "muted small" }, "None.");

// ---- where marks were lost: "-3: reason" lines and "Wrong: x. Correct: y" lines
const LOST_RE = /^-(\d+(?:\.\d+)?):\s*(.*)$/;
const WRONG_RE = /^Wrong:\s*(.*?)(?:\s+Correct:\s*(.*))?$/s;

const lostRows = (items) => {
  if (!items || !items.length) return h("p", { class: "muted small" }, "Full marks, nothing was lost.");
  return h("div", { style: { display: "grid", gap: ".45rem" } }, items.map((line) => {
    const lost = LOST_RE.exec(line);
    if (lost) {
      return h("div", { style: { display: "flex", gap: ".5rem", alignItems: "flex-start" } },
        h("span", { class: "badge", style: { background: "#fee2e2", color: "#b91c1c", flexShrink: 0 } }, `-${lost[1]}`),
        h("span", { class: "small" }, lost[2]));
    }
    const wrong = WRONG_RE.exec(line);
    if (wrong) {
      return h("div", { style: { borderLeft: "3px solid #f59e0b", paddingLeft: ".6rem" } },
        h("div", { class: "small" }, h("b", {}, "Said: "), wrong[1]),
        wrong[2] ? h("div", { class: "small" }, h("b", {}, "Correct: "), wrong[2]) : null);
    }
    return h("div", { class: "small" }, line);
  }));
};

const pointsBlock = (item) =>
  h("div", { class: "pts" },
    h("div", {}, h("h4", {}, "What was good"), list(item.covered_points, "list-good")),
    h("div", {}, h("h4", {}, "Where marks were lost"), lostRows(item.missing_points)));

const reasonLine = (text) => {
  if (!text) return null;
  const tag = "What you conveyed:";
  return h("p", { class: "muted small", style: { marginTop: ".5rem" } },
    text.startsWith(tag) ? [h("b", {}, tag), text.slice(tag.length)] : text);
};

export function renderReport(r, { heading = "Interview report", actions = [] } = {}) {
  const tone = scoreTone(r.overall_score);
  const duration = r.started_at && r.ended_at ? Math.max(1, Math.round((new Date(r.ended_at) - new Date(r.started_at)) / 60000)) : null;
  return h("div", { class: "report" },
    h("div", { class: "card" },
      h("div", { class: "report-head" },
        h("div", { class: "ring " + tone, style: { "--p": Math.round(r.overall_percent) } },
          h("div", {}, h("div", {}, h("b", {}, Number(r.overall_score).toFixed(1)), h("span", {}, "out of 10")))),
        h("div", { class: "stack" },
          h("h1", {}, heading),
          h("div", { class: "row" }, recBadge(r.recommendation), h("span", { class: "muted small" }, r.ended_at ? fmtDate(r.ended_at) : "")),
          h("div", { class: "stats" },
            stat(r.questions_asked, "Questions asked"),
            stat(r.answered, "Answered"),
            stat(r.skipped, "Skipped"),
            followupCount(r) ? stat(followupCount(r), "Follow-ups") : null,
            duration ? stat(duration + " min", "Duration") : null))),
      actions.length ? h("div", { class: "row no-print", style: { marginTop: "1rem" } }, actions) : null),
    h("div", { class: "two-col" },
      h("div", { class: "card" }, h("h2", {}, "Strengths"), list(r.strengths, "list-good")),
      h("div", { class: "card" }, h("h2", {}, "Areas to improve"), list(r.weaknesses, "list-bad"))),
    h("div", { class: "card" },
      h("h2", {}, "Question by question"),
      r.questions.map((q) =>
        h("div", { class: "qcard" },
          h("header", {},
            h("div", {}, h("b", {}, `Q${q.number}. `), levelBadge(q.level), q.question, q.had_followup ? h("span", { class: "badge", style: { marginLeft: ".5rem" } }, (q.followup_numbers || []).length ? `follow-up asked (${q.followup_numbers.map((n) => "Q" + n).join(", ")})` : "follow-up asked") : null),
            q.answered ? scoreBadge(q.score) : h("span", { class: "badge" }, "skipped")),
          answerLine(q.answer),
          q.answered
            ? pointsBlock(q)
            : null,
          reasonLine(q.reason),
          (q.followups || []).map(followupBlock)))));
}

const levelBadge = (lvl) => (lvl ? h("span", { class: "badge", style: { marginRight: ".4rem" } }, `L${lvl}`) : null);

const answerLine = (text) =>
  text ? h("p", { class: "small", style: { marginTop: ".5rem" } }, h("b", {}, "Answer: "), text) : null;

const followupCount = (r) => r.questions.reduce((n, q) => n + (q.followups || []).length, 0);

const followupBlock = (f) =>
  h("div", { class: "followup", style: { marginTop: ".75rem", paddingLeft: ".75rem", borderLeft: "3px solid #c7d2fe" } },
    h("header", {},
      h("div", {}, h("b", {}, `Q${f.number} (follow-up). `), f.question),
      f.answered ? scoreBadge(f.score) : h("span", { class: "badge" }, "skipped")),
    answerLine(f.answer),
    f.answered
      ? pointsBlock(f)
      : null,
    reasonLine(f.reason));

const stat = (value, label) => h("div", { class: "stat" }, h("b", {}, String(value)), h("span", {}, label));
