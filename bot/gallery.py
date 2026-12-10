"""Store a small public product gallery after the publication was approved."""
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse
import warnings

import requests
from PIL import Image, ImageOps

CDN_SUFFIXES = (".telegram-cdn.org", ".telesco.pe", ".cdn-telegram.org", ".cdn-telegram.me")
IMAGE_LIMIT = 7 * 1024 * 1024
VIDEO_LIMIT = 10 * 1024 * 1024


def allowed_cdn(url):
    try:
        p = urlparse(url)
        return (p.scheme == "https" and not p.username and not p.password
                and p.port in (None, 443) and bool(p.hostname)
                and p.hostname.lower().endswith(CDN_SUFFIXES))
    except (TypeError, ValueError):
        return False


def fetch_media(url, limit, *, cdn=True):
    if cdn and not allowed_cdn(url):
        raise ValueError("unapproved media host")
    with requests.get(url, timeout=(8, 15), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("media unavailable")
        declared = response.headers.get("Content-Length", "")
        if declared.isdigit() and int(declared) > limit:
            raise ValueError("media too large")
        output = bytearray()
        for block in response.iter_content(64 * 1024):
            output.extend(block)
            if len(output) > limit:
                raise ValueError("media too large")
        return bytes(output)


def draft_media(group):
    items = []
    supplied = group.get("media") or []
    for entry in supplied:
        if not isinstance(entry, dict):
            continue
        kind, url = entry.get("kind"), entry.get("url")
        if kind in ("photo", "video") and isinstance(url, str) and allowed_cdn(url):
            items.append({"kind": kind, "url": url})
    if not any(x["kind"] == "photo" for x in items):
        for file_id in (group.get("photos") or [])[:5]:
            if isinstance(file_id, str) and file_id:
                items.append({"kind": "photo", "file_id": file_id})
    if not any(x["kind"] == "video" for x in items) and isinstance(group.get("video"), str) and group["video"]:
        items.append({"kind": "video", "file_id": group["video"]})
    unique = []
    for item in items:
        if item not in unique:
            unique.append(item)
    return [x for x in unique if x["kind"] == "photo"][:5] + [x for x in unique if x["kind"] == "video"][:1]


def write_gallery(root, post, media, load_tg, log):
    if not isinstance(post, int) or post < 1:
        raise ValueError("invalid post identifier")
    result = []
    ordered = [e for e in media if isinstance(e, dict) and e.get("kind") == "photo"][:5]
    ordered += [e for e in media if isinstance(e, dict) and e.get("kind") == "video"][:1]
    for entry in ordered:
        kind = entry.get("kind")
        if kind not in ("photo", "video"):
            continue
        limit = IMAGE_LIMIT if kind == "photo" else VIDEO_LIMIT
        try:
            content = (fetch_media(entry["url"], limit) if entry.get("url")
                       else load_tg(entry["file_id"], limit))
            if not content or len(content) > limit:
                raise ValueError("invalid media size")
            idx = len(result) + 1
            rel = f"img/g{post}_{idx}." + ("jpg" if kind == "photo" else "mp4")
            out = Path(root) / rel
            if kind == "photo":
                with warnings.catch_warnings():
                    warnings.simplefilter("error", Image.DecompressionBombWarning)
                    with Image.open(BytesIO(content)) as raw:
                        photo = ImageOps.exif_transpose(raw).convert("RGB")
                photo.thumbnail((1440, 1440), Image.Resampling.LANCZOS)
                photo.save(out, format="JPEG", quality=86, optimize=True)
            else:
                if content[4:8] != b"ftyp":
                    raise ValueError("not a supported MP4")
                out.write_bytes(content)
            result.append({"kind": kind, "src": rel})
        except (requests.RequestException, OSError, ValueError, KeyError, Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
            log("gallery media skipped", kind, type(error).__name__)
    return result
