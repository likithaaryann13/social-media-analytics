from __future__ import annotations

import base64
import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from flask import Flask, jsonify, render_template, request

app = Flask(__name__)


def extract_username(raw_input: str) -> str:
    """Extract a clean X/Twitter username from a handle or profile URL."""
    text = (raw_input or "").strip()
    if not text:
        raise ValueError("Please enter a Twitter/X username or profile URL.")

    if text.startswith("@"):
        handle = text[1:].split("/")[0].split("?")[0].strip()
    elif text.startswith(("http://", "https://", "x.com/", "twitter.com/", "www.")):
        url = text if text.startswith(("http://", "https://")) else f"https://{text}"
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if not any(domain in host for domain in ("x.com", "twitter.com")):
            raise ValueError("URL must be a valid x.com or twitter.com profile link.")
        parts = [p for p in parsed.path.split("/") if p]
        if not parts:
            raise ValueError("Could not find a username in that URL.")
        handle = parts[0].lstrip("@")
    else:
        handle = text.split("/")[0].split("?")[0].strip()

    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
        raise ValueError(
            f"'{handle}' doesn't look like a valid X/Twitter username (1-15 letters, numbers, or underscores)."
        )
    return handle


def parse_compact_number(value: str) -> Optional[float]:
    if not value:
        return None
    cleaned = str(value).strip().replace(",", "").replace(" ", "")
    match = re.search(r"([+-]?\d+(?:\.\d+)?)\s*([KMBkmb%])?", cleaned)
    if not match:
        return None
    num = float(match.group(1))
    suffix = (match.group(2) or "").upper()
    if suffix == "K":
        num *= 1_000
    elif suffix == "M":
        num *= 1_000_000
    elif suffix == "B":
        num *= 1_000_000_000
    return num


# ---------- TweetHunter parser ----------
def _th_card(lines: List[str], label: str) -> Dict[str, Optional[str]]:
    label_low = label.lower()
    for i, line in enumerate(lines):
        if line.lower() == label_low or line.lower().startswith(label_low):
            value = None
            benchmark = None
            for j in range(i + 1, min(i + 4, len(lines))):
                cand = lines[j].strip()
                if not cand:
                    continue
                if value is None and re.search(r"\d", cand):
                    m = re.search(r"([0-9][0-9.,]*\s*[KMBkmb%]?)", cand)
                    if m:
                        value = m.group(1).replace(" ", "")
                        continue
                if value is not None and re.search(r"(below avg|above avg)", cand, re.I):
                    benchmark = cand
                    break
                if value is not None:
                    break
            if value:
                return {"value": value, "benchmark": benchmark}
    return {"value": None, "benchmark": None}


def _th_post(page_text: str, heading: str) -> Dict[str, Optional[str]]:
    pat = rf"{re.escape(heading)}\s*\n+(.*?)\n+([0-9.,]+[KMBkmb]?\s+engagements?)"
    m = re.search(pat, page_text, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return {
            "text": " ".join(m.group(1).strip().split()),
            "engagements": m.group(2).strip(),
        }
    return {"text": None, "engagements": None}


def parse_tweethunter_text(page_text: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    card_map = {
        "total_views": "Total Views",
        "avg_views": "Avg Views / Post",
        "median_views": "Median Views / Post",
        "avg_views_per_follower": "Avg Views / Followers",
        "total_engagements": "Total Engagements",
        "avg_engagements": "Avg Engagements / Post",
        "median_engagements": "Median Engagements / Post",
        "avg_engagements_per_follower": "Avg Engagements / Followers",
        "engagement_rate": "Engagement Rate",
    }
    out: Dict[str, Any] = {}
    found = 0
    for key, label in card_map.items():
        res = _th_card(lines, label)
        if res["value"]:
            found += 1
            out[key] = res["value"]
            out[f"{key}_num"] = parse_compact_number(res["value"])
            if res["benchmark"]:
                out[f"{key}_benchmark"] = res["benchmark"]

    top_post = _th_post(page_text, "TOP PERFORMING")
    low_post = _th_post(page_text, "LOWEST PERFORMING")
    if top_post["text"] or top_post["engagements"]:
        out["top_post"] = top_post
    if low_post["text"] or low_post["engagements"]:
        out["lowest_post"] = low_post
    out["_found_count"] = found
    return out


# ---------- SquidX parser ----------
def _sq_card(lines: List[str], label: str) -> Dict[str, Optional[str]]:
    label_low = label.lower()
    for i, line in enumerate(lines):
        if line.lower() == label_low:
            value = None
            subtitle = None
            for j in range(i + 1, min(i + 5, len(lines))):
                cand = lines[j].strip()
                if not cand:
                    continue
                if value is None and re.search(r"\d", cand):
                    value = cand
                    continue
                if value is not None and len(cand) > 3:
                    subtitle = cand
                    break
            if value:
                return {"value": value, "subtitle": subtitle}
    return {"value": None, "subtitle": None}


def _sq_formats(page_text: str) -> List[Dict[str, Any]]:
    formats = []
    for label in ("Text only", "With a link", "Image", "Video"):
        pat = rf"{re.escape(label)}\s+([0-9.,]+[KMBkmb]?\s*views)\s*[·•|-]\s*([0-9.]+%)"
        m = re.search(pat, page_text, flags=re.IGNORECASE)
        if m:
            views_str = m.group(1).strip()
            pct_str = m.group(2).strip()
            formats.append(
                {
                    "label": label,
                    "views": views_str,
                    "views_num": parse_compact_number(views_str) or 0,
                    "share": pct_str,
                    "share_num": parse_compact_number(pct_str) or 0,
                }
            )
    return formats


def parse_squidx_text(page_text: str) -> Dict[str, Any]:
    lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
    ppw = _sq_card(lines, "Posts per week")
    med = _sq_card(lines, "Median views")
    reach = _sq_card(lines, "Reach rate")
    gap = _sq_card(lines, "Longest gap")
    formats = _sq_formats(page_text)
    found = sum(1 for b in (ppw, med, reach, gap) if b["value"]) + (1 if formats else 0)
    return {
        "posts_per_week": ppw["value"],
        "posts_per_week_sub": ppw["subtitle"],
        "median_views": med["value"],
        "median_views_num": parse_compact_number(med["value"] or ""),
        "median_views_sub": med["subtitle"],
        "reach_rate": reach["value"],
        "reach_rate_sub": reach["subtitle"],
        "longest_gap": gap["value"],
        "longest_gap_sub": gap["subtitle"],
        "formats": formats,
        "weekly_posts": [],
        "views_per_post": [],
        "posting_heatmap": [],
        "daily_calendar": [],
        "_found_count": found,
    }


def _enrich_squidx_from_json(metrics: Dict[str, Any], payloads: List[Any]) -> None:
    def walk(obj: Any):
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = k.lower()
                if isinstance(v, list) and v and all(isinstance(x, (int, float)) for x in v):
                    if "view" in kl and not metrics["views_per_post"]:
                        metrics["views_per_post"] = [float(x) for x in v[-30:]]
                    elif "week" in kl and not metrics["weekly_posts"]:
                        metrics["weekly_posts"] = [float(x) for x in v[-8:]]
                elif isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    walk(item)

    for p in payloads:
        walk(p)


def _find_visible_input(page):
    selectors = [
        'input[placeholder*="username" i]',
        'input[placeholder*="handle" i]',
        'input[placeholder*="profile" i]',
        'input[placeholder*="twitter" i]',
        'input[placeholder*="x.com" i]',
        'input[placeholder*="@" i]',
        'input[type="text"]',
        'input[type="search"]',
        'input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])',
    ]
    for sel in selectors:
        loc = page.locator(sel)
        for i in range(min(loc.count(), 5)):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    return el
            except Exception:
                continue
    return None


def _save_debug(page, name: str, text: str) -> None:
    try:
        page.screenshot(path=f"debug_{name}.png", full_page=True)
        with open(f"debug_{name}.txt", "w", encoding="utf-8") as f:
            f.write(text)
    except Exception:
        pass



def _extract_squidx_dom_charts(page, metrics: Dict[str, Any]) -> None:
    """
    Extract SquidX's visual charts directly from the rendered DOM/SVG:
    - When they post (7x12 heatmap cell intensities)
    - Posts per week (bar heights scaled to card y-axis max)
    - Posts per day (xN labels in the 6-week calendar)
    - Views per post (last 30 bar heights scaled to median views)
    """
    try:
        dom_data = page.evaluate("""() => {
            const out = { calendar_counts: [], heatmap_grid: [], weekly_bars: [], views_bars: [] };

            const findCard = (heading) => {
                const hl = heading.toLowerCase();
                // 1) Exact leaf heading match, walk up to card container with content
                const leaves = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, p, span, div'))
                    .filter(el => el.children.length === 0 && (el.textContent || '').trim().toLowerCase() === hl);
                for (const leaf of leaves) {
                    let cur = leaf.parentElement;
                    for (let step = 0; step < 5 && cur; step++) {
                        const rect = cur.getBoundingClientRect();
                        if (rect.height >= 120 && (cur.querySelector('svg, canvas') || cur.querySelectorAll('div').length >= 12)) {
                            return cur;
                        }
                        cur = cur.parentElement;
                    }
                }
                // 2) Fallback: smallest container starting with heading text
                const candidates = Array.from(document.querySelectorAll('section, div'))
                    .filter(el => {
                        const t = (el.innerText || '').trim().toLowerCase();
                        return t.startsWith(hl) && t.length < 2200 && el.children.length > 0;
                    })
                    .sort((a, b) => (a.innerText || '').length - (b.innerText || '').length);
                return candidates[0] || null;
            };

            // 1. Posts per day (6-week calendar): read 'x3', 'x11', etc.
            const calCard = findCard('Posts per day');
            if (calCard) {
                const cells = Array.from(calCard.querySelectorAll('div'))
                    .filter(d => d.children.length >= 1 && d.children.length <= 3 && /^\s*\d{1,2}\b/.test(d.innerText || '') && (d.innerText || '').length < 24);
                const counts = [];
                for (const c of cells) {
                    const m = (c.innerText || '').match(/x(\d+)/i);
                    counts.push(m ? parseInt(m[1], 10) : 0);
                }
                if (counts.length >= 35) {
                    const slice = counts.slice(-42);
                    for (let w = 0; w < 6; w++) {
                        out.calendar_counts.push(slice.slice(w * 7, w * 7 + 7));
                    }
                }
            }

            // 2. When they post (7x12 heatmap): sample opacity/alpha/luminance of small square cells
            const hmCard = findCard('When they post');
            if (hmCard) {
                const squares = Array.from(hmCard.querySelectorAll('div, span')).filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.width >= 6 && r.width <= 34 && r.height >= 6 && r.height <= 34 && el.children.length === 0;
                });
                if (squares.length >= 84) {
                    const vals = squares.slice(0, 84).map(el => {
                        const cs = getComputedStyle(el);
                        const bg = cs.backgroundColor || '';
                        const nums = bg.match(/[\d.]+/g) || [];
                        if (nums.length >= 3) {
                            const r = Number(nums[0]), g = Number(nums[1]), b = Number(nums[2]);
                            const a = nums.length >= 4 ? Number(nums[3]) : 1;
                            // Higher red/brightness * alpha => higher intensity
                            const score = Math.max(r, g, b) * a;
                            return score;
                        }
                        return 0;
                    });
                    const maxVal = Math.max(...vals, 1);
                    const minVal = Math.min(...vals, 0);
                    const range = Math.max(1, maxVal - minVal);
                    const norm = vals.map(v => Math.round(((v - minVal) / range) * 5));
                    for (let d = 0; d < 7; d++) {
                        out.heatmap_grid.push(norm.slice(d * 12, d * 12 + 12));
                    }
                }
            }

            // Helper: extract bar heights from Recharts/SVG or flex bar divs
            const extractBars = (card) => {
                if (!card) return [];
                const rects = Array.from(card.querySelectorAll('svg rect'))
                    .map(r => r.getBoundingClientRect())
                    .filter(r => r.width >= 3 && r.width <= 60 && r.height >= 1 && r.height <= 420);
                if (rects.length >= 2) {
                    // Sort left to right
                    rects.sort((a, b) => a.left - b.left);
                    return rects.map(r => Number(r.height.toFixed(2)));
                }
                const divs = Array.from(card.querySelectorAll('div'))
                    .map(d => ({ el: d, r: d.getBoundingClientRect() }))
                    .filter(({ el, r }) => el.children.length === 0 && r.width >= 3 && r.width <= 48 && r.height >= 2 && r.height <= 320);
                if (divs.length >= 4) {
                    divs.sort((a, b) => a.r.left - b.r.left);
                    return divs.map(x => Number(x.r.height.toFixed(2)));
                }
                return [];
            };

            const wkCard = findCard('Posts per week');
            if (wkCard) {
                const raw = extractBars(wkCard);
                if (raw.length) out.weekly_bars = raw.slice(-8);
            }

            const vpCard = findCard('Views per post');
            if (vpCard) {
                const raw = extractBars(vpCard);
                if (raw.length) out.views_bars = raw.slice(-30);
            }

            return out;
        }""")

        if not metrics.get("daily_calendar") and dom_data.get("calendar_counts"):
            metrics["daily_calendar"] = dom_data["calendar_counts"]

        if not metrics.get("posting_heatmap") and dom_data.get("heatmap_grid"):
            metrics["posting_heatmap"] = dom_data["heatmap_grid"]

        if not metrics.get("weekly_posts") and dom_data.get("weekly_bars"):
            bars = dom_data["weekly_bars"]
            max_h = max(bars) or 1
            ppw = parse_compact_number(metrics.get("posts_per_week") or "") or 10
            scale = (ppw * 1.15) / max_h
            metrics["weekly_posts"] = [max(0, round(h * scale)) for h in bars]

        if not metrics.get("views_per_post") and dom_data.get("views_bars"):
            bars = dom_data["views_bars"]
            sorted_b = sorted(bars)
            med_h = sorted_b[len(sorted_b) // 2] or 1
            med_v = metrics.get("median_views_num") or 10000
            scale = med_v / med_h
            metrics["views_per_post"] = [max(0, round(h * scale)) for h in bars]
    except Exception as exc:
        print(f"[SquidX DOM chart extract warning] {exc}")



def _capture_squidx_card_screenshots(page, metrics: Dict[str, Any]) -> None:
    """
    Capture ONLY each individual SquidX graph card cleanly in full original color,
    strictly excluding all section headers ('Rhythm', 'Visibility') and sibling cards.
    """
    specs = [
        {
            "key": "when_they_post",
            "heading": "When they post",
            "must_include": ["mon", "sun"],
            "must_exclude": ["rhythm", "posts per week", "posts per day", "views per post", "what works, by format", "visibility"],
            "min_h": 180,
            "max_w": 680,
        },
        {
            "key": "posts_per_week",
            "heading": "Posts per week",
            "must_include": ["last 8 weeks"],
            "must_exclude": ["rhythm", "when they post", "posts per day", "views per post", "active in ", "median views"],
            "min_h": 180,
            "max_w": 680,
        },
        {
            "key": "posts_per_day",
            "heading": "Posts per day",
            "must_include": ["last 6 weeks", "mon", "sun"],
            "must_exclude": ["rhythm", "when they post", "posts per week", "views per post", "what works, by format", "visibility"],
            "min_h": 220,
            "max_w": 1150,
        },
        {
            "key": "views_per_post",
            "heading": "Views per post",
            "must_include": ["last 30 posts"],
            "must_exclude": ["visibility", "what works, by format", "when they post", "posts per week", "posts per day"],
            "min_h": 200,
            "max_w": 820,
        },
    ]
    images: Dict[str, str] = {}

    for spec in specs:
        key = spec["key"]
        heading = spec["heading"]
        try:
            found = page.evaluate("""(spec) => {
                const hl = spec.heading.toLowerCase();
                const mustInc = (spec.must_include || []).map(s => s.toLowerCase());
                const mustExc = (spec.must_exclude || []).map(s => s.toLowerCase());

                const leaves = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, p, span, div'))
                    .filter(el => el.children.length === 0 && (el.textContent || '').trim().toLowerCase() === hl);

                let best = null;
                let bestArea = Infinity;

                for (const leaf of leaves) {
                    let cur = leaf.parentElement;
                    for (let step = 0; step < 7 && cur; step++) {
                        const r = cur.getBoundingClientRect();
                        const txt = (cur.innerText || '').toLowerCase();
                        if (r.width >= 220 && r.width <= spec.max_w && r.height >= spec.min_h) {
                            const hasAllInc = mustInc.every(m => txt.includes(m));
                            const hasAnyExc = mustExc.some(m => txt.includes(m));
                            const hasContent = cur.querySelector('svg, canvas') !== null || cur.querySelectorAll('div').length >= 12;
                            if (hasAllInc && !hasAnyExc && hasContent) {
                                const area = r.width * r.height;
                                if (area < bestArea) {
                                    bestArea = area;
                                    best = cur;
                                }
                                break;
                            }
                        }
                        cur = cur.parentElement;
                    }
                }

                if (best) {
                    document.querySelectorAll(`[data-xmetrics-cap="${spec.key}"]`).forEach(el => el.removeAttribute('data-xmetrics-cap'));
                    best.setAttribute('data-xmetrics-cap', spec.key);
                    return true;
                }
                return false;
            }""", spec)

            if not found:
                print(f"[SquidX Capture] Could not tightly isolate card: {heading}")
                continue

            locator = page.locator(f'[data-xmetrics-cap="{key}"]').first
            locator.scroll_into_view_if_needed(timeout=5000)
            page.wait_for_timeout(400)
            box = locator.bounding_box()
            if box and box["width"] > 0 and box["height"] > 0:
                png_bytes = page.screenshot(
                    type="png",
                    clip={
                        "x": box["x"],
                        "y": box["y"],
                        "width": box["width"],
                        "height": box["height"],
                    },
                    timeout=10000,
                )
            else:
                png_bytes = locator.screenshot(type="png", timeout=10000)

            images[key] = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
            print(f"[SquidX Capture] Clean crop saved: {heading} ({int(box['width'])}x{int(box['height']) if box else 0})")
        except Exception as exc:
            print(f"[SquidX Capture warning] {heading}: {exc}")

    metrics["images"] = images

def _extract_profile_pic(page) -> Optional[str]:
    """Grab the X profile avatar URL from the loaded page and upgrade to 400x400 if possible."""
    try:
        src = page.evaluate("""() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            for (const img of imgs) {
                const s = img.getAttribute('src') || '';
                if (s.includes('pbs.twimg.com/profile_images') || s.includes('unavatar.io/')) {
                    return s;
                }
            }
            return null;
        }""")
        if src:
            return re.sub(r"_normal(?=\.\w+(\?.*)?$)", "_400x400", src)
    except Exception:
        pass
    return None


def _scrape_site(page, url: str, username: str, label: str, parser_fn, button_labels: List[str], timeout_ms: int = 45000):
    captured_json: List[Any] = []

    def on_response(resp):
        try:
            ct = resp.headers.get("content-type", "")
            if "application/json" in ct and resp.status == 200:
                captured_json.append(resp.json())
        except Exception:
            pass

    page.on("response", on_response)
    try:
        print(f"[{label}] Opening {url} for @{username}...")
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(2500)

        inp = _find_visible_input(page)
        if inp is None:
            _save_debug(page, label.lower(), page.inner_text("body"))
            raise RuntimeError(f"Could not find the input box on {label}. Saved debug_{label.lower()}.png")

        inp.click()
        inp.fill(username)

        clicked = False
        for text in button_labels:
            btn = page.locator(f'button:has-text("{text}")').first
            try:
                if btn.count() > 0 and btn.is_visible():
                    btn.click()
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            inp.press("Enter")

        print(f"[{label}] Waiting for results...")
        deadline = time.time() + (timeout_ms / 1000.0)
        parsed: Dict[str, Any] = {}
        last_text = ""

        while time.time() < deadline:
            page.wait_for_timeout(1500)
            last_text = page.inner_text("body")
            parsed = parser_fn(last_text)
            if parsed.get("_found_count", 0) >= 3:
                page.wait_for_timeout(1200)
                last_text = page.inner_text("body")
                parsed = parser_fn(last_text)
                break

        if parsed.get("_found_count", 0) == 0:
            _save_debug(page, label.lower(), last_text)
            snippet = " ".join(last_text.split())[:220]
            raise RuntimeError(
                f"{label} did not return metrics in time (saved debug_{label.lower()}.png & .txt). "
                f"Snapshot: {snippet}"
            )

        if label == "SquidX":
            _enrich_squidx_from_json(parsed, captured_json)
            _extract_squidx_dom_charts(page, parsed)
            _capture_squidx_card_screenshots(page, parsed)
            hm_len = len(parsed.get("posting_heatmap") or [])
            wk_len = len(parsed.get("weekly_posts") or [])
            cal_len = len(parsed.get("daily_calendar") or [])
            vp_len = len(parsed.get("views_per_post") or [])
            print(f"[SquidX Charts] heatmap={hm_len}/7, weekly={wk_len}/8, calendar={cal_len}/6, views={vp_len}/30")
            if min(hm_len, wk_len, cal_len, vp_len) == 0:
                _save_debug(page, "squidx_charts", last_text)
                try:
                    with open("debug_squidx.html", "w", encoding="utf-8") as hf:
                        hf.write(page.content())
                except Exception:
                    pass
                print("[SquidX Charts] Saved debug_squidx_charts.png, debug_squidx_charts.txt, and debug_squidx.html")

        print(f"[{label}] Parsed {parsed.get('_found_count')} items.")
        parsed.pop("_found_count", None)
        if label == "SquidX":
            missing = []
            imgs = parsed.get("images") or {}
            if not imgs.get("when_they_post") and not parsed.get("posting_heatmap"): missing.append("When they post")
            if not imgs.get("posts_per_week") and not parsed.get("weekly_posts"): missing.append("Posts per week")
            if not imgs.get("posts_per_day") and not parsed.get("daily_calendar"): missing.append("Posts per day")
            if not imgs.get("views_per_post") and not parsed.get("views_per_post"): missing.append("Views per post")
            if missing:
                parsed["_chart_warning"] = "Could not extract live DOM data for: " + ", ".join(missing) + ". Check debug_squidx_charts.png / debug_squidx.html."
        return parsed
    finally:
        page.remove_listener("response", on_response)


def fetch_both_live(username: str, want_th: bool = True, want_sq: bool = True, show_browser: bool = False) -> Dict[str, Any]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is not installed. Run: python -m pip install flask playwright && python -m playwright install chromium"
        ) from exc

    headless = not show_browser and os.getenv("HEADLESS", "1") != "0"
    result: Dict[str, Any] = {
        "username": username,
        "profile_url": f"https://x.com/{username}",
        "profile_pic": f"https://unavatar.io/x/{username}",
        "source_mode": "live",
        "tweethunter": None,
        "squidx": None,
        "errors": {},
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 900},
            device_scale_factor=2,
        )
        page = context.new_page()

        try:
            if want_th:
                try:
                    result["tweethunter"] = _scrape_site(
                        page,
                        "https://tweethunter.io/metrics-calculator",
                        username,
                        "TweetHunter",
                        parse_tweethunter_text,
                        ["Analyze Profile", "Analyze", "Calculate"],
                    )
                except Exception as exc:
                    print(f"[TweetHunter ERROR] {exc}")
                    result["errors"]["tweethunter"] = str(exc)

            if want_sq:
                try:
                    result["squidx"] = _scrape_site(
                        page,
                        "https://squidx.io/free-tools/x-profile-analytics",
                        username,
                        "SquidX",
                        parse_squidx_text,
                        ["Analyze", "Check", "Get", "Submit", "Go"],
                    )
                except Exception as exc:
                    print(f"[SquidX ERROR] {exc}")
                    result["errors"]["squidx"] = str(exc)
        finally:
            browser.close()

    return result


def build_demo_combined(username: str) -> Dict[str, Any]:
    seed = sum((idx + 1) * ord(ch) for idx, ch in enumerate(username.lower()))

    def fmt(n: float) -> str:
        if n >= 1_000_000:
            return f"{n / 1_000_000:.1f}M"
        if n >= 1_000:
            return f"{n / 1_000:.1f}K"
        return str(int(n))

    # TweetHunter demo
    total_views = 1_200_000 + ((seed * 45_000) % 9_500_000)
    avg_views = int(total_views / 5)
    median_views = int(avg_views * (0.74 + (seed % 20) / 100))
    eng_rate = round(0.9 + ((seed % 320) / 100.0), 2)
    total_eng = int(total_views * (eng_rate / 100.0))
    avg_eng = int(total_eng / 5)
    median_eng = int(avg_eng * 0.85)
    vpf = round(0.6 + ((seed % 450) / 100.0), 2)
    epf = round(vpf * (eng_rate / 100.0), 2)

    th = {
        "total_views": fmt(total_views),
        "total_views_num": total_views,
        "avg_views": fmt(avg_views),
        "avg_views_num": avg_views,
        "median_views": fmt(median_views),
        "median_views_num": median_views,
        "avg_views_per_follower": f"{vpf:.2f}%",
        "avg_views_per_follower_benchmark": "below avg" if vpf < 2.5 else "above avg",
        "total_engagements": fmt(total_eng),
        "total_engagements_num": total_eng,
        "avg_engagements": fmt(avg_eng),
        "avg_engagements_num": avg_eng,
        "median_engagements": fmt(median_eng),
        "median_engagements_num": median_eng,
        "avg_engagements_per_follower": f"{epf:.2f}%",
        "avg_engagements_per_follower_benchmark": "below avg" if epf < 0.1 else "above avg",
        "engagement_rate": f"{eng_rate:.2f}%",
        "engagement_rate_num": eng_rate,
        "engagement_rate_benchmark": "below avg" if eng_rate < 2.0 else "above avg",
        "top_post": {
            "text": f"Top sample post for @{username}.",
            "engagements": f"{fmt(avg_eng * 1.9)} engagements",
        },
        "lowest_post": {
            "text": f"Lowest sample post for @{username}.",
            "engagements": f"{fmt(max(400, avg_eng * 0.32))} engagements",
        },
    }

    # SquidX demo
    ppw = round(4.5 + ((seed % 320) / 10.0), 1)
    active_weeks = 2 + (seed % 7)
    sq_med = 12000 + ((seed * 3457) % 620000)
    best_v = int(sq_med * (2.6 + (seed % 25) / 10.0))
    reach_rate = round(0.4 + ((seed % 42) / 10.0), 1)
    followers = int(sq_med / (reach_rate / 100.0))
    gap_days = 1 + (seed % 6)
    last_hours = 2 + (seed % 20)

    weekly_posts = [0 if i < (8 - active_weeks) else max(1, int(ppw * (0.6 + ((seed + i * 7) % 70) / 100))) for i in range(8)]
    views_per_post = [max(500, int(sq_med * (0.28 + ((seed + i * 19) % 190) / 100))) for i in range(30)]
    views_per_post[seed % 30] = best_v
    heatmap = [[((seed + d * 13 + h * 7) % 6) if ((seed + d * 3 + h * 5) % 4 != 0) else 0 for h in range(12)] for d in range(7)]
    calendar = [[((seed + w * 11 + d * 5) % 9) if w >= (6 - min(4, active_weeks)) else 0 for d in range(7)] for w in range(6)]
    formats = [
        {"label": "Text only", "views": f"{fmt(sq_med * 1.85)} views", "views_num": int(sq_med * 1.85), "share": "28%", "share_num": 28},
        {"label": "With a link", "views": f"{fmt(sq_med * 0.94)} views", "views_num": int(sq_med * 0.94), "share": "22%", "share_num": 22},
        {"label": "Image", "views": f"{fmt(sq_med * 0.82)} views", "views_num": int(sq_med * 0.82), "share": "28%", "share_num": 28},
        {"label": "Video", "views": f"{fmt(sq_med * 0.68)} views", "views_num": int(sq_med * 0.68), "share": "22%", "share_num": 22},
    ]

    sq = {
        "posts_per_week": str(ppw),
        "posts_per_week_sub": f"Active in {active_weeks} of the last 8 weeks.",
        "median_views": fmt(sq_med),
        "median_views_num": sq_med,
        "median_views_sub": f"Best post reached {fmt(best_v)}.",
        "reach_rate": f"{reach_rate}%",
        "reach_rate_sub": f"Of {fmt(followers)} followers see a typical post.",
        "longest_gap": f"{gap_days} days",
        "longest_gap_sub": f"Last post {last_hours} hours ago.",
        "weekly_posts": weekly_posts,
        "views_per_post": views_per_post,
        "posting_heatmap": heatmap,
        "daily_calendar": calendar,
        "formats": formats,
    }

    return {
        "username": username,
        "profile_url": f"https://x.com/{username}",
        "profile_pic": f"https://unavatar.io/x/{username}",
        "source_mode": "demo",
        "tweethunter": th,
        "squidx": sq,
        "errors": {},
    }


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


@app.route("/api/analyze", methods=["POST"])
def analyze():
    payload = request.get_json(silent=True) or {}
    raw_query = payload.get("query", "")
    demo_mode = bool(payload.get("demo", False)) or os.getenv("DEMO_MODE") == "1"
    show_browser = bool(payload.get("show_browser", False))
    want_th = bool(payload.get("fetch_tweethunter", True))
    want_sq = bool(payload.get("fetch_squidx", True))

    try:
        username = extract_username(raw_query)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    if demo_mode:
        return jsonify(build_demo_combined(username))

    try:
        data = fetch_both_live(username, want_th=want_th, want_sq=want_sq, show_browser=show_browser)
        if not data["tweethunter"] and not data["squidx"]:
            return jsonify({"error": "Both sources failed to return data.", **data}), 502
        return jsonify(data)
    except Exception as exc:
        print(f"[ERROR] {exc}")
        return jsonify({"error": str(exc), "username": username}), 502


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    print(f"XMetrics (TweetHunter + SquidX) running on http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=True)
