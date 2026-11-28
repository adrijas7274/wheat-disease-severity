"""Phase 10 Part A (POST HOC, after final-v1): three-level output from the frozen uncertainty score.

final-v1 turns its uncertainty score (photometric TTA spread) into two outcomes: answer (number + decision) or
"consult an expert". This module splits the score into three tiers, fitted on validation
(`configs/experiments/phase10_three_level.yaml`):

    reliable     number + range, one action (monitor, or contact KVK / Kisan Call Centre at medium or high)
    provisional  range only + "scan more leaves" (no treatment decision)
    unreliable   no number, no advice: contact KVK / Kisan Call Centre

and compares old (final-v1) and new policy on test: referral rate, decision flips, wrong-direction advice and
the empirical coverage of the range. Gate, model, severity and score are unchanged. Gold is not used.

Usage:
    python -m src.uncertainty.three_level --config configs/config.yaml \
        --experiment configs/experiments/phase10_three_level.yaml [--debug]
"""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import date
from pathlib import Path

import numpy as np
import yaml

from src.corruptions import benchmark as bm
from src.uncertainty import phase6 as p6
from src.uncertainty import phase6_v2 as v2
from src.utils.config import load_config
from src.utils.experiment import create_experiment_dir
from src.utils.git import get_git_commit_hash

TABLE = Path("report/tables/three_level.md")
POLICY = Path("demo/three_level_policy.json")
TIERS = ("reliable", "provisional", "unreliable")
SPRAY_LEVELS = ("medium", "high")


# ----------------------------------------------------------------------------- fitting (validation)

def fit_t1(score: np.ndarray, unreliable: np.ndarray, max_share: float) -> float:
    """Largest score t such that the estimates with score <= t have an unreliable share <= max_share.
    Ties are kept together (a threshold covers every estimate with that score). -inf if none qualifies."""
    order = np.argsort(score, kind="stable")
    s, u = score[order], unreliable[order].astype(float)
    share = np.cumsum(u) / np.arange(1, len(u) + 1)
    last_of_value = np.r_[s[1:] != s[:-1], True]       # a threshold must include all ties
    ok = (share <= max_share + 1e-12) & last_of_value
    return float(s[ok].max()) if ok.any() else float("-inf")


def tier_of(score: float, t1: float, t2: float) -> str:
    """Tier for one gate-passed estimate. A missing score counts as unreliable."""
    if score is None or not np.isfinite(score) or score > t2:
        return "unreliable"
    return "reliable" if score <= t1 else "provisional"


def fit_policy(val_passed: list[dict], score_key: str, t2: float, max_share: float, range_q: float) -> dict:
    """t1, t2 and the range half-width per tier, all from gate-passed corrupted validation photos."""
    score = np.array([r[score_key] for r in val_passed], dtype=float)
    unrel = np.array([r["unreliable"] for r in val_passed], dtype=float)
    shift = np.array([r["shift"] for r in val_passed], dtype=float)
    t1 = min(fit_t1(score, unrel, max_share), t2)
    tiers = np.array([tier_of(s, t1, t2) for s in score])
    half = {t: float(np.nanquantile(shift[tiers == t], range_q)) if (tiers == t).any() else float("nan") for t in ("reliable", "provisional")}
    shares = {t: float((tiers == t).mean()) for t in TIERS}
    unrel_share = {t: float(unrel[tiers == t].mean()) if (tiers == t).any() else float("nan") for t in TIERS}
    return {"t1": t1, "t2": t2, "half_width": half, "val_shares": shares, "val_unreliable_share": unrel_share,
            "range_quantile": range_q, "n_val": len(val_passed)}


# ----------------------------------------------------------------------------- the two policies (pure)

def level_of(sev: float, config: dict) -> str | None:
    return None if sev is None or not np.isfinite(sev) else bm.severity_level(sev, config["severity_thresholds"])


def old_action(gate_failed: bool, score: float, sev: float, threshold: float, config: dict) -> str:
    """final-v1: retake / consult / the placeholder decision (no_action, monitor, treat, treat_urgently)."""
    if gate_failed:
        return "retake"
    if score > threshold:               # same comparison as p6.policy_outcome
        return "consult"
    d = bm.decision(sev, config)
    return d if d is not None else "consult"


def new_output(gate_failed: bool, score: float, sev: float, fit: dict, config: dict) -> dict:
    """Phase 10 output: tier, the ONE action on the main card, and the range (None when not shown)."""
    if gate_failed:
        return {"tier": "retake", "action": "retake_natural_light", "range": None}
    if sev is None or not np.isfinite(sev):
        return {"tier": "unreliable", "action": "contact_kvk", "range": None}
    tier = tier_of(score, fit["t1"], fit["t2"])
    if tier == "unreliable":
        return {"tier": tier, "action": "contact_kvk", "range": None}
    h = fit["half_width"][tier]
    rng = (max(0.0, sev - h), min(100.0, sev + h))
    if tier == "provisional":
        return {"tier": tier, "action": "scan_more_leaves", "range": rng}
    return {"tier": tier, "action": "contact_kvk" if level_of(sev, config) in SPRAY_LEVELS else "monitor", "range": rng}


def spray_side(sev: float, config: dict) -> bool:
    """The treatment direction of a severity: medium/high (old treat, new contact KVK) vs none/low."""
    return level_of(sev, config) in SPRAY_LEVELS


# ----------------------------------------------------------------------------- evaluation (test)

def outcomes(pool: list[dict], gate: np.ndarray, score_key: str, old_thr: float, fit: dict, config: dict) -> list[dict]:
    """Per estimate: the old and the new output, plus what is needed for the metrics."""
    out = []
    for r, g in zip(pool, gate):
        sev, s = r["severity"], r[score_key]
        o = old_action(bool(g), s, sev, old_thr, config)
        n = new_output(bool(g), s, sev, fit, config)
        out.append({"name": r["name"], "corruption": r["corruption"], "level": r["level"], "severity": sev,
                    "clean_severity": r.get("clean_severity"), "shift": r.get("shift"), "old": o, "new": n})
    return out


def summarise(rows: list[dict], config: dict, clean_actions: dict | None) -> dict:
    """Shares and risks for both policies. `clean_actions` = {name: {"old": action, "new": action}} of the clean
    photo under the same policy (None for the clean pool itself)."""
    n = len(rows)
    old_num = [r for r in rows if r["old"] not in ("retake", "consult")]
    new_num = [r for r in rows if r["new"]["tier"] == "reliable"]
    res = {"n": n, "n_images": len({r["name"] for r in rows}),
           "old": {"retake": _share(rows, lambda r: r["old"] == "retake"),
                   "referral": _share(rows, lambda r: r["old"] == "consult"),
                   "numbered": len(old_num) / n if n else float("nan")},
           "new": {"retake": _share(rows, lambda r: r["new"]["tier"] == "retake"),
                   "referral": _share(rows, lambda r: r["new"]["tier"] == "unreliable"),
                   "provisional": _share(rows, lambda r: r["new"]["tier"] == "provisional"),
                   "numbered": len(new_num) / n if n else float("nan")}}
    if clean_actions is None:
        return res
    for key, num in (("old", old_num), ("new", new_num)):
        d = res[key]
        d["shift_numbered"] = _mean([r["shift"] for r in num])
        d["flip4_numbered"] = _mean([bm.decision(r["severity"], config) != bm.decision(r["clean_severity"], config) for r in num])
        d["flip2_numbered"] = _mean([spray_side(r["severity"], config) != spray_side(r["clean_severity"], config) for r in num])
        # wrong-direction advice per 100 corrupted photos: a number was given and its treatment side differs from the clean photo's
        d["wrong_direction_per_100"] = 100 * sum(spray_side(r["severity"], config) != spray_side(r["clean_severity"], config) for r in num) / n
        # false spray-side advice per 100: numbered at medium/high while the clean photo is none/low
        d["false_spray_per_100"] = 100 * sum(spray_side(r["severity"], config) and not spray_side(r["clean_severity"], config) for r in num) / n
        d["missed_spray_per_100"] = 100 * sum(not spray_side(r["severity"], config) and spray_side(r["clean_severity"], config) for r in num) / n
        act = (lambda r: r["old"]) if key == "old" else (lambda r: r["new"]["action"])
        d["action_change_vs_clean"] = _mean([act(r) != clean_actions[r["name"]][key] for r in rows])
    ranged = [r for r in rows if r["new"]["range"] is not None]
    res["range"] = {t: _range_stats([r for r in ranged if r["new"]["tier"] == t]) for t in ("reliable", "provisional")}
    return res


def _range_stats(rows: list[dict]) -> dict:
    if not rows:
        return {"n": 0, "covers_clean": float("nan"), "mean_width": float("nan")}
    cov = [lo - 1e-9 <= r["clean_severity"] <= hi + 1e-9 for r in rows for lo, hi in [r["new"]["range"]]]
    return {"n": len(rows), "covers_clean": float(np.mean(cov)), "mean_width": float(np.mean([hi - lo for r in rows for lo, hi in [r["new"]["range"]]]))}


def _share(rows: list[dict], pred) -> float:
    return float(np.mean([pred(r) for r in rows])) if rows else float("nan")


def _mean(values) -> float:
    v = [float(x) for x in values if x is not None and np.isfinite(float(x))]
    return float(np.mean(v)) if v else float("nan")


def bootstrap(rows: list[dict], config: dict, clean_actions: dict, n_boot: int, seed: int, keys: list[tuple[str, str]]) -> dict:
    """95% CI over images for selected (policy, metric) pairs, and for the new-minus-old difference."""
    by_image: dict[str, list[dict]] = {}
    for r in rows:
        by_image.setdefault(r["name"], []).append(r)
    names = sorted(by_image)
    rng = np.random.default_rng(seed)
    draws: dict[str, list[float]] = {}
    for _ in range(n_boot):
        sample = [r for i in rng.integers(0, len(names), len(names)) for r in by_image[names[i]]]
        s = summarise(sample, config, clean_actions)
        for pol, m in keys:
            draws.setdefault(f"{pol}.{m}", []).append(s[pol][m])
        for _, m in {(None, m) for _, m in keys}:
            draws.setdefault(f"diff.{m}", []).append(s["new"][m] - s["old"][m])
    return {k: [float(np.nanpercentile(v, 2.5)), float(np.nanpercentile(v, 97.5))] for k, v in draws.items()}


def analyse(val: list[dict], test: list[dict], ranges: dict, experiment: dict, thresholds: dict, config: dict) -> dict:
    """Fit tiers on gate-passed corrupted validation photos; evaluate old and new once on test."""
    key, limit = experiment["policy_score"], experiment["unreliable_shift"]
    val = v2.attach_clean(p6.add_errors(val, config, limit))
    test = v2.attach_clean(p6.add_errors(test, config, limit))
    val_pool = p6.corrupted(val)
    val_passed = [r for r, g in zip(val_pool, p6.gate_flags(val_pool, ranges)) if not g]
    old_thr, t2 = thresholds[experiment["old_coverage"]], thresholds[experiment["provisional_coverage"]]
    fit = fit_policy(val_passed, key, t2, experiment["reliable_max_unreliable_share"], experiment["range_quantile"])
    fit["old_threshold"] = old_thr

    res = {"fit": fit}
    for split, recs in (("val", val), ("test", test)):
        clean = [r for r in recs if r["corruption"] == "clean"]
        pool = p6.corrupted(recs)
        clean_rows = outcomes(clean, p6.gate_flags(clean, ranges), key, old_thr, fit, config)
        clean_actions = {r["name"]: {"old": r["old"], "new": r["new"]["action"]} for r in clean_rows}
        rows = outcomes(pool, p6.gate_flags(pool, ranges), key, old_thr, fit, config)
        res[split] = {"clean": summarise(clean_rows, config, None), "corrupted": summarise(rows, config, clean_actions)}
        if split == "test":
            metrics = ["referral", "numbered", "flip4_numbered", "flip2_numbered", "wrong_direction_per_100", "action_change_vs_clean"]
            res[split]["ci"] = bootstrap(rows, config, clean_actions, experiment["n_bootstrap"], config["seed"],
                                         [(p, m) for p in ("old", "new") for m in metrics])
            res[split]["per_corruption"] = {c: summarise([r for r in rows if r["corruption"] == c], config, clean_actions)
                                            for c in p6.BENCH}
            res[split]["clean_tiers"] = {t: sum(r["new"]["tier"] == t for r in clean_rows) for t in TIERS + ("retake",)}
    return res


# ----------------------------------------------------------------------------- report

def _p(x: float) -> str:
    return "-" if x is None or not np.isfinite(x) else f"{100 * x:.0f}%"


def _f(x: float, fmt: str = "{:.2f}") -> str:
    return "-" if x is None or not np.isfinite(x) else fmt.format(x)


def _ci(ci: dict, k: str, pct: bool = False, fmt: str = "{:.2f}") -> str:
    lo, hi = ci[k]
    return f"{100 * lo:.0f}% to {100 * hi:.0f}%" if pct else f"{fmt.format(lo)} to {fmt.format(hi)}"


def format_report(res: dict, experiment: dict, commit: str) -> str:
    f, t = res["fit"], res["test"]
    c, k, ci = t["corrupted"], t["clean"], t["ci"]
    lines = [
        f"# Phase 10 Part A (POST HOC): three-level output ({date.today().isoformat()})", "",
        f"Commit at run time: `{commit}`. Generated by `python -m src.uncertainty.three_level`. "
        "**Post hoc: decided after final-v1 was frozen and evaluated.** The final-v1 results stay as reported. "
        "Pipeline, gate, model and uncertainty score (photometric TTA spread) are final-v1, unchanged; only the mapping "
        "from score to output is new. Thresholds and ranges were fitted on validation (gate-passed corrupted photos) and "
        "the comparison was run once on test. Gold was not used. Levels, decisions and corruption levels are PLACEHOLDERS; "
        "error is the distance from the same pipeline's estimate on the clean photo, not from expert ratings.", "",
        "## Rule (fixed before the test run)", "",
        f"- **reliable**: score <= t1 = {f['t1']:.3f}, the largest validation score whose reliable set has at most "
        f"{_p(experiment['reliable_max_unreliable_share'])} unreliable estimates (shift > {experiment['unreliable_shift']} points). "
        "Card: severity, range, and one action (monitor at none/low; contact KVK / Kisan Call Centre at medium/high).",
        f"- **provisional**: t1 < score <= t2 = {f['t2']:.3f} (final-v1's frozen 90%-coverage threshold). Card: range only, "
        "\"scan more leaves\"; no treatment decision.",
        "- **unreliable**: score > t2, or no estimate. Card: no number, no advice; contact KVK / Kisan Call Centre.",
        f"- Old policy (final-v1): answer when score <= {f['old_threshold']:.3f}, otherwise consult an expert.",
        f"- Range: estimate +/- the {int(100 * f['range_quantile'])}th percentile of the validation shift in the same tier: "
        f"reliable +/- {f['half_width']['reliable']:.1f} points, provisional +/- {f['half_width']['provisional']:.1f} points "
        "(clipped to 0-100). It is a photo-quality range, not an error bar against expert ratings.", "",
        f"Validation (fitted, {f['n_val']} gate-passed corrupted estimates): reliable {_p(f['val_shares']['reliable'])}, provisional "
        f"{_p(f['val_shares']['provisional'])}, unreliable {_p(f['val_shares']['unreliable'])}; unreliable share within each: "
        + ", ".join(f"{tt} {_p(f['val_unreliable_share'][tt])}" for tt in TIERS) + ".", "",
        "## Old vs new on test", "",
        f"Corrupted test photos: n = {c['n']} ({c['n_images']} images x 10 corruptions x 5 levels). Clean test photos: n = {k['n']}. "
        "95% CIs: bootstrap over images (1000 resamples).", "",
        "| | old (final-v1) | new (three-level) | new - old (95% CI) |", "|---|---:|---:|---|",
        f"| retake (gate, unchanged) | {_p(c['old']['retake'])} | {_p(c['new']['retake'])} | - |",
        f"| **referral** (old: consult an expert; new: unreliable) | {_p(c['old']['referral'])} ({_ci(ci, 'old.referral', True)}) | "
        f"{_p(c['new']['referral'])} ({_ci(ci, 'new.referral', True)}) | {_ci(ci, 'diff.referral', True)} |",
        f"| provisional (range + scan more leaves) | - | {_p(c['new']['provisional'])} | - |",
        f"| number + action given | {_p(c['old']['numbered'])} | {_p(c['new']['numbered'])} | {_ci(ci, 'diff.numbered', True)} |",
        f"| shift of numbered estimates, points | {_f(c['old']['shift_numbered'])} | {_f(c['new']['shift_numbered'])} | - |",
        f"| decision flip among numbered (4 placeholder levels) | {_f(c['old']['flip4_numbered'])} ({_ci(ci, 'old.flip4_numbered')}) | "
        f"{_f(c['new']['flip4_numbered'])} ({_ci(ci, 'new.flip4_numbered')}) | {_ci(ci, 'diff.flip4_numbered')} |",
        f"| treatment-side flip among numbered (none/low vs medium/high) | {_f(c['old']['flip2_numbered'])} ({_ci(ci, 'old.flip2_numbered')}) | "
        f"{_f(c['new']['flip2_numbered'])} ({_ci(ci, 'new.flip2_numbered')}) | {_ci(ci, 'diff.flip2_numbered')} |",
        f"| **wrong-side advice per 100 corrupted photos** | {_f(c['old']['wrong_direction_per_100'], '{:.1f}')} ({_ci(ci, 'old.wrong_direction_per_100', fmt='{:.1f}')}) | "
        f"{_f(c['new']['wrong_direction_per_100'], '{:.1f}')} ({_ci(ci, 'new.wrong_direction_per_100', fmt='{:.1f}')}) | {_ci(ci, 'diff.wrong_direction_per_100', fmt='{:.1f}')} |",
        f"| - of which spray side when the clean photo is none/low | {_f(c['old']['false_spray_per_100'], '{:.1f}')} | {_f(c['new']['false_spray_per_100'], '{:.1f}')} | - |",
        f"| - of which none/low side when the clean photo is medium/high | {_f(c['old']['missed_spray_per_100'], '{:.1f}')} | {_f(c['new']['missed_spray_per_100'], '{:.1f}')} | - |",
        f"| card action differs from the clean photo's card action | {_p(c['old']['action_change_vs_clean'])} | {_p(c['new']['action_change_vs_clean'])} | {_ci(ci, 'diff.action_change_vs_clean', True)} |",
        "", "Clean test photos:", "",
        "| | old (final-v1) | new (three-level) |", "|---|---:|---:|",
        f"| retake | {_p(k['old']['retake'])} | {_p(k['new']['retake'])} |",
        f"| **referral** | {_p(k['old']['referral'])} | {_p(k['new']['referral'])} |",
        f"| provisional | - | {_p(k['new']['provisional'])} |",
        f"| number + action given | {_p(k['old']['numbered'])} | {_p(k['new']['numbered'])} |", "",
        "Notes: the old \"decision\" is the placeholder 4-level mapping; the new card has only two treatment-side actions "
        "(monitor, contact KVK), so the 4-level flip is shown for comparability and the treatment-side flip is the like-for-like "
        "measure. \"Card action differs\" compares each corrupted photo's card with its clean photo's card under the same policy; "
        "a change to \"retake\", \"scan more leaves\" or a referral counts as a change too, so it is not a harm measure.", "",
        "## Range coverage on test (gate-passed corrupted photos)", "",
        "| tier | estimates | clean estimate inside the range | mean width, points |", "|---|---:|---:|---:|"]
    for tt in ("reliable", "provisional"):
        r = c["range"][tt]
        lines.append(f"| {tt} | {r['n']} | {_p(r['covers_clean'])} | {_f(r['mean_width'], '{:.1f}')} |")
    lines += ["", f"Target: {int(100 * f['range_quantile'])}% (fitted on validation).", "",
              "## Per corruption (test, all levels pooled)", "",
              "| corruption | referral old / new | provisional (new) | numbered old / new | treatment-side flip among numbered old / new | wrong-side advice per 100 old / new |",
              "|---|---|---:|---|---|---|"]
    for name, s in t["per_corruption"].items():
        lines.append(f"| {name} | {_p(s['old']['referral'])} / {_p(s['new']['referral'])} | {_p(s['new']['provisional'])} | "
                     f"{_p(s['old']['numbered'])} / {_p(s['new']['numbered'])} | {_f(s['old']['flip2_numbered'])} / {_f(s['new']['flip2_numbered'])} | "
                     f"{_f(s['old']['wrong_direction_per_100'], '{:.1f}')} / {_f(s['new']['wrong_direction_per_100'], '{:.1f}')} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- main

def policy_file(res: dict, run: Path, experiment: dict) -> dict:
    """The fitted values the app needs (written to demo/three_level_policy.json, read by export_web_policy)."""
    f = res["fit"]
    return {"tag": "phase10a (post hoc, after final-v1)", "source_run": run.as_posix(), "score": experiment["policy_score"],
            "t1": f["t1"], "t2": f["t2"], "half_width": f["half_width"], "range_quantile": f["range_quantile"],
            "note": "reliable: score <= t1; provisional: t1 < score <= t2; unreliable: score > t2. Range = photo-quality "
                    "range (val shift quantile), not an error bar against expert ratings."}


def load_split(base_run: Path, v2_run: Path, split: str, debug: bool) -> list[dict]:
    records = v2._read(base_run / f"records_{split}.jsonl")
    block = {(r["name"], r["corruption"], r["level"]): r["blockiness"] for r in v2._read(v2_run / f"blockiness_{split}.jsonl")}
    if debug:
        keep = sorted({r["name"] for r in records})[:20]
        records = [r for r in records if r["name"] in keep]
    return v2.with_blockiness(records, block)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--experiment", default="configs/experiments/phase10_three_level.yaml")
    parser.add_argument("--debug", action="store_true", help="20 images per split; outputs only in the experiment folder")
    parser.add_argument("--report-only", default=None, help="re-write the table from an existing run's metrics.json (no recomputation)")
    args = parser.parse_args()
    if args.report_only:
        run = Path(args.report_only)
        experiment = yaml.safe_load((run / Path(args.experiment).name).read_text(encoding="utf-8"))
        res = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
        commit = json.loads((run / "meta.json").read_text(encoding="utf-8")).get("git_commit", "unknown") if (run / "meta.json").exists() else "unknown"
        TABLE.write_text(format_report(res, experiment, commit), encoding="utf-8")
        POLICY.write_text(json.dumps(policy_file(res, run, experiment), indent=1), encoding="utf-8")
        print(f"Re-wrote {TABLE} and {POLICY} from {run}")
        return
    config = load_config(args.config)
    experiment = yaml.safe_load(Path(args.experiment).read_text(encoding="utf-8"))
    base_run, v2_run = Path(experiment["base_run"]), Path(experiment["v2_run"])
    frozen = json.loads((v2_run / "metrics.json").read_text(encoding="utf-8"))
    assert frozen["policy_score"] == experiment["policy_score"], "final-v1 policy score differs from the experiment file"
    ranges = {k: tuple(v) for k, v in frozen["gate"]["ranges"].items()}

    exp_dir = create_experiment_dir("phase10_three_level" + ("_debug" if args.debug else ""), args.config)
    shutil.copy(args.experiment, exp_dir / Path(args.experiment).name)
    val = load_split(base_run, v2_run, "val", args.debug)
    test = load_split(base_run, v2_run, "test", args.debug)
    res = analyse(val, test, ranges, experiment, frozen["thresholds"], config)
    (exp_dir / "metrics.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    report = format_report(res, experiment, get_git_commit_hash())
    out = exp_dir / TABLE.name if args.debug else TABLE
    out.write_text(report, encoding="utf-8")
    if not args.debug:
        POLICY.write_text(json.dumps(policy_file(res, exp_dir, experiment), indent=1), encoding="utf-8")
    print(f"t1 = {res['fit']['t1']:.3f}, t2 = {res['fit']['t2']:.3f}, half-widths {res['fit']['half_width']}. Wrote {out}; {exp_dir}")


if __name__ == "__main__":
    main()
