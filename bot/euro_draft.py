"""Prepare the daily euro rate for moderator approval."""
import os
import time
import datetime as dt
import xml.etree.ElementTree as ET

import requests

from instant import EURO_CATALOG_BUTTON, MSK, OWNER, api, tg
from delivery import send_once


def official_rate(day):
    response = requests.get("https://www.cbr.ru/scripts/XML_daily.asp",
                            params={"date_req": day.strftime("%d/%m/%Y")}, timeout=30)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    effective = dt.datetime.strptime(root.attrib["Date"], "%d.%m.%Y").date()
    if effective > day or (day - effective).days > 14:
        raise ValueError("Unexpected effective date")
    euro = root.find("./Valute[CharCode='EUR']")
    official = float(euro.findtext("Value").replace(",", ".")) / int(euro.findtext("Nominal"))
    if official <= 0:
        raise ValueError("Invalid euro rate")
    return effective, official


def rate_text(day):
    effective, official = official_rate(day)
    if effective < day:
        trend = f"Сегодня продолжает действовать курс ЦБ от {effective:%d.%m}. По сравнению со вчерашним днем курс не изменился."
    else:
        _, previous = official_rate(day - dt.timedelta(days=1))
        change = official - previous
        if abs(change) < 0.00005:
            trend = "По сравнению со вчерашним днем официальный курс евро не изменился."
        else:
            direction = "вырос" if change > 0 else "снизился"
            percent = f"{abs(change) / previous * 100:.2f}".replace(".", ",")
            amount = f"{abs(change):.4f}".rstrip("0").rstrip(".").replace(".", ",")
            trend = f"По сравнению со вчерашним днем официальный курс евро {direction} на {amount} ₽ ({percent} %)."
    weekdays = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")
    shop = f"{round(official * 1.05, 2):.2f}".replace(".", ",")
    mood = (
        "Начинаем неделю с курса евро.",
        "Начинаем день с курса евро.",
        "Уже середина недели!",
        "Смотрим, что сегодня с евро.",
        "До выходных рукой подать!",
        "Хороших выходных!",
        "Хорошего воскресенья!",
    )
    icon = "📈" if "вырос" in trend else "📉" if "снизился" in trend else "➖"
    return (f"Доброе утро! ☕️ Сегодня {weekdays[day.weekday()]}, {day:%d.%m.%Y}. "
            f"{mood[day.weekday()]}\n\n"
            f"💶 <b>Курс для заказов ItalBridge: 1 € = {shop} ₽</b>\n\n"
            f"{icon} {trend}\n\n"
            "Удачных находок! 🛍️")


def send():
    start = int(os.environ.get("EURO_SEND_FROM", "0"))
    end = int(os.environ.get("EURO_SEND_UNTIL", "0"))
    day = dt.datetime.now(MSK).date()
    key = f"eur-{day.isoformat()}"
    draft = api(f"/api/idraft?key={key}")
    if not draft.get("key"):
        if not draft.get("missing"):
            raise RuntimeError("Unexpected draft lookup response")
        draft = {"key": key, "srcDate": int(dt.datetime.now().timestamp() * 1000)}
    if api(f"/api/dec?key={key}"):
        return
    if draft.get("format_version") != 3:
        draft["html"] = rate_text(day)
        draft["format_version"] = 3
        for field in ("msg", "manager_msg"):
            draft.pop(field + "_ready", None)
        if not api("/api/idraft", draft).get("ok"):
            raise RuntimeError("Could not save revised draft")
    lana = api("/api/state").get("lana")
    buttons = {"inline_keyboard": [[{"text": "✅ Опубликовать", "callback_data": f"ipub:{key}"},
                                    {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}], [EURO_CATALOG_BUTTON]]}
    if start > time.time():
        time.sleep(max(0, start - time.time()))
    incomplete = False
    for chat, field in ((OWNER, "msg"), (lana, "manager_msg")):
        if not chat:
            incomplete = True
            print("Morning draft recipient unavailable:", field, flush=True)
            continue
        if field == "manager_msg" and chat == OWNER:
            continue
        try:
            if not draft.get(field):
                if end and not start <= time.time() < end:
                    print("Skipped euro send outside the planned window:", day.isoformat(), field, flush=True)
                    incomplete = True
                    continue
                receipt = send_once(api, lambda: tg("sendMessage", chat_id=chat, text="Черновик на согласование\n\n" + draft["html"],
                                    parse_mode="HTML"), "greeting:" + key, chat)
                if str(receipt["chat"]["id"]) != str(chat):
                    raise RuntimeError("Unexpected Telegram recipient")
                draft[field] = receipt["message_id"]
                draft["chat"] = OWNER
                print("Euro draft receipt stored:", day.isoformat(), field, flush=True)
                if not api("/api/idraft", draft).get("ok"):
                    raise RuntimeError("Could not save draft")
            if not draft.get(field + "_ready"):
                tg("editMessageText", chat_id=chat, message_id=draft[field], reply_markup=buttons,
                   text="Черновик на согласование\n\n" + draft["html"], parse_mode="HTML")
                draft[field + "_ready"] = True
                if not api("/api/idraft", draft).get("ok"):
                    raise RuntimeError("Could not save approval readiness")
                print("Euro draft confirmed:", day.isoformat(), field, flush=True)
        except Exception as error:
            incomplete = True
            print("Morning draft incomplete:", field, type(error).__name__, flush=True)
    if incomplete:
        raise RuntimeError("Morning draft or reviewer delivery incomplete")



if __name__ == "__main__":
    send()
