"""Phase 10 Part B (POST HOC): per-photo records of the app's pipeline for Stage A and the false-alarm evaluation.

One record per photo, with the mobile pipeline (SegFormer-B0 INT8, EfficientSAM-Ti INT8), the automatic click
(Phase 4 rule on the mobile region) and the Part A2 tap consensus (majority leaf of 5 points), photos capped at
2048 px. A record holds the gate features (+ the colour-cast features), the consensus disagreement, and per colour
rule: severity, photometric spread and the Stage A features. Healthy photos get all three rules (the farmer could
name any disease); diseased photos get their own disease's rule.

Sets (`--sets`):
    plantseg_train / plantseg_val / plantseg_test   PlantSeg wheat close-ups (all diseased)
    bangladesh                                      Bangladesh healthy ORIGINALS (Mendeley 5gc7hwydwg), split
                                                    60/20/20 by near-duplicate group (`bangladesh_split`)
    mendeley                                        Mendeley Wheat Leaf (Ethiopia): NOT independent (Phase 7)
    jic                                             JIC set: second use (single independent use was Phase 7)

Usage:
    python -m src.mobile.field_records --sets plantseg_train plantseg_val bangladesh [--debug]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

GROUPS = ("rust", "necrotic", "mildew")
STAGE_A = ("leaf_share", "region_in_leaf", "prob_mean", "prob_p90", "severity", "log_severity", "spread",
           "green_share", "yellow_share", "sat_mean", "val_mean")
SPLIT_SHARES = (("train", 0.6), ("val", 0.2), ("test", 0.2))


# ----------------------------------------------------------------------------- Bangladesh split (pure)

def bangladesh_split(names: list[str], dup_groups: list[list[int]]) -> dict[str, str]:
    """train / val / test by group: near-duplicates share their group's split; a group's split comes from the
    SHA-256 of its first (sorted) name, so it does not depend on the order or on other photos."""
    rep = {i: i for i in range(len(names))}
    for g in dup_groups:
        for i in g:
            rep[i] = min(g, key=lambda k: names[k])
    out = {}
    for i, n in enumerate(names):
        u = int(hashlib.sha256(f"bangladesh-split/{names[rep[i]]}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        acc = 0.0
        for split, share in SPLIT_SHARES:
            acc += share
            if u <= acc:
                out[n] = split
                break
        else:
            out[n] = SPLIT_SHARES[-1][0]
    return out


def near_duplicate_groups(paths: list[Path]) -> tuple[list[list[int]], list[tuple]]:
    from PIL import Image

    from src.data.near_duplicates import dhash, find_pairs, groups, thumbnail

    hashes, thumbs = [], []
    for p in paths:
        im = Image.open(p)
        hashes.append(dhash(im))
        thumbs.append(thumbnail(im))
    pairs = find_pairs(np.stack(hashes), np.stack(thumbs))
    return groups(len(paths), pairs), pairs


# ----------------------------------------------------------------------------- Stage A features (pure)

def stage_a_features(image: np.ndarray, leaf: np.ndarray, region: np.ndarray, prob_small: np.ndarray,
                     severity: float | None, spread: float, policy: dict) -> dict[str, float]:
    """Features of one leaf for the "credible disease present?" check (all already computed by the pipeline,
    plus HSV shares inside the leaf with the pipeline's own green and yellow ranges)."""
    import cv2

    n = int(leaf.sum())
    small_leaf = cv2.resize(leaf.astype(np.uint8), prob_small.shape[::-1], interpolation=cv2.INTER_NEAREST).astype(bool)
    probs = prob_small[small_leaf] if small_leaf.any() else np.zeros(1)
    hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)[leaf] if n else np.zeros((1, 3), np.uint8)
    (glo, ghi), (ylo, yhi) = policy["green_hsv"], policy["yellow_hsv"]
    inr = lambda lo, hi: np.all((hsv >= np.array(lo)) & (hsv <= np.array(hi)), axis=1)
    sev = float(severity) if severity is not None and np.isfinite(severity) else 0.0
    return {"leaf_share": float(leaf.mean()), "region_in_leaf": float((region & leaf).sum() / n) if n else 0.0,
            "prob_mean": float(probs.mean()), "prob_p90": float(np.quantile(probs, 0.9)),
            "severity": sev, "log_severity": float(np.log1p(sev)), "spread": float(spread) if np.isfinite(spread) else 0.0,
            "green_share": float(inr(glo, ghi).mean()), "yellow_share": float(inr(ylo, yhi).mean()),
            "sat_mean": float(hsv[:, 1].mean() / 255), "val_mean": float(hsv[:, 2].mean() / 255)}


def segformer_probs(session, image: np.ndarray, image_size: int) -> np.ndarray:
    """Infected-region probability at the model's resolution without padding (same pass as `segformer_region`)."""
    from src.data.severity_transforms import build_transform

    out = build_transform(image_size, train=False)(image=image, masks=[np.ones(image.shape[:2], np.uint8)])
    logits = session.run(None, {"image": out["image"].numpy()[None].astype(np.float32)})[0][0]
    e = np.exp(logits - logits.max(axis=0, keepdims=True))
    prob = e[1] / e.sum(axis=0)
    ys, xs = np.nonzero(np.asarray(out["masks"][0]) > 0)
    return prob[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


# ----------------------------------------------------------------------------- records

def photo_record(runner, image: np.ndarray, groups: list[str], policy: dict) -> dict:
    from src.mobile import tap_jitter as tj
    from src.severity import refinement as rf
    from src.uncertainty import colour_cast as cc

    st = runner.prepare(image)
    prob_small = segformer_probs(runner.pipe.region_session, st["image"], runner.config["image"]["size"])
    tap = st["click"]
    leaves = [runner.leaf(st, p) for p in tj.consensus_points(tap, st["image"].shape)]
    vote = tj.majority(leaves)
    rec = {"shape": list(st["image"].shape[:2]), "failed": st["failed"], "features": st["features"],
           "cast": cc.features(st["image"]), "click": list(tap), "disagreement": tj.disagreement(leaves, vote),
           "leaf_share_single": float(leaves[0].mean()), "groups": {}}
    disease_of = {"rust": "wheat stripe rust", "necrotic": "wheat septoria blotch", "mildew": "wheat powdery mildew"}
    for g in groups:
        sev, spread = runner.severity(st, vote, disease_of[g]) if vote.any() else (None, float("nan"))
        rec["groups"][g] = {"severity": sev, "spread": spread,
                            "stage_a": stage_a_features(st["image"], vote, st["region"], prob_small, sev, spread, policy)}
    assert all(rf.DISEASE_GROUPS[d] == g for g, d in disease_of.items())
    return rec


def entries_for(set_name: str, config: dict) -> list[dict]:
    """name, path, label, (split) of every photo of one set."""
    import yaml

    from src.corruptions.cache import split_entries
    from src.external.phase7 import list_mendeley
    from src.severity.phase5_v2 import healthy_entries

    if set_name.startswith("plantseg_"):
        return [{"name": e["name"], "path": e["image_path"], "label": e["disease"], "split": set_name.split("_")[1]}
                for e in split_entries(config, set_name.split("_")[1])]
    if set_name == "bangladesh":
        root = Path("data/raw/bangladesh_wheat/extracted")
        paths = healthy_entries(root, ["original", "healthy"])
        names = [p.relative_to(root).as_posix() for p in paths]
        dup, _ = near_duplicate_groups(paths)
        split = bangladesh_split(names, dup)
        return [{"name": n, "path": str(p), "label": "healthy", "split": split[n]} for n, p in zip(names, paths)]
    exp = yaml.safe_load(Path({"mendeley": "configs/experiments/phase7_mendeley_final.yaml",
                               "jic": "configs/experiments/phase7_jic.yaml"}[set_name]).read_text(encoding="utf-8"))
    entries, _ = list_mendeley(Path(exp["mendeley"]["dir"]), exp["mendeley"]["classes"])
    return [{"name": e["name"], "path": e["path"], "label": e["label"], "split": "external"} for e in entries]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--sets", nargs="+", required=True)
    parser.add_argument("--debug", action="store_true", help="3 photos per set; outputs only in the experiment folder")
    parser.add_argument("--resume", default=None)
    parser.add_argument("--threads", type=int, default=4, help="onnxruntime threads (fewer saves memory)")
    args = parser.parse_args()

    from PIL import Image

    from src.external.phase7 import cap_long_side
    from src.mobile.pipeline_ref import load_policy
    from src.mobile.tap_jitter import TapRunner
    from src.severity import refinement as rf
    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir

    config = load_config(args.config)
    policy = load_policy() | {k: v for k, v in json.loads(Path("app/web/policy.json").read_text(encoding="utf-8")).items()
                              if k in ("green_hsv", "yellow_hsv")}
    runner = TapRunner(config, load_policy(), threads=args.threads)
    exp = Path(args.resume) if args.resume else create_experiment_dir("field_records" + ("_debug" if args.debug else ""), args.config)
    for s in args.sets:
        entries = entries_for(s, config)
        if args.debug:
            entries = entries[:3]
        out = exp / f"records_{s}.jsonl"
        done = {json.loads(l)["name"] for l in out.read_text(encoding="utf-8").splitlines()} if out.exists() else set()
        for k, e in enumerate(entries, 1):
            if e["name"] in done:
                continue
            image = cap_long_side(np.array(Image.open(e["path"]).convert("RGB")), 2048)
            groups = list(GROUPS) if e["label"] == "healthy" else [rf.DISEASE_GROUPS[e["label"]]]
            rec = {"set": s, "name": e["name"], "label": e["label"], "split": e["split"]} | photo_record(runner, image, groups, policy)
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            if k % 10 == 0 or args.debug:
                print(f"[{s}] {k}/{len(entries)}", flush=True)
    print(f"wrote {exp}")


if __name__ == "__main__":
    main()
