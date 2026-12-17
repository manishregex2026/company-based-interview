// Setup screen: company -> role -> package -> devices -> start.
import { h, clear } from "../lib/dom.js";
import { api, sendJson } from "../lib/api.js";
import { store } from "../lib/store.js";
import { fmtLpa } from "../lib/format.js";
import { notify, spinner } from "../lib/ui.js";
import {
  media, listDevices, openMic, stopStream, watchLevel, describeMediaError, supportsPcm,
  supportsSpeakerChoice, applySpeaker, playBlob, stopPlayback, makeBeep,
} from "./devices.js";

const cleanName = (s) => s.replace(/[^A-Za-z .'-]/g, "").slice(0, 40).trim();

// Must match QUESTIONS_BY_MINUTES in backend/services/interview_setup_service.py.
const QUESTIONS_BY_MINUTES = { 5: 2, 10: 5, 15: 7, 20: 10, 25: 12, 30: 15, 35: 17, 40: 20, 45: 22 };
const questionsFor = (minutes) => QUESTIONS_BY_MINUTES[minutes] || Math.max(2, Math.floor(minutes / 2));

export function candidateId() {
  let id = store.get("candidateId");
  if (!/^cand-[a-z0-9-]+$/.test(id)) {
    id = "cand-" + (crypto.randomUUID ? crypto.randomUUID() : Math.random().toString(16).slice(2) + Date.now().toString(16));
    store.set("candidateId", id);
  }
  return id;
}

export async function renderSetup(root, { onStart }) {
  const st = {
    name: store.get("candidateName"), company: null, role: null, min: "", max: "", experience: store.get("experience", ""),
    duration: store.get("duration", "20"), micOk: false, speakerOk: false, preview: null, starting: false,
  };
  let stopMeter = null;

  root.replaceChildren(h("div", { class: "wizard" },
    h("div", { class: "hero" }, h("h1", {}, "Start your AI interview"), h("p", {}, "Choose a company and role, check your microphone and speaker, then begin.")),
    spinner("Loading companies...")));
  const wizard = root.firstChild;

  let companies;
  try {
    companies = await api("/companies?active_only=true");
  } catch (e) {
    wizard.append(h("p", { class: "err" }, e.message));
    return () => {};
  }
  companies = companies.filter((c) => c.roles > 0);

  const sections = {
    who: h("section", { class: "card" }),
    company: h("section", { class: "card" }),
    role: h("section", { class: "card hidden" }),
    pkg: h("section", { class: "card hidden" }),
    dev: h("section", { class: "card hidden" }),
  };
  const startBtn = h("button", { class: "btn primary big", type: "button", disabled: true }, "Start interview");
  const startHint = h("p", { class: "muted small" });
  const startBar = h("div", { class: "start-bar hidden" }, startBtn, startHint);
  wizard.replaceChildren(
    h("div", { class: "hero" }, h("h1", {}, "Start your AI interview"), h("p", {}, "Choose a company and role, check your microphone and speaker, then begin.")),
    ...Object.values(sections), startBar);

  const title = (n, text) => h("div", { class: "section-title" }, h("span", { class: "num" }, n), h("h2", { style: { margin: 0 } }, text));

  // ---- 1. details
  const nameInput = h("input", { id: "name", type: "text", maxlength: "40", autocomplete: "name", placeholder: "Your name", value: st.name });
  nameInput.addEventListener("input", () => {
    st.name = nameInput.value;
    store.set("candidateName", st.name);
  });
  sections.who.append(title(1, "About you"),
    h("div", {}, h("label", { for: "name" }, "Your name (the interviewer will greet you with it)"), nameInput));

  // ---- 2. company
  const companyGrid = h("div", { class: "choice-grid", role: "group", "aria-label": "Company" });
  sections.company.append(title(2, "Choose a company"), companyGrid);
  if (!companies.length) companyGrid.replaceWith(h("p", { class: "muted" }, "No company has open roles yet. Ask the admin to add one."));
  companies.forEach((c) => {
    const btn = h("button", { class: "choice", type: "button", "aria-pressed": "false" }, h("b", {}, c.name), h("span", {}, `${c.roles} role${c.roles === 1 ? "" : "s"}`));
    btn.addEventListener("click", () => pickCompany(c, btn));
    companyGrid.append(btn);
  });

  const select = (grid, btn) => {
    grid.querySelectorAll(".choice").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
  };

  // ---- 3. role
  async function pickCompany(company, btn) {
    select(companyGrid, btn);
    st.company = company;
    st.role = null;
    sections.pkg.classList.add("hidden");
    sections.dev.classList.add("hidden");
    startBar.classList.add("hidden");
    sections.role.classList.remove("hidden");
    sections.role.replaceChildren(title(3, "Choose a role"), spinner("Loading roles..."));
    try {
      const roles = (await api(`/roles?active_only=true&company_id=${company.id}`)).filter((r) => r.questions_approved > 0);
      const grid = h("div", { class: "choice-grid", role: "group", "aria-label": "Role" });
      if (!roles.length) {
        sections.role.replaceChildren(title(3, "Choose a role"), h("p", { class: "muted" }, "This company has no role with approved questions yet."));
        return;
      }
      roles.forEach((r) => {
        const rb = h("button", { class: "choice", type: "button", "aria-pressed": "false" },
          h("b", {}, r.name));
        rb.addEventListener("click", () => pickRole(r, rb, grid));
        grid.append(rb);
      });
      sections.role.replaceChildren(title(3, "Choose a role"), grid);
      if (roles.length === 1) grid.firstChild.click();
    } catch (e) {
      sections.role.replaceChildren(title(3, "Choose a role"), h("p", { class: "err" }, e.message));
    }
  }

  // ---- 4. interview length. The question levels come from the company package and/or experience of the role.
  const DURATIONS = [5, 10, 15, 20, 25, 30, 35, 40, 45];
  const durInput = h("select", { id: "dur" },
    DURATIONS.map((m) => h("option", { value: String(m) }, `${m} minutes`)));
  durInput.value = DURATIONS.includes(Number(st.duration)) ? String(Number(st.duration)) : "20";
  const offerNote = h("p", { class: "muted small" });
  const previewBox = h("div", { class: "preview", "aria-live": "polite" });

  sections.pkg.append(title(4, "Interview length"), offerNote,
    h("div", { class: "grid", style: { marginTop: ".75rem" } },
      h("div", {}, h("label", { for: "dur" }, "Interview length (minutes)"), durInput)),
    previewBox);

  const companyPackage = (r) => r.ctc_min_lpa != null && r.ctc_max_lpa != null;
  const companyExperience = (r) => r.experience_min_years != null;
  const yearsText = (r) => (r.experience_max_years == null ? `${r.experience_min_years}+` : r.experience_max_years === r.experience_min_years ? `${r.experience_min_years}` : `${r.experience_min_years}-${r.experience_max_years}`) + " years";
  function applyRoleMode() {
    offerNote.textContent = "The package, experience and question levels below are set by the company for this role.";
  }

  function pickRole(role, btn, grid) {
    select(grid, btn);
    st.role = role;
    applyRoleMode(role);
    sections.pkg.classList.remove("hidden");
    sections.dev.classList.remove("hidden");
    startBar.classList.remove("hidden");
    refreshPreview();
    refreshStart();
    sections.pkg.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  let previewSeq = 0;
  let previewTimer;
  function refreshPreview() {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      const seq = ++previewSeq;
      previewBox.textContent = "Checking questions...";
      try {
        const p = await sendJson("/packages/preview", { job_role_id: st.role.id, num_questions: 1000 });
        if (seq !== previewSeq) return;
        st.preview = p;
        const levels = (p.levels || []).map((l) => "L" + l).join(", ");
        const empty = p.approved_pool.easy + p.approved_pool.medium + p.approved_pool.hard === 0;
        previewBox.replaceChildren(...[
          h("div", {}, h("b", {}, "Interview: "), `${durInput.value} minutes`),
          h("div", {}, h("b", {}, "Company package: "), companyPackage(st.role) ? `${st.role.ctc_min_lpa}-${st.role.ctc_max_lpa} LPA` : "not set"),
          h("div", {}, h("b", {}, "Company experience: "), companyExperience(st.role) ? yearsText(st.role) : "not set"),
          h("div", {}, h("b", {}, "Question levels: "), levels || "mixed"),
          empty ? h("div", { class: "err" }, "No approved questions for this role yet.") : null,
          ...(p.notes || []).filter((n) => !n.startsWith("Question levels used")).map((n) => h("div", { class: "muted small" }, n)),
        ].filter(Boolean));
      } catch (e) {
        if (seq !== previewSeq) return;
        st.preview = null;
        previewBox.replaceChildren(h("span", { class: "err" }, e.message));
      }
      refreshStart();
    }, 250);
  }
  durInput.addEventListener("input", () => {
    store.set("duration", durInput.value);
    refreshPreview();
    refreshStart();
  });

  // ---- 5. devices
  const micSelect = h("select", { id: "mic", "aria-label": "Microphone" });
  const speakerSelect = h("select", { id: "spk", "aria-label": "Speaker" });
  const meterBar = h("i");
  const micStatus = h("div", { class: "status-line muted" }, "Press Test microphone and allow access, then say a few words.");
  const spkStatus = h("div", { class: "status-line muted" }, "Press Play test sound. You should hear a short beep.");
  const micTestBtn = h("button", { class: "btn primary", type: "button" }, "Test microphone");
  const beepBtn = h("button", { class: "btn primary", type: "button" }, "Play test sound");
  const heardBtn = h("button", { class: "btn good hidden", type: "button" }, "I heard it");
  const micBox = h("div", { class: "device" },
    h("h3", {}, "Microphone"), h("label", { for: "mic" }, "Select microphone"), micSelect,
    h("div", { class: "meter", "aria-hidden": "true" }, meterBar), h("div", { class: "row" }, micTestBtn), micStatus);
  const spkBox = h("div", { class: "device" },
    h("h3", {}, "Speaker"),
    supportsSpeakerChoice() ? h("div", {}, h("label", { for: "spk" }, "Select speaker"), speakerSelect) : h("p", { class: "muted small" }, "This browser uses your system default speaker."),
    h("div", { class: "row", style: { marginTop: ".6rem" } }, beepBtn, heardBtn), spkStatus);
  sections.dev.append(title(5, "Check your microphone and speaker"));
  if (!supportsPcm()) sections.dev.append(h("p", { class: "err" }, "This browser cannot capture microphone audio. Use a recent Chrome, Edge, Firefox or Safari."));
  sections.dev.append(h("div", { class: "grid" }, micBox, spkBox));

  const fillSelect = (sel, items, current) => {
    clear(sel);
    items.forEach((d) => sel.append(h("option", { value: d.id }, d.label)));
    if (items.some((d) => d.id === current)) sel.value = current;
  };
  async function refreshDevices() {
    try {
      const d = await listDevices();
      fillSelect(micSelect, d.mics, media.micId);
      fillSelect(speakerSelect, d.speakers, media.speakerId);
      if (!d.mics.length) micStatus.textContent = "No microphone detected. Connect one and press Test microphone.";
    } catch (_) {
      /* labels appear after permission is granted */
    }
  }
  refreshDevices();
  navigator.mediaDevices?.addEventListener?.("devicechange", refreshDevices);

  const setMicOk = (ok) => {
    st.micOk = ok;
    micBox.classList.toggle("ok", ok);
    refreshStart();
  };
  async function testMic() {
    if (stopMeter) stopMeter();
    stopMeter = null;
    setMicOk(false);
    micTestBtn.disabled = true;
    micStatus.className = "status-line muted";
    micStatus.textContent = "Opening microphone...";
    try {
      const stream = await openMic(micSelect.value || undefined);
      await refreshDevices();
      let peak = 0;
      let confirmed = false;
      stopMeter = watchLevel(stream, (lvl) => {
        meterBar.style.width = Math.round(lvl * 100) + "%";
        peak = Math.max(peak, lvl);
        if (!confirmed && peak > 0.15) {
          confirmed = true;
          micStatus.className = "status-line";
          micStatus.textContent = "Microphone works. We can hear you.";
          setMicOk(true);
        }
      });
      micStatus.textContent = "Speak now, the bar should move.";
    } catch (e) {
      micStatus.className = "status-line err";
      micStatus.textContent = describeMediaError(e);
    } finally {
      micTestBtn.disabled = false;
    }
  }
  micTestBtn.addEventListener("click", testMic);
  micSelect.addEventListener("change", () => {
    media.micId = micSelect.value;
    store.set("micId", media.micId);
    if (st.micOk || media.stream) testMic();
  });

  speakerSelect.addEventListener("change", async () => {
    await applySpeaker(speakerSelect.value);
    st.speakerOk = false;
    spkBox.classList.remove("ok");
    heardBtn.classList.add("hidden");
    refreshStart();
  });
  applySpeaker(media.speakerId || undefined);
  beepBtn.addEventListener("click", async () => {
    beepBtn.disabled = true;
    spkStatus.className = "status-line muted";
    spkStatus.textContent = "Playing...";
    const ok = await playBlob(makeBeep());
    beepBtn.disabled = false;
    if (ok) {
      spkStatus.textContent = "Did you hear the beep? If not, pick another speaker or check your system volume, then play again.";
      heardBtn.classList.remove("hidden");
      beepBtn.textContent = "Play again";
    } else {
      spkStatus.className = "status-line err";
      spkStatus.textContent = "The browser could not play sound on this speaker. Pick another one.";
    }
  });
  heardBtn.addEventListener("click", () => {
    st.speakerOk = true;
    spkBox.classList.add("ok");
    spkStatus.className = "status-line";
    spkStatus.textContent = "Speaker confirmed.";
    heardBtn.classList.add("hidden");
    refreshStart();
  });

  // ---- start
  function problem() {
    if (!st.role) return "Choose a company and role.";
    const dur = Number(durInput.value);
    if (!Number.isInteger(dur) || dur < 5 || dur > 90) return "Interview length must be 5 to 90 minutes.";
    if (!st.preview) return "Waiting for the question check.";
    if (st.preview.approved_pool.easy + st.preview.approved_pool.medium + st.preview.approved_pool.hard === 0) return "This role has no approved questions.";
    if (!st.micOk) return "Test your microphone first.";
    if (!st.speakerOk) return "Test your speaker first.";
    return "";
  }
  function refreshStart() {
    const p = problem();
    startBtn.disabled = !!p || st.starting;
    startHint.textContent = p;
  }
  startBtn.addEventListener("click", async () => {
    if (problem()) return;
    st.starting = true;
    startBtn.disabled = true;
    startBtn.textContent = "Preparing your interview...";
    try {
      const info = await sendJson("/interviews/setup", {
        candidate_profile_id: candidateId(),
        job_role_id: st.role.id,
        duration_minutes: Number(durInput.value),
        mic_ok: true,
        camera_ok: true,
      });
      if (stopMeter) stopMeter();
      stopMeter = null;
      stopPlayback();
      stopStream();
      onStart({ session: info, name: cleanName(st.name), company: st.company.name });
    } catch (e) {
      notify(e.message, true);
      st.starting = false;
      startBtn.textContent = "Start interview";
      refreshStart();
    }
  });

  return () => {
    if (stopMeter) stopMeter();
    navigator.mediaDevices?.removeEventListener?.("devicechange", refreshDevices);
    clearTimeout(previewTimer);
  };
}

export { stopStream };
