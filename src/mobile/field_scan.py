"""Phase 10 Part C (POST HOC): multi-leaf field scan, adaptive sampling, field history; sampling SIMULATION.

Rules: configs/experiments/phase10_field_scan.yaml (fixed before any simulation number). The JavaScript port is
app/web/js/field.js (parity test in tests/test_mobile_app.py). Levels, actions and the spray boundary are
PLACEHOLDERS. The simulation measures SAMPLING error only (a few leaves vs scanning every leaf in a simulated field
built from test photos grouped by disease); it is not an error against expert ratings. Gold is not used.

Usage:
    python -m src.mobile.field_scan simulate --split val      # check
    python -m src.mobile.field_scan simulate --split test     # report -> report/tables/field_scan.md
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from math import comb
from pathlib import Path

import numpy as np
import yaml

TABLE = Path("report/tables/field_scan.md")
COUNTED = ("reliable", "provisional", "none_found")


# ----------------------------------------------------------------------------- per-leaf result (shipped app card)

def leaf_result(rec: dict, group: str, pol: dict, thresholds: dict) -> dict:
    """The shipped app card for one leaf (mirrors app/web/js/pipeline.js threeLevel with A2-v2 and Stage A).

    Returns {"tier", "severity", "lo", "hi"}; severity/lo/hi are None for leaves that are not counted.
    """
    from src.corruptions.benchmark import severity_level  # noqa: F401  (kept for symmetry with other modules)
    from src.uncertainty import colour_cast as cc
    from src.uncertainty import stage_a as sa

    none = {"tier": None, "severity": None, "lo": None, "hi": None}
    if rec["failed"] or cc.probability(rec["cast"], pol["cast"]) > pol["cast"]["threshold"]:
        return none | {"tier": "retake"}
    g = rec["groups"][group]
    sev, spread = g["severity"], g["spread"]
    if sev is None:
        return none | {"tier": "tap_middle"}
    three = pol["three"]
    if not np.isfinite(spread) or spread > three["t2"]:
        return none | {"tier": "unreliable"}
    if pol.get("stage_a") and sa.probability(sa.vector(g["stage_a"], group), pol["stage_a"]) <= pol["stage_a"]["threshold"]:
        return {"tier": "none_found", "severity": 0.0, "lo": 0.0, "hi": 0.0}
    tier = "reliable" if spread <= three["t1"] else "provisional"
    if pol.get("tap") and rec["disagreement"] is not None and rec["disagreement"] > pol["tap"]["photo_e"]:
        tier = "provisional"
    h = three["half_width"][tier]
    return {"tier": tier, "severity": float(sev), "lo": max(0.0, sev - h), "hi": min(100.0, sev + h)}


# ----------------------------------------------------------------------------- field summary (pure)

def order_index(n: int, coverage: float) -> int:
    """Largest k (>= 1) such that [x_(k), x_(n-k+1)] covers the median with probability >= coverage."""
    best = 1
    for k in range(1, n // 2 + 1):
        tail = sum(comb(n, i) for i in range(k)) / 2 ** n      # P(Bin(n, 1/2) <= k - 1)
        if 1 - 2 * tail >= coverage:
            best = k
    return best


def summary(leaves: list[dict], thresholds: dict, coverage: float) -> dict | None:
    """Field summary of counted leaves (dicts with severity, lo, hi); None if there are none."""
    from src.corruptions.benchmark import severity_level

    if not leaves:
        return None
    sev = np.array([x["severity"] for x in leaves], dtype=float)
    lo, hi = np.sort([x["lo"] for x in leaves]), np.sort([x["hi"] for x in leaves])
    n = len(leaves)
    k = order_index(n, coverage)
    interval = [float(lo[k - 1]), float(hi[n - k])]
    b = 100 * thresholds["low_max"]
    med = float(np.median(sev))
    return {"n": n, "incidence": float(np.mean([severity_level(s, thresholds) != "none" for s in sev])),
            "median": med, "iqr": [float(np.percentile(sev, 25)), float(np.percentile(sev, 75))], "interval": interval,
            "confident": bool(interval[1] < b or interval[0] >= b), "spray": bool(med >= b)}


def next_step(s: dict | None, cfg: dict) -> str:
    """Adaptive field action: scan_more (2 more leaves), monitor, contact_kvk, uncertain_contact_kvk."""
    if s is None or s["n"] < cfg["min_leaves"]:
        return "scan_more"
    if s["confident"]:
        return "contact_kvk" if s["spray"] else "monitor"
    return "scan_more" if s["n"] < cfg["max_leaves"] else "uncertain_contact_kvk"


def final_action(s: dict | None, cfg: dict) -> str:
    """Action when the scan stops: gave_up below min_leaves; a still-uncertain field is uncertain_contact_kvk."""
    if s is None or s["n"] < cfg["min_leaves"]:
        return "gave_up"
    a = next_step(s, cfg)
    return "uncertain_contact_kvk" if a == "scan_more" else a


def progression(prev: dict, cur: dict, days: float) -> dict | None:
    """Change since the last scan and points per day; None unless both are confident and >= 1 day apart."""
    if not (prev and cur and prev.get("confident") and cur.get("confident")) or days < 1:
        return None
    d = cur["median"] - prev["median"]
    return {"change": d, "per_day": d / days, "days": days}


# ----------------------------------------------------------------------------- app rule after the simulation

# POST-TEST CHANGE (Adrija, 2026-11-28), made after the test simulation showed adaptive sampling does not save
# scans: the app uses a fixed 5-leaf scan. The functions below describe what the app SHOWS; no accuracy claim is
# made for them (the simulation above does not test this display or its action rule). PLACEHOLDER actions.

def app_summary(leaves: list[dict]) -> dict | None:
    """What the app shows for a field scan: diseased count first, then median severity and the leaves' range."""
    if not leaves:
        return None
    sev = np.array([x["severity"] for x in leaves], dtype=float)
    return {"n": len(leaves), "diseased": int(np.sum(sev > 0)), "median": float(np.median(sev)),
            "range": [float(sev.min()), float(sev.max())]}


def app_action(s: dict | None, thresholds: dict, n_leaves: int) -> str:
    """scan_more (fewer than n_leaves counted), contact_kvk (median at or past the spray boundary), scan_again
    (median below it but at least one leaf at or past it: scan again in a few days), else monitor."""
    if s is None or s["n"] < n_leaves:
        return "scan_more"
    b = 100 * thresholds["low_max"]
    if s["median"] >= b:
        return "contact_kvk"
    return "scan_again" if s["range"][1] >= b else "monitor"


def app_progression(prev: dict | None, cur: dict | None, days: float, n_leaves: int) -> dict | None:
    """Change in the field median since the last complete scan; None unless both have n_leaves and >= 1 day apart."""
    if not (prev and cur) or prev["n"] < n_leaves or cur["n"] < n_leaves or days < 1:
        return None
    d = cur["median"] - prev["median"]
    return {"change": d, "per_day": d / days, "days": days}


# ----------------------------------------------------------------------------- simulation

def weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    o = np.argsort(values, kind="stable")
    v, w = values[o], weights[o]
    c = np.cumsum(w) / w.sum()
    i = int(np.searchsorted(c, 0.5))
    return float((v[i] + v[i + 1]) / 2) if np.isclose(c[i], 0.5) and i + 1 < len(v) else float(v[i])


def simulate_field(dis: list[dict], hea: list[dict], p: float, cfg: dict, thresholds: dict, rng: np.random.Generator) -> dict:
    """One simulated field: adaptive and fixed-size scans. Leaves are per-leaf results (counted or not)."""
    def draw() -> dict:
        pool = dis if rng.random() < p else hea
        return pool[int(rng.integers(len(pool)))]

    cov = cfg["interval_coverage"]
    counted, scans, out = [], 0, {}
    want = cfg["min_leaves"]
    while True:
        while len(counted) < want and scans < cfg["max_scans"]:
            x = draw(); scans += 1
            if x["tier"] in COUNTED:
                counted.append(x)
        if len(counted) < want or next_step(summary(counted, thresholds, cov), cfg) != "scan_more":
            break
        want += cfg["step"]
    s = summary(counted, thresholds, cov)
    out["adaptive"] = {"summary": s, "scans": scans, "action": final_action(s, cfg)}
    for n in cfg["fixed_sizes"]:
        c, sc = [], 0
        while len(c) < n and sc < 2 * cfg["max_scans"]:
            x = draw(); sc += 1
            if x["tier"] in COUNTED:
                c.append(x)
        out[f"fixed_{n}"] = {"summary": summary(c, thresholds, cov), "scans": sc}
    return out


def run_simulation(diseased: dict[str, list[dict]], healthy: dict[str, list[dict]], cfg: dict, thresholds: dict, seed: int) -> dict:
    """diseased: disease -> per-leaf results; healthy: group -> per-leaf results (Bangladesh, that group's rule)."""
    from src.severity import refinement as rf

    b = 100 * thresholds["low_max"]
    res = {}
    for d, dis in sorted(diseased.items()):
        hea = healthy[rf.DISEASE_GROUPS[d]]
        dc, hc = [x for x in dis if x["tier"] in COUNTED], [x for x in hea if x["tier"] in COUNTED]
        for p in cfg["incidences"]:
            vals = np.array([x["severity"] for x in dc] + [x["severity"] for x in hc])
            w = np.array([p / len(dc)] * len(dc) + [(1 - p) / len(hc)] * len(hc)) if p < 1 else np.array([1.0 / len(dc)] * len(dc) + [0.0] * len(hc))
            true_med = weighted_median(vals, w)
            rng = np.random.default_rng([seed, int(1000 * p), sum(map(ord, d))])
            fields = [simulate_field(dis, hea, p, cfg, thresholds, rng) for _ in range(cfg["n_fields"])]
            row = {"true_median": true_med, "true_spray": bool(true_med >= b), "n_diseased_pool": len(dis), "n_healthy_pool": len(hea)}
            for m in ["adaptive"] + [f"fixed_{n}" for n in cfg["fixed_sizes"]]:
                fs = [f[m] for f in fields]
                ok = [f for f in fs if f["summary"] is not None]
                row[m] = {"scans": float(np.mean([f["scans"] for f in fs])),
                          "leaves": float(np.mean([f["summary"]["n"] for f in ok])) if ok else float("nan"),
                          "wrong_side": float(np.mean([f["summary"]["spray"] != (true_med >= b) for f in ok])) if ok else float("nan"),
                          "abs_err": float(np.mean([abs(f["summary"]["median"] - true_med) for f in ok])) if ok else float("nan")}
                if m == "adaptive":
                    acts = [f["action"] for f in fs]
                    row[m] |= {"uncertain": float(np.mean([a == "uncertain_contact_kvk" for a in acts])),
                               "gave_up": float(np.mean([a == "gave_up" for a in acts])),
                               "wrong_side_confident": float(np.mean([f["summary"]["spray"] != (true_med >= b) for f in fs
                                                                      if f["action"] in ("monitor", "contact_kvk")]) if any(
                                   f["action"] in ("monitor", "contact_kvk") for f in fs) else float("nan"))}
            res[f"{d}|{p}"] = row
    return res


def overall(res: dict, methods: list[str]) -> dict:
    keys = ("scans", "leaves", "wrong_side", "abs_err")
    out = {m: {k: float(np.nanmean([r[m][k] for r in res.values()])) for k in keys} for m in methods}
    for k in ("uncertain", "gave_up", "wrong_side_confident"):
        out["adaptive"][k] = float(np.nanmean([r["adaptive"][k] for r in res.values()]))
    return out


# ----------------------------------------------------------------------------- report

def format_report(res: dict, cfg: dict, split: str, counts: dict, commit: str, val_overall: dict | None) -> str:
    methods = ["adaptive"] + [f"fixed_{n}" for n in cfg["fixed_sizes"]]
    ov = overall(res, methods)
    name = {"adaptive": f"adaptive ({cfg['min_leaves']} + {cfg['step']} up to {cfg['max_leaves']})", **{f"fixed_{n}": f"fixed {n}" for n in cfg["fixed_sizes"]}}
    L = [f"# Phase 10 Part C (POST HOC): field scan, adaptive vs fixed sampling — SIMULATION ({date.today().isoformat()})", "",
         f"Commit at run time: `{commit}`. Generated by `python -m src.mobile.field_scan simulate --split {split}`. Rules: "
         "`configs/experiments/phase10_field_scan.yaml`, fixed before any simulation number. **Simulation, not field data:** each "
         f"simulated field mixes one disease's PlantSeg {split} photos (incidence p) with Bangladesh healthy {split} photos, drawn "
         "with replacement; every scanned leaf gets the shipped app card (gate, colour cast, Part A tiers, A2-v2 photo check, "
         "Stage A) at the automatic click. Truth = the result of scanning every leaf of the simulated field, so the numbers measure "
         "SAMPLING error only, not error against expert ratings, and real fields (leaf-to-leaf correlation, plant position, "
         "farmer's choice of leaves) are not modelled. The spray boundary (5%) and actions are PLACEHOLDERS. Gold was not used.", "",
         f"Pools: {', '.join(f'{k} {v}' for k, v in counts.items())}. {cfg['n_fields']} fields per disease x incidence.", "",
         "## Overall (mean over diseases x incidences)", "",
         "| sampling | scans per field | leaves counted | wrong-side field decision | mean abs. error of the median, points |",
         "|---|---:|---:|---:|---:|"]
    for m in methods:
        o = ov[m]
        L.append(f"| {name[m]} | {o['scans']:.1f} | {o['leaves']:.1f} | {100 * o['wrong_side']:.1f}% | {o['abs_err']:.2f} |")
    a = ov["adaptive"]
    L += ["", f"Adaptive: field result uncertain at {cfg['max_leaves']} leaves {100 * a['uncertain']:.1f}%; gave up (fewer than "
          f"{cfg['min_leaves']} counted leaves in {cfg['max_scans']} scans) {100 * a['gave_up']:.1f}%; wrong side among confident "
          f"field results {100 * a['wrong_side_confident']:.1f}%."]
    if val_overall:
        L += ["", "Validation simulation (check, same rules): " + "; ".join(
            f"{name[m]} {val_overall[m]['scans']:.1f} scans, {100 * val_overall[m]['wrong_side']:.1f}% wrong side" for m in methods) + "."]
    L += ["", "## Per disease and incidence", "",
          "| disease | p | true median | adaptive: scans / wrong side / uncertain | " + " | ".join(f"fixed {n}: wrong side" for n in cfg["fixed_sizes"]) + " |",
          "|---|---:|---:|---|" + "---:|" * len(cfg["fixed_sizes"])]
    for key, r in res.items():
        d, p = key.split("|")
        ad = r["adaptive"]
        L.append(f"| {d.replace('wheat ', '')} | {float(p):.2f} | {r['true_median']:.2f} | {ad['scans']:.1f} / {100 * ad['wrong_side']:.1f}% / "
                 f"{100 * ad['uncertain']:.1f}% | " + " | ".join(f"{100 * r[f'fixed_{n}']['wrong_side']:.1f}%" for n in cfg["fixed_sizes"]) + " |")
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- main

def load_pools(cfg: dict, split: str, thresholds: dict) -> tuple[dict, dict, dict]:
    from src.severity import refinement as rf
    from src.uncertainty import stage_a as sa

    pol = {"three": json.loads(Path("demo/three_level_policy.json").read_text(encoding="utf-8")),
           "cast": json.loads(Path("demo/cast_policy.json").read_text(encoding="utf-8")),
           "stage_a": json.loads(sa.POLICY.read_text(encoding="utf-8")),
           "tap": json.loads(Path("demo/tap_policy_v2.json").read_text(encoding="utf-8"))}
    if not pol["tap"].get("ship"):
        pol["tap"] = None
    rec_dir = Path(cfg["records"])
    read = lambda s: [json.loads(l) for l in (rec_dir / f"records_{s}.jsonl").read_text(encoding="utf-8").splitlines()]
    pools = cfg["pools"][split]
    diseased: dict[str, list[dict]] = {}
    for r in read(pools["diseased"]):
        g = rf.DISEASE_GROUPS[r["label"]]
        diseased.setdefault(r["label"], []).append(leaf_result(r, g, pol, thresholds))
    hs, hsplit = pools["healthy"]
    hrec = [r for r in read(hs) if r["split"] == hsplit and r["label"] == "healthy"]
    healthy = {g: [leaf_result(r, g, pol, thresholds) for r in hrec] for g in ("rust", "necrotic", "mildew")}
    counts = {d.replace("wheat ", ""): len(v) for d, v in diseased.items()} | {f"healthy ({hs} {hsplit})": len(hrec)}
    return diseased, healthy, counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["simulate"])
    parser.add_argument("--split", choices=["val", "test"], required=True)
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--experiment", default="configs/experiments/phase10_field_scan.yaml")
    parser.add_argument("--debug", action="store_true", help="50 fields per cell")
    args = parser.parse_args()

    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir
    from src.utils.git import get_git_commit_hash

    config = load_config(args.config)
    cfg = yaml.safe_load(Path(args.experiment).read_text(encoding="utf-8"))
    if args.debug:
        cfg["n_fields"] = 50
    thr = config["severity_thresholds"]
    out = create_experiment_dir(f"field_scan_{args.split}" + ("_debug" if args.debug else ""), args.config)
    diseased, healthy, counts = load_pools(cfg, args.split, thr)
    res = run_simulation(diseased, healthy, cfg, thr, config["seed"])
    methods = ["adaptive"] + [f"fixed_{n}" for n in cfg["fixed_sizes"]]
    (out / "metrics.json").write_text(json.dumps({"cells": res, "overall": overall(res, methods), "counts": counts}, indent=1), encoding="utf-8")
    print(json.dumps(overall(res, methods), indent=1))
    if args.split == "test" and not args.debug:
        val_runs = sorted(Path("experiments").glob("*_field_scan_val"))
        val_ov = json.loads((val_runs[-1] / "metrics.json").read_text(encoding="utf-8"))["overall"] if val_runs else None
        TABLE.write_text(format_report(res, cfg, args.split, counts, get_git_commit_hash(), val_ov), encoding="utf-8")
        print(f"wrote {TABLE}")


if __name__ == "__main__":
    main()
