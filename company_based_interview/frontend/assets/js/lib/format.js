export const fmtDate = (s) => (s ? new Date(s).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");

export function fmtClock(totalSeconds) {
  const s = Math.max(0, Math.round(totalSeconds));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

export const scoreTone = (s) => (s == null ? "" : s >= 7 ? "good" : s >= 5 ? "warn" : "bad");

export const REC_LABEL = {
  recommended: "Recommended",
  maybe: "Maybe",
  not_recommended: "Not recommended",
  insufficient_data: "Not enough data",
};
export const REC_TONE = { recommended: "good", maybe: "warn", not_recommended: "bad", insufficient_data: "" };

export const fmtLpa = (lo, hi) => {
  const a = lo == null ? null : Number(lo);
  const b = hi == null ? null : Number(hi);
  if (a == null && b == null) return "";
  if (a === b) return `${a} LPA`;
  return `${a ?? "?"}-${b ?? "?"} LPA`;
};
