"""Conservative source-backed sizes and stock for ItalBridge."""
import re
from html import escape
from html.parser import HTMLParser
import requests

CHANNELS = frozenset(("italianshops", "italianshopsman"))
SOLD_WORD = r"(?:продан[оаыі]?|розпродано|распродано|sold(?:\s*out)?)"
SIZE_WORD = r"(?:размер(?:ы|ах)?|розм[іи]р(?:и|ах)?|sizes?|р-р)"
# A marked list may be introduced by availability/last-size wording, not just "Размеры:".
SIZE_STATUS = r"(?:останні|останній|остання|последние|последний|последняя|доступні|доступний|доступна|доступные|доступный|доступная|залишилися|залишились|залишився|залишилась|остались|остался|осталась|в\\s+наличии|[ув]\\s+наявності|last|remaining|available)"
ALERT_PREFIX = re.compile(r"^(?:(?:#\\w+|терміново|терминово|срочно|urgent|[!‼❗⚠]+)\\s*)+", re.I)
SIZE_ATOM = r"(?:[2-9]?X{0,4}[SL]|M|[2-9]\d(?:[.,]5)?|ONE\s+SIZE)"
COLOR = r"(?:ч[её]рн\w*|бел\w*|біл\w*|син\w*|сер\w*|сір\w*|зел[её]н\w*|зелен\w*|красн\w*|червон\w*|беж\w*|коричнев\w*|розов\w*|black|white|navy|blue|gray|grey|beige|brown|green|red|pink)"
COLOR_ALIASES = (
    (r"ч[её]рн\w*|black", "чёрный"), (r"бел\w*|біл\w*|white", "белый"),
    (r"син\w*|navy|blue", "синий"), (r"сер\w*|сір\w*|gray|grey", "серый"),
    (r"зел[её]н\w*|зелен\w*|green", "зелёный"), (r"красн\w*|червон\w*|red", "красный"),
    (r"беж\w*|beige", "бежевый"), (r"коричнев\w*|brown", "коричневый"),
    (r"розов\w*|pink", "розовый"),
)
COLOR_RE = re.compile(rf"(?<!\w){COLOR}(?!\w)", re.I)
SIZE_RE = re.compile(rf"(?<![\w€$]){SIZE_ATOM}(?![\w€$])", re.I)


def clean_source(text):
    return str(text or "").replace("\xa0", " ").replace("\u200b", "").replace("\ufe0f", "")


def source_lines(text):
    return [s.strip(" \t✅❌✔️⚠️🔴▪️▫️•📏🎨") for s in re.split(r"[\n;]+|(?<=[.!?])\s+", clean_source(text)) if s.strip()]


def caption_text(node):
    if node is None:
        return ""
    for br in node.find_all("br"):
        br.replace_with("\n")
    return node.get_text("", strip=False).strip()


def source_key(channel, number):
    if not isinstance(channel, str) or not re.fullmatch(r"[a-z0-9_]+", channel):
        return None
    if channel not in CHANNELS or not re.fullmatch(r"[1-9]\d{0,9}", str(number or "")):
        return None
    return f"{channel}/{number}"


class SourceCaption(HTMLParser):
    def __init__(self, post):
        super().__init__(convert_charrefs=True)
        self.post = post
        self.depth = 0
        self.outer = self.caption = None
        self.parts = []
        self.done = False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        attrs = dict(attrs)
        if tag == "div":
            self.depth += 1
            if attrs.get("data-post") == self.post:
                self.outer = self.depth
            if self.outer and "tgme_widget_message_text" in (attrs.get("class") or "").split():
                self.caption = self.depth
        if tag == "br" and self.caption:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.done or tag != "div":
            return
        if self.depth == self.caption:
            self.done = True
        if self.depth == self.outer:
            self.outer = None
        self.depth = max(0, self.depth - 1)

    def handle_data(self, data):
        if self.caption and not self.done:
            self.parts.append(data)


def read_source(key):
    if not isinstance(key, str) or "/" not in key:
        return None
    channel, number = key.split("/", 1)
    if source_key(channel, number) != key:
        return None
    response = requests.get(f"https://t.me/s/{channel}", params={"before": int(number)+1},
                            timeout=12, allow_redirects=False)
    if response.status_code != 200:
        return None
    parser = SourceCaption(key)
    parser.feed(response.content.decode("utf-8", errors="replace"))
    text = "".join(parser.parts).strip()
    return text if parser.done and text else None


def normalize_sizes(part):
    raw = re.sub(rf"\b(?:только|лише|тільки|есть|є|р-р|EU|IT|UK|US|{SIZE_STATUS})\b", "", part, flags=re.I)
    raw = raw.strip(" :-—–.()[]")
    sep = r"(?:\s*(?:[,/|–—-]|\bи\b|\bта\b)\s*|\s+)"
    if not re.fullmatch(rf"{SIZE_ATOM}(?:{sep}{SIZE_ATOM})*", raw, re.I):
        return []
    return list(dict.fromkeys(m.group(0).upper() for m in SIZE_RE.finditer(raw)))


def sold_target(part):
    part = re.sub(rf"\b(?:{SIZE_WORD}|товар(?:ы)?|цвет(?:а)?|кол[іи]р|вариант(?:ы)?|вар[іи]ант)\b", " ", part, flags=re.I)
    color_found = COLOR_RE.search(part)
    if color_found:
        c = color_found.group(0)
        color = next((name for pattern, name in COLOR_ALIASES if re.fullmatch(pattern, c, re.I)), c.lower())
        rest = (part[:color_found.start()] + part[color_found.end():]).strip(" ,:()–—-")
        sizes = normalize_sizes(rest) if rest else []
        if not rest or sizes:
            return [f"{color}, размер {s}" for s in sizes] if sizes else [color]
        return []
    return ["Размер " + x for x in normalize_sizes(part)]


def inspect(text):
    sizes, sold = [], []
    full = ambiguous = False
    for line in source_lines(text):
        line = line.strip(" .!:–—-")
        if not line:
            continue
        if re.search(rf"(?<!\w){SOLD_WORD}(?!\w)", line, re.I):
            if re.fullmatch(rf"(?:(?:весь товар|товар|вс[её]|все размеры|ус[іи] розм[іи]ри|всі варіанти|все варианты)\s+)?{SOLD_WORD}[.!]?", line, re.I):
                full = True
                continue
            if re.search(r"\b(?:не|ще не|не все|часть)\s", line, re.I):
                ambiguous = True
                continue
            a = re.split(rf"(?<!\w){SOLD_WORD}(?!\w)", line, maxsplit=1, flags=re.I)
            a = [s.strip(" .:–—-") for s in a if s.strip(" .:–—-")]
            targets = sold_target(a[0]) if len(a) == 1 else []
            if targets:
                sold.extend(targets)
            else:
                ambiguous = True
            continue
        # Remove only leading source tags and urgency markers, never arbitrary descriptions.
        size_line = ALERT_PREFIX.sub("", line).strip(" .!:–—-‼❗⚠")
        m = re.fullmatch(rf"(?:({COLOR})\s*[:–—-]\s*)?(?:{SIZE_STATUS}\s+)?{SIZE_WORD}\s*[:–—-]?\s*(.+)", size_line, re.I)
        if not m:
            m = re.fullmatch(rf"({COLOR})\s*[:–—-]\s*(.+)", line, re.I)
        if m:
            values = normalize_sizes(m.group(2))
            if values:
                sizes.append((m.group(1).capitalize() + ": " if m.group(1) else "") + ", ".join(values))
    sold = list(dict.fromkeys(sold))[:12]
    sizes = list(dict.fromkeys(sizes))[:8]
    if full and not sold and not ambiguous:
        state = "sold"
    elif ambiguous or full:
        state = "review"
    elif sold:
        state = "partial"
    elif re.search(r"\b(?:отправлен\w*|відправлен\w*|отправили|виїхал\w*)\b", clean_source(text), re.I):
        state = "review"
    else:
        state = "unknown"
    return {"state": state, "sizes": sizes, "sold": sold, "colors": declared_colors(text)}


def declared_colors(text):
    for line in source_lines(text):
        found = re.fullmatch(r"(?:цвета?|кольори?|colors?)\s*[:–—-]\s*(.{1,55})", line, re.I)
        if found and all(COLOR_RE.fullmatch(x.strip()) for x in re.split(r"[,/]", found.group(1))):
            return found.group(1)
    return None


def sold_label(stock):
    if stock.get("state") == "sold":
        return "❌ Продано"
    targets = stock.get("sold") or []
    return ("❌ Продано: " + "; ".join(targets)) if targets else ""


def with_stock(html, stock):
    lines = [line for line in html.splitlines() if not line.startswith(("📏 ", "🎨 ", "❌ Продано"))]
    after = next((i+1 for i, line in enumerate(lines) if line.startswith("📦 ")), len(lines))
    if stock.get("sizes") and stock.get("state") not in {"review", "sold"}:
        lines.insert(after, "📏 Размеры: " + escape("; ".join(stock["sizes"])))
    elif any(line.startswith("📏 ") for line in html.splitlines()):
        lines.insert(after, "📏 Размеры: уточняйте у менеджера")
    if stock.get("colors") and stock.get("state") != "sold":
        lines.insert(after, "🎨 Цвета: " + escape(stock["colors"]))
    if stock.get("state") == "partial":
        lines.insert(after, escape(sold_label(stock)))
    return "\n".join(lines)
