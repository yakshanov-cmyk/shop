"""Private editorial calendar: prepare only, review exact revision, publish once.

No inventory, prices, private calendar or credentials are stored in the repository.
The live workflow consumes ITALBRIDGE_PLAN_B64 (gzip + base64 JSON) from Actions.
"""
import base64
import datetime as dt
import gzip
import hashlib
import html
import io
import json
import os
import re
import sys
from pathlib import Path

MSK = dt.timezone(dt.timedelta(hours=3))
FIELDS = ('time', 'rubric', 'topic', 'format', 'materials', 'cta', 'metric', 'draft_at')
DATE = re.compile(r'2027-\d{2}-\d{2}\Z')
CATALOG = 'https://t.me/ItalBridgeBot/shop'


def load_plan(encoded):
    raw = gzip.decompress(base64.b64decode(encoded.strip(), validate=True))
    if len(raw) > 500_000:
        raise ValueError('calendar too large')
    data = json.loads(raw)
    expected = {(dt.date(2027, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(365)}
    if not isinstance(data, dict) or set(data) != expected:
        raise ValueError('calendar must contain exactly 365 dates')
    for day, entry in data.items():
        if not isinstance(entry, dict) or any(not isinstance(entry.get(k), str) or not entry[k].strip() or len(entry[k]) > 1200 for k in FIELDS):
            raise ValueError('bad calendar entry')
        if entry['draft_at'] != '11:00' or entry['time'] != ('12:00' if dt.date.fromisoformat(day).weekday() >= 5 else '18:00'):
            raise ValueError('unexpected Moscow schedule')
    return data


def now_msk():
    return dt.datetime.now(MSK)


def slot_open(now, day, hhmm, minutes=30):
    start = dt.datetime.combine(dt.date.fromisoformat(day), dt.time.fromisoformat(hhmm), MSK)
    return start <= now < start + dt.timedelta(minutes=minutes)


def root_key(day):
    return 'plan-current-' + day


def draft_key(day, version):
    return f'plan-{day}-v{version}'


def fingerprint(caption, file_id):
    return hashlib.sha256((caption + '\0' + file_id).encode()).hexdigest()


def poll_for(entry):
    if entry['format']!='Опрос': return None
    title=entry['topic'].strip().rstrip('?')
    if title.startswith('Какие сумки искать в первую очередь:'):
        return {'question':'Какие сумки искать в первую очередь?', 'options':['Furla','Michael Kors','Другие бренды']}
    choices=title.rsplit(': ',1)[-1].split(' или ')
    if len(choices)==2 and all(1<=len(c.strip())<=100 for c in choices):
        return {'question':title+'?', 'options':[c.strip() for c in choices]}
    return None


def review_hash(record):
    if record.get('poll'):
        return fingerprint(record['html'],json.dumps(record['poll'],ensure_ascii=False,sort_keys=True,separators=(',',':')))
    return fingerprint(record['html'],record['editorial_photo'])


def safe_text(value):
    """Generated editorial advice cannot masquerade as live inventory or an offer."""
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not 80 <= len(value) <= 740 or re.search(r'https?://|t\.me/|@\w+|\d[\d\s.,–-]*\s*(?:тыс\.?\s*)?(?:₽|€|%|рубл|евро)', value, re.I):
        return False
    if re.search(r'\b(?:в наличии|остал[ао]сь\s+\d|последн\w+ экземпляр|прямо сейчас в продаже|гарантируем доставку|уже выкупили|мы привезли|купили у нас|отзывы наших клиентов)\b', value, re.I):
        return False
    return True


def fallback(entry):
    topic = entry['topic']
    # Omit the marketing budget or number when there is no verified priced item.
    topic = re.sub(r'\s*(?:до|около|в районе|от)?\s*\d[\d\s–-]*\s*(?:тыс\.?\s*)?₽', '', topic, flags=re.I).strip(' ,;:')
    rubric = entry['rubric']
    if rubric == 'Выбираем вместе':
        bridge = 'Интересно, какой вариант вам ближе. Ваши ответы помогут выбрать следующие модели для поиска.'
    elif rubric == 'Стиль без переплат':
        bridge = 'Начните с вещей, которые уже есть в гардеробе: аксессуар должен сочетаться с ними, а не требовать еще нескольких покупок.'
    elif rubric == 'Стоит ли брать?':
        bridge = 'Перед заказом стоит уточнить размеры, материал и итоговую стоимость. Не спешите принимать решение только по одному красивому фото.'
    elif rubric == 'За кулисами':
        bridge = 'До оплаты важно согласовать конкретную модель, цену и детали доставки. Если что-то непонятно, лучше уточнить заранее.'
    elif rubric == 'Находки недели':
        bridge = 'Сегодня собираем пожелания к подборке. Конкретную модель, ее наличие и стоимость проверим по актуальным предложениям перед заказом.'
    elif rubric == 'Найдем по запросу':
        bridge = 'Для поиска пригодятся фото или описание, желаемые цвет, размер и бюджет. Наличие и итоговую цену уточним отдельно.'
    else:
        bridge = 'Хочется, чтобы канал помогал выбирать вещи обдуманно. Ваши пожелания подскажут, что искать и о чем рассказать дальше.'
    return f'{topic}\n\n{bridge}\n\n{entry["cta"]}'[:740]


def generate(entry, previous=None):
    import requests
    token = os.environ.get('GITHUB_TOKEN', '')
    if token:
        try:
            prompt = ('Ты редактор магазина ItalBridge. Напиши живой короткий пост по теме, 300–650 символов, на русском, один призыв. '
                      'Отвечай JSON с единственным полем text. Только полезная редакционная идея, никакой выдуманной цены, скидки, наличия, отзывов, продаж, '
                      'срока или товара. Если тема про находки, создай приглашение к подбору, а не карточку фиктивного товара. '
                      'Не добавляй URL и телефоны. Не описывай несуществующие фотографии. Тема и формат: ' + json.dumps({k:entry[k] for k in ('rubric','topic','format','cta')}, ensure_ascii=False))
            if previous:
                prompt += '\nПредыдущий вариант возвращен владельцем: предложи другой ракурс и формулировку; не меняй тему.'
            res = requests.post('https://models.github.ai/inference/chat/completions', timeout=30,
                headers={'Authorization':'Bearer '+token,'Accept':'application/vnd.github+json','Content-Type':'application/json'},
                json={'model':'openai/gpt-4o-mini','temperature':0.65,'response_format':{'type':'json_object'},'messages':[{'role':'user','content':prompt}]})
            if res.ok:
                text = json.loads(res.json()['choices'][0]['message']['content'])['text']
                if safe_text(text):
                    return text.strip(), False
        except (ValueError, KeyError, TypeError, IndexError, requests.RequestException):
            pass
    text = fallback(entry)
    if not safe_text(text):
        raise ValueError('editorial draft needs manual preparation')
    if previous and text == previous:
        text = f'{entry["rubric"]}: новый ракурс\n\n' + text[:690]
    return text, True


def cover(entry):
    """Original editorial cover; explicitly no simulated product photography."""
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new('RGB',(1080,1080),'#F1EDE5'); dr = ImageDraw.Draw(im)
    def font(size,bold=False):
        candidates = [Path(__file__).parent/'fonts'/('Inter-Bold.otf' if bold else 'Inter-Regular.otf'),
                      Path('/usr/share/fonts/truetype/dejavu')/('DejaVuSans-Bold.ttf' if bold else 'DejaVuSans.ttf')]
        return ImageFont.truetype(str(next(p for p in candidates if p.exists())),size)
    dr.rectangle((0,0,1080,184),fill='#253D35'); dr.text((70,58),'ITALBRIDGE',font=font(48,True),fill='#FFFFFF')
    dr.rectangle((70,245,1010,250),fill='#AB8B62')
    dr.text((70,300),entry['rubric'].upper(),font=font(37,True),fill='#755537')
    title = re.sub(r'\s*(?:до|около|в районе|от)?\s*\d[\d\s–-]*\s*(?:тыс\.?\s*)?₽', '', entry['topic'], flags=re.I).strip(' ,;:')
    f = font(57,True); lines=[]; line=''
    for word in title.split():
        proposed=(line+' '+word).strip()
        if dr.textlength(proposed,font=f)>930 and line:
            lines.append(line); line=word
        else: line=proposed
    if line: lines.append(line)
    if len(lines)>7: raise ValueError('cover headline too long')
    y=390
    for ln in lines: dr.text((70,y),ln,font=f,fill='#253D35'); y+=76
    dr.rectangle((70,948,1010,953),fill='#AB8B62'); dr.text((70,980),'РЕДАКЦИОННАЯ РУБРИКА',font=font(28),fill='#755537')
    out=io.BytesIO();im.save(out,format='JPEG',quality=92);out.seek(0);return out


def controls(day,rev):
    return {'inline_keyboard':[[{'text':'✅ Согласовать','callback_data':f'plan:approve:{day}:{rev}'},
                                 {'text':'✏️ На правку','callback_data':f'plan:revise:{day}:{rev}'}],
                                [{'text':'⏭ Пропустить','callback_data':f'plan:skip:{day}:{rev}'}]]}


def prepare(api,tg,send_once,entry,day,owner,now,requested_rev=None,writer=generate,make_cover=cover):
    if day != now.date().isoformat(): return 'stale'
    root = api('/api/idraft?key='+root_key(day))
    if not root.get('key') and not root.get('missing'): raise RuntimeError('calendar state unavailable')
    old_rev = int(root.get('revision',0))
    old_key = draft_key(day,old_rev) if old_rev else None
    if requested_rev is not None:
        if old_rev == requested_rev + 1 and not root.get('ready'):
            rev=old_rev  # recover after storing root, before showing controls
        elif old_rev != requested_rev: return 'stale revision'
        else:
            dec=api('/api/dec?key='+old_key)
            if dec.get('d')!='plan_revision' or dec.get('approved_by')!=owner: return 'not requested'
            rev=old_rev+1
        # An alternative cannot be delivered after the day's publication window begins.
        if now.time() >= dt.time.fromisoformat(entry['time']): return 'expired revision'
    else:
        if not slot_open(now,day,entry['draft_at'],45): return 'outside draft window'
        if old_rev and root.get('ready'): return 'already delivered'
        rev=old_rev or 1
    if rev>8: return 'revision limit'
    key=draft_key(day,rev)
    record=api('/api/idraft?key='+key)
    if not record.get('key'):
        if not record.get('missing'): raise RuntimeError('draft lookup failed')
        previous=api('/api/idraft?key='+old_key).get('text') if requested_rev and old_key else None
        poll=poll_for(entry)
        if poll:
            if requested_rev:
                # The question is still that day's theme, but the wording and order are new.
                poll['question']='Ваш выбор: '+poll['question']
                poll['options']=list(reversed(poll['options'])) if rev%2==0 else poll['options']
            text=poll['question']+'\n\n'+'\n'.join(f'{i+1}. {opt}' for i,opt in enumerate(poll['options']))
            reserve=False
        else:
            text,reserve=writer(entry,previous)
            if not safe_text(text): raise ValueError('draft failed editorial guard')
        record={'key':key,'day':day,'revision':rev,'chat':owner,'text':text,'html':html.escape(text,quote=False),'publication':entry['time'],'reserve':reserve}
        if poll: record['poll']=poll
        if not api('/api/idraft',record).get('ok'): raise RuntimeError('draft save failed')
    if record.get('chat')!=owner or record.get('day')!=day or record.get('revision')!=rev: raise RuntimeError('draft identity mismatch')
    if not record.get('msg') or (not record.get('poll') and not record.get('editorial_photo')):
        # Avoid delivery after a delayed Actions run; the send journal blocks unknown repeats.
        prefix=f'📝 Черновик ItalBridge на {day} {entry["time"]} МСК (v{rev})\n'
        if record.get('reserve'): prefix+='Резервный текст: проверьте формулировки.\n'
        private=prefix+'\n'+record['html']
        if record.get('poll'):
            receipt=send_once(api,lambda:tg('sendMessage',chat_id=owner,text=private+'\n\nФормат публикации: анонимный опрос.',parse_mode='HTML'),'plan-draft:'+key,owner)
        else:
            receipt=send_once(api,lambda:tg('sendPhoto',files={'photo':('cover.jpg',make_cover(entry),'image/jpeg')},chat_id=owner,caption=private,parse_mode='HTML'),
                              'plan-draft:'+key,owner,'photo')
            record['editorial_photo']=receipt['photo'][-1]['file_id']
        record['msg']=receipt['message_id'];record['hash']=review_hash(record)
        if not api('/api/idraft',record).get('ok'): raise RuntimeError('receipt save failed')
    current={'key':root_key(day),'day':day,'revision':rev,'msg':record['msg'],'owner':owner,'hash':record['hash'],'publication':entry['time'],'ready':False}
    if not api('/api/idraft',current).get('ok'): raise RuntimeError('current revision save failed')
    tg('editMessageReplyMarkup',chat_id=owner,message_id=record['msg'],reply_markup=controls(day,rev))
    current['ready']=True
    if not api('/api/idraft',current).get('ok'): raise RuntimeError('review readiness save failed')
    return 'draft delivered'


def publish(api,tg,send_once,entry,day,owner,channel,now,enabled=False):
    if not enabled: return 'publication disabled'
    if day!=now.date().isoformat() or not slot_open(now,day,entry['time'],25): return 'outside publication window'
    root=api('/api/idraft?key='+root_key(day))
    if not root.get('ready') or root.get('owner')!=owner or root.get('publication')!=entry['time']: return 'no review ready'
    key=draft_key(day,root['revision']); record=api('/api/idraft?key='+key); dec=api('/api/dec?key='+key)
    if dec.get('published'): return 'already published'
    if dec.get('d')!='plan_approved' or dec.get('approved_by')!=owner or dec.get('msg')!=record.get('msg'): return 'not approved'
    if not (record.get('poll') or record.get('editorial_photo')) or record.get('chat')!=owner: return 'invalid draft'
    expected=review_hash(record)
    if not (expected==record.get('hash')==root.get('hash')==dec.get('hash') and root.get('msg')==record.get('msg')): return 'changed after approval'
    if record.get('poll'):
        poll=record['poll']
        sender=lambda:tg('sendPoll',chat_id=channel,question=poll['question'],options=[{'text':x} for x in poll['options']],is_anonymous=True)
    else:
        sender=lambda:tg('sendPhoto',chat_id=channel,photo=record['editorial_photo'],caption=record['html'],parse_mode='HTML',reply_markup={'inline_keyboard':[[{'text':'🛍 Открыть каталог','url':CATALOG}]]})
    receipt=send_once(api,sender,'plan-publication:'+day,channel)
    n=receipt['message_id']
    if not api('/api/published',{'key':key,'post':n}).get('ok'): raise RuntimeError('publication receipt not saved')
    tg('editMessageReplyMarkup',chat_id=owner,message_id=record['msg'],reply_markup={'inline_keyboard':[[{'text':f'✅ Опубликовано №{n}','url':f'https://t.me/buyitru/{n}'}]]})
    return 'published'


def preview(api,tg,send_once,data,owner,now,writer=generate,make_cover=cover):
    """Manual private sample, independent of all approval and publishing state."""
    candidates=[d for d in sorted(data) if d>=now.date().isoformat() and not poll_for(data[d])]
    if not candidates: return 'no upcoming preview entry'
    day=candidates[0]; entry=data[day]
    text,reserve=writer(entry)
    if not safe_text(text): raise ValueError('preview failed editorial guard')
    prefix=f'🧪 ТЕСТ ItalBridge — пример черновика на {day} {entry["time"]} МСК\n'
    if reserve: prefix+='Резервный текст: проверьте формулировки.\n'
    caption=prefix+'\n'+html.escape(text,quote=False)+'\n\nТолько предпросмотр. В канал ничего не опубликовано.'
    receipt=send_once(api,lambda:tg('sendPhoto',files={'photo':('cover.jpg',make_cover(entry),'image/jpeg')},chat_id=owner,caption=caption,parse_mode='HTML'),
                      'plan-preview:'+now.date().isoformat(),owner,'photo')
    return 'preview already delivered' if receipt.get('_reused') else 'private preview delivered'


def main():
    if os.environ.get('ITALBRIDGE_PLAN_ENABLED')!='true':
        return print('Editorial calendar disabled')
    from instant import OWNER, CHANNEL, api, tg
    from delivery import send_once
    data=load_plan(os.environ['ITALBRIDGE_PLAN_B64']); now=now_msk(); day=now.date().isoformat()
    mode=sys.argv[1]
    if mode=='preview':
        if os.environ.get('ITALBRIDGE_PLAN_PUBLICATION')!='false': return print('Preview requires publications disabled')
        return print(preview(api,tg,send_once,data,OWNER,now))
    if day not in data: return print('No date in calendar')
    if mode=='publish': result=publish(api,tg,send_once,data[day],day,OWNER,CHANNEL,now,os.environ.get('ITALBRIDGE_PLAN_PUBLICATION')=='true')
    elif mode=='revise':
        payload=json.loads(os.environ.get('PLAN_PAYLOAD','{}'))
        if payload.get('day')!=day or type(payload.get('revision')) is not int: return print('Invalid or stale revision')
        result=prepare(api,tg,send_once,data[day],day,OWNER,now,payload['revision'])
    elif mode=='draft': result=prepare(api,tg,send_once,data[day],day,OWNER,now)
    else: raise ValueError('unknown mode')
    print(result)


if __name__=='__main__':
    try: main()
    except Exception as error:
        # Never print plan, token, model response, request URL or private recipient.
        print('Editorial job stopped:',type(error).__name__,file=sys.stderr)
        sys.exit(1)
