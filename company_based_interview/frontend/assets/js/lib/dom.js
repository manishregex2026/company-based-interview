// Tiny DOM helpers (no framework).

export function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  let value;
  for (const [key, val] of Object.entries(attrs || {})) {
    if (val === false || val == null) continue;
    if (key === "class") el.className = val;
    else if (key === "style" && typeof val === "object") {
      for (const [k, v] of Object.entries(val)) (k.startsWith("--") ? el.style.setProperty(k, v) : (el.style[k] = v));
    }
    else if (key === "value") value = val;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), val);
    else el.setAttribute(key, val === true ? "" : val);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  if (value !== undefined) el.value = value;
  return el;
}

export function svg(markup) {
  const tpl = document.createElement("template");
  tpl.innerHTML = markup.trim();
  return tpl.content.firstElementChild;
}

export const clear = (el) => el.replaceChildren();

export function setText(el, text) {
  if (el.textContent !== text) el.textContent = text;
}
