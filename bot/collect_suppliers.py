"""Collect recent supplier posts from public Telegram channel previews."""
import datetime as dt
import json
import os
from concurrent.futures import ThreadPoolExecutor
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from instant import OWNER, ROOT, TMP, api, deliver_prepared, git, make_draft, push_with_retry, supplier_slot_open, tg
from delivery import send_once
from gallery import allowed_cdn
from editorial import editorial_type
from stock import caption_text, inspect as inspect_stock, read_source

CHANNELS = ("italianshops", "italianshopsman")


def posts(channel, cutoff):
    before = None
    while True:
        response = requests.get(f"https://t.me/s/{channel}", params={"before": before} if before else {}, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        messages = soup.select(".tgme_widget_message[data-post]")
        if not messages:
            raise RuntimeError(f"Public preview unavailable for {channel}")
        ids = []
        reached_cutoff = False
        for message in messages:
            source, number = message["data-post"].split("/")
            if source.lower() != channel:
                continue
            ids.append(int(number))
            date = dt.datetime.fromisoformat(message.select_one(".tgme_widget_message_date time")["datetime"]).timestamp()
            if date < cutoff:
                reached_cutoff = True
                continue
            caption = message.select_one(".tgme_widget_message_text")
            images = []
            for node in message.select(".tgme_widget_message_photo_wrap[style]"):
                match = re.search(r"""url\(['"]?([^'")]+)""", node["style"])
                if match:
                    url = match[1]
                    host = urlparse(url).hostname or ""
                    if url.startswith("https://") and host.endswith((".telegram-cdn.org", ".telesco.pe", ".cdn-telegram.org", ".cdn-telegram.me")):
                        images.append(url)
                    else:
                        raise RuntimeError("Unexpected Telegram image host")
            video = next(((node.get("src") or node.get("data-src")) for node in message.select("video[src], video[data-src], video source[src]")
                          if allowed_cdn(node.get("src") or node.get("data-src") or "")), None)
            record_text = caption_text(caption)
            if (record_text and images) or video or editorial_type(record_text, False, False, False):
                media = [{"kind": "photo", "url": url} for url in images[:5]]
                if video:
                    media.append({"kind": "video", "url": video})
                yield {"src": channel, "srcMsg": int(number), "date": int(date * 1000),
                       "text": record_text, "group": f"{channel}-{number}", "media": media}, images
        if not ids or (before and min(ids) >= before):
            raise RuntimeError(f"Pagination stopped advancing for {channel}")
        if reached_cutoff or not soup.select_one(".tme_messages_more[data-before]"):
            return
        before = min(ids)


def download_images(urls):
    paths = []
    for index, url in enumerate(urls[:6]):
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        path = Path(TMP) / f"supplier-{index}.jpg"
        path.write_bytes(response.content)
        paths.append(str(path))
    return paths


def prepare_collection(batch, slot=None):
    cutoff = (slot or time.time()) - 48 * 3600
    deadline = slot - 60 if slot else None
    for channel in CHANNELS:
        try:
            for post, urls in posts(channel, cutoff):
                if deadline and time.time() >= deadline:
                    batch["failed"].update(CHANNELS)
                    return
                key = f"{channel}:{post['srcMsg']}"
                signature = post.get("text", "")
                if batch["seen"].get(key) == signature:
                    continue
                batch["posts"].pop(key, None)
                batch["price_reviews"].pop(key, None)
                try:
                    draft = api(f"/api/idraft?key={key}")
                    if not draft.get("key") and not draft.get("missing"):
                        raise RuntimeError("Unexpected draft lookup response")
                    staged = []
                    if not draft.get("key"):
                        make_draft(post, lambda: download_images(urls), stage=staged.append,
                                   price_review=lambda reason: batch["price_reviews"].__setitem__(key, reason))
                    if staged:
                        media_bytes = lambda item: len(item[3][3]) if item and item[3] else 0
                        if media_bytes(staged[0]) + sum(map(media_bytes, batch["posts"].values())) > 96 * 1024 * 1024:
                            raise RuntimeError("Supplier preparation media budget reached")
                    if staged or draft.get("key"):
                        batch["posts"][key] = staged[0] if staged else None
                    batch["seen"][key] = signature
                except Exception as error:
                    print(f"{channel}: preparation {type(error).__name__}", flush=True)
                    batch["failed_items"].add(key)
                else:
                    batch["failed_items"].discard(key)
        except Exception as error:
            print(f"{channel}: {type(error).__name__}", flush=True)
            batch["failed"].add(channel)
        else:
            batch["failed"].discard(channel)


def deliver_collection(batch):
    if not supplier_slot_open():
        print("Skipped stale supplier slot", flush=True)
        return
    lana = api("/api/state").get("lana")
    created = 0
    failures = len(batch["failed"]) + len(batch["failed_items"])
    for key, prepared in sorted(batch["posts"].items(), key=lambda entry: entry[1] is None):
        if not supplier_slot_open():
            print("Supplier slot closed; remaining posts stay for next window", flush=True)
            return
        stage = "owner_lookup"
        try:
            draft = api(f"/api/idraft?key={key}")
            if not draft.get("key") and prepared:
                if not draft.get("missing"):
                    raise RuntimeError("Unexpected draft lookup response")
                stage = "owner_delivery"
                draft = deliver_prepared(prepared)
                created += not draft.get("_reused")
                print(f"Supplier owner card {'receipt recovered' if draft.get('_reused') else 'accepted'}: {key}", flush=True)
            if draft.get("chat") == OWNER and lana and lana != OWNER and not draft.get("supplier_copy"):
                stage = "manager_decision"
                decision = api(f"/api/dec?key={key}")
                if decision:
                    print(f"Supplier manager copy skipped; existing decision: {key}", flush=True)
                    continue
                markup = {"inline_keyboard": [[{"text": "✅ Опубликовать", "callback_data": f"ipub:{key}"},
                                               {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
                stage = "manager_copy"
                copy = send_once(api, lambda: tg("copyMessage", chat_id=lana, from_chat_id=OWNER,
                                 message_id=draft["msg"], reply_markup=markup), "reviewer-copy:" + key, lana)
                stage = "manager_receipt_store"
                if not api("/api/idraft", {**draft, "supplier_copy": copy["message_id"]}).get("ok"):
                    raise RuntimeError("Could not save supplier reviewer copy")
                print(f"Supplier manager card {'receipt recovered' if copy.get('_reused') else 'accepted'}: {key}", flush=True)
        except Exception as error:
            print(f"Supplier card incomplete: {type(error).__name__}; source={key}; stage={stage}", flush=True)
            failures += 1
    if not supplier_slot_open():
        print("Supplier slot closed before summary", flush=True)
        return
    status = (f"Новых черновиков на согласование: {created}." if created else
              "Новых черновиков на согласование нет.")
    if failures:
        status += " Подборка неполная: не все источники или карточки удалось обработать."
    reviews = batch["price_reviews"]
    if reviews:
        labels = (("multiple_prices", "Несколько разных цен"), ("discount_conflict", "Цены и скидка не сходятся"))
        for reason, label in labels:
            keys = sorted(key for key, issue in reviews.items() if issue == reason)
            if not keys:
                continue
            links = ", ".join("https://t.me/" + key.replace(":", "/") for key in keys[:4])
            extra = f" (+{len(keys) - 4})" if len(keys) > 4 else ""
            status += f"\n⚠️ {label} ({len(keys)}), нужны уточнения: {links}{extra}."
        print(f"Supplier price reviews: {len(reviews)}", flush=True)
    text = "ItalBridge · Проверка поставщиков завершена. " + status
    for role, chat in (("owner", OWNER), ("manager", lana)):
        if not chat or (role == "manager" and chat == OWNER):
            continue
        try:
            slot = os.environ.get("SUPPLIER_SLOT_AT")
            if slot:
                sent = send_once(api, lambda: tg("sendMessage", chat_id=chat, text=text, disable_web_page_preview=True), "supplier-summary:" + slot, chat)
            else:
                sent = tg("sendMessage", chat_id=chat, text=text, disable_web_page_preview=True)
            if str(sent["chat"]["id"]) != str(chat) or not sent.get("message_id"):
                raise RuntimeError("Unexpected Telegram receipt")
            if sent.get("_reused"):
                print(f"Collection summary receipt recovered without resending: {role}", flush=True)
            else:
                print(f"Collection summary accepted: {role}, new drafts: {created}", flush=True)
        except Exception as error:
            print(f"Summary delivery failed: {role}, {type(error).__name__}", flush=True)
            failures += 1
    if failures or not lana:
        raise RuntimeError("Supplier collection or reviewer delivery incomplete")


def collect():
    batch = {"posts": {}, "seen": {}, "failed": set(), "failed_items": set(), "price_reviews": {}}
    raw_slot = os.environ.get("SUPPLIER_SLOT_AT")
    if raw_slot and os.environ.get("SUPPLIER_EARLY_PREP") == "1":
        slot = int(raw_slot) / 1000  # Workflow validates and normalizes it first.
        def wait_until(target):
            delay = target - time.time()
            if delay > 0:
                time.sleep(delay)
        wait_until(slot - 20 * 60)
        if time.time() < slot - 60:
            prepare_collection(batch, slot)
            if time.time() < slot - 180:
                wait_until(slot - 180)
                prepare_collection(batch, slot)
        else:
            # An unusually late runner still tries inside the window, never afterwards.
            wait_until(slot)
            if supplier_slot_open():
                prepare_collection(batch)
            else:
                batch["failed"].update(CHANNELS)
        print(f"Supplier preparation complete: {len(batch['posts'])} candidates; {len(batch['failed'])} incomplete sources", flush=True)
        wait_until(slot)
    elif supplier_slot_open():
        prepare_collection(batch)
    deliver_collection(batch)


def review_catalog():
    if not supplier_slot_open():
        print("Skipped catalog review outside supplier window", flush=True)
        return
    git("pull", "-q", "--rebase", "origin", "main")
    path = Path(ROOT) / "catalog.json"
    with path.open(encoding="utf-8") as file:
        catalog = json.load(file)
    linked = [x for x in catalog["items"] if x.get("source") and x.get("stock", {}).get("state") != "sold"]
    # Rotate through older linked cards as the catalog grows, while checking the newest first.
    recent = linked[:12]
    older = linked[12:]
    if older:
        start = (int(time.time() // 43200) * 24) % len(older)
        recent += (older[start:] + older[:start])[:24]

    def inspect_item(item):
        try:
            text = read_source(item["source"])
        except requests.RequestException:
            return "unreadable", None
        if not text:
            return "unreadable", None
        stock = inspect_stock(text)
        if stock["state"] == "review":
            return "ambiguous", None
        if item.get("stock", {}).get("state") == "partial" and stock["state"] == "unknown":
            return "no_explicit_sale", None
        return (stock["state"] if stock["state"] != "unknown" else "no_explicit_sale"), stock

    changed = 0
    outcomes = dict.fromkeys(("unreadable", "ambiguous", "no_explicit_sale", "partial", "sold"), 0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        for item, (outcome, stock) in zip(recent, pool.map(inspect_item, recent)):
            outcomes[outcome] += 1
            if stock is not None and stock != item.get("stock"):
                item["stock"] = stock
                changed += 1
    if changed:
        with path.open("w", encoding="utf-8") as file:
            json.dump(catalog, file, ensure_ascii=False, indent=1)
        push_with_retry("Каталог: сверка размеров и наличия")
    print(f"Supplier catalog stock review: {len(recent)} checked, {changed} updated", flush=True)
    print("Supplier stock source outcomes:", json.dumps(outcomes, sort_keys=True), flush=True)


if __name__ == "__main__":
    try:
        collect()
    finally:
        review_catalog()
