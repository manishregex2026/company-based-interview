// localStorage with safe fallbacks (storage can be blocked or full).

export const store = {
  get(key, fallback = "") {
    try {
      const v = localStorage.getItem(key);
      return v === null ? fallback : v;
    } catch (_) {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(key, value);
    } catch (_) {
      /* storage unavailable */
    }
  },
  del(key) {
    try {
      localStorage.removeItem(key);
    } catch (_) {
      /* storage unavailable */
    }
  },
};
