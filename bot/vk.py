#!/usr/bin/env python3
"""Публикация в сообщество ВКонтакте ItalBridge (club232870356).
Для товарных фото используем ключ администратора (VK_WALL_TOKEN) и загрузку на стену.
VK_TOKEN остается доступным для текстовых вызовов CLI.

Использование:
  VK_WALL_TOKEN=… BOT_TOKEN=… python3 bot/vk.py --html-file post.html --file-id <file_id карточки в Telegram>
  VK_WALL_TOKEN=… python3 bot/vk.py --html-file post.html --photo card.jpg
  VK_TOKEN=… python3 bot/vk.py --text "Курс…"          (пост без фото)
Печатает: VK_OK <post_id> или VK_FAIL <причина>.
"""
import argparse, html, os, re, sys, time, requests

GID = 232870356
V = "5.199"


def vk(token, method, **p):
    p.update(access_token=token, v=V)
    r = requests.post("https://api.vk.com/method/" + method, data=p, timeout=60).json()
    if "error" in r:
        raise RuntimeError(f"{method}: {r['error'].get('error_msg')}")
    return r["response"]


def tg_to_vk(h):
    """HTML-подпись поста Telegram → текст для ВК (без разметки, без ссылок на Telegram)."""
    t = h
    # «💶 <s>СТАРАЯ</s> → <b>НОВАЯ</b> (−XX %)» → «💶 НОВАЯ (вместо СТАРАЯ, −XX %)»
    t = re.sub(r"<s>(.*?)</s>\s*→\s*<b>(.*?)</b>\s*\((−\s?\d+\s?%)\)", r"\2 (вместо \1, \3)", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = t.replace("🇮🇹 Оригинал из Италии · заказ — кнопкой под постом 👇", "🇮🇹 Оригинал из Италии\n🛍 Для заказа напишите нам в сообщения сообщества")
    t = re.sub(r"уточняйте у менеджера @\w+", "уточняйте в сообщениях сообщества", t)
    t = re.sub(r"\s*@\w+", "", t) if "@" in t else t
    t = re.sub(r"(https?://)?t\.me/\S+", "", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def upload_wall_photo(token, data):
    if not data:
        raise RuntimeError("Пустое фото для ВК")
    server = vk(token, "photos.getWallUploadServer", group_id=GID)
    response = requests.post(server["upload_url"], files={"photo": ("card.jpg", data, "image/jpeg")}, timeout=90)
    response.raise_for_status()
    uploaded = response.json()
    if not uploaded.get("photo") or uploaded["photo"] == "[]":
        raise RuntimeError("ВК не принял фото для стены")
    saved = vk(token, "photos.saveWallPhoto", group_id=GID,
               photo=uploaded["photo"], server=uploaded["server"], hash=uploaded["hash"])
    if not saved or not saved[0].get("id") or not saved[0].get("owner_id"):
        raise RuntimeError("ВК не вернул сохраненное фото стены")
    return saved[0]


def tg_file(bot, file_id):
    p = requests.get(f"https://api.telegram.org/bot{bot}/getFile", params={"file_id": file_id}, timeout=30).json()["result"]["file_path"]
    return requests.get(f"https://api.telegram.org/file/bot{bot}/{p}", timeout=60).content


def post(token, text, photo_bytes=None):
    if photo_bytes is None:
        return vk(token, "wall.post", owner_id=-GID, from_group=1, message=text)["post_id"]
    photo = upload_wall_photo(token, photo_bytes)
    att = f"photo{photo['owner_id']}_{photo['id']}"
    if photo.get("access_key"):
        att += "_" + photo["access_key"]
    vid = vk(token, "wall.post", owner_id=-GID, from_group=1, message=text,
             attachments=att)["post_id"]
    # Verify the exact attachment, without ever retrying the write.
    for pause in (0, 1, 2):
        if pause:
            time.sleep(pause)
        try:
            result = vk(token, "wall.getById", posts=f"-{GID}_{vid}")
            items = result if isinstance(result, list) else result.get("items", [])
            for item in items:
                if item.get("id") == vid and item.get("owner_id") == -GID:
                    for attachment in item.get("attachments") or []:
                        p = attachment.get("photo") or {}
                        if attachment.get("type") == "photo" and (p.get("owner_id"), p.get("id")) == (photo["owner_id"], photo["id"]):
                            return vid
        except (RuntimeError, ValueError, requests.RequestException):
            # Report a saved post ID so the operator does not publish a duplicate.
            pass
    raise RuntimeError(f"ВК создал запись №{vid}, но фото не подтверждено; не перепубликуйте")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--html-file"); a.add_argument("--text"); a.add_argument("--photo"); a.add_argument("--file-id")
    a.add_argument("--dry", action="store_true")
    o = a.parse_args()
    try:
        text = o.text if o.text else tg_to_vk(open(o.html_file, encoding="utf-8").read())
        if o.dry:
            print(text); sys.exit(0)
        with_photo = bool(o.photo or o.file_id)
        tok = os.environ.get("VK_WALL_TOKEN" if with_photo else "VK_TOKEN", "")
        if not tok:
            raise RuntimeError("Не настроен ключ ВКонтакте для этого типа публикации")
        data = open(o.photo, "rb").read() if o.photo else (tg_file(os.environ["BOT_TOKEN"], o.file_id) if o.file_id else None)
        print("VK_OK", post(tok, text, data))
    except Exception as e:
        print("VK_FAIL", str(e)[:200]); sys.exit(1)
