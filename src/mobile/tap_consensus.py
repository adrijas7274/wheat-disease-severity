"""Phase 10 Part A2 (POST HOC): fit the tap-consensus rule on validation, evaluate before/after on test.

Before = the app after Part A: one decoder call at the tap, Part A tiers from the photometric spread.
After  = tap consensus (majority leaf of 5 points, src.mobile.tap_jitter) + Part A tiers on the consensus estimate +
         the disagreement rule (D > d1: at most provisional; D > d2: "tap the middle of the leaf").
Records: src.mobile.tap_jitter (5 simulated user taps per image around the automatic click). Gate-failed images
are left out (every tap gives "retake"). Gold is not used.

Usage:
    python -m src.mobile.tap_consensus fit                       # val only: d1, d2 -> experiment folder + demo/tap_policy.json
    python -m src.mobile.tap_consensus test --test-run experiments/<tap_jitter_test>
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import yaml

from src.corruptions.benchmark import severity_level

TABLE = Path("report/tables/tap_consensus.md")
POLICY = Path("demo/tap_policy.json")
SPRAY = ("medium", "high")


# ----------------------------------------------------------------------------- pure

def fit_d1(d: np.ndarray, unreliable: np.ndarray, share: float) -> float:
    """Smallest D value such that the estimates with D above it are at least `share` unreliable (inf if none)."""
    vals = np.unique(d)
    for v in vals:
        tail = d > v
        if tail.any() and unreliable[tail].mean() >= share:
            return float(v)
    return float("inf")


def card(sev: float | None, spread: float, D: float | None, three: dict, tap: dict | None, thresholds: dict) -> str:
    """Card action for one gate-passed estimate. tap=None: before (no D rule)."""
    if tap is not None and D is not None and D > tap["d2"]:
        return "tap_middle"
    if sev is None or not np.isfinite(spread) or spread > three["t2"]:
        return "contact_kvk_unreliable"
    tier = "reliable" if spread <= three["t1"] else "provisional"
    if tap is not None and D is not None and D > tap["d1"]:
        tier = "provisional"
    if tier == "provisional":
        return "scan_more_leaves"
    return "contact_kvk" if severity_level(sev, thresholds) in SPRAY else "monitor"


def image_metrics(r: dict, method: str, three: dict, tap: dict | None, thresholds: dict, limit: float) -> dict | None:
    """Spread of the 5 user-tap estimates of one image, and how often the card changes across them."""
    a = r["auto"][method]["severity"]
    users = [u[method] for u in r["users"]]
    sevs = [u["severity"] for u in users]
    if a is None or any(s is None for s in sevs):
        return None
    cards = [card(u["severity"], u["spread"], u.get("disagreement"), three, tap, thresholds) for u in users]
    numbered = [(s, c) for s, c in zip(sevs, cards) if c in ("monitor", "contact_kvk")]
    errs = [abs(s - a) for s in sevs]
    return {"sd": float(np.std(sevs)), "range": float(max(sevs) - min(sevs)), "err": float(np.mean(errs)),
            "unrel": float(np.mean([e > limit for e in errs])),
            "level_change": float(len({severity_level(s, thresholds) for s in sevs}) > 1),
            "card_change": float(len(set(cards)) > 1),
            "treat_side_change": float(len({c for _, c in numbered}) > 1),
            "cards": cards}


def summarise(rows: list[dict]) -> dict:
    keys = ("sd", "range", "err", "unrel", "level_change", "card_change", "treat_side_change")
    out = {k: float(np.mean([r[k] for r in rows])) for k in keys}
    allc = [c for r in rows for c in r["cards"]]
    for c in ("monitor", "contact_kvk", "scan_more_leaves", "contact_kvk_unreliable", "tap_middle"):
        out[f"share_{c}"] = float(np.mean([x == c for x in allc]))
    out["n_images"] = len(rows)
    return out


def bootstrap(before: list[dict], after: list[dict], n: int, seed: int) -> dict:
    rng = np.random.default_rng(seed)
    keys = ("sd", "err", "unrel", "level_change", "card_change", "treat_side_change")
    draws = {k: [] for k in keys}
    m = len(before)
    for _ in range(n):
        idx = rng.integers(0, m, m)
        for k in keys:
            draws[k].append(np.mean([after[i][k] for i in idx]) - np.mean([before[i][k] for i in idx]))
    return {k: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] for k, v in draws.items()}


def evaluate(records: list[dict], three: dict, tap: dict, thresholds: dict, limit: float, n_boot: int, seed: int) -> dict:
    passed = [r for r in records if not r["failed"]]
    pairs = [(image_metrics(r, "single", three, None, thresholds, limit), image_metrics(r, "consensus", three, tap, thresholds, limit))
             for r in passed]
    pairs = [(b, a) for b, a in pairs if b is not None and a is not None]
    before, after = [b for b, _ in pairs], [a for _, a in pairs]
    return {"n_images": len(records), "n_passed": len(passed), "n_used": len(pairs),
            "before": summarise(before), "after": summarise(after), "diff_ci": bootstrap(before, after, n_boot, seed)}


# ----------------------------------------------------------------------------- report

def _p(x: float) -> str:
    return f"{100 * x:.0f}%"


def format_report(res: dict, fit: dict, exp: dict, commit: str, timing: dict | None) -> str:
    b, a, ci = res["before"], res["after"], res["diff_ci"]
    rows = [("severity SD across the 5 taps, points", "sd", "{:.2f}"), ("distance from the auto-tap estimate, points", "err", "{:.2f}"),
            (f"taps moved > {exp['unreliable_shift']} points", "unrel", "pct"), ("images whose level changes across taps", "level_change", "pct"),
            ("images whose card action changes across taps", "card_change", "pct"),
            ("images whose treatment side (monitor vs contact KVK) changes among numbered taps", "treat_side_change", "pct")]
    lines = [f"# Phase 10 Part A2 (POST HOC): tap jitter and tap consensus ({date.today().isoformat()})", "",
             f"Commit at run time: `{commit}`; rule tagged `phase10a2-prereg` before the test records. Generated by "
             "`python -m src.mobile.tap_consensus`. **Post hoc** (after final-v1). App pipeline (SegFormer-B0 INT8, EfficientSAM-Ti INT8), "
             "photos capped at 2048 px, clean test photos that pass the gate. Each image: the automatic click plus 5 simulated user taps drawn "
             "uniformly within 3% of the photo's short side of it. Errors are distances from the same method's estimate at the automatic click, "
             "not from expert ratings. Levels and actions are PLACEHOLDERS. Gold was not used.", "",
             "## Rule (fitted on validation)", "",
             "- Consensus: the tap plus 4 points at 2% of the short side (right, down, left, up); each point's leaf by the frozen rule; "
             "majority vote; D = 1 - mean IoU of the 5 leaves with the majority leaf.",
             f"- D > d1 = {fit['d1']:.3f} (smallest val D whose tail is >= {_p(exp['tail_unreliable_share'])} tap-unreliable): at most provisional.",
             f"- D > d2 = {fit['d2']:.3f} (val {int(100 * exp['retap_quantile'])}th percentile): \"tap the middle of the leaf\".",
             f"- Validation ({fit['n_val']} images): before / after {fit['val_before_unrel']:.3f} / {fit['val_after_unrel']:.3f} of taps moved > "
             f"{exp['unreliable_shift']} points.", "",
             f"## Before / after on test ({res['n_used']} of {res['n_images']} images; {res['n_images'] - res['n_passed']} failed the gate)", "",
             "| | before (one point) | after (consensus + D rule) | after - before (95% CI) |", "|---|---:|---:|---|"]
    for label, k, fmt in rows:
        f = (lambda x: _p(x)) if fmt == "pct" else (lambda x, fmt=fmt: fmt.format(x))
        lo, hi = ci[k]
        cis = f"{100 * lo:.0f} to {100 * hi:.0f} points" if fmt == "pct" else f"{lo:.2f} to {hi:.2f}"
        lines.append(f"| {label} | {f(b[k])} | {f(a[k])} | {cis} |")
    lines += ["", "Card actions over all user taps:", "", "| card | before | after |", "|---|---:|---:|"]
    for c, label in (("monitor", "monitor"), ("contact_kvk", "contact KVK (reliable, medium/high)"), ("scan_more_leaves", "provisional: scan more leaves"),
                     ("contact_kvk_unreliable", "unreliable: contact KVK, no number"), ("tap_middle", "tap the middle of the leaf")):
        lines.append(f"| {label} | {_p(b['share_' + c])} | {_p(a['share_' + c])} |")
    if timing:
        lines += ["", "## Speed", "", timing["text"]]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- main

def _read(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["fit", "test"])
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--experiment", default="configs/experiments/phase10_tap_consensus.yaml")
    parser.add_argument("--test-run", default=None)
    parser.add_argument("--timing", default=None, help="json with a 'text' field (phone-speed note) for the report")
    args = parser.parse_args()

    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir
    from src.utils.git import get_git_commit_hash

    config = load_config(args.config)
    exp = yaml.safe_load(Path(args.experiment).read_text(encoding="utf-8"))
    three = json.loads(Path(exp["three_level"]).read_text(encoding="utf-8"))
    thr, limit = config["severity_thresholds"], exp["unreliable_shift"]
    val = _read(Path(exp["val_run"]) / "records.jsonl")
    d, unrel = [], []
    for r in val:
        if r["failed"] or r["auto"]["consensus"]["severity"] is None:
            continue
        for u in r["users"]:
            if u["consensus"]["severity"] is not None:
                d.append(u["consensus"]["disagreement"])
                unrel.append(abs(u["consensus"]["severity"] - r["auto"]["consensus"]["severity"]) > limit)
    d, unrel = np.array(d), np.array(unrel, dtype=float)
    fit = {"d1": fit_d1(d, unrel, exp["tail_unreliable_share"]), "d2": float(np.quantile(d, exp["retap_quantile"])),
           "n_val": len({r["name"] for r in val})}
    val_res = evaluate(val, three, fit, thr, limit, 200, config["seed"])
    fit |= {"val_before_unrel": val_res["before"]["unrel"], "val_after_unrel": val_res["after"]["unrel"]}
    out = create_experiment_dir(f"tap_consensus_{args.stage}", args.config)
    if args.stage == "fit":
        (out / "fit.json").write_text(json.dumps(fit | {"val": val_res}, indent=1), encoding="utf-8")
        POLICY.write_text(json.dumps({"tag": "phase10a2 (post hoc, after final-v1)", "source_run": out.as_posix(),
                                      "consensus_radius": 0.02, "d1": fit["d1"], "d2": fit["d2"]}, indent=1), encoding="utf-8")
        print(json.dumps(fit, indent=1))
        return
    tap = json.loads(POLICY.read_text(encoding="utf-8"))
    assert abs(tap["d1"] - fit["d1"]) < 1e-12 and abs(tap["d2"] - fit["d2"]) < 1e-12, "tap policy differs from the val fit"
    res = evaluate(_read(Path(args.test_run) / "records.jsonl"), three, tap, thr, limit, exp["n_bootstrap"], config["seed"])
    (out / "metrics.json").write_text(json.dumps(res | {"fit": fit}, indent=1), encoding="utf-8")
    timing = json.loads(Path(args.timing).read_text(encoding="utf-8")) if args.timing else None
    TABLE.write_text(format_report(res, fit, exp, get_git_commit_hash(), timing), encoding="utf-8")
    print(f"wrote {TABLE}")


if __name__ == "__main__":
    main()
