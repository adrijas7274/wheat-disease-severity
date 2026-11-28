"""Phase 10 Part B (POST HOC): colour-cast detector for the quality gate (retake, never correct).

The Phase 6 `cast` feature (largest channel-mean log-ratio) cannot see casts on leaf photos: green leaves are
strongly channel-imbalanced by themselves (even level-5 casts stay inside the clean range on validation). This
detector uses colour statistics that a white-balance error shifts in the same direction everywhere in the photo:

    mean       log(R/G), log(B/G) of the channel means
    bright     the same for the brightest 5% of pixels (white-patch idea)
    edge       the same for the mean absolute gradients (gray-edge idea: edges are on average achromatic)
    pixel      5th / 50th / 95th percentiles of per-pixel log(R/G) and log(B/G)

all in linear light on the gate's 512 px photo, ignoring clipped and very dark pixels. A small standardised
MLP (`fit`; one hidden layer of 16, chosen on train by grouped CV) gives the probability of a cast; the photo is sent back when it exceeds a threshold.
`features` has a JavaScript twin in app/web/js/pipeline.js (`castFeatures`).
"""

from __future__ import annotations

import numpy as np

from src.uncertainty import quality_gate as qg

NAMES = ("mean_rg", "mean_bg", "bright_rg", "bright_bg", "edge_rg", "edge_bg",
         "p05_rg", "p50_rg", "p95_rg", "p05_bg", "p50_bg", "p95_bg")
EPS = 1e-4
DARK, CLIP = 0.02, 0.98     # linear-light bounds of the pixels used


def _small(image: np.ndarray) -> np.ndarray:
    """The gate's photo: long side LONG_SIDE (INTER_AREA), as float linear light."""
    import cv2

    h, w = image.shape[:2]
    s = min(1.0, qg.LONG_SIDE / max(h, w))
    small = cv2.resize(image, (max(1, round(w * s)), max(1, round(h * s))), interpolation=cv2.INTER_AREA) if s < 1 else image
    return np.power(small.astype(np.float32) / 255.0, qg.GAMMA)


def features(image: np.ndarray) -> dict[str, float]:
    """Colour statistics of one RGB uint8 photo (see the module docstring)."""
    lin = _small(image)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    ok = (lin.max(axis=2) < CLIP) & (lin.max(axis=2) > DARK)
    if ok.sum() < 100:
        ok = np.ones_like(ok)
    lr = np.log((r + EPS) / (g + EPS))[ok]
    lb = np.log((b + EPS) / (g + EPS))[ok]
    luma = (0.2126 * r + 0.7152 * g + 0.0722 * b)[ok]
    top = luma >= np.quantile(luma, 0.95)
    rr, gg, bb = r[ok], g[ok], b[ok]

    def ratio(x: np.ndarray, y: np.ndarray) -> float:
        return float(np.log((x.mean() + EPS) / (y.mean() + EPS)))

    def grad(c: np.ndarray) -> np.ndarray:
        gx = np.abs(np.diff(c, axis=1))[:-1, :]
        gy = np.abs(np.diff(c, axis=0))[:, :-1]
        return gx + gy

    gr, gg_, gb = grad(r), grad(g), grad(b)
    q_r, q_b = np.quantile(lr, [0.05, 0.5, 0.95]), np.quantile(lb, [0.05, 0.5, 0.95])
    vals = [ratio(rr, gg), ratio(bb, gg), ratio(rr[top], gg[top]), ratio(bb[top], gg[top]),
            ratio(gr, gg_), ratio(gb, gg_), *q_r, *q_b]
    return dict(zip(NAMES, map(float, vals)))


def vector(feats: dict[str, float]) -> np.ndarray:
    return np.array([feats[n] for n in NAMES], dtype=float)


HIDDEN = 16
ALPHA = 1e-2   # chosen with the model by mean out-of-fold catch on TRAIN (exploration logged 2026-11-25)


def make_model(seed: int = 42):
    from sklearn.neural_network import MLPClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), MLPClassifier((HIDDEN,), alpha=ALPHA, max_iter=3000, random_state=seed))


def fit(x: np.ndarray, y: np.ndarray, groups: np.ndarray, folds: int = 5, seed: int = 42):
    """Standardised MLP (one hidden ReLU layer). Returns (model, out-of-fold probabilities by grouped CV)."""
    from sklearn.model_selection import GroupKFold

    oof = np.zeros(len(y))
    for tr, te in GroupKFold(n_splits=folds).split(x, y, groups):
        oof[te] = make_model(seed).fit(x[tr], y[tr]).predict_proba(x[te])[:, 1]
    return make_model(seed).fit(x, y), oof


def export(model) -> dict:
    """Weights for the app: h = relu(W1 z + b1), p = sigmoid(w2 h + b2), z = (x - mean) / scale."""
    sc, mlp = model.named_steps["standardscaler"], model.named_steps["mlpclassifier"]
    return {"names": list(NAMES), "mean": sc.mean_.tolist(), "scale": sc.scale_.tolist(),
            "w1": mlp.coefs_[0].T.tolist(), "b1": mlp.intercepts_[0].tolist(),
            "w2": mlp.coefs_[1][:, 0].tolist(), "b2": float(mlp.intercepts_[1][0])}


def probability(feats: dict[str, float], weights: dict) -> float:
    """Same formula as the app (no sklearn needed)."""
    z = (vector(feats) - np.array(weights["mean"])) / np.array(weights["scale"])
    h = np.maximum(0.0, np.array(weights["w1"]) @ z + np.array(weights["b1"]))
    return float(1.0 / (1.0 + np.exp(-(float(np.dot(weights["w2"], h)) + weights["b2"]))))
