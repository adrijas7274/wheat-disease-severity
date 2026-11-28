"""Phase 10 Part B (POST HOC): Stage A "credible disease present?" check before any severity advice.

A tiny standardised logistic regression on features the app already computes for the leaf (src.mobile.field_records
`STAGE_A`, without `leaf_share`, which mostly describes how the photo was framed, plus a one-hot of the colour-rule
group). Positives: PlantSeg wheat TRAIN close-ups (all diseased). Negatives: the Bangladesh healthy ORIGINALS in the
train part of a 60/20/20 split by near-duplicate group; a healthy photo gives one row per colour rule, because the
farmer can name any disease. C by grouped (photo) 5-fold CV on train.

Threshold (validation): the largest value that keeps >= KEEP_DETECTIONS of the PlantSeg val diseased leaves positive.
In the app, a leaf below the threshold gets "No clear disease seen on this leaf" (no number, no product), unless the
photo is sent back first (gate, colour cast, tap the middle).

Evaluation (once, after tag phase10b-stagea-prereg):
    * false spray-side advice per 100 healthy leaves (reliable medium/high), per colour rule and overall, before and
      after Stage A: Bangladesh test split (same source as the negatives), Mendeley Wheat Leaf healthy (NOT independent),
      JIC healthy (second use; the single independent use was Phase 7)
    * true detections (gate passed, leaf found, severity above 0) per disease before and after: PlantSeg test,
      Mendeley and JIC diseased (labelled as above)
"Before" is the app after Parts A, A2 and the colour-cast check. Gold is not used.

Usage:
    python -m src.uncertainty.stage_a neardup                   # near-duplicate checks (no model)
    python -m src.uncertainty.stage_a fit --records experiments/<field_records run>
    python -m src.uncertainty.stage_a test --records experiments/<field_records run> [--records ...]
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np

GROUPS = ("rust", "necrotic", "mildew")
FEATURES = ("region_in_leaf", "prob_mean", "prob_p90", "severity", "log_severity", "spread",
            "green_share", "yellow_share", "sat_mean", "val_mean")
KEEP_DETECTIONS = 0.95
POLICY = Path("demo/stage_a_policy.json")
TABLE = Path("report/tables/stage_a.md")
DUP_TABLE = Path("report/tables/stage_a_near_duplicates.md")
SPRAY = ("medium", "high")


# ----------------------------------------------------------------------------- rows (pure)

def vector(stage_a: dict, group: str) -> np.ndarray:
    return np.array([stage_a[f] for f in FEATURES] + [float(group == g) for g in GROUPS], dtype=float)


def rows_of(records: list[dict], split: str | None = None) -> list[dict]:
    """One row per (photo, colour rule) with label 1 = diseased."""
    out = []
    for r in records:
        if split is not None and r["split"] != split:
            continue
        for g, v in r["groups"].items():
            out.append({"set": r["set"], "name": r["name"], "label": r["label"], "group": g,
                        "y": int(r["label"] != "healthy"), "x": vector(v["stage_a"], g), "rec": r})
    return out


def fit_model(x: np.ndarray, y: np.ndarray, groups: np.ndarray, c_grid=(0.01, 0.1, 1.0, 10.0), seed: int = 42):
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import log_loss
    from sklearn.model_selection import GroupKFold
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    def make(c):
        return make_pipeline(StandardScaler(), LogisticRegression(C=c, class_weight="balanced", max_iter=5000, random_state=seed))

    best = None
    for c in c_grid:
        oof = np.zeros(len(y))
        for tr, te in GroupKFold(n_splits=5).split(x, y, groups):
            oof[te] = make(c).fit(x[tr], y[tr]).predict_proba(x[te])[:, 1]
        loss = log_loss(y, np.clip(oof, 1e-6, 1 - 1e-6))
        if best is None or loss < best[0]:
            best = (loss, c)
    return make(best[1]).fit(x, y), best[1]


def export(model, c: float) -> dict:
    sc, lr = model.named_steps["standardscaler"], model.named_steps["logisticregression"]
    return {"features": list(FEATURES), "groups": list(GROUPS), "mean": sc.mean_.tolist(), "scale": sc.scale_.tolist(),
            "coef": lr.coef_[0].tolist(), "intercept": float(lr.intercept_[0]), "C": c}


def probability(x: np.ndarray, w: dict) -> float:
    z = (x - np.array(w["mean"])) / np.array(w["scale"])
    return float(1 / (1 + np.exp(-(np.dot(w["coef"], z) + w["intercept"]))))


def threshold_keep(p_pos: np.ndarray, keep: float) -> float:
    """Largest threshold t with share(p > t) >= keep among the positives."""
    return float(np.quantile(p_pos, 1 - keep, method="lower")) - 1e-12


# ----------------------------------------------------------------------------- outputs (pure)

def card(rec: dict, group: str, policies: dict, thresholds: dict, stage_a: bool) -> str:
    """App output for one leaf and colour rule: Part A tiers + A2 tap rule + colour-cast gate (+ Stage A)."""
    from src.corruptions.benchmark import severity_level
    from src.mobile import tap_consensus as tc
    from src.uncertainty import colour_cast as cc

    if rec["failed"] or cc.probability(rec["cast"], policies["cast"]) > policies["cast"]["threshold"]:
        return "retake"
    g = rec["groups"][group]
    if g["severity"] is None:       # no leaf at the tap: the app asks to tap the middle of the leaf
        return "tap_middle"
    out = tc.card(g["severity"], g["spread"], rec["disagreement"], policies["three"], policies["tap"], thresholds)
    if out == "tap_middle" or not stage_a:
        return out
    p = probability(vector(g["stage_a"], group), policies["stage_a"])
    return out if p > policies["stage_a"]["threshold"] else "no_clear_disease"


def detected(rec: dict, group: str, out: str, thresholds: dict) -> bool:
    from src.corruptions.benchmark import severity_level

    sev = rec["groups"][group]["severity"]
    return out not in ("retake", "tap_middle", "no_clear_disease") and sev is not None and severity_level(sev, thresholds) != "none"


def share_ci(flags: list[bool], n_boot: int = 1000, seed: int = 42) -> tuple[float, float, float]:
    a = np.asarray(flags, dtype=float)
    if not len(a):
        return float("nan"), float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    boots = [a[rng.integers(0, len(a), len(a))].mean() for _ in range(n_boot)]
    return float(a.mean()), float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))


# ----------------------------------------------------------------------------- near duplicates

def near_duplicates() -> str:
    """Within Bangladesh (groups kept in one split) and across Bangladesh vs PlantSeg wheat, Mendeley and JIC."""
    from PIL import Image

    from src.data.near_duplicates import dhash, find_pairs, thumbnail
    from src.mobile.field_records import entries_for
    from src.utils.config import load_config

    config = load_config("configs/config.yaml")
    sets = {"bangladesh": entries_for("bangladesh", config), "mendeley": entries_for("mendeley", config),
            "jic": entries_for("jic", config)}
    sets["plantseg"] = sum((entries_for(f"plantseg_{s}", config) for s in ("train", "val", "test")), [])
    items = [(k, e) for k, es in sets.items() for e in es]
    hashes, thumbs = [], []
    for _, e in items:
        im = Image.open(e["path"])
        hashes.append(dhash(im))
        thumbs.append(thumbnail(im))
    pairs = find_pairs(np.stack(hashes), np.stack(thumbs))
    within = [(i, j) for i, j, *_ in pairs if items[i][0] == items[j][0] == "bangladesh"]
    split_mix = [(i, j) for i, j in within if items[i][1]["split"] != items[j][1]["split"]]
    cross = {}
    for i, j, *_ in pairs:
        a, b = sorted((items[i][0], items[j][0]))
        if "bangladesh" in (a, b) and a != b:
            cross.setdefault(f"{a} - {b}", []).append((items[i][1]["name"], items[j][1]["name"]))
    lines = [f"# Stage A near-duplicate checks ({date.today().isoformat()})", "",
             "dHash (<= 6 of 64 bits) + 32 x 32 thumbnail difference (<= 12 grey levels), as `src.data.near_duplicates`. "
             "Generated by `python -m src.uncertainty.stage_a neardup`.", "",
             f"- Bangladesh healthy originals: {len(sets['bangladesh'])} photos, {len(within)} near-duplicate pairs inside the set, "
             f"{len(split_mix)} pairs split across train/val/test (must be 0).",
             "- Split sizes: " + ", ".join(f"{s} {sum(e['split'] == s for e in sets['bangladesh'])}" for s in ("train", "val", "test")) + "."]
    for k in ("bangladesh - jic", "bangladesh - mendeley", "bangladesh - plantseg"):
        v = cross.get(k, [])
        lines.append(f"- {k}: {len(v)} pairs" + (": " + "; ".join(f"{a} / {b}" for a, b in v[:10]) if v else "."))
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- main

def _read(paths: list[str]) -> list[dict]:
    out = []
    for p in paths:
        for f in sorted(Path(p).glob("records_*.jsonl")):
            out += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()]
    return out


def _policies() -> dict:
    return {"three": json.loads(Path("demo/three_level_policy.json").read_text(encoding="utf-8")),
            "tap": json.loads(Path("demo/tap_policy.json").read_text(encoding="utf-8")),
            "cast": json.loads(Path("demo/cast_policy.json").read_text(encoding="utf-8")),
            "stage_a": json.loads(POLICY.read_text(encoding="utf-8")) if POLICY.exists() else None}


def fit_stage(records: list[dict], out: Path, seed: int) -> dict:
    tr = rows_of([r for r in records if r["set"] in ("plantseg_train", "bangladesh")], "train")
    va = rows_of([r for r in records if r["set"] in ("plantseg_val", "bangladesh")], "val")
    x, y = np.stack([r["x"] for r in tr]), np.array([r["y"] for r in tr])
    model, c = fit_model(x, y, np.array([f"{r['set']}/{r['name']}" for r in tr]), seed=seed)
    w = export(model, c)
    pv = np.array([probability(r["x"], w) for r in va])
    yv = np.array([r["y"] for r in va])
    w["threshold"] = threshold_keep(pv[yv == 1], KEEP_DETECTIONS)
    rep = {"n_train_rows": len(tr), "n_train_pos": int(y.sum()), "n_val_rows": len(va), "C": c, "threshold": w["threshold"],
           "val_keep": float((pv[yv == 1] > w["threshold"]).mean()),
           "val_healthy_positive": {g: float((pv[(yv == 0) & np.array([r["group"] == g for r in va])] > w["threshold"]).mean())
                                    for g in GROUPS}}
    (out / "fit.json").write_text(json.dumps(rep | {"weights": w}, indent=1), encoding="utf-8")
    POLICY.write_text(json.dumps({"tag": "phase10b-stagea (post hoc, after final-v1)", "source_run": out.as_posix(),
                                  "keep_detections": KEEP_DETECTIONS} | w, indent=1), encoding="utf-8")
    return rep


def evaluate(records: list[dict], thresholds: dict, n_boot: int, seed: int) -> dict:
    pol = _policies()
    res = {"healthy": {}, "diseased": {}}
    healthy_sets = (("bangladesh", "test"), ("mendeley", "external"), ("jic", "external"))
    for s, split in healthy_sets:
        recs = [r for r in records if r["set"] == s and r["split"] == split and r["label"] == "healthy"]
        d = {"n_photos": len(recs)}
        for g in GROUPS + ("all",):
            gs = GROUPS if g == "all" else (g,)
            for when, sa in (("before", False), ("after", True)):
                outs = [card(r, gg, pol, thresholds, sa) for r in recs for gg in gs]
                d[f"{g}/{when}/spray_per_100"] = [100 * v for v in share_ci([o == "contact_kvk" for o in outs], n_boot, seed)]
                d[f"{g}/{when}/number_shown"] = share_ci([o in ("monitor", "contact_kvk", "scan_more_leaves") and
                                                          r["groups"][gg]["severity"] not in (None, 0.0)
                                                          for r, gg, o in zip([r for r in recs for _ in gs], [x for _ in recs for x in gs], outs)], n_boot, seed)[0]
        res["healthy"][s] = d
    for s, split in (("plantseg_test", "test"), ("mendeley", "external"), ("jic", "external")):
        recs = [r for r in records if r["set"] == s and r["split"] == split and r["label"] != "healthy"]
        d = {}
        for lab in sorted({r["label"] for r in recs}):
            sub = [r for r in recs if r["label"] == lab]
            g = next(iter(sub[0]["groups"]))
            b = [detected(r, g, card(r, g, pol, thresholds, False), thresholds) for r in sub]
            a = [detected(r, g, card(r, g, pol, thresholds, True), thresholds) for r in sub]
            d[lab] = {"n": len(sub), "before": float(np.mean(b)), "after": float(np.mean(a)),
                      "lost": int(sum(x and not y for x, y in zip(b, a)))}
        res["diseased"][s] = d
    return res


def format_report(res: dict, fit: dict, commit: str) -> str:
    lab = {"bangladesh": "Bangladesh healthy, test split (same source as the negatives)",
           "mendeley": "Mendeley Wheat Leaf healthy (NOT independent: the false-alarm problem was found here)",
           "jic": "JIC healthy (second use; the single independent use was Phase 7)"}
    p = lambda x: f"{100 * x:.0f}%"
    L = [f"# Phase 10 Part B (POST HOC): Stage A \"credible disease present?\" check ({date.today().isoformat()})", "",
         f"Commit at run time: `{commit}`; rule tagged `phase10b-stagea-prereg` before the test records were evaluated. Generated by "
         "`python -m src.uncertainty.stage_a`. **Post hoc** (after final-v1). App pipeline (SegFormer-B0 INT8, EfficientSAM-Ti INT8, "
         "automatic click with tap consensus, photos capped at 2048 px). \"Before\" = the app after Parts A, A2 and the colour-cast "
         "check; \"after\" adds Stage A (a leaf below the threshold gets \"No clear disease seen on this leaf\"). Spray-side advice = "
         "reliable result at medium/high (\"contact KVK\"). Levels are PLACEHOLDERS. Gold was not used.", "",
         f"Model: logistic regression (C {fit['C']}) on {len(FEATURES)} leaf features + colour-rule group, "
         f"{fit['n_train_rows']} train rows ({fit['n_train_pos']} diseased). Threshold {fit['threshold']:.3f} keeps "
         f"{p(fit['val_keep'])} of the PlantSeg val diseased leaves (target {p(KEEP_DETECTIONS)}).", "",
         "## False spray-side advice per 100 healthy leaves (95% CI)", "",
         "| healthy set | photos | colour rule | before | after |", "|---|---:|---|---:|---:|"]
    for s, d in res["healthy"].items():
        for g in GROUPS + ("all",):
            b, a = d[f"{g}/before/spray_per_100"], d[f"{g}/after/spray_per_100"]
            L.append(f"| {lab[s]} | {d['n_photos']} | {g} | {b[0]:.1f} ({b[1]:.1f}-{b[2]:.1f}) | {a[0]:.1f} ({a[1]:.1f}-{a[2]:.1f}) |")
    L += ["", "Share of healthy leaves shown any severity number or range above 0 (all rules): " +
          "; ".join(f"{s} {p(d['all/before/number_shown'])} -> {p(d['all/after/number_shown'])}" for s, d in res["healthy"].items()) + ".",
          "", "## True detections per disease (gate passed, leaf found, severity above 0)", "",
          "| set | disease | n | before | after | lost |", "|---|---|---:|---:|---:|---:|"]
    names = {"plantseg_test": "PlantSeg test", "mendeley": "Mendeley (not independent)", "jic": "JIC (second use)"}
    for s, d in res["diseased"].items():
        for lab_, v in d.items():
            L.append(f"| {names[s]} | {lab_} | {v['n']} | {p(v['before'])} | {p(v['after'])} | {v['lost']} |")
    return "\n".join(L) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("stage", choices=["neardup", "fit", "test"])
    parser.add_argument("--records", nargs="+", default=[])
    parser.add_argument("--config", default="configs/config.yaml")
    args = parser.parse_args()

    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir
    from src.utils.git import get_git_commit_hash

    config = load_config(args.config)
    if args.stage == "neardup":
        DUP_TABLE.write_text(near_duplicates(), encoding="utf-8")
        print(DUP_TABLE.read_text(encoding="utf-8"))
        return
    records = _read(args.records)
    out = create_experiment_dir(f"stage_a_{args.stage}", args.config)
    if args.stage == "fit":
        print(json.dumps(fit_stage(records, out, config["seed"]), indent=1))
        return
    fit = json.loads((Path(json.loads(POLICY.read_text(encoding="utf-8"))["source_run"]) / "fit.json").read_text(encoding="utf-8"))
    res = evaluate(records, config["severity_thresholds"], 1000, config["seed"])
    (out / "metrics.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    TABLE.write_text(format_report(res, fit, get_git_commit_hash()), encoding="utf-8")
    print(f"wrote {TABLE}")


if __name__ == "__main__":
    main()
