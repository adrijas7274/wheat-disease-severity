"""Phase 10 Part A (post hoc): screenshots of the three-level result card in the built app.

Runs real photos through the app (app/www served on 127.0.0.1:8080 by `npm run serve`) and saves the result
screen of each to report/figures/app/three_level/, with the card text, so every tier the photos produce is shown.
The photos are the demo examples and degraded copies of them made with the Phase 4 corruptions (not test images).

Usage (repository root): python app/parity/ui_three_level.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8080/"
OUT = Path("report/figures/app/three_level")
EX = Path("demo/examples")
# (file, disease tile key, tap x, tap y as a share of the photo, corruption or None)
CASES = [  # chosen after trying the examples so that every card state appears once (see experiments/LOG.md)
    ("wheat_stripe_rust_1.jpg", "d_stripe_rust", 0.7, 0.5, None),                 # reliable, medium: contact KVK + panel
    ("wheat_leaf_rust_1.jpg", "d_leaf_rust", 0.5, 0.5, None),                     # reliable, low: monitor
    ("wheat_stripe_rust_1.jpg", "d_stripe_rust", 0.5, 0.5, None),                 # provisional: scan more leaves
    ("wheat_septoria_blotch_1.jpg", "d_septoria", 0.5, 0.5, ("combined", 3)),     # unreliable: contact KVK, no number
    ("wheat_stripe_rust_1.jpg", "d_stripe_rust", 0.5, 0.5, ("gaussian_blur", 4)), # gate: retake in natural light
    ("wheat_stripe_rust_1.jpg", "d_stripe_rust", 0.5, 0.5, ("colour_cast", 4)),   # known gap: colour cast passes as 0% (Part B)
]


def photo_for(case, tmp: Path) -> Path:
    name, _, _, _, corr = case
    if corr is None:
        return EX / name
    from src.corruptions.cache import condition_image
    img = np.array(Image.open(EX / name).convert("RGB"))
    out = tmp / f"{Path(name).stem}_{corr[0]}_{corr[1]}.jpg"
    Image.fromarray(condition_image(img, corr, 42, name)).save(out, quality=95)
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in (f for f in OUT.glob("*.png") if not f.name.startswith("00_")):  # 00_ = the old final-v1 card, kept
        old.unlink()
    report = []
    tmp = Path(tempfile.mkdtemp())
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(**p.devices["Pixel 5"], locale="en-IN")
        page = ctx.new_page()
        logs = []
        page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
        page.goto(URL)
        page.wait_for_selector("#loading", state="hidden", timeout=180_000)
        page.wait_for_selector("#s-lang:not([hidden])")
        page.click(".langTile[lang='en']")
        page.click("#howtoDone")
        page.wait_for_selector("#s-home:not([hidden])")
        for k, case in enumerate(CASES, 1):
            photo = photo_for(case, tmp)
            page.set_input_files("#gallery", str(photo))
            page.wait_for_selector("#s-disease:not([hidden]), #s-result:not([hidden])", timeout=180_000)
            page.wait_for_timeout(4000)  # the gate result (stage 1) can switch straight to "retake"
            if page.is_visible("#s-disease"):
                page.click(f"#diseases .choice[data-key='{case[1]}']")
                page.wait_for_selector("#s-tap:not([hidden])")
                page.wait_for_timeout(1000)  # let the screen animation finish: a box measured mid-animation moved the tap by ~4 px
                box = page.locator("#photo").bounding_box()
                page.mouse.click(box["x"] + case[2] * box["width"], box["y"] + case[3] * box["height"])
            page.wait_for_selector("#s-result:not([hidden])", timeout=180_000)
            page.wait_for_timeout(1400)
            tier = page.inner_text("#tierBadge") if page.is_visible("#tierBadge") else "retake"
            label = f"{k:02d}_{Path(case[0]).stem}{'_' + case[4][0] + str(case[4][1]) if case[4] else ''}"
            page.screenshot(path=OUT / f"{label}.png", full_page=True)
            row = {"case": label, "tier": tier, "last": page.evaluate("globalThis.__wheatLast || null"), "card": page.inner_text("#card"),
                   "panel_shown": page.is_visible("#advice")}
            if row["panel_shown"]:
                page.click("#advice summary")
                page.wait_for_timeout(300)
                page.screenshot(path=OUT / f"{label}_panel_open.png", full_page=True)
                row["panel_text"] = page.inner_text("#advice")[:400]
            report.append(row)
            page.click("#again")
            page.wait_for_selector("#s-home:not([hidden])")
        report.append({"errors": logs})
        browser.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    main()
