"""Phase 10 Part A2-v2 (POST HOC, second attempt, test set reused): tap consensus + one whole-photo check.

Baseline = no consensus: one decoder call at the tap, Part A tiers from the photometric spread.
v2       = consensus leaf at the tap (majority of 5 points), Part A tiers on the consensus estimate, and one
           whole-photo check: D_photo (consensus disagreement at the automatic click) > e caps the card at
           "provisional". No per-tap D rule, no "tap the middle".
Rule, ship rule and wrong-side definition: configs/experiments/phase10_tap_consensus_v2.yaml (fixed before val).
Records: the v1 tap_jitter runs (5 simulated user taps per image). Gate-failed images are left out. Gold is not used.

Usage:
    python -m src.mobile.tap_consensus_v2 fit     # val: e, ship decision -> experiment folder + demo/tap_policy_v2.json
    python -m src.mobile.tap_consensus_v2 test    # single test run -> report/tables/tap_consensus_v2.md
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import yaml

from src.corruptions.benchmark import severity_level
from src.mobile.tap_consensus import SPRAY, fit_d1

TABLE = Path("report/tables/tap_consensus_v2.md")
POLICY = Path("demo/tap_policy_v2.json")
CARDS = ("monitor", "contact_kvk", "scan_more_leaves", "contact_kvk_unreliable")


def card(sev: float | None, spread: float, photo_flag: bool, three: dict, thresholds: dict) -> str:
    """Card action for one gate-passed estimate; photo_flag (D_photo > e) caps the tier at provisional."""
    if sev is None or not np.isfinite(spread) or spread > three["t2"]:
        return "contact_kvk_unreliable"
    if photo_flag or spread > three["t1"]:
        return "scan_more_leaves"
    return "contact_kvk" if severity_level(sev, thresholds) in SPRAY else "monitor"


def spray_side(sev: float, thresholds: dict) -> bool:
    return severity_level(sev, thresholds) in SPRAY


def image_metrics(r: dict, method: str, e: float | None, three: dict, thresholds: dict, limit: float) -> dict | None:
    """Card change, wrong-side advice and severity steadiness over the 5 user taps of one image.

    method "single" = baseline (no photo check); "consensus" = v2 with the photo check D_photo > e.
    """
    ref = r["auto"]["single"]["severity"]
    own_auto = r["auto"][method]["severity"]
    users = [u[method] for u in r["users"]]
    sevs = [u["severity"] for u in users]
    if ref is None or own_auto is None or any(s is None for s in sevs):
        return None
    flag = method == "consensus" and e is not None and r["auto"]["consensus"]["disagreement"] > e
    cards = [card(u["severity"], u["spread"], flag, three, thresholds) for u in users]
    numbered = [(s, c) for s, c in zip(sevs, cards) if c in ("monitor", "contact_kvk")]
    errs = [abs(s - own_auto) for s in sevs]
    return {"sd": float(np.std(sevs)), "err": float(np.mean(errs)), "unrel": float(np.mean([x > limit for x in errs])),
            "level_change": float(len({severity_level(s, thresholds) for s in sevs}) > 1),
            "card_change": float(len(set(cards)) > 1),
            "treat_side_change": float(len({c for _, c in numbered}) > 1),
            "wrong_side": float(sum(spray_side(s, thresholds) != spray_side(ref, thresholds) for s, _ in numbered)),
            "n_taps": len(users), "flagged": float(flag), "cards": cards}


def summarise(rows: list[dict]) -> dict:
    keys = ("sd", "err", "unrel", "level_change", "card_change", "treat_side_change", "flagged")
    out = {k: float(np.mean([r[k] for r in rows])) for k in keys}
    out["wrong_side_per_100"] = 100 * sum(r["wrong_side"] for r in rows) / sum(r["n_taps"] for r in rows)
    allc = [c for r in rows for c in r["cards"]]
    out |= {f"share_{c}": float(np.mean([x == c for x in allc])) for c in CARDS}
    out["n_images"] = len(rows)
    return out


def bootstrap(before: list[dict], after: list[dict], n: int, seed: int) -> dict:
    """95% CI of after - before, resampling images."""
    rng = np.random.default_rng(seed)
    keys = ("sd", "err", "unrel", "level_change", "card_change", "treat_side_change", "wrong_side_per_100")
    draws = {k: [] for k in keys}
    m = len(before)
    for _ in range(n):
        idx = rng.integers(0, m, m)
        b, a = summarise([before[i] for i in idx]), summarise([after[i] for i in idx])
        for k in keys:
            draws[k].append(a[k] - b[k])
    return {k: [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] for k, v in draws.items()}


def evaluate(records: list[dict], e: float, three: dict, thresholds: dict, limit: float, n_boot: int, seed: int) -> dict:
    passed = [r for r in records if not r["failed"]]
    pairs = [(image_metrics(r, "single", None, three, thresholds, limit), image_metrics(r, "consensus", e, three, thresholds, limit))
             for r in passed]
    pairs = [(b, a) for b, a in pairs if b is not None and a is not None]
    before, after = [b for b, _ in pairs], [a for _, a in pairs]
    return {"n_images": len(records), "n_passed": len(passed), "n_used": len(pairs),
            "before": summarise(before), "after": summarise(after), "diff_ci": bootstrap(before, after, n_boot, seed)}


def fit_e(records: list[dict], limit: float, share: float) -> float:
    """v1's d1 recipe on the photo-level D: smallest D_photo whose tail of user taps is >= share tap-unreliable."""
    d, unrel = [], []
    for r in records:
        if r["failed"] or r["auto"]["consensus"]["severity"] is None:
            continue
        a = r["auto"]["consensus"]["severity"]
        for u in r["users"]:
            if u["consensus"]["severity"] is not None:
                d.append(r["auto"]["consensus"]["disagreement"])
                unrel.append(abs(u["consensus"]["severity"] - a) > limit)
    return fit_d1(np.array(d), np.array(unrel, dtype=float), share)


def ship(val: dict) -> bool:
    """Adrija's ship rule: fewer card changes and no more wrong-side advice than no consensus, on val."""
    b, a = val["before"], val["after"]
    return a["card_change"] < b["card_change"] and a["wrong_side_per_100"] <= b["wrong_side_per_100"]


# ----------------------------------------------------------------------------- report

def _p(x: float) -> str:
    return f"{100 * x:.0f}%"


ROWS = (("severity SD across the 5 taps, points", "sd", "f"), ("distance from the same method's auto-tap estimate, points", "err", "f"),
        ("taps moved > 3.64 points", "unrel", "pct"), ("images whose level changes across taps", "level_change", "pct"),
        ("**images whose card action changes across taps**", "card_change", "pct"),
        ("images whose treatment side changes among numbered taps", "treat_side_change", "pct"),
        ("**wrong-side advice per 100 taps** (vs the single-point auto-click estimate)", "wrong_side_per_100", "n"),
        ("images flagged by the photo check", "flagged", "pct"))


def _table(res: dict, with_ci: bool) -> list[str]:
    b, a = res["before"], res["after"]
    head = "| | no consensus | v2 |" + (" v2 - no consensus (95% CI) |" if with_ci else "")
    L = [head, "|---|---:|---:|" + ("---|" if with_ci else "")]
    for label, k, fmt in ROWS:
        f = _p if fmt == "pct" else (lambda x: f"{x:.2f}") if fmt == "f" else (lambda x: f"{x:.1f}")
        row = f"| {label} | {f(b[k])} | {f(a[k])} |"
        if with_ci and k in res["diff_ci"]:
            lo, hi = res["diff_ci"][k]
            row += (f" {100 * lo:.0f} to {100 * hi:.0f} points |" if fmt == "pct" else f" {lo:.2f} to {hi:.2f} |")
        elif with_ci:
            row += " |"
        L.append(row)
    L += ["", "| card over all user taps | no consensus | v2 |", "|---|---:|---:|"]
    for c, lab in (("monitor", "monitor"), ("contact_kvk", "contact KVK (reliable, medium/high)"),
                   ("scan_more_leaves", "provisional: scan more leaves"), ("contact_kvk_unreliable", "unreliable: contact KVK, no number")):
        L.append(f"| {lab} | {_p(b['share_' + c])} | {_p(a['share_' + c])} |")
    return L


def format_report(test: dict, fit: dict, commit: str) -> str:
    L = [f"# Phase 10 Part A2-v2 (POST HOC, second attempt; test set reused): tap consensus + one whole-photo check ({date.today().isoformat()})", "",
         f"Commit at run time: `{commit}`; rule tagged `phase10a2v2-prereg` before this test run. Generated by `python -m src.mobile.tap_consensus_v2`. "
         "**Second post-hoc attempt; the test set was already used for A2 v1** (which failed: card changes 12% -> 30%), so these test "
         "numbers are not an independent check. No further attempts will be made. App pipeline, clean test photos that pass the gate, "
         "5 simulated user taps within 3% of the short side of the automatic click (same records as v1). Levels and actions are "
         "PLACEHOLDERS. Gold was not used.", "",
         "## Rule (fitted on validation)", "",
         "- Leaf: consensus (majority of the tap + 4 points at 2% of the short side); Part A tiers on its estimate; no per-tap D rule.",
         f"- Photo check: D at the automatic click > e = {fit['e']:.3f} caps the card at provisional (same recipe as v1's d1).",
         f"- Ship rule (fixed before val): fewer card changes and no more wrong-side advice than no consensus, on val. "
         f"**Val outcome: {'SHIP' if fit['ship'] else 'DO NOT SHIP (app reverts to no consensus)'}.**", "",
         f"### Validation ({fit['val']['n_used']} images)", ""] + _table(fit["val"], False) + [
         "", f"## Test ({test['n_used']} of {test['n_images']} images; {test['n_images'] - test['n_passed']} failed the gate)", ""] + _table(test, True)
    return "\n".join(L) + "\n"


# ----------------------------------------------------------------------------- main

def _read(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["fit", "test"])
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--experiment", default="configs/experiments/phase10_tap_consensus_v2.yaml")
    args = parser.parse_args()

    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir
    from src.utils.git import get_git_commit_hash

    config = load_config(args.config)
    exp = yaml.safe_load(Path(args.experiment).read_text(encoding="utf-8"))
    three = json.loads(Path(exp["three_level"]).read_text(encoding="utf-8"))
    thr, limit = config["severity_thresholds"], exp["unreliable_shift"]
    val = _read(Path(exp["val_run"]) / "records.jsonl")
    e = fit_e(val, limit, exp["tail_unreliable_share"])
    val_res = evaluate(val, e, three, thr, limit, 200, config["seed"])
    fit = {"e": e, "ship": ship(val_res), "val": val_res}
    out = create_experiment_dir(f"tap_consensus_v2_{args.stage}", args.config)
    if args.stage == "fit":
        (out / "fit.json").write_text(json.dumps(fit, indent=1), encoding="utf-8")
        POLICY.write_text(json.dumps({"tag": "phase10a2v2 (post hoc, second attempt, after final-v1)", "source_run": out.as_posix(),
                                      "consensus_radius": 0.02, "photo_e": e, "ship": fit["ship"]}, indent=1), encoding="utf-8")
        print(json.dumps({k: v for k, v in fit.items() if k != "val"} | {"val_before": val_res["before"], "val_after": val_res["after"]}, indent=1))
        return
    pol = json.loads(POLICY.read_text(encoding="utf-8"))
    assert abs(pol["photo_e"] - e) < 1e-12 and pol["ship"] == fit["ship"], "tap policy v2 differs from the val fit"
    res = evaluate(_read(Path(exp["test_run"]) / "records.jsonl"), e, three, thr, limit, exp["n_bootstrap"], config["seed"])
    (out / "metrics.json").write_text(json.dumps(res | {"fit": fit}, indent=1), encoding="utf-8")
    TABLE.write_text(format_report(res, fit, get_git_commit_hash()), encoding="utf-8")
    print(f"wrote {TABLE}")


if __name__ == "__main__":
    main()
