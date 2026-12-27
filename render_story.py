#!/usr/bin/env python3
"""Minimal standalone Story card renderer (1080x1920 JPEG via Playwright + Estedad)."""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent
TEMPLATE_PATH = BASE_DIR / "story_template.html"
OUT_DIR = BASE_DIR / "output"
IMG_DIR = OUT_DIR / "img_cache"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _ssl_ctx() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _is_safe_public_url(url: str) -> bool:
    if not url or not url.startswith(("http://", "https://")):
        return False
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except Exception:
        return False
    return True


def _looks_bad_img_url(url: str) -> bool:
    low = url.lower()
    return any(tok in low for tok in ("favicon", "logo", "avatar", "sprite", ".svg", "google_news", "1x1"))


def _download_and_save_photo(img_url: str, out_jpg: Path, ctx: ssl.SSLContext) -> bool:
    if not _is_safe_public_url(img_url) or _looks_bad_img_url(img_url):
        return False
    try:
        req = urllib.request.Request(img_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=10, context=ctx) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if "image/" not in ctype or "svg" in ctype:
                return False
            raw = resp.read(4_000_000)
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        if im.width < 360 or im.height < 200:
            return False
        gray = im.convert("L").resize((64, 36))
        arr = np.asarray(gray, dtype=np.float32)
        if float(np.mean(arr > 228)) > 0.42 or float(np.mean(arr[:16, :] > 220)) > 0.62 or float(np.std(arr)) < 18.0:
            return False
        im.thumbnail((1200, 900), Image.Resampling.LANCZOS)
        im.save(out_jpg, "JPEG", quality=92)
        return out_jpg.exists() and out_jpg.stat().st_size > 4096
    except Exception:
        return False


def fetch_story_photo(image_url: str, article_url: str) -> str:
    """Return a file:// URI for the best verified photo, or '' if unavailable."""
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    ctx = _ssl_ctx()
    key = hashlib.sha256((image_url or article_url).encode("utf-8")).hexdigest()[:14]
    out_jpg = IMG_DIR / f"ph_{key}.jpg"

    if image_url and _download_and_save_photo(image_url, out_jpg, ctx):
        return out_jpg.resolve().as_uri()

    if not article_url or "news.google.com/rss/" in article_url or not _is_safe_public_url(article_url):
        return ""
    try:
        req = urllib.request.Request(article_url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=8, context=ctx) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype:
                return ""
            raw_html = r.read(250_000).decode("utf-8", errors="ignore")
        m = (
            re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', raw_html, re.I)
            or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']', raw_html, re.I)
            or re.search(r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']', raw_html, re.I)
        )
        if not m:
            return ""
        og_url = urllib.parse.urljoin(article_url, html.unescape(m.group(1).strip()))
        if _download_and_save_photo(og_url, out_jpg, ctx):
            return out_jpg.resolve().as_uri()
    except Exception:
        pass
    return ""


def _parse_items(raw_payload: str) -> list[dict[str, Any]]:
    data = json.loads(raw_payload)
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and isinstance(data.get("items"), list):
        items = data["items"]
    elif isinstance(data, dict):
        items = [data]
    else:
        items = []
    out: list[dict[str, Any]] = []
    for it in items[:10]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title_fa") or it.get("title") or "").strip()
        if not title:
            continue
        out.append({
            "title_fa": title[:140],
            "detail_fa": str(it.get("detail_fa") or it.get("summary_fa") or it.get("summary") or "").strip()[:750],
            "why_matters_fa": str(it.get("why_matters_fa") or "").strip()[:240],
            "handle": str(it.get("handle") or "CGIMANI").strip()[:24],
            "image_url": str(it.get("image_url") or it.get("image") or "").strip(),
            "link": str(it.get("link") or "").strip(),
            "theme": str(it.get("theme") or "").strip().lower()[:16],
            "accent": str(it.get("accent") or "").strip()[:12],
        })
    return out


def render_items(items: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Path]]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tpl_html = TEMPLATE_PATH.read_text(encoding="utf-8")
    base_href = BASE_DIR.resolve().as_uri() + "/"
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")

    rendered: list[tuple[dict[str, Any], Path]] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-gpu-sandbox", "--font-render-hinting=none"],
        )
        page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
        for idx, it in enumerate(items, 1):
            photo_uri = fetch_story_photo(it["image_url"], it["link"])
            payload = {
                "title_fa": it["title_fa"],
                "detail_fa": it["detail_fa"],
                "why_matters_fa": it["why_matters_fa"],
                "handle": it["handle"],
                "photo_uri": photo_uri,
                "theme": it.get("theme", ""),
                "accent": it.get("accent", ""),
            }
            safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
            tmp_html = OUT_DIR / f"_story_{idx:02d}.html"
            tmp_html.write_text(
                tpl_html
                .replace("<head>", f'<head>\n<base href="{base_href}" />', 1)
                .replace("__STORY_DATA__", safe_json),
                encoding="utf-8",
            )
            out_jpg = OUT_DIR / f"story_{stamp}_{idx:02d}.jpg"
            page.goto(tmp_html.resolve().as_uri(), wait_until="load")
            page.evaluate("() => document.fonts.ready")
            page.wait_for_timeout(180)
            page.screenshot(path=str(out_jpg), type="jpeg", quality=93)
            tmp_html.unlink(missing_ok=True)
            if out_jpg.exists() and out_jpg.stat().st_size > 10_000:
                rendered.append((it, out_jpg))
                print(f"Rendered {out_jpg.name} (photo={'yes' if photo_uri else 'no'}, {out_jpg.stat().st_size // 1024} KB)")
        browser.close()
    return rendered


def _redact(text: str, token: str) -> str:
    return text.replace(token, "[REDACTED]") if token else text


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def send_telegram(chat_id: str, token: str, rendered: list[tuple[dict[str, Any], Path]]) -> dict[str, Any]:
    if not token or not chat_id or not rendered:
        return {"skipped": True}

    if len(rendered) == 1:
        it, jpg = rendered[0]
        cap = f"📱 <b>{_esc(it['title_fa'])}</b>"
        if it.get("link") and it["link"].startswith(("http://", "https://")):
            cap += f'\n<a href="{_esc(it["link"])}">مشاهده منبع خبر</a>'
        url = f"https://api.telegram.org/bot{token}/sendPhoto"
        res = subprocess.run([
            "curl", "-sS", "-X", "POST", url,
            "--form-string", f"chat_id={chat_id}",
            "-F", f"photo=@{jpg}",
            "--form-string", f"caption={cap[:1000]}",
            "--form-string", "parse_mode=HTML",
        ], capture_output=True, text=True, timeout=60)
        raw = _redact(res.stdout, token)
        data = json.loads(raw) if res.returncode == 0 and raw.strip().startswith("{") else {}
        return {"ok": bool(data.get("ok")), "count": 1 if data.get("ok") else 0, "message_id": data.get("result", {}).get("message_id")}

    url = f"https://api.telegram.org/bot{token}/sendMediaGroup"
    cap = f"📱 <b>{len(rendered)} استوری آماده اینستاگرام (1080×1920)</b>"
    media = []
    cmd = ["curl", "-sS", "-X", "POST", url, "--form-string", f"chat_id={chat_id}"]
    for i, (_it, jpg) in enumerate(rendered[:10]):
        att = f"story_{i}"
        entry: dict[str, Any] = {"type": "photo", "media": f"attach://{att}"}
        if i == 0:
            entry["caption"] = cap
            entry["parse_mode"] = "HTML"
        media.append(entry)
        cmd += ["-F", f"{att}=@{jpg}"]
    cmd += ["--form-string", f"media={json.dumps(media, ensure_ascii=False)}"]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    raw = _redact(res.stdout, token)
    data = json.loads(raw) if res.returncode == 0 and raw.strip().startswith("{") else {}
    mids = [m.get("message_id") for m in (data.get("result") or []) if isinstance(m, dict)]
    return {"ok": bool(data.get("ok")), "count": len(mids), "message_ids": mids}


def main() -> int:
    raw = os.environ.get("STORY_PAYLOAD", "").strip()
    if not raw:
        print(json.dumps({"ok": False, "error": "STORY_PAYLOAD is empty"}))
        return 1
    items = _parse_items(raw)
    if not items:
        print(json.dumps({"ok": False, "error": "no valid items in STORY_PAYLOAD"}))
        return 1

    rendered = render_items(items)
    if not rendered:
        print(json.dumps({"ok": False, "error": "rendering produced no images"}))
        return 1

    token = os.environ.get("TG_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TG_MEDIA_CHANNEL_ID", "").strip()
    tg_res = send_telegram(chat_id, token, rendered) if (token and chat_id) else {"skipped": True}
    print(json.dumps({"ok": True, "rendered": len(rendered), "telegram": tg_res}, ensure_ascii=False))
    if not tg_res.get("skipped") and not tg_res.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
