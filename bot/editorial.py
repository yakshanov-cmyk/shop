"""Separate promotional or editorial posts from product cards."""
import re

PROMO = re.compile(r"\b(?:распродаж\w*|розпродаж\w*|промоакци\w*|промоакці\w*|промокод\w*|скидки до|знижки до|sale event)\b", re.I)


def editorial_type(text, has_photos, has_video, has_price):
    if has_photos and has_price:
        return None
    if PROMO.search(text or ""):
        return "promo"
    if has_video:
        return "video"
    return None


def editorial_caption(kind, text, esc):
    body = re.sub(r"https?://\S+|(?:t\.me|vk\.me)/\S+|(?<!\w)@\w+", "", text or "", flags=re.I)
    body = re.sub(r"[ \t]+", " ", body).strip()[:500]
    header = "🛍 Распродажа и акции" if kind == "promo" else "🎥 Видео из Италии"
    return f"<b>{header}</b>" + ("\n\n" + esc(body) if body else "")
