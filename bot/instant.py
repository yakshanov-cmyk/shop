#!/usr/bin/env python3
"""Мгновенные черновики ItalBridge (запускается GitHub Actions по сигналу бота).

  python3 bot/instant.py draft   PAYLOAD='{"group": "..."}'  — пересланный пост → карточка → черновик Александру
  python3 bot/instant.py publish PAYLOAD='{"key": "fwd:..."}' — ✅ на мгновенном черновике → пост в канал + каталог + навигатор

Текстовые черновики (idraft без file_id, напр. пост про курс из italbridge-outbox)
публикуются обычным сообщением. Пост о курсе включает кнопку каталога.

Нужны переменные: BOT_TOKEN (секрет репозитория), GITHUB_TOKEN (для ИИ GitHub Models, права models: read).
Репозиторий публичный — в лог ничего лишнего не печатаем (ни текстов, ни источников).
"""
import base64, io, json, math, os, re, subprocess, sys, time, datetime as dt
import requests
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from card import card, thumb  # noqa: E402
from gallery import IMAGE_LIMIT, VIDEO_LIMIT, draft_media, fetch_media, write_gallery  # noqa: E402
from editorial import editorial_type, editorial_caption  # noqa: E402
from delivery import send_once  # noqa: E402
from stock import declared_colors, inspect as inspect_stock, read_source, source_key, with_stock

BOT = os.environ.get("BOT_TOKEN", "")
GH = os.environ.get("GITHUB_TOKEN", "")
W = "https://italbridge.italbridge-1cd0ad.workers.dev"
OWNER = 568002310
CHANNEL = -1001620098965
MANAGER = "LanaY777"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = "/tmp/ib"
os.makedirs(TMP, exist_ok=True)
CATS = ["сумки", "обувь", "одежда", "аксессуары", "косметика"]
MSK = dt.timezone(dt.timedelta(hours=3))
EURO_CATALOG_BUTTON = {"text": "🛍 Каталог с фильтрами", "url": "https://t.me/ItalBridgeBot/shop"}


def log(*a):
    print(*a, flush=True)


# ---------- Telegram и бот ----------
def supplier_slot_open():
    slot = os.environ.get("SUPPLIER_SLOT_AT")
    if not slot:
        return True
    try:
        start = int(slot) / 1000
        stamp = dt.datetime.fromtimestamp(start, dt.timezone.utc)
        now = time.time()
        return (stamp.hour, stamp.minute, stamp.second) in ((6, 0, 0), (16, 0, 0)) and start <= now < start + 300
    except (ValueError, OverflowError, OSError):
        return False


def tg(method, files=None, **params):
    for attempt in range(5):
        if method in ("sendMessage", "sendPhoto", "sendVideo", "copyMessage"):
            if not supplier_slot_open():
                raise RuntimeError("Supplier delivery window closed")
            end = os.environ.get("EURO_SEND_UNTIL")
            if end and not int(os.environ["EURO_SEND_FROM"]) <= time.time() < int(end):
                raise RuntimeError("Euro delivery window closed")
        if files:
            for _, stream, *_ in files.values():
                if hasattr(stream, "seek"):
                    stream.seek(0)
            r = requests.post(f"https://api.telegram.org/bot{BOT}/{method}", data={k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in params.items()}, files=files, timeout=60)
        else:
            r = requests.post(f"https://api.telegram.org/bot{BOT}/{method}", json=params, timeout=60)
        d = r.json()
        if d.get("ok"):
            return d["result"]
        if d.get("error_code") == 429:
            time.sleep(int(d.get("parameters", {}).get("retry_after", 3)) + 1); continue
        if "message is not modified" in str(d.get("description", "")):
            return None
        raise RuntimeError(f"{method}: {d.get('description')}")
    raise RuntimeError(f"{method}: too many retries")


def api(path, body=None):
    h = {"X-Api-Key": BOT, "User-Agent": "ItalBridge-actions"}
    r = requests.post(W + path, json=body, headers=h, timeout=40) if body is not None else requests.get(W + path, headers=h, timeout=40)
    r.raise_for_status()
    return r.json()


def download(file_id, path):
    fp = tg("getFile", file_id=file_id)["file_path"]
    r = requests.get(f"https://api.telegram.org/file/bot{BOT}/{fp}", timeout=60)
    r.raise_for_status()
    open(path, "wb").write(r.content)
    return path


def load_gallery_tg(file_id, limit):
    fp = tg("getFile", file_id=file_id)["file_path"]
    if re.fullmatch(r"[A-Za-z0-9._/-]+", fp) is None or any(part in ("", ".", "..") for part in fp.split("/")):
        raise ValueError("invalid Telegram media path")
    return fetch_media(f"https://api.telegram.org/file/bot{BOT}/{fp}", limit, cdn=False)


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def rub(n):
    return f"{int(n):,}".replace(",", " ") + " ₽"


def msk(ms):
    return dt.datetime.fromtimestamp(ms / 1000, MSK).strftime("%d.%m %H:%M")


# ---------- цены ----------
# Money tokens may group thousands with a dot, comma, or a space.
# A final separator with one or two digits is decimal; three digits mean
# thousands. Never recover a suffix from a malformed number.
_AMOUNT = (r"(?<![\d.,])"
           r"((?:\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
           r"|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
           r"|\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?"
           r"|\d{1,5}(?:[.,]\d{1,2})?))"
           r"(?![\d.,])")
_EURO = r"(?:€|евро\b|eur\b)"
_DISCOUNT = re.compile(_AMOUNT + r"\s*(?:" + _EURO + r")?\s*[-–−]\s*(\d{1,3})?\s*%\s*=\s*" + _AMOUNT + r"\s*" + _EURO, re.I)


def _money_value(token):
    token = re.sub(r"[ \u00a0\u202f]", "", token)
    decimal = re.search(r"[.,](\d{1,2})$", token)
    if decimal:
        whole = re.sub(r"[.,]", "", token[:decimal.start()])
        amount = float(whole + "." + decimal.group(1))
    else:
        amount = float(re.sub(r"[.,]", "", token))
    return amount if 5 <= amount < 100000 else None


_PRICE_TOKEN = re.compile(_AMOUNT + r"\s*" + _EURO, re.I)
_PERCENT_TOKEN = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d{1,2})?)\s*%")
_OLD_LABEL = re.compile(r"\b(?:было|було|старая\s+цена|стара\s+ціна|was|old\s+price)\b", re.I)
_NEW_LABEL = re.compile(r"\b(?:стало|тепер|теперь|новая\s+цена|нова\s+ціна|now|new\s+price)\b", re.I)
_PRICE_REASONS = {
    "multiple_prices": "несколько цен, неясно к каким вариантам они относятся",
    "discount_conflict": "цены и скидка не сходятся или скидка записана неоднозначно",
}


def _valid_discount(original, current, percentages):
    return (original is not None and current is not None and original > current
            and len(percentages) <= 1
            and all(0 < pct < 100 and abs(current - original * (100 - pct) / 100) <= 1
                    for pct in percentages))


def inspect_prices(text):
    """Return (current, old, reason). Never flatten different variant prices."""
    t = text or ""
    matches = list(_PRICE_TOKEN.finditer(t))
    values = [_money_value(m[1]) for m in matches]
    percentages = {float(m[1].replace(",", ".")) for m in _PERCENT_TOKEN.finditer(t)}
    equations = list(_DISCOUNT.finditer(t))
    if equations:
        if len(equations) != 1:
            return None, None, "multiple_prices"
        m = equations[0]
        if any(not (m.start() <= x.start() < m.end()) for x in matches):
            return None, None, "multiple_prices"
        original, current = _money_value(m[1]), _money_value(m[3])
        if _valid_discount(original, current, percentages):
            return current, original, None
        return None, None, "discount_conflict"
    # A broken equation must not silently become a plain price.
    if re.search(r"[-–−]\s*(?:\d+[.,]?\d*\s*)?%\s*=", t):
        return None, None, "discount_conflict"
    if not values or all(v is None for v in values):
        return None, None, None
    if None in values:
        return None, None, "multiple_prices"
    if len(set(values)) == 1:
        return values[0], None, None
    if len(values) == 2:
        first, second = matches
        before, between = t[:first.start()], t[first.end():second.start()]
        if re.fullmatch(r"\s*(?:→|->|➡️?)\s*", between) or (
            _OLD_LABEL.search(before) and _NEW_LABEL.search(between)
        ):
            if _valid_discount(values[0], values[1], percentages):
                return values[1], values[0], None
            return None, None, "discount_conflict"
    return None, None, "multiple_prices"


def parse_prices(text):
    return inspect_prices(text)[:2]


def kurs():
    try:
        # с 16.11.2026: курс ЦБ × 1,05 (карточный курс Т-Банка недоступен автоматически; bankiros даёт курс наличных)
        k = round(float(requests.get("https://www.cbr-xml-daily.ru/daily_json.js", timeout=20).json()["Valute"]["EUR"]["Value"]) * 1.05, 2)
        if 60 < k < 150:
            return k
    except Exception:
        pass
    src = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    return float(re.search(r"KURS:\s*([\d.]+)", src).group(1))


def price_rub(eur, k):
    # формула 2 (с 12.11.2026): евро × курс Т-Банка × 1,20, вверх до 100 ₽; доставка отдельно
    return int(math.ceil((eur * k * 1.20) / 100 - 1e-9) * 100)


def price_tag(p):
    return "#до15тыс" if p <= 15000 else "#до30тыс" if p <= 30000 else "#до60тыс" if p <= 60000 else "#от60тыс"


def dnum(x):
    s = (f"{x:.2f}".rstrip("0").rstrip(".")) if isinstance(x, float) else str(x)
    return s.replace(".", "d")


# ---------- ИИ (GitHub Models): тип вещи, бренд, перевод ----------
PROMPT = """Ты помогаешь магазину ItalBridge (оригинальные брендовые вещи из Италии) оформить пост из поста поставщика.
Текст поста поставщика (часто на украинском) и фото товара — ниже. Ответь ТОЛЬКО JSON:
{"brand": "официальное написание бренда латиницей, напр. Harmont & Blaine",
 "brand_tag": "бренд латиницей без пробелов и знаков, CamelCase, напр. HarmontBlaine",
 "title": "что за вещь по-русски, со строчной, 1–5 слов: тип вещи + заметная деталь (цвет, материал), напр. «мужская куртка с капюшоном». Только то, что видно на фото или есть в тексте; модели и состав НЕ выдумывай. Если тип товара неясен, верни пустую строку; не пиши «новинка»",
 "category": "одна из: сумки | обувь | одежда | аксессуары | косметика",
 "weight": "1 — одежда/сумки/косметика, 2 — верхняя одежда/обувь, 05 — украшения/аксессуары/очки/часы/ремни",
 "sized": true если у такой вещи бывает размер (одежда, верхняя одежда, обувь, ремни, кольца, перчатки), иначе false,
 "size": "размеры из текста по-русски (напр. «только XL», «S, M», «41») или null",
 "colors": "цвета из текста по-русски, если перечислены, иначе null",
 "men": true если вещь мужская,
 "main_photo": номер (с 0) фото, где вещь видна лучше всего целиком (не селфи в зеркале),
 "skip": null или короткая причина по-русски, если пост НЕ товар для продажи: «уже в Украине», «уже в Беларуси» (вещь в наличии в Украине или Беларуси, а не в магазине в Италии), «продано», «анонс без товара», «нет цены»}"""


def ai(text, photos):
    if not GH:
        return None
    content = [{"type": "text", "text": PROMPT + "\n\nТЕКСТ ПОСТА:\n" + (text or "(нет текста)")}]
    for p in photos[:4]:
        im = Image.open(p).convert("RGB"); im.thumbnail((512, 512))
        b = io.BytesIO(); im.save(b, "JPEG", quality=80)
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode(), "detail": "low"}})
    for attempt in range(2):
        try:
            r = requests.post("https://models.github.ai/inference/chat/completions", timeout=22,
                          headers={"Authorization": "Bearer " + GH, "Content-Type": "application/json", "Accept": "application/vnd.github+json"},
                          json={"model": "openai/gpt-4o-mini", "temperature": 0.2, "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": content}]})
            if r.status_code != 200:
                log("ai status", r.status_code)
                if r.status_code not in (429, 500, 502, 503, 504):
                    return None
                continue
            try:
                payload = r.json()
            except ValueError:
                log("ai response envelope is not JSON")
                continue
            raw = payload["choices"][0]["message"]["content"]
            if not isinstance(raw, str):
                log("ai message is empty")
                continue
            raw = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw, flags=re.I)
            try:
                result = json.loads(raw)
            except ValueError:
                log("ai draft content is not JSON")
                continue
            if isinstance(result, dict):
                return result
        except (requests.RequestException, KeyError, IndexError, TypeError) as error:
            log("ai error", type(error).__name__)
    return None


# Explicit supplier wording (Russian, Ukrainian and common English terms).
# Strip brand tags and URLs; arbitrary names and numeric sizes are not evidence.
PRODUCT_WORDS = {
    "сумки": r"сумк\w*|рюкзак\w*|клатч\w*|bags?|handbags?|backpacks?",
    "обувь": r"взутт\w*|обув\w*|кросс?овк\w*|кросівк\w*|туфл\w*|черевик\w*|ботин\w*|сапог\w*|чобот\w*|лофер\w*|кед\w*|sneakers?|shoes?|boots?|loafers?",
    "одежда": r"одяг\w*|одежд\w*|пальто|пуховик\w*|куртк\w*|джемпер\w*|с[в]?итер\w*|светер\w*|футболк\w*|брюк\w*|штан\w*|джинс\w*|плать\w*|сукн\w*|юбк\w*|спідниц\w*|сорочк\w*|рубашк\w*|худі|худи|jeans|shirts?|hoodies?|t-shirts?|jackets?|coats?|dresses?",
    "аксессуары": r"аксессуар\w*|аксесуар\w*|ремін\w*|ремень|ремн\w*|окуляр\w*|очк[иов]+|гаманець|гаманц\w*|кошел\w*|шарф\w*|хуст\w*|прикрас\w*|годинник\w*|wallets?|scarves|belts?|sunglasses",
    "косметика": r"космет\w*|парфум\w*|парфюм\w*|крем\w*|perfumes?|lipsticks?",
}


def explicit_categories(text):
    words = re.sub(r"https?://\S+|#\w+", " ", text or "")
    return {category for category, pattern in PRODUCT_WORDS.items()
            if re.search(r"\b(?:" + pattern + r")\b", words, re.IGNORECASE)}


def fallback(text):
    tag = (re.findall(r"#([A-Za-z][\w&]*)", text) or ["ItalBridge"])[0]
    brand = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tag)
    t = text.lower()
    cat = "сумки" if re.search(r"сумк|bag|рюкзак|клатч", t) else "обувь" if re.search(r"взутт|обув|кросівк|кроссовк|туфл|черевик|ботин|сапог|чоботи|лофер", t) \
        else "аксессуары" if re.search(r"ремін|ремень|окуляр|очки|гаманець|кошел|шарф|хуст|прикрас|годинник|час", t) \
        else "косметика" if re.search(r"космет|парфум|парфюм|крем|адвент", t) else "одежда"
    # Use a concrete title only when the supplier explicitly names a recognizable item.
    title_rules = (
        (r"\b(?:пальто)\b", "пальто"),
        (r"\b(?:пуховик\w*)\b", "пуховик"),
        (r"\b(?:куртк\w*|курточк\w*)\b", "куртка"),
        (r"\b(?:джемпер\w*|светер\w*|свитер\w*)\b", "джемпер"),
        (r"\b(?:футболк\w*)\b", "футболка"),
        (r"\b(?:брюк\w*|штан\w*)\b", "брюки"),
        (r"\b(?:джинс\w*)\b", "джинсы"),
        (r"\b(?:плать\w*|сукн\w*)\b", "платье"),
        (r"\b(?:юбк\w*|спідниц\w*)\b", "юбка"),
        (r"\b(?:сорочк\w*|рубашк\w*)\b", "рубашка"),
        (r"\b(?:рюкзак\w*)\b", "рюкзак"),
        (r"\b(?:клатч\w*)\b", "клатч"),
        (r"\b(?:сумк\w*|bags?)\b", "сумка"),
        (r"\b(?:кроссовк\w*|кросівк\w*)\b", "кроссовки"),
        (r"\b(?:ботинк\w*|черевик\w*)\b", "ботинки"),
        (r"\b(?:сапог\w*|чобот\w*)\b", "сапоги"),
        (r"\b(?:туфл\w*)\b", "туфли"),
        (r"\b(?:лофер\w*)\b", "лоферы"),
        (r"\b(?:кошел[её]к\w*|кошель\w*|гаманець|гаманц\w*)\b", "кошелёк"),
        (r"\b(?:ремень|ремн\w*|ремін\w*)\b", "ремень"),
        (r"\b(?:очк[иов]+|окуляр\w*)\b", "очки"),
        (r"\b(?:шарф\w*)\b", "шарф"),
    )
    titles = {name for pattern, name in title_rules if re.search(pattern, t)}
    title = next(iter(titles)) if len(titles) == 1 else ""
    categories = explicit_categories(text)
    category = next(iter(categories)) if len(categories) == 1 else None
    return {"brand": brand, "brand_tag": tag, "title": title, "category": category, "weight": "2" if cat == "обувь" else "05" if cat == "аксессуары" else "1",
            "sized": cat in ("одежда", "обувь"), "size": None, "colors": None, "men": False, "main_photo": 0, "skip": None, "_fallback": True}


# ---------- черновик ----------
def build_caption(a, price, old, disc):
    brand, title = a["brand"], a["title"]
    lines = [f"<b>{esc(brand)}</b>" + (f" — {esc(title)}" if title else ""), ""]
    lines.append(f"💶 <s>{rub(old)}</s> → <b>{rub(price)}</b> (−{disc} %)" if old else f"💶 <b>{rub(price)}</b>")
    lines.append("📦 Доставка до Москвы — от 1 500 ₽")
    if a.get("colors"):
        lines.append(f"🎨 Цвета: {esc(a['colors'])}")
    if a.get("size"):
        lines.append(f"📏 Размер: {esc(a['size'])}")
    elif a.get("sized"):
        lines.append(f"📏 Размеры — уточняйте у менеджера @{MANAGER}")
    lines += ["", "🇮🇹 Оригинал из Италии · заказ — кнопкой под постом 👇"]
    tags = [f"#{a['brand_tag']}"] + ([f"#{a['category']}"] if a["category"] else []) + (["#мужское"] if a.get("men") else []) + (["#скидки"] if old else []) + [price_tag(price)]
    lines.append(" ".join(tags))
    return "\n".join(lines)


def clean(a, text):
    fb = fallback(text)
    for k, v in fb.items():
        if k not in a or a[k] in (None, "") and k not in ("size", "colors", "skip"):
            a[k] = v
    a["brand"] = re.sub(r"[@<>]|https?://\S+", "", str(a["brand"])).strip()[:40] or fb["brand"]
    a["brand_tag"] = re.sub(r"[^A-Za-z0-9]", "", str(a.get("brand_tag") or a["brand"])) or fb["brand_tag"]
    title = re.sub(r"[@<>#]|https?://\S+", "", str(a.get("title") or "")).strip(" .–—-")[:60]
    title = re.sub(r"^новинка\s*[:—–-]\s*", "", title, flags=re.I)
    if not title or re.fullmatch(r"новинк[аи](?:\s+сезона)?|новый товар|товар|одежда|не определ[её]но|unknown|null|n/a", title, re.I):
        title = fb["title"]
    a["title"] = title[:1].lower() + title[1:] if title[:2].upper() != title[:2] else title
    categories = explicit_categories(text)
    category = a["category"]
    if len(categories) > 1:
        a["category"] = None
    elif categories:
        a["category"] = fb["category"]
    elif not isinstance(category, str) or category.strip().lower() not in CATS:
        a["category"] = None
    else:
        a["category"] = category.strip().lower()
    a["weight"] = str(a.get("weight") or "1").replace("0.5", "05").replace("0,5", "05")
    if a["weight"] not in ("1", "2", "05"):
        a["weight"] = fb["weight"]
    for k in ("size", "colors"):
        v = a.get(k)
        a[k] = re.sub(r"[@<>]|https?://\S+", "", str(v)).strip()[:60] if v not in (None, "", "null") else None
    return a


def do_draft(group):
    time.sleep(20)  # ждём, пока дойдут все фото альбома
    q = api("/api/queue").get("queue", [])
    g = next((x for x in q if x["group"] == group), None)
    if not g:
        log("group not in queue"); return
    make_draft(g)


def make_editorial(g, recipient, key, src_line, text, kind, media, photo_loader, stage=None):
    html_text = editorial_caption(kind, text, esc)
    priv = "\n\n🔒 Источник для проверки: " + esc(src_line)
    markup = {"inline_keyboard": [[{"text": "✅ Опубликовать", "callback_data": f"ipub:{key}"},
                                    {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
    video = next((x for x in media if x["kind"] == "video"), None)
    photo = next((x for x in media if x["kind"] == "photo"), None)
    data = {"key": key, "html": html_text, "srcDate": g["date"], "post_type": kind, "chat": recipient}
    attachment = None
    caption = "📝 Отдельный черновик · не попадёт в каталог\n\n" + html_text + priv
    if video:
        try:
            content = (fetch_media(video["url"], VIDEO_LIMIT) if video.get("url")
                       else load_gallery_tg(video["file_id"], VIDEO_LIMIT))
            if content[4:8] != b"ftyp":
                raise ValueError("not a supported MP4")
        except (ValueError, KeyError, OSError, requests.RequestException, RuntimeError) as error:
            log("editorial video unavailable", type(error).__name__)
            caption += "\n⚠️ Видео не удалось приложить. Проверьте черновик перед публикацией."
        else:
            attachment = ("sendVideo", "video", "video.mp4", content, "video/mp4")
    if attachment is None and photo:
        try:
            content = (fetch_media(photo["url"], IMAGE_LIMIT) if photo.get("url")
                       else load_gallery_tg(photo["file_id"], IMAGE_LIMIT))
        except (ValueError, KeyError, OSError, requests.RequestException, RuntimeError) as error:
            log("editorial photo unavailable", type(error).__name__)
            caption += "\n⚠️ Фото не удалось приложить."
        else:
            attachment = ("sendPhoto", "photo", "photo.jpg", content, "image/jpeg")
    if attachment is None and not text.strip():
        if not photo_loader:
            api("/api/queue/done", {"group": g["group"]})
        return
    prepared = (data, caption, markup, attachment, g["group"] if not photo_loader else None)
    if stage is not None:
        stage(prepared)
    else:
        deliver_prepared(prepared)


def deliver_prepared(prepared):
    stored, caption, markup, attachment, queue_group = prepared
    data = dict(stored)
    recipient = data["chat"]
    if attachment:
        method, field, filename, content, mime = attachment
        params = {"supports_streaming": True} if field == "video" else {}
        result = send_once(api, lambda: tg(method, files={field: (filename, io.BytesIO(content), mime)}, chat_id=recipient,
                           caption=caption, parse_mode="HTML", reply_markup=markup, **params), "draft:" + data["key"], recipient, field)
        file_id = result[field]["file_id"] if field == "video" else result[field][-1]["file_id"]
        data["editorial_" + field if data.get("post_type") else "file_id"] = file_id
    else:
        result = send_once(api, lambda: tg("sendMessage", chat_id=recipient, text=caption, parse_mode="HTML",
                           disable_web_page_preview=True, reply_markup=markup), "draft:" + data["key"], recipient)
    data["msg"] = result["message_id"]
    if not api("/api/idraft", data).get("ok"):
        raise RuntimeError("Could not save delivered draft")
    if queue_group:
        api("/api/queue/done", {"group": queue_group})
    if result.get("_reused"):
        log("Private draft receipt recovered without resending")
        return {**data, "_reused": True}
    if data.get("post_type"):
        log("editorial draft sent", data["post_type"])
    else:
        log("draft sent")
    return data


def make_draft(g, photo_loader=None, *, stage=None, price_review=None):
    group = g["group"]
    # Старые записи очереди не содержат recipient: оставляем прежний адресат.
    recipient = g.get("recipient")
    if type(recipient) is not int or recipient <= 0:
        recipient = OWNER
    key = f"{g['src']}:{g['srcMsg']}" if g.get("srcMsg") and re.fullmatch(r"[A-Za-z]\w{3,}", g.get("src") or "") else f"fwd:{group}"
    key = key[:58]
    if api(f"/api/idraft?key={requests.utils.quote(key)}").get("key"):
        if photo_loader:
            return
        tg("sendMessage", chat_id=recipient, text="Этот пост уже обработан. Повторный черновик не создан.")
        log("already drafted"); api("/api/queue/done", {"group": group}); return
    age_h = (time.time() * 1000 - g["date"]) / 3600e3
    src_line = (f"https://t.me/{g['src']}/{g['srcMsg']}" if key != f"fwd:{group}" else f"переслано: {esc(g['src'])}") + f", пост от {msk(g['date'])}"
    if age_h > 48:
        if photo_loader:
            return
        tg("sendMessage", chat_id=recipient, text=f"⏭ Пропущено (посту больше 2 суток): {src_line}", disable_web_page_preview=True)
        api("/api/queue/done", {"group": group}); return
    text = g.get("text") or ""
    eur, old_eur, price_issue = inspect_prices(text)
    stock = inspect_stock(text)
    supplier = source_key(g.get("src"), g.get("srcMsg"))
    if stock["state"] == "sold":
        if not photo_loader:
            tg("sendMessage", chat_id=recipient, text="❌ Продано. Черновик для публикации не создан.\n" + src_line, disable_web_page_preview=True)
            api("/api/queue/done", {"group": group})
        return
    if price_issue:
        if price_review is not None:
            price_review(price_issue)
        if not photo_loader:
            tg("sendMessage", chat_id=recipient, text=f"⚠️ Нужна проверка цены: {_PRICE_REASONS[price_issue]}. {src_line}",
               disable_web_page_preview=True)
            api("/api/queue/done", {"group": group})
        return
    media = draft_media(g)
    kind = editorial_type(text, bool(g.get("photos")) or any(m["kind"] == "photo" for m in media),
                          any(m["kind"] == "video" for m in media), bool(eur))
    if kind:
        make_editorial(g, recipient, key, src_line, text, kind, media, photo_loader, stage=stage)
        return
    if photo_loader and not eur:
        return
    photos = photo_loader() if photo_loader else [download(fid, f"{TMP}/p{i}.jpg") for i, fid in enumerate(g["photos"][:6])]
    if not photos:
        if photo_loader:
            raise RuntimeError("Supplier photos unavailable")
        tg("sendMessage", chat_id=recipient, text=f"⏭ Пропущено (в посте нет фото): {src_line}", disable_web_page_preview=True)
        api("/api/queue/done", {"group": group}); return
    analysis = ai(text, photos)
    a = clean(analysis or fallback(text), text)
    a["size"] = None  # The model cannot declare supplier availability.
    a["colors"] = declared_colors(text)
    if g.get("src", "").lower() == "italianshopsman":
        a["men"] = True
    if not a.get("skip") and re.search(r"(в|у)\s+(наявност\w*|наличии)\s+(в|у)\s+(україн|украин|білорус|беларус|белорус|рб\b|мінськ|минск)|вже\s+(в|у)\s+україн|уже\s+в\s+(украин|беларус|белорус)", text, re.I):
        a["skip"] = "вещь уже в Украине или Беларуси"
    if re.search(r"продан|розпрод|распрод|sold", str(a.get("skip") or ""), re.I):
        a["skip"] = None  # Only explicit supplier text controls sold status.
    if a.get("skip") or not eur:
        reason = a.get("skip") or "нет цены в евро"
        if photo_loader:
            return
        tg("sendMessage", chat_id=recipient, text=f"⏭ Пропущено ({esc(reason)}): {src_line}\nЕсли это ошибка — перешлите пост ещё раз с пояснением менеджеру.", parse_mode="HTML", disable_web_page_preview=True)
        api("/api/queue/done", {"group": group}); return
    k = kurs()
    price = price_rub(eur, k)
    old = price_rub(old_eur, k) if old_eur and old_eur > eur else None
    disc = round((1 - eur / old_eur) * 100) if old else None
    mi = a.get("main_photo") if isinstance(a.get("main_photo"), int) and 0 <= a["main_photo"] < len(photos) else 0
    order = [photos[mi]] + [p for i, p in enumerate(photos) if i != mi]
    out = card(order[:3], a["brand"], a["title"][:1].upper() + a["title"][1:], price, old, disc, a.get("colors"), f"{TMP}/card.jpg", eur=eur)
    html = with_stock(build_caption(a, price, old, disc), stock)
    startapp = f"e{dnum(eur)}" + (f"_o{dnum(old_eur)}" if old else "") + f"_c{a['weight']}_k{dnum(round(k, 2))}_f2"
    calc = f"{eur:g} € × {str(round(k, 2)).replace('.', ',')} × 1,20 → {rub(price)}"
    priv = ["", "———", "🔒 Только для вас (в канал не попадёт):", src_line, f"Курс: {str(round(k, 2)).replace('.', ',')} · {calc}", f"Вес: {a['weight'].replace('05', '0,5')} кг"]
    if disc is None:
        priv.append("⚠️ Скидка не подтверждена: нет исходной старой цены.")
    elif disc < 40:
        priv.append("⚠️ Скидка меньше 40 % — сравните цену перед согласованием.")
    if analysis is None:
        priv.append("⚠️ Анализ фото не завершился. Проверьте название и варианты.")
    if stock["state"] == "review":
        priv.append("⚠️ Статус наличия неясен. Сверьте исходный пост.")
    if not a["category"]:
        priv.append("⚠️ Категория не подтверждена. Сверьте тип товара с исходным постом.")
    if not a["title"]:
        priv.append("⚠️ Не определено название товара. Проверьте фото и исходный пост перед согласованием.")
    gallery = draft_media(g)
    if len(gallery) > 1:
        priv.append(f"🖼 В галерее до {len(gallery)} материалов из исходного поста. Проверьте, что они относятся к одному товару.")
    caption = "⚡ ЧЕРНОВИК — после ✅ выйдет сразу\n\n" + html + "\n" + "\n".join(priv)
    kb = {"inline_keyboard": [[{"text": "💶 Цена и заказ (проверка)", "url": f"https://t.me/ItalBridgeBot/shop?startapp={startapp}"}],
                              [{"text": "✅ Опубликовать сразу", "callback_data": f"ipub:{key}"}, {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
    with open(out, "rb") as fh:
        attachment = ("sendPhoto", "photo", "card.jpg", fh.read(), "image/jpeg")
    item = {"brand": a["brand"], "title": a["title"], "price": price, "old": old, "disc": disc, "eur": eur, "oldEur": old_eur if old else None,
            "c": a["weight"], "k": round(k, 2), "cat": a["category"], "men": bool(a.get("men")), "sale": bool(old), "f": 2}
    stored = {"key": key, "html": html, "startapp": startapp, "item": item, "srcDate": g["date"],
              "chat": recipient, "brand_tag": a["brand_tag"], "ts": int(time.time() * 1000),
              "gallery": gallery, "source": supplier, "stock": stock, "sourcePrices": [eur, old_eur]}
    prepared = (stored, caption, kb, attachment, group if not photo_loader else None)
    if stage is not None:
        stage(prepared)
    else:
        deliver_prepared(prepared)


# ---------- публикация ----------
def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], check=True, capture_output=True, text=True).stdout


def push_with_retry(msg):
    git("add", "-A", "catalog.json", "img", "bot/navigator.json")
    if not git("status", "--porcelain").strip():
        return
    git("commit", "-q", "-m", msg)
    for i in range(5):
        try:
            git("pull", "-q", "--rebase", "origin", "main"); git("push", "-q", "origin", "HEAD:main"); return
        except subprocess.CalledProcessError:
            time.sleep(3 + 3 * i)
    raise RuntimeError("push failed")


def add_brand_to_nav(tag):
    path = os.path.join(ROOT, "bot", "navigator.json")
    nav = json.load(open(path, encoding="utf-8"))
    m = re.search(r"(🏷 <b>Бренды</b>\n)([^\n]*)", nav["html"])
    if not m:
        return False
    brands = [b.strip() for b in m.group(2).split("·") if b.strip()]
    if f"#{tag}".lower() in [b.lower() for b in brands]:
        return False
    brands = sorted(brands + [f"#{tag}"], key=lambda b: b.lower())
    nav["html"] = nav["html"][:m.start(2)] + " · ".join(brands) + nav["html"][m.end(2):]
    tg("editMessageText", chat_id=CHANNEL, message_id=nav["message_id"], text=nav["html"], parse_mode="HTML", disable_web_page_preview=True,
       reply_markup={"inline_keyboard": [[nav["button"]]]})
    json.dump(nav, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return True


def verify_product(d, key, decision=None):
    source = d.get("source")
    if not source:
        if ":" in key:
            ch, number = key.split(":", 1)
            source = source_key(ch, number)
        if not source:
            return d
    try:
        text = read_source(source)
    except requests.RequestException:
        text = None
    stock = inspect_stock(text)
    price, old = parse_prices(text) if text else (None, None)
    watchers = [(d["chat"], d["msg"])]
    if decision and decision.get("chat") and decision.get("msg"):
        watchers.append((decision["chat"], decision["msg"]))
    if d.get("supplier_copy"):
        lana = api("/api/state").get("lana")
        if lana:
            watchers.append((lana, d["supplier_copy"]))
    watchers = list(dict.fromkeys(watchers))
    retry_button = {"inline_keyboard": [[{"text": "🔁 Проверить снова", "callback_data": f"ipub:{key}"},
                                         {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
    if stock["state"] == "sold":
        for chat, msg in watchers:
            tg("editMessageReplyMarkup", chat_id=chat, message_id=msg,
               reply_markup={"inline_keyboard": [[{"text": "❌ Продано", "callback_data": "noop"}]]})
        tg("sendMessage", chat_id=(decision or {}).get("chat") or d["chat"], text="❌ Продано по данным поставщика. Товар не опубликован.")
        return None
    stored = d.get("sourcePrices") or [d.get("item", {}).get("eur"), d.get("item", {}).get("oldEur")]
    if not text or stock["state"] == "review" or price is None or list(stored) != [price, old]:
        reason = "источник недоступен" if not text else "наличие неясно" if stock["state"] == "review" else "изменилась или не подтверждена цена"
        api("/api/forget", {"key": key})
        for chat, msg in watchers:
            tg("editMessageReplyMarkup", chat_id=chat, message_id=msg, reply_markup=retry_button)
        tg("sendMessage", chat_id=(decision or {}).get("chat") or d["chat"], text="Пост не опубликован: " + reason + ". Проверьте исходный пост: https://t.me/" + source)
        return None
    old_stock = d.get("stock") or {"state": "unknown", "sizes": [], "sold": []}
    revised = {**d, "source": source, "sourcePrices": [price, old], "stock": stock, "html": with_stock(d["html"], stock)}
    if stock != old_stock or revised["html"] != d["html"]:
        reply = {"inline_keyboard": [[{"text": "✅ Согласовать обновлённый черновик", "callback_data": f"ipub:{key}"},
                                     {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
        body = "♻️ Сверено с поставщиком. Проверьте обновлённые размеры и наличие.\n\n" + revised["html"]
        for chat, msg in watchers:
            tg("editMessageCaption", chat_id=chat, message_id=msg, caption=body, parse_mode="HTML", reply_markup=reply)
        if not api("/api/idraft", revised).get("ok"):
            raise RuntimeError("Could not save revised stock")
        api("/api/forget", {"key": key})
        return None
    return revised


def do_publish(key):
    d = api(f"/api/idraft?key={requests.utils.quote(key)}")
    if not d.get("key"):
        tg("sendMessage", chat_id=OWNER, text="Не нашёл данные черновика — опубликую в ближайшее окно (~10:00 / ~20:00)."); return
    dec = api(f"/api/dec?key={requests.utils.quote(key)}")
    if dec.get("published") or dec.get("d") != "pub":
        log("nothing to do"); return
    if (time.time() * 1000 - d["srcDate"]) / 3600e3 > 72:
        tg("editMessageReplyMarkup", chat_id=d["chat"], message_id=d["msg"], reply_markup={"inline_keyboard": [[{"text": "⌛ Устарел — не опубликован", "callback_data": "noop"}]]})
        return
    if d.get("post_type") in ("promo", "video"):
        if d.get("editorial_video"):
            res = tg("sendVideo", chat_id=CHANNEL, video=d["editorial_video"], caption=d["html"],
                     parse_mode="HTML", supports_streaming=True)
        elif d.get("editorial_photo"):
            res = tg("sendPhoto", chat_id=CHANNEL, photo=d["editorial_photo"], caption=d["html"], parse_mode="HTML")
        else:
            res = tg("sendMessage", chat_id=CHANNEL, text=d["html"], parse_mode="HTML", disable_web_page_preview=True)
        n = res["message_id"]
        api("/api/published", {"key": key, "post": n})
        tg("editMessageReplyMarkup", chat_id=d["chat"], message_id=d["msg"],
           reply_markup={"inline_keyboard": [[{"text": f"✅ Опубликовано №{n}", "url": f"https://t.me/buyitru/{n}"}]]})
        log("published editorial", n)
        return
    if not d.get("file_id"):
        options = {}
        html = d["html"]
        if re.fullmatch(r"eur-\d{4}-\d{2}-\d{2}", key):
            options["reply_markup"] = {"inline_keyboard": [[EURO_CATALOG_BUTTON]]}
            # Guard old pending drafts as well as future formatted ones.
            html = html.replace(" Курс магазина включает надбавку 5 %.", "")
        res = tg("sendMessage", chat_id=CHANNEL, text=html, parse_mode="HTML",
                 disable_web_page_preview=True, **options)
        n = res["message_id"]
        api("/api/published", {"key": key, "post": n})
        tg("editMessageReplyMarkup", chat_id=d["chat"], message_id=d["msg"], reply_markup={"inline_keyboard": [[{"text": f"✅ Опубликовано №{n}", "url": f"https://t.me/buyitru/{n}"}]]})
        log("published text", n)
        return
    d = verify_product(d, key, dec)
    if not d:
        return
    btn = lambda sa: {"inline_keyboard": [[{"text": "💶 Цена и заказ", "url": f"https://t.me/ItalBridgeBot/shop?startapp={sa}"}]]}
    res = tg("sendPhoto", chat_id=CHANNEL, photo=d["file_id"], caption=d["html"], parse_mode="HTML", reply_markup=btn(d["startapp"]))
    n = res["message_id"]
    tg("editMessageReplyMarkup", chat_id=CHANNEL, message_id=n, reply_markup=btn(f"p{n}_" + d["startapp"]))
    api("/api/published", {"key": key, "post": n})
    tg("editMessageReplyMarkup", chat_id=d["chat"], message_id=d["msg"], reply_markup={"inline_keyboard": [[{"text": f"✅ Опубликовано №{n}", "url": f"https://t.me/buyitru/{n}"}]]})
    log("published", n)
    # дубль в сообщество ВКонтакте (если задан секрет VK_TOKEN)
    if os.environ.get("VK_TOKEN"):
        try:
            import vk as vkmod
            vid = vkmod.post(os.environ["VK_TOKEN"], vkmod.tg_to_vk(d["html"]), vkmod.tg_file(BOT, d["file_id"]))
            log("vk", vid)
        except Exception as e:
            log("vk error", str(e)[:200])
            tg("sendMessage", chat_id=OWNER, text=f"Пост №{n} вышел в Telegram, но в ВК не опубликовался ({str(e)[:100]}).")
    # каталог и навигатор
    try:
        git("pull", "-q", "--rebase", "origin", "main")
        download(d["file_id"], f"{TMP}/pub.jpg")
        thumb(f"{TMP}/pub.jpg", os.path.join(ROOT, "img", f"{n}.jpg"))
        cpath = os.path.join(ROOT, "catalog.json")
        cat = json.load(open(cpath, encoding="utf-8"))
        if not any(i.get("post") == n for i in cat["items"]):
            it = dict(d["item"]); it.update({"post": n, "date": dt.datetime.now(MSK).strftime("%Y-%m-%d"), "img": f"img/{n}.jpg"})
            entry = {k: it.get(k) for k in ["post", "brand", "title", "price", "old", "disc", "eur", "oldEur", "c", "k", "cat", "men", "sale", "date", "img"] + (["f"] if it.get("f") else [])}
            if d.get("source"):
                entry["source"] = d["source"]
                entry["stock"] = d["stock"]
            if d.get("gallery"):
                media = write_gallery(ROOT, n, d["gallery"], load_gallery_tg, log)
                if media:
                    entry["media"] = media
            cat["items"].insert(0, entry)
            cat["updated"] = dt.datetime.now(MSK).strftime("%Y-%m-%d")
            json.dump(cat, open(cpath, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        added = add_brand_to_nav(d.get("brand_tag") or re.sub(r"[^A-Za-z0-9]", "", d["item"]["brand"]))
        push_with_retry(f"Каталог: +№{n} (мгновенная публикация)" + (" · навигатор: +бренд" if added else ""))
    except Exception as e:
        log("catalog/nav error", type(e).__name__, str(e)[:200])
        tg("sendMessage", chat_id=OWNER, text=f"Пост №{n} опубликован, но каталог не обновился — обновлю в ближайший запуск.")


if __name__ == "__main__":
    mode = sys.argv[1]
    payload = json.loads(os.environ.get("PAYLOAD") or "{}")
    try:
        if mode == "draft":
            do_draft(payload["group"])
        elif mode == "publish":
            do_publish(payload["key"])
    except Exception as e:
        log("error", type(e).__name__, str(e)[:300])
        try:
            tg("sendMessage", chat_id=OWNER, text=f"⚠️ Мгновенный {'черновик' if mode == 'draft' else 'пост'} не получился ({type(e).__name__}). Пост останется в очереди — его возьмёт ближайший запуск (~9:00 / ~19:00).")
        except Exception:
            pass
        sys.exit(1)
