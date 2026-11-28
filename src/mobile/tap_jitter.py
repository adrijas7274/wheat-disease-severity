"""Phase 10 Part A2 (POST HOC): tap jitter and multi-point tap consensus, on the app's mobile pipeline.

The app asks the farmer to tap the leaf; the leaf finder (EfficientSAM-Ti INT8 + the frozen `min_area` rule) is
prompted with that one point. Part A showed a 5 px change of the tap can change the result. This module writes,
per image of one split, the records needed to measure that and to evaluate the fix:

    auto tap      the automatic click (deepest point of the largest predicted region, Phase 4 rule, here from
                  the mobile SegFormer INT8 region at its output resolution)
    user taps     N_USER taps drawn uniformly in a disc of radius USER_RADIUS x the photo's short side around the
                  auto tap (seeded by image name), i.e. simulated farmers aiming at the same spot
    single        the current app: one decoder call at the tap
    consensus     the fix: the tap plus 4 points at CONSENSUS_RADIUS x short side (right, down, left, up); each
                  point's leaf by the frozen rule; pixel-wise majority vote (>= 3 of 5); disagreement
                  D = 1 - mean IoU of the 5 leaves with the majority leaf

Severity and the photometric spread use the same colour rule and views as final-v1, for both leaves.
Images are capped to 2048 px as in the app. Evaluation of the records: src.mobile.tap_consensus.

Usage:
    python -m src.mobile.tap_jitter --split val [--debug]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np

N_USER = 5
USER_RADIUS = 0.03          # of the short side; about +/- 1.5 mm on a 5 cm wide leaf photo filling the frame
CONSENSUS_RADIUS = 0.02     # of the short side
CONSENSUS_DIRS = ((1, 0), (0, 1), (-1, 0), (0, -1))


# ----------------------------------------------------------------------------- pure helpers

def clip_point(p: tuple[float, float], shape: tuple[int, ...]) -> tuple[int, int]:
    h, w = shape[:2]
    return int(min(w - 1, max(0, round(p[0])))), int(min(h - 1, max(0, round(p[1]))))


def user_taps(click: tuple[int, int], shape: tuple[int, ...], name: str, n: int = N_USER,
              radius: float = USER_RADIUS) -> list[tuple[int, int]]:
    """n taps uniform in a disc around the click (deterministic per image name)."""
    seed = int(hashlib.sha256(name.encode("utf-8")).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    r_px = radius * min(shape[:2])
    out = []
    for _ in range(n):
        r, a = r_px * np.sqrt(rng.random()), 2 * np.pi * rng.random()
        out.append(clip_point((click[0] + r * np.cos(a), click[1] + r * np.sin(a)), shape))
    return out


def consensus_points(tap: tuple[int, int], shape: tuple[int, ...], radius: float = CONSENSUS_RADIUS) -> list[tuple[int, int]]:
    """The tap first, then the 4 offset points (clipped to the photo)."""
    d = radius * min(shape[:2])
    return [tuple(tap)] + [clip_point((tap[0] + dx * d, tap[1] + dy * d), shape) for dx, dy in CONSENSUS_DIRS]


def majority(masks: list[np.ndarray]) -> np.ndarray:
    """Pixel-wise majority vote (strictly more than half)."""
    return np.sum(np.stack(masks), axis=0) * 2 > len(masks)


def iou(a: np.ndarray, b: np.ndarray) -> float:
    u = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / u) if u else 1.0


def disagreement(masks: list[np.ndarray], vote: np.ndarray) -> float:
    """1 - mean IoU of each point's leaf with the majority leaf (0 = all identical)."""
    return float(1.0 - np.mean([iou(m, vote) for m in masks]))


# ----------------------------------------------------------------------------- pipeline pieces

class TapRunner:
    """Mobile pipeline pieces with per-image caching of the region and the encoder output."""

    def __init__(self, config: dict, policy: dict, threads: int = 4):
        from src.mobile.pipeline_ref import MobilePipeline

        self.config, self.policy = config, policy
        self.pipe = MobilePipeline(config, policy, threads=threads)

    def prepare(self, image: np.ndarray) -> dict:
        from src.external.phase7 import cap_long_side
        from src.mobile.pipeline_ref import segformer_region
        from src.severity.auto_click import click_from_region
        from src.uncertainty import quality_gate as qg

        image = cap_long_side(image, self.policy["max_long_side"])
        region, small = segformer_region(self.pipe.region_session, image, self.config["image"]["size"])
        feats = qg.features(image) | {"blockiness": qg.blockiness(image)}
        return {"image": image, "region": region, "click": click_from_region(small, image.shape),
                "features": feats, "failed": qg.failed_checks(feats, self.policy["gate_ranges"]),
                "emb": self.pipe.leaf_model.embed(image), "cache": {}}

    def leaf(self, st: dict, point: tuple[int, int]) -> np.ndarray:
        from src.severity.leaf_mask import select_leaf

        if point not in st["cache"]:
            masks, scores = self.pipe.leaf_model.candidates(st["emb"], point)
            sam = self.config["sam2"]
            st["cache"][point] = masks[select_leaf(masks, scores, point, sam["leaf_rule"], sam["leaf_min_area_share"])]
        return st["cache"][point]

    def severity(self, st: dict, leaf: np.ndarray, disease: str) -> tuple[float | None, float]:
        from src.severity import refinement as rf
        from src.uncertainty import scores as sc

        group = rf.DISEASE_GROUPS[disease]
        thr = self.policy["colour_thresholds"][group]
        image, region = st["image"], st["region"]

        def sev(picture: np.ndarray) -> float:
            return rf.severity_pct(rf.refine_c1(region & leaf, picture, group, thr), leaf)

        s = sev(image)
        spread = sc.spread([s] + [sev(v) for v in sc.photometric_views(image)])
        return (float(s) if np.isfinite(s) else None), float(spread)

    def tap_record(self, st: dict, tap: tuple[int, int], disease: str) -> dict:
        single = self.leaf(st, tap)
        pts = consensus_points(tap, st["image"].shape)
        leaves = [self.leaf(st, p) for p in pts]
        vote = majority(leaves)
        s1, u1 = self.severity(st, single, disease)
        sc_, uc = self.severity(st, vote, disease) if vote.any() else (None, float("nan"))
        return {"tap": list(tap), "single": {"severity": s1, "spread": u1, "leaf_share": float(single.mean())},
                "consensus": {"severity": sc_, "spread": uc, "leaf_share": float(vote.mean()),
                              "disagreement": disagreement(leaves, vote)}}


def image_record(runner: TapRunner, image: np.ndarray, name: str, disease: str) -> dict:
    st = runner.prepare(image)
    t0 = time.perf_counter()
    auto = runner.tap_record(st, st["click"], disease)
    users = [runner.tap_record(st, t, disease) for t in user_taps(st["click"], st["image"].shape, name)]
    return {"name": name, "disease": disease, "shape": list(st["image"].shape[:2]), "failed": st["failed"],
            "auto": auto, "users": users, "seconds_taps": time.perf_counter() - t0}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/config.yaml")
    parser.add_argument("--split", required=True, choices=["val", "test"])
    parser.add_argument("--debug", action="store_true", help="3 images, outputs only in the experiment folder")
    parser.add_argument("--resume", default=None)
    args = parser.parse_args()

    from PIL import Image

    from src.corruptions.cache import split_entries
    from src.mobile.pipeline_ref import load_policy
    from src.utils.config import load_config
    from src.utils.experiment import create_experiment_dir

    config = load_config(args.config)
    runner = TapRunner(config, load_policy())
    entries = split_entries(config, args.split)
    if args.debug:
        entries = entries[:3]
    exp = Path(args.resume) if args.resume else create_experiment_dir(f"tap_jitter_{args.split}" + ("_debug" if args.debug else ""), args.config)
    out = exp / "records.jsonl"
    done = {json.loads(l)["name"] for l in out.read_text(encoding="utf-8").splitlines()} if out.exists() else set()
    for k, e in enumerate(entries, 1):
        if e["name"] in done:
            continue
        rec = image_record(runner, np.array(Image.open(e["image_path"]).convert("RGB")), e["name"], e["disease"])
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"[{args.split}] {k}/{len(entries)} {e['name'][:50]} {rec['seconds_taps']:.1f}s", flush=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
