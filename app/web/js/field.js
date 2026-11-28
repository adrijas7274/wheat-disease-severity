// Phase 10 Part C (POST HOC): fields, fixed 5-leaf field scan, field summary and per-field history.
// The rules mirror src/mobile/field_scan.py app_* (configs/experiments/phase10_field_scan.yaml app_rule); parity test in
// tests/test_mobile_app.py. Stored on this phone only (localStorage). Levels and actions are PLACEHOLDERS.

export const KEY = "wheat-app-fields";
export const RULE = { n_leaves: 5 };
const COUNTED = ["reliable", "provisional", "none_found"];

// ------------------------------------------------------------------------------------------------ pure
// POST-TEST CHANGE (2026-11-28): a fixed 5-leaf scan replaces adaptive sampling, which the test simulation showed
// does not save scans (negative result, report/tables/field_scan.md). No accuracy claim for this display or rule.

/** A counted leaf from a threeLevel() result, or null if the leaf is not counted (retake, tap, unreliable). */
export function leafEntry(tl, severity) {
  if (!COUNTED.includes(tl.tier)) return null;
  if (tl.tier === "none_found") return { tier: tl.tier, severity: 0, lo: 0, hi: 0 };
  return { tier: tl.tier, severity, lo: tl.range[0], hi: tl.range[1] };
}

/** field_scan.app_summary: diseased count, median severity, range (min-max) of the leaves. */
export function summary(leaves) {
  if (!leaves.length) return null;
  const sev = leaves.map((x) => x.severity).sort((a, b) => a - b);
  const n = sev.length, m = Math.floor(n / 2);
  const median = n % 2 ? sev[m] : (sev[m - 1] + sev[m]) / 2;
  return { n, diseased: sev.filter((s) => s > 0).length, median, range: [sev[0], sev[n - 1]] };
}

/** field_scan.app_action: scan_more | contact_kvk | scan_again | monitor (PLACEHOLDER actions). */
export function nextStep(s, thresholds, rule = RULE) {
  if (!s || s.n < rule.n_leaves) return "scan_more";
  const b = 100 * thresholds.low_max;
  if (s.median >= b) return "contact_kvk";
  return s.range[1] >= b ? "scan_again" : "monitor";
}

/** field_scan.app_progression: change and points per day; null unless both scans are complete and >= 1 day apart. */
export function progression(prev, cur, days, rule = RULE) {
  if (!prev || !cur || !(prev.n >= rule.n_leaves) || !(cur.n >= rule.n_leaves) || days < 1 || prev.range === undefined) return null;
  const change = cur.median - prev.median;
  return { change, per_day: change / days, days };
}

// ------------------------------------------------------------------------------------------------ storage

export function load() {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) || "[]");
    return Array.isArray(v) ? v : [];
  } catch {
    return [];
  }
}

export function save(list) {
  try { localStorage.setItem(KEY, JSON.stringify(list)); return true; } catch { return false; }
}

export function addField({ name, variety = "", sowing = "" }) {
  const list = load();
  const f = { id: `f${Date.now().toString(36)}`, name: name.trim(), variety: variety.trim(), sowing, scans: [] };
  list.unshift(f);
  save(list);
  return f;
}

export function getField(id) { return load().find((f) => f.id === id) || null; }

/** Save a finished field scan (newest first) and return the progression vs the previous scan of that disease. */
export function addScan(id, scan) {
  const list = load();
  const f = list.find((x) => x.id === id);
  if (!f) return null;
  const prev = f.scans.find((s) => s.disease === scan.disease);
  f.scans.unshift(scan);
  save(list);
  return prev ? progression(prev.summary, scan.summary, (scan.t - prev.t) / 86400000) : null;
}

export function removeField(id) { save(load().filter((f) => f.id !== id)); }
