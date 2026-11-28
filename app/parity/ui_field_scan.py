"""Phase 10 Part C (post hoc): screenshots of the field-scan flow in the built app.

Adds a field, runs one field scan (leaves = the stripe-rust demo example tapped at different points, and mildly
degraded copies of it, NOT test images), finishes it, moves that scan 7 days back in the phone's storage so the
change-since-last-scan line can be shown, runs a second scan and saves screenshots to report/figures/app/field_scan/.
This is a UI walk-through, not an evaluation.

Usage (repository root, with `npm run serve` running in app/): python app/parity/ui_field_scan.py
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
OUT = Path("report/figures/app/field_scan")
EX = Path("demo/examples/wheat_stripe_rust_1.jpg")
# (tap x, tap y as a share of the photo, corruption or None); scan 1 then scan 2
SCAN1 = [(0.7, 0.5, None), (0.5, 0.5, None), (0.62, 0.45, ("jpeg", 1)), (0.55, 0.6, ("sensor_noise", 1)),
         (0.66, 0.55, ("motion_blur", 1)), (0.6, 0.5, ("jpeg", 2)), (0.52, 0.42, None), (0.7, 0.6, ("sensor_noise", 2)),
         (0.58, 0.52, ("jpeg", 3)), (0.64, 0.48, None)]
SCAN2 = [(0.7, 0.5, None), (0.72, 0.52, ("jpeg", 1)), (0.68, 0.47, None), (0.7, 0.55, ("sensor_noise", 1)),
         (0.73, 0.5, None), (0.69, 0.53, ("jpeg", 2)), (0.71, 0.49, None), (0.7, 0.51, ("jpeg", 1)),
         (0.72, 0.48, None), (0.68, 0.52, None)]


def photo(corr, tmp: Path, k: int) -> Path:
    if corr is None:
        return EX
    from src.corruptions.cache import condition_image
    out = tmp / f"leaf_{k}_{corr[0]}{corr[1]}.jpg"
    Image.fromarray(condition_image(np.array(Image.open(EX).convert("RGB")), corr, 42, EX.name)).save(out, quality=95)
    return out


def leaf(page, path: Path, tap, first: bool) -> dict:
    """One leaf from the home screen (first) or from the field box's "Next leaf" button."""
    if first:
        page.set_input_files("#gallery", str(path))
    else:           # live camera is turned off in this test, so "Next leaf" opens the phone's camera picker
        with page.expect_file_chooser() as fc:
            page.click("#fxNext")
        fc.value.set_files(str(path))
    page.wait_for_selector("#s-disease:not([hidden]), #s-tap:not([hidden]), #s-result:not([hidden])", timeout=180_000)
    page.wait_for_timeout(4000)
    if page.is_visible("#s-disease"):
        page.click("#diseases .choice[data-key='d_stripe_rust']")
    if page.is_visible("#s-tap"):
        page.wait_for_timeout(1000)
        box = page.locator("#photo").bounding_box()
        page.mouse.click(box["x"] + tap[0] * box["width"], box["y"] + tap[1] * box["height"])
    try:
        page.wait_for_selector("#s-result:not([hidden])", timeout=120_000)
    except Exception:
        page.screenshot(path=OUT / "debug_stuck.png", full_page=True)
        vis = page.evaluate("[...document.querySelectorAll('section.screen')].filter(s => !s.hidden).map(s => s.id)")
        raise RuntimeError(f"no result; visible screens {vis}; diag {page.evaluate('JSON.stringify(globalThis.__wheatLast||null)')}")
    page.wait_for_timeout(1000)
    return {"tier": page.inner_text("#tierBadge") if page.is_visible("#tierBadge") else "retake",
            "field": page.inner_text("#fieldBox"), "next": page.is_visible("#fxNext")}


def scan(page, cases, tmp: Path, tag: str) -> list[dict]:
    page.click("#fdStart")
    page.wait_for_selector("#fieldBanner:not([hidden])")
    page.screenshot(path=OUT / f"{tag}_0_home_banner.png", full_page=True)
    rows = []
    for k, (x, y, corr) in enumerate(cases, 1):
        rows.append(leaf(page, photo(corr, tmp, k), (x, y), k == 1))
        page.locator("#fieldBox").screenshot(path=OUT / f"{tag}_{k:02d}_field_box.png")
        if not rows[-1]["next"]:
            break
    page.screenshot(path=OUT / f"{tag}_result_last_leaf.png", full_page=True)
    page.click("#fxFinish")
    page.wait_for_selector("#s-field:not([hidden])")
    page.screenshot(path=OUT / f"{tag}_field_history.png", full_page=True)
    return rows


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.png"):
        old.unlink()
    tmp = Path(tempfile.mkdtemp())
    report = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(**p.devices["Pixel 5"], locale="en-IN")
        # headless Chromium's fake camera fails late and the app's fallback then leaves the photo screens;
        # turn the live camera off so "Next leaf" takes the phone-camera (file input) route
        ctx.add_init_script("if (navigator.mediaDevices) navigator.mediaDevices.getUserMedia = undefined;")
        page = ctx.new_page()
        logs = []
        page.on("pageerror", lambda e: logs.append(f"pageerror: {e}"))
        page.on("console", lambda m: logs.append(f"console {m.type}: {m.text}") if m.type == "error" else None)
        page.goto(URL)
        page.wait_for_selector("#loading", state="hidden", timeout=180_000)
        page.wait_for_selector("#s-lang:not([hidden])")
        page.click(".langTile[lang='en']")
        page.click("#howtoDone")
        page.wait_for_selector("#s-home:not([hidden])")
        page.screenshot(path=OUT / "00_home.png", full_page=True)
        page.click("#fieldsBtn")
        page.fill("#ffName", "North plot")
        page.fill("#ffVariety", "HD 2967")
        page.fill("#ffSowing", "2026-11-10")
        page.click("#fieldForm button[type=submit]")
        page.screenshot(path=OUT / "01_fields.png", full_page=True)
        page.click(".fieldItem")
        page.wait_for_selector("#s-field:not([hidden])")
        report["scan1"] = scan(page, SCAN1, tmp, "02_scan1")
        # move the first scan 7 days back so the second scan can show change since the last scan
        page.evaluate("""() => { const k = 'wheat-app-fields'; const f = JSON.parse(localStorage.getItem(k));
                                 f[0].scans[0].t -= 7 * 86400000; localStorage.setItem(k, JSON.stringify(f)); }""")
        report["scan2"] = scan(page, SCAN2, tmp, "03_scan2")
        report["history"] = page.inner_text("#s-field")
        page.click("#langBtn")
        page.click(".langTile[lang='hi']")
        page.wait_for_timeout(500)
        page.screenshot(path=OUT / "04_field_history_hindi.png", full_page=True)
        report["errors"] = logs
        browser.close()
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))
    main()
