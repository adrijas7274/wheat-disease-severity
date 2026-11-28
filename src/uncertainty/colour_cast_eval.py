"""Phase 10 Part B (POST HOC): fit and evaluate the colour-cast detector (src.uncertainty.colour_cast).

Stage `fit` (train + val only):
    * PlantSeg wheat TRAIN close-ups: every image clean (label 0) and with the Phase 4 colour cast at all 5 levels
      (label 1). Small MLP (colour_cast.make_model); out-of-fold probabilities by grouped 5-fold CV.
    * Threshold: the TARGET_FALSE_RETAKE upper quantile of the out-of-fold cast probability of the clean TRAIN photos.
    * Validation (check only): clean false-retake rate and catch rate per level.
    Writes cast_model.json (weights + threshold) to the experiment folder.
Stage `test` (once, after the rule is tagged): clean false-retake (overall, per disease), catch rate per level on the
colour-cast corruptions, retake rate added on the other corruptions, and the Part A table's colour-cast row with the
detector added to the gate (records of the final-v1 run, `three_level` rule unchanged).

Usage:
    python -m src.uncertainty.colour_cast_eval fit [--debug]
    python -m src.uncertainty.colour_cast_eval test --fit-run experiments/<dir>
    python -m src.uncertainty.colour_cast_eval report --run experiments/<colour_cast_test dir>
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from src.uncertainty import colour_cast as cc

TARGET_FALSE_RETAKE = 0.02
SEED = 42
TABLE = Path("report/tables/colour_cast.md")
PART_A_EXPERIMENT = Path("configs/experiments/phase10_three_level.yaml")
PART_A_RUN = Path("experiments/20261124_215344_phase10_three_level")   # Part A fit (t1, t2, ranges), unchanged


def _job(job: dict) -> list[dict]:
    """Features of the clean photo and of the requested corrupted versions of one image."""
    from PIL import Image

    from src.corruptions.cache import condition_image

    image = np.array(Image.open(job["path"]).convert("RGB"))
    return [{"name": job["name"], "disease": job["disease"], "corruption": c, "level": lv,
             "feats": cc.features(condition_image(image, (c, lv), SEED, job["name"]))} for c, lv in job["conditions"]]


def run_jobs(jobs: list[dict], workers: int) -> list[dict]:
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for k, r in enumerate(pool.map(_job, jobs, chunksize=4), 1):
            rows += r
            if k % 50 == 0:
                print(f"  {k}/{len(jobs)}", flush=True)
    return rows


def fit_stage(config: dict, exp: Path, debug: bool, workers: int) -> None:
    from src.corruptions.cache import split_entries

    train = split_entries(config, "train")
    val = split_entries(config, "val")
    if debug:
        train, val = train[:30], val[:10]
    tr_rows = run_jobs([{"name": e["name"], "disease": e["disease"], "path": e["image_path"],
                         "conditions": [("clean", 0)] + [("colour_cast", lv) for lv in range(1, 6)]} for e in train], workers)
    x = np.stack([cc.vector(r["feats"]) for r in tr_rows])
    y = np.array([r["corruption"] == "colour_cast" for r in tr_rows], dtype=int)
    groups = np.array([r["name"] for r in tr_rows])
    model, oof = cc.fit(x, y, groups, seed=SEED)
    thr = float(np.quantile(oof[y == 0], 1 - TARGET_FALSE_RETAKE))
    lv = np.array([r["level"] for r in tr_rows])
    weights = cc.export(model) | {"model": f"MLP({cc.HIDDEN}), alpha {cc.ALPHA}", "threshold": thr, "target_false_retake": TARGET_FALSE_RETAKE,
                                  "n_train_images": len(train)}
    va_rows = run_jobs([{"name": e["name"], "disease": e["disease"], "path": e["image_path"],
                         "conditions": [("clean", 0)] + [("colour_cast", lv) for lv in range(1, 6)]} for e in val], workers)
    for r in va_rows:
        r["p"] = cc.probability(r["feats"], weights)
    val_report = {"clean_false_retake": float(np.mean([r["p"] > thr for r in va_rows if r["corruption"] == "clean"])),
                  "catch": {lv: float(np.mean([r["p"] > thr for r in va_rows if r["corruption"] == "colour_cast" and r["level"] == lv]))
                            for lv in range(1, 6)},
                  "train_oof_catch": {int(k): float(np.mean(oof[lv == k] > thr)) for k in range(1, 6)},
                  "train_oof_clean": float(np.mean(oof[y == 0] > thr))}
    (exp / "cast_model.json").write_text(json.dumps(weights, indent=1), encoding="utf-8")
    (exp / "val_rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in va_rows), encoding="utf-8")
    (exp / "fit_report.json").write_text(json.dumps(val_report, indent=1), encoding="utf-8")
    print(json.dumps({"threshold": thr} | val_report, indent=1))


def test_stage(config: dict, exp: Path, fit_run: Path, workers: int, split: str = "test") -> None:
    from src.corruptions.cache import split_entries
    from src.uncertainty import phase6 as p6

    weights = json.loads((fit_run / "cast_model.json").read_text(encoding="utf-8"))
    thr = weights["threshold"]
    test = split_entries(config, split)
    conds = [("clean", 0)] + [(c, lv) for c in p6.BENCH for lv in p6.LEVELS]
    rows = run_jobs([{"name": e["name"], "disease": e["disease"], "path": e["image_path"], "conditions": conds} for e in test], workers)
    for r in rows:
        r["p"] = cc.probability(r["feats"], weights)
        r["cast_fail"] = bool(r["p"] > thr)
    (exp / "test_rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (exp / "cast_meta.json").write_text(json.dumps({"fit_run": fit_run.as_posix(), "split": split}), encoding="utf-8")
    print(f"wrote {exp / 'test_rows.jsonl'}; analyse with src.uncertainty.colour_cast_eval report --run {exp}")


def analyse(rows: list[dict], config: dict, fit_run: str, split: str = "test") -> dict:
    """Detector alone and inside the Part A gate, on the test records of the final-v1 run (Part A rule unchanged)."""
    import yaml

    from src.uncertainty import phase6 as p6
    from src.uncertainty import three_level as tl

    exp = yaml.safe_load(PART_A_EXPERIMENT.read_text(encoding="utf-8"))
    v2_run = Path(exp["v2_run"])
    frozen = json.loads((v2_run / "metrics.json").read_text(encoding="utf-8"))
    ranges = {k: tuple(v) for k, v in frozen["gate"]["ranges"].items()}
    fit = json.loads((PART_A_RUN / "metrics.json").read_text(encoding="utf-8"))["fit"]
    cast = {(r["name"], r["corruption"], r["level"]): r["cast_fail"] for r in rows}
    recs = [r for r in tl.load_split(Path(exp["base_run"]), v2_run, split, False) if r["corruption"] in ("clean", *p6.BENCH)]
    recs = tl.v2.attach_clean(p6.add_errors(recs, config, exp["unreliable_shift"]))
    missing = [k for k in ((r["name"], r["corruption"], r["level"]) for r in recs) if k not in cast]
    assert not missing, f"cast rows do not cover the Part A records, e.g. {missing[:3]}"

    def flags(sub: list[dict], add: bool) -> np.ndarray:
        g = p6.gate_flags(sub, ranges)
        return g | np.array([cast[(r["name"], r["corruption"], r["level"])] for r in sub], dtype=bool) if add else g

    clean_rows = [r for r in rows if r["corruption"] == "clean"]
    res = {"fit_run": fit_run, "split": split, "n_images": len(clean_rows),
           "clean_false_retake": float(np.mean([r["cast_fail"] for r in clean_rows])),
           "clean_false_retake_per_disease": {d: float(np.mean([r["cast_fail"] for r in clean_rows if r["disease"] == d]))
                                              for d in sorted({r["disease"] for r in clean_rows})},
           "catch_alone": {}, "retake_gate": {}, "retake_gate_cast": {}}
    for c in ["clean"] + list(p6.BENCH):
        for lv in ([0] if c == "clean" else p6.LEVELS):
            sub = [r for r in recs if r["corruption"] == c and r["level"] == lv]
            k = f"{c}/{lv}"
            res["catch_alone"][k] = float(np.mean([cast[(r["name"], c, lv)] for r in sub]))
            res["retake_gate"][k] = float(flags(sub, False).mean())
            res["retake_gate_cast"][k] = float(flags(sub, True).mean())
    clean = [r for r in recs if r["corruption"] == "clean"]
    pool = p6.corrupted(recs)
    res["part_a"] = {}
    for name, add in (("gate", False), ("gate+cast", True)):
        crow = tl.outcomes(clean, flags(clean, add), exp["policy_score"], fit["old_threshold"], fit, config)
        ca = {r["name"]: {"old": r["old"], "new": r["new"]["action"]} for r in crow}
        prow = tl.outcomes(pool, flags(pool, add), exp["policy_score"], fit["old_threshold"], fit, config)
        res["part_a"][name] = {"clean": tl.summarise(crow, config, None)["new"],
                               "all_corrupted": tl.summarise(prow, config, ca)["new"],
                               "colour_cast": tl.summarise([r for r in prow if r["corruption"] == "colour_cast"], config, ca)["new"]}
    return res


def format_report(res: dict, weights: dict, commit: str) -> str:
    from datetime import date

    from src.uncertainty import phase6 as p6

    def p(x: float) -> str:
        return f"{100 * x:.0f}%"

    lines = [f"# Phase 10 Part B (POST HOC): colour-cast check in the gate ({date.today().isoformat()})", "",
             f"Commit at run time: `{commit}`; rule tagged `phase10b-cast-prereg` before the test run. Generated by "
             "`python -m src.uncertainty.colour_cast_eval`. **Post hoc** (after final-v1). The check sends the photo back "
             "(\"Retake in natural daylight\"); it never corrects colours. Model: "
             f"{weights['model']} on 12 colour statistics, trained on {weights['n_train_images']} PlantSeg train close-ups "
             f"(clean vs the Phase 4 colour cast at levels 1-5); threshold {weights['threshold']:.3f} = the "
             f"{p(1 - weights['target_false_retake'])} quantile of the clean train photos' out-of-fold probability. "
             "The casts are the synthetic Phase 4 ones (warm, cool, green white-balance gains), not real phone casts. "
             "Gold was not used.", "",
             f"## {res.get('split', 'test').capitalize()} ({res['n_images']} images)", "",
             f"- Clean photos sent back by the cast check: **{p(res['clean_false_retake'])}** ("
             + ", ".join(f"{d.replace('wheat ', '')} {p(v)}" for d, v in res["clean_false_retake_per_disease"].items()) + ").",
             "", "| colour cast level | caught by the cast check | retake, gate before | retake, gate + cast check |",
             "|---|---:|---:|---:|"]
    for lv in p6.LEVELS:
        k = f"colour_cast/{lv}"
        lines.append(f"| {lv} | {p(res['catch_alone'][k])} | {p(res['retake_gate'][k])} | {p(res['retake_gate_cast'][k])} |")
    lines += ["", "Retakes on clean photos and the other corruptions (mean over levels):", "",
              "| photos | gate before | gate + cast check |", "|---|---:|---:|"]
    for c in ["clean"] + [c for c in p6.BENCH if c != "colour_cast"]:
        ks = [k for k in res["retake_gate"] if k.split("/")[0] == c]
        lines.append(f"| {c} | {p(np.mean([res['retake_gate'][k] for k in ks]))} | {p(np.mean([res['retake_gate_cast'][k] for k in ks]))} |")
    lines += ["", "## Effect on the Part A output (Part A rule unchanged)", "", "| | gate | gate + cast check |", "|---|---:|---:|"]
    a, b = res["part_a"]["gate"], res["part_a"]["gate+cast"]
    for label, pool, key, pct in (("clean: retake", "clean", "retake", True), ("clean: reliable number", "clean", "numbered", True),
                                  ("colour cast: retake", "colour_cast", "retake", True),
                                  ("colour cast: wrong-side advice per 100", "colour_cast", "wrong_direction_per_100", False),
                                  ("colour cast: false spray-side per 100", "colour_cast", "false_spray_per_100", False),
                                  ("all corrupted: retake", "all_corrupted", "retake", True),
                                  ("all corrupted: wrong-side advice per 100", "all_corrupted", "wrong_direction_per_100", False)):
        f = p if pct else (lambda x: f"{x:.1f}")
        lines.append(f"| {label} | {f(a[pool][key])} | {f(b[pool][key])} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["fit", "test", "report"])
    parser.add_argument("--run", default=None)
    parser.add_argument("--split", default="test", choices=["val", "test"], help="val = dry run of the test code")
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--fit-run", default=None)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir

    config = load_config(args.config)
    if args.stage == "report":
        from src.utils.git import get_git_commit_hash

        run = Path(args.run)
        meta = json.loads((run / "cast_meta.json").read_text(encoding="utf-8"))
        weights = json.loads((Path(meta["fit_run"]) / "cast_model.json").read_text(encoding="utf-8"))
        rows = [json.loads(line) for line in (run / "test_rows.jsonl").read_text(encoding="utf-8").splitlines()]
        res = analyse(rows, config, meta["fit_run"], meta["split"])
        (run / "metrics.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        out = TABLE if meta["split"] == "test" else run / TABLE.name
        out.write_text(format_report(res, weights, get_git_commit_hash()), encoding="utf-8")
        print(f"wrote {out}")
        return
    exp = create_experiment_dir(f"colour_cast_{args.stage}" + ("_val" if args.split == "val" and args.stage == "test" else "") + ("_debug" if args.debug else ""), args.config)
    if args.stage == "fit":
        fit_stage(config, exp, args.debug, args.workers)
    else:
        test_stage(config, exp, Path(args.fit_run), args.workers, args.split)


if __name__ == "__main__":
    main()
