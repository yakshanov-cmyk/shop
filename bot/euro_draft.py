"""Prepare the daily euro rate for moderator approval."""
import datetime as dt
import xml.etree.ElementTree as ET

import requests

from instant import MSK, OWNER, api, tg


def rate_text(day):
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
    shop = f"{round(official * 1.05, 2):.2f}".replace(".", ",")
    base = f"{official:.4f}".replace(".", ",")
    return (f"💶 <b>Курс евро на {day:%d.%m.%Y}</b>\n\n"
            f"Для расчёта заказов ItalBridge: <b>1 € = {shop} ₽</b>.\n"
            f"Официальный курс Банка России: {base} ₽. Курс магазина включает надбавку 5 %.")


def send():
    day = dt.datetime.now(MSK).date()
    key = f"eur-{day.isoformat()}"
    draft = api(f"/api/idraft?key={key}")
    if not draft.get("key"):
        if not draft.get("missing"):
            raise RuntimeError("Unexpected draft lookup response")
        draft = {"key": key, "html": rate_text(day), "srcDate": int(dt.datetime.now().timestamp() * 1000)}
    if api(f"/api/dec?key={key}"):
        return
    lana = api("/api/state").get("lana")
    buttons = {"inline_keyboard": [[{"text": "✅ Опубликовать", "callback_data": f"ipub:{key}"},
                                    {"text": "❌ Отклонить", "callback_data": f"irej:{key}"}]]}
    for chat, field in ((OWNER, "msg"), (lana, "manager_msg")):
        if not chat:
            raise RuntimeError("Missing moderator chat")
        if draft.get(field) or (field == "manager_msg" and chat == OWNER):
            continue
        receipt = tg("sendMessage", chat_id=chat, text="Черновик на согласование\n\n" + draft["html"],
                     parse_mode="HTML")
        if str(receipt["chat"]["id"]) != str(chat):
            raise RuntimeError("Unexpected Telegram recipient")
        draft[field] = receipt["message_id"]
        draft["chat"] = OWNER
        if not api("/api/idraft", draft).get("ok"):
            raise RuntimeError("Could not save draft")
    for chat, field in ((OWNER, "msg"), (lana, "manager_msg")):
        if field in draft and not draft.get(field + "_ready"):
            tg("editMessageReplyMarkup", chat_id=chat, message_id=draft[field], reply_markup=buttons)
            draft[field + "_ready"] = True
            if not api("/api/idraft", draft).get("ok"):
                raise RuntimeError("Could not save delivery receipt")
            print("Euro draft confirmed:", day.isoformat(), field, flush=True)


if __name__ == "__main__":
    send()
