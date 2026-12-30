"""
test_bot.py — сквозная проверка Telegram-бота без Telegram и без root.

Обработчики aiogram получают настоящие апдейты (dp.feed_update), бот зовёт
настоящий `awg2 api` собранного awg2 в песочнице (sandbox.py), а сеть
Telegram подменена сессией, которая записывает вызовы Bot API.

Запуск:  python3 tests/test_bot.py [путь/к/dist/awg2.sh]
         (нужен aiogram: pip install -r awg_bot/requirements.txt)
"""
import asyncio
import datetime
import hashlib
import hmac
import itertools
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from urllib.parse import urlencode

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sandbox import *  # noqa: E402,F401,F403

try:
    import aiogram  # noqa: F401
except ImportError:
    print("aiogram не установлен — тест бота пропущен (pip install -r awg_bot/requirements.txt)")
    sys.exit(0)

import parts  # noqa: E402

# Тест идёт частями разом (tests/parts.py): у каждой части своя песочница и свой бот.
# Общее — окружение бота и помощники до первой метки «# ══ часть:», итог в конце
parts.run(__file__)
import aiohttp  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter  # noqa: E402
from aiogram.fsm.storage.base import StorageKey  # noqa: E402
from aiogram.types import (CallbackQuery, Chat, ChatMemberLeft, ChatMemberMember, ChatMemberUpdated,  # noqa: E402
                           InlineKeyboardMarkup, Message, MessageEntity, Sticker, StickerSet, Update, User)

# Как Telegram обходится с иконками (custom emoji) от бота: ok — показывает
# (Premium у владельца), strip — молча срезает, reject — отклоняет запрос
PREMIUM = {"mode": "strip"}
# Telegram не принимает адрес Mini App (например, IP вместо домена)
WEBAPP_REJECT = [False]
DELETE_FAIL = [None]        # исключение на deleteMessages (чистка уведомлений)
PACK = {"🖥": "111", "👥": "222", "🌐": "333", "🗑": "444", "⭐": "555", "💿": "666", "🟢": "777"}

# ── Окружение бота ────────────────────────────────────────
API = api_wrapper()
# Каскад до сервера «работает» только с входов 203.0.113.x — остальные проверку не проходят;
# у сервера есть IPv6, и он готов принимать клиентов
with open(API) as f:
    _w = f.read()
with open(API, "w") as f:
    f.write(_w.replace('api_main "$@"', 'entry_probe() { [[ "$1" == 203.0.113.* || "$1" == "[2a01:4f8:c0c:1234::1]:"* ]]; }\n'
                       'public_ip6() { echo 2a01:4f8:c0c:1234::1; }\napi_main "$@"'))
STATE = os.path.join(TMP, "botstate")
os.makedirs(STATE)
BOT_CONF = os.path.join(TMP, "awg-bot.conf")
with open(BOT_CONF, "w") as f:
    f.write("BOT_TOKEN=123456:" + "A" * 35 + "\nADMIN_ID=111\n")
os.environ.update(ENV)
# Кэш чтений выключен: тест меняет файлы сервера в обход awg2 между нажатиями
# (сам кэш проверяется отдельно — «Кэш вызовов awg2»)
os.environ.update(AWG_API_CACHE_TTL="0")
os.environ.update(AWG2_BIN=API, AWG_BOT_STATE=STATE, AWG_ADMINS_FILE=os.path.join(STATE, "admins.json"),
                  AWG_BOT_CONF=BOT_CONF, AWG_CERT_FULL=os.path.join(ROOT, "etc/awg2/cert/fullchain.pem"),
                  AWG_CERT_KEY=os.path.join(ROOT, "etc/awg2/cert/key.pem"))
sys.path.insert(0, os.path.join(HERE, "..", "awg_bot"))

from awgbot import admins, api as botapi, bot as botmod, jobs, store, ui, webapp  # noqa: E402

USER_NAMED = ("cl:v:", "tc:t:", "ex:pick:", "xr:delok:", "xr:delq:", "wo:v:", "adm:rm:", "diag:sn:", "mod:tag:",
              "ent:e:", "cl:ents:", "ex:ordup:", "cl:rt:", "cl:rts:", "xs:sk:")    # cl:rt, xs:sk — имена серверов

logging.getLogger("aiogram").setLevel(logging.WARNING)

jobs.POLL, jobs.EDIT_EVERY = 0.2, 0.0

os.makedirs(os.path.join(ROOT, "etc/amnezia/amneziawg"), exist_ok=True)
os.makedirs(os.path.join(ROOT, "root"), exist_ok=True)
with open(os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf"), "w") as f:
    f.write(OLD20)
for n in ("alice", "bob"):
    with open(os.path.join(ROOT, "root", n + "_awg2.conf"), "w") as f:
        f.write("[Interface]\nPrivateKey = X\nAddress = 10.23.45.2/32\n")


# AWG_DUMP_KB=файл — все экраны с раскладкой кнопок, для глаз
DUMP = open(os.environ["AWG_DUMP_KB"], "w") if os.environ.get("AWG_DUMP_KB") else None


class FakeSession(BaseSession):
    """Bot API без сети: запоминает вызовы, ведёт «чат» (какие сообщения
    бота живы и с кнопками ли они) и отвечает правдоподобно."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.chat = {}          # id сообщения бота → "screen" | "text" | "file"
        self.text = {}          # id сообщения бота → его текущий текст
        self.deleted = set()

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        self.sent.append((name, method))
        if DUMP and name in ("SendMessage", "EditMessageText") and method.reply_markup:
            DUMP.write("\n" + "═" * 60 + "\n" + (method.text or "")[:300] + "\n")
            for row in method.reply_markup.inline_keyboard:
                DUMP.write("  " + " | ".join(f"[{b.text}]" for b in row) + "\n")
        if name == "GetMe":
            return User(id=999, is_bot=True, first_name="Bot", username="testbot").as_(bot)
        if name == "DeleteMessage":
            self.deleted.add(method.message_id)
            self.chat.pop(method.message_id, None)
            return True
        if name == "DeleteMessages":
            if DELETE_FAIL[0]:
                raise DELETE_FAIL[0](method)
            self.deleted |= set(method.message_ids)
            for m in method.message_ids:
                self.chat.pop(m, None)
            return True
        if name == "SetChatMenuButton" and WEBAPP_REJECT[0] and method.menu_button.type == "web_app":
            raise TelegramBadRequest(method=method, message="Bad Request: BUTTON_URL_INVALID")
        if name == "GetStickerSet":
            return StickerSet(name=method.name, title="Icons", sticker_type="custom_emoji", stickers=[
                Sticker(file_id=f"f{i}", file_unique_id=f"u{i}", type="custom_emoji", width=100, height=100,
                        is_animated=False, is_video=False, emoji=e, custom_emoji_id=i) for e, i in PACK.items()])
        if name == "EditMessageReplyMarkup":
            if method.message_id in self.chat and not method.reply_markup:
                self.chat[method.message_id] = "text"
            return True
        if name in ("SendMessage", "EditMessageText", "SendDocument", "SendPhoto"):
            markup = getattr(method, "reply_markup", None)
            icons_in = "<tg-emoji" in (getattr(method, "text", None) or "") or (
                isinstance(markup, InlineKeyboardMarkup)
                and any(b.icon_custom_emoji_id for row in markup.inline_keyboard for b in row))
            if WEBAPP_REJECT[0] and isinstance(markup, InlineKeyboardMarkup) and any(
                    b.web_app for row in markup.inline_keyboard for b in row):
                raise TelegramBadRequest(method=method, message="Bad Request: BUTTON_URL_INVALID")
            if icons_in and PREMIUM["mode"] == "reject":
                raise TelegramBadRequest(method=method, message="Bad Request: custom emoji not allowed")
            entities, echo = None, markup
            if icons_in and PREMIUM["mode"] == "ok":
                entities = [MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="111")]
            elif icons_in and isinstance(markup, InlineKeyboardMarkup):
                echo = InlineKeyboardMarkup(inline_keyboard=[
                    [b.model_copy(update={"icon_custom_emoji_id": None}) for b in row] for row in markup.inline_keyboard])
            # В личном чате номера сообщений общие для обеих сторон
            mid = getattr(method, "message_id", None) or next(MSG_IDS)
            if method.chat_id == OWNER.id:
                self.chat[mid] = ("file" if name in ("SendDocument", "SendPhoto")
                                  else "screen" if method.reply_markup else "text")
                self.text[mid] = getattr(method, "text", None) or getattr(method, "caption", None) or ""
            return Message(message_id=mid, date=datetime.datetime.now(), chat=Chat(id=method.chat_id, type="private"),
                           text=getattr(method, "text", None), entities=entities,
                           reply_markup=echo if isinstance(echo, InlineKeyboardMarkup) else None).as_(bot)
        return True

    def texts(self):
        """Живые текстовые сообщения бота у владельца (без файлов)."""
        return [m for m, kind in self.chat.items() if kind != "file"]

    def screen_id(self):
        screens = [m for m, kind in self.chat.items() if kind == "screen"]
        return max(screens) if screens else 0

    async def stream_content(self, *args, **kwargs):
        raise NotImplementedError
        yield b""                                               # pragma: no cover

    async def close(self):
        pass


MSG_IDS = itertools.count(1)
SESSION = FakeSession()
BOT, DP = botmod.build(SESSION)
OWNER = User(id=111, is_bot=False, first_name="Owner", username="owner")
STRANGER = User(id=222, is_bot=False, first_name="Stranger")
seq = itertools.count(1)


def _msg(user, text, entities=None):
    return Message(message_id=next(MSG_IDS), date=datetime.datetime.now(), chat=Chat(id=user.id, type="private"),
                   from_user=user, text=text, entities=entities)


LAST_SAID = [0]


async def say(text, user=OWNER, entities=None):
    mark = len(SESSION.sent)
    msg = _msg(user, text, entities)
    LAST_SAID[0] = msg.message_id
    await DP.feed_update(BOT, Update(update_id=next(seq), message=msg))
    return SESSION.sent[mark:]


def btn(buttons, prefix):
    """callback_data кнопки с этим началом: номер снимка выбора каждый раз свой."""
    return next((d for _, d in buttons if d.startswith(prefix)), "noop")


def no_hourglass(label):
    """Ни одно сообщение бота не осталось висеть на «⏳ …»."""
    stuck = [SESSION.text[m] for m in SESSION.texts() if SESSION.text.get(m, "").startswith("⏳")]
    chk(f"{label}: нет повисших «⏳»", not stuck, stuck)


async def press(data, user=OWNER):
    """Нажатие кнопки на текущем экране (как в настоящем чате)."""
    mark = len(SESSION.sent)
    msg = _msg(user, "экран")
    if user is OWNER and SESSION.screen_id():
        msg = Message(message_id=SESSION.screen_id(), date=datetime.datetime.now(),
                      chat=Chat(id=user.id, type="private"), text="экран")
    cb = CallbackQuery(id=str(next(seq)), from_user=user, chat_instance="ci", data=data, message=msg)
    await DP.feed_update(BOT, Update(update_id=next(seq), callback_query=cb))
    return SESSION.sent[mark:]


def screen(sent):
    """Последний показанный экран: текст и кнопки (текст, данные)."""
    for name, m in reversed(sent):
        if name in ("SendMessage", "EditMessageText"):
            rows = m.reply_markup.inline_keyboard if m.reply_markup else []
            return m.text or "", [(b.text, b.callback_data or b.url or ("webapp:" + b.web_app.url if b.web_app else None))
                                  for row in rows for b in row]
    return "", []


def keyboard(sent):
    """Строки кнопок последнего экрана."""
    for name, m in reversed(sent):
        if name in ("SendMessage", "EditMessageText"):
            return m.reply_markup.inline_keyboard if m.reply_markup else []
    return []


def alerts(sent):
    return [m.text or "" for name, m in sent if name == "AnswerCallbackQuery"]


def docs(sent):
    return [m for name, m in sent if name == "SendDocument"]


async def until(cond, timeout=10):
    """Дождаться того, что делается в фоне."""
    for _ in range(int(timeout / 0.02)):
        if cond():
            return True
        await asyncio.sleep(0.02)
    return False


async def wait_jobs(timeout=60):
    for _ in range(int(timeout / 0.1)):
        if not jobs._tasks:
            return True
        await asyncio.sleep(0.1)
    return False


async def run():
    # ══ часть: a
    print("Доступ")
    text, _ = screen(await say("/start", STRANGER))
    chk("чужой видит отказ и свой ID", "Доступ запрещён" in text and "222" in text, text)
    chk("чужое нажатие отклонено", "⛔️ Нет доступа" in alerts(await press("cl", STRANGER)))
    for text in ("/startfoo", "/start@otherbot", "/startinv_x"):
        sent = await say(text, STRANGER)
        shown = screen(sent)[0]
        chk(f"чужому «{text}» — не меню со сводкой сервера", "AWG Toolza" not in shown and not keyboard(sent),
            [n for n, _ in sent])

    group = Chat(id=-1001234, type="supergroup", title="Группа")
    mark = len(SESSION.sent)
    await DP.feed_update(BOT, Update(update_id=next(seq), message=Message(
        message_id=next(MSG_IDS), date=datetime.datetime.now(), chat=group, from_user=OWNER, text="/start")))
    chk("в группе бот молчит даже владельцу", not [n for n, _ in SESSION.sent[mark:]], SESSION.sent[mark:])
    mark = len(SESSION.sent)
    gmsg = Message(message_id=next(MSG_IDS), date=datetime.datetime.now(), chat=group, text="экран")
    await DP.feed_update(BOT, Update(update_id=next(seq), callback_query=CallbackQuery(
        id=str(next(seq)), from_user=OWNER, chat_instance="g", data="cl", message=gmsg)))
    chk("кнопка в группе — отказ, экран не показан",
        alerts(SESSION.sent[mark:]) == ["Бот работает только в личных сообщениях"]
        and not screen(SESSION.sent[mark:])[0], SESSION.sent[mark:])
    mark = len(SESSION.sent)
    now = datetime.datetime.now()
    await DP.feed_update(BOT, Update(update_id=next(seq), my_chat_member=ChatMemberUpdated(
        chat=group, from_user=STRANGER, date=now,
        old_chat_member=ChatMemberLeft(user=User(id=999, is_bot=True, first_name="Bot")),
        new_chat_member=ChatMemberMember(user=User(id=999, is_bot=True, first_name="Bot")))))
    left = [m for n, m in SESSION.sent[mark:] if n == "LeaveChat"]
    chk("бота добавили в группу — сам выходит", len(left) == 1 and left[0].chat_id == group.id, SESSION.sent[mark:])
    chk("выход из групп включён в получаемые апдейты", "my_chat_member" in DP.resolve_used_update_types())

    print("Главное меню")
    text, buttons = screen(await say("/start"))
    chk("сводка сервера", "AWG Toolza" in text and "AWG 2.0" in text and "2 клиента · 0 онлайн" in text, text)
    chk("шапка блоками", text.count("<blockquote>") >= 3 and "<b>vm" not in text.split("<blockquote>")[0], text)
    datas = [d for _, d in buttons]
    chk("пункты меню в порядке awg2, веб-панель — как «w»",
        datas[:10] == ["srv", "cl", "diag", "bk", "tun", "botm", "del", "upd", "wo", "web"], buttons)
    rows = keyboard(SESSION.sent)
    chk("главное меню — два столбца, «Обновить» и «Поддержать» во всю ширину",
        [len(r) for r in rows] == [2, 2, 2, 2, 2, 1, 1] and rows[-2][0].callback_data == "main",
        [[b.text for b in r] for r in rows])
    chk("в самом низу — «Поддержать 💚» во всю ширину, ссылкой",
        rows[-1][0].text == "Поддержать 💚" and rows[-1][0].url == "https://t.me/awgToolza/156/157"
        and rows[-1][0].callback_data is None, rows[-1])
    menu_id = SESSION.screen_id()
    sent = await say("/start")
    chk("повторный /start — всегда новое меню внизу, старое не трогается",
        any(n == "SendMessage" for n, _ in sent) and SESSION.screen_id() > menu_id
        and not any(n in ("DeleteMessage", "EditMessageText") for n, _ in sent), [n for n, _ in sent])
    text, _ = screen(await say("что-нибудь"))
    chk("любой текст вне ввода — меню", "AWG Toolza" in text, text)
    chk("устаревшая кнопка", any("устарела" in a for a in alerts(await press("zzz:1"))))

    print("Клиенты")
    text, buttons = screen(await press("cl"))
    chk("список клиентов", "Клиенты: 2" in text and ("cl:v:alice" in [d for _, d in buttons]), [text, buttons])
    now = int(time.time())
    with open(AWG_DUMP, "w") as f:
        f.write(f"PRIV\tPUB\t51820\toff\nPUBALICE=\t(none)\t(none)\t10.23.45.2/32\t{now - 3600}\t0\t0\toff\n"
                f"PUBBOB=\t(none)\t1.2.3.4:5555\t10.23.45.3/32\t{now - 30}\t100\t200\toff\n")
    text, buttons = screen(await press("cl:sort:activity"))
    order = [d.split(":")[2] for _, d in buttons if d.startswith("cl:v:")]
    chk("сортировка по активности: онлайн первым, с давностью",
        order == ["bob", "alice"] and "по активности" in text and any(t.startswith("🟢 bob · ") for t, _ in buttons),
        [text, buttons])
    text, buttons = screen(await press("cl:sort:name"))
    order = [d.split(":")[2] for _, d in buttons if d.startswith("cl:v:")]
    chk("сортировка по имени", order == ["alice", "bob"] and "по имени" in text
        and ("🔃 По активности", "cl:sort:activity") in buttons, [text, buttons])
    chk("сортировка запоминается", store.setting("clients_sort") == "name", store.setting("clients_sort"))
    os.remove(AWG_DUMP)
    text, buttons = screen(await press("cl:v:alice"))
    chk("карточка", "alice" in text and "10.23.45.2" in text and ("cl:conf:alice" in [d for _, d in buttons]), text)

    await press("cl:add")
    text, buttons = screen(await say("bad name!"))
    chk("неверное имя — повторный вопрос", "латиница" in text, text)
    text, buttons = screen(await say("carol"))
    chk("после имени — срок", "Срок действия" in text and "cl:ne:+1d" in [d for _, d in buttons], [text, buttons])
    text, buttons = screen(await press("cl:ne:+1d"))
    chk("профиль pro — выбор мимикрии", "cl:nm:none" in [d for _, d in buttons], [text, buttons])
    sent = await press("cl:nm:none")
    d = docs(sent)
    chk("конфиг нового клиента файлом", d and d[0].document.filename == "carol_awg2.conf", [n for n, _ in sent])
    chk("и QR", any(n == "SendPhoto" for n, _ in sent))
    text, _ = screen(sent)
    chk("карточка нового клиента со сроком", "carol" in text and "через" in text, text)
    no_hourglass("добавление клиента")
    chk("«⏳» становится карточкой, файлы — под ней, лишних экранов нет",
        not any(n == "SendMessage" for n, _ in sent) and SESSION.screen_id() < max(SESSION.chat),
        [n for n, _ in sent])
    card_id = SESSION.screen_id()
    sent = await press("cl:conf:carol")
    chk("«Конфиг и QR» — только файлы, карточка остаётся на месте",
        docs(sent) and not any(n in ("SendMessage", "EditMessageText", "DeleteMessage") for n, _ in sent)
        and SESSION.screen_id() == card_id, [n for n, _ in sent])
    text, _ = screen(await press("cl:mim:carol"))
    chk("мимикрия: у QUIC сказано, что в цепочку влезает только I1, у DNS — нет",
        "<b>QUIC</b> — Chrome, HTTP/3 ⚠️ в цепочку влезает только I1" in text
        and "⚠️" not in text.split("<b>DNS</b>")[1].split("\n")[0], text)
    text, _ = screen(await press("cl:ms:carol|dns:3"))
    chk("мимикрия обновлена — сколько пакетов вышло", "обновлена (I1-I5)" in text, text)


    await press("cl:note:carol")
    await say("домашний роутер")
    chk("ответ на вопрос остаётся в чате", LAST_SAID[0] not in SESSION.deleted)
    await press("cl:mon:carol")
    chk("заметка и мониторинг", store.note("carol") == "домашний роутер #ping" and store.monitored("carol"),
        store.notes())
    await press("cl:ren:carol")
    text, _ = screen(await say("dave"))
    chk("переименование переносит заметку", "dave" in text and store.note("dave").startswith("домашний"), text)
    text, _ = screen(await press("cl:ex:dave|none"))
    chk("снять срок", "бессрочно" in text, text)
    await press("cl:delok:dave")
    chk("удаление клиента и его заметки", not os.path.exists(os.path.join(ROOT, "root", "dave_awg2.conf"))
        and store.note("dave") == "")

    text, buttons = screen(await press("cl:bulk"))
    chk("массовое создание: выбор — префикс и количество или имена",
        [d for _, d in buttons][:2] == ["cl:bpre", "cl:bnames"], buttons)
    await press("cl:bpre")
    text, buttons = screen(await say("u"))
    chk("после префикса — количество кнопками", "cl:bn:10" in [d for _, d in buttons]
        and "cl:bn:ask" in [d for _, d in buttons], buttons)
    await press("cl:bn:2")
    sent = await press("cl:be:none")
    d = docs(sent)
    chk("несколько клиентов — zip", d and d[0].document.filename == "awg_clients.zip" and len(d[0].document.data) > 100,
        [n for n, _ in sent])
    text, buttons = screen(sent)
    chk("итог массового создания — на месте «⏳», архив под ним",
        "Создано клиентов: 2" in text and "u-001" in text and ("👥 Клиенты", "cl") in buttons
        and SESSION.screen_id() < max(SESSION.chat), [text, buttons])
    no_hourglass("массовое создание")

    await press("cl:bnames")
    await say("e1,e2")
    await press("cl:be:date")
    sent = await say("2099-01-01 10:00")
    text, _ = screen(sent)
    chk("срок датой: итог ответом на дату, архив под ним",
        "Создано клиентов: 2" in text and docs(sent)
        and [n for n, _ in sent if n in ("SendMessage", "SendDocument")] == ["SendMessage", "SendDocument"],
        [n for n, _ in sent])
    no_hourglass("массовое создание со сроком-датой")
    await press("cl:bnames")
    await say("x1, x2, x3")
    sent = await press("cl:be:none")
    chk("имена через запятую — все созданы", "Создано клиентов: 3" in screen(sent)[0]
        and "Конфиги: 3" in (docs(sent)[0].caption if docs(sent) else ""), [n for n, _ in sent])
    await press("cl:bnames")
    await say("alice zed1\nzed2")
    text, _ = screen(await press("cl:be:none"))
    chk("имена через пробел и с новой строки — отдельные; занятое названо, итог «N из M»",
        "Создано клиентов: 2 из 3" in text and "zed1, zed2" in text and "Имя уже занято: alice" in text, text)
    real_call_b = botapi.call

    async def subnet_full(*args, **kw):
        if args[:2] == ("clients", "bulk"):
            line = "━" * 20
            return botapi.Result(True, data=["q-001", "q-002"],
                                 log=f"  √ q-001 → 10.23.45.40\n  √ q-002 → 10.23.45.41\n  ▲ Подсеть заполнена — стоп\n"
                                     f"{line}\n  Создано клиентов: 2 из 5\n{line}\n")
        return await real_call_b(*args, **kw)
    await press("cl:bpre")
    await say("q")
    await press("cl:bn:5")
    botapi.call = subnet_full
    try:
        text, _ = screen(await press("cl:be:none"))
    finally:
        botapi.call = real_call_b
    chk("подсеть заполнена: «2 из 5» и предупреждение awg2 в итоге",
        "Создано клиентов: 2 из 5" in text and "▲ Подсеть заполнена — стоп" in text, text)
    await press("cl:bpre")
    await say("p")
    await press("cl:bn:ask")
    text, _ = screen(await say("²"))
    chk("массовое создание: не-ASCII цифры — повторный вопрос, не исключение", "Нужно число от 1 до 200" in text, text)
    await say("25")
    await press("cl:be:none")
    text, buttons = screen(await press("cl:dsel"))
    chk("удаление нескольких: экран выбора", "Никто не отмечен" in text and "cl:ds:0|e1" in [d for _, d in buttons],
        [text, buttons[:4]])
    await press("cl:ds:0|e1")
    text, buttons = screen(await press("cl:ds:0|e2"))
    chk("отмечено двое", "Отмечено: 2" in text and ("🗑 e1", "cl:ds:0|e1") in buttons
        and ("🗑 Удалить: 2", "cl:dsgo") in buttons, [text, buttons])
    text, buttons = screen(await press("cl:ds:0|e2"))
    chk("повторное нажатие снимает отметку", "Отмечено: 1" in text and ("⬜️ e2", "cl:ds:0|e2") in buttons, text)
    await press("cl:ds:0|e2")
    text, buttons = screen(await press("cl:dsgo"))
    chk("подтверждение со списком", "Удалить клиентов: <b>2</b>" in text and "e1, e2" in text, text)
    text, buttons = screen(await press(btn(buttons, "cl:dsok:")))
    chk("удалены оба, конфиги тоже", "Удалено клиентов: 2" in text
        and not os.path.exists(os.path.join(ROOT, "root", "e1_awg2.conf"))
        and not os.path.exists(os.path.join(ROOT, "root", "e2_awg2.conf")), text)
    no_hourglass("удаление нескольких")
    await press("cl:dsel")
    _, buttons = screen(await press("cl:dsp:1"))
    mark_all = next((d for t, d in buttons if t == "☑️ Отметить всех"), "")
    _, buttons = screen(await press(mark_all))
    on_page2 = any(d.startswith("cl:ds:1|") for _, d in buttons) and ("◀️ Стр. 1", "cl:dsp:0") in buttons
    clear = next((d for t, d in buttons if t == "⬜️ Снять все"), "")
    _, buttons = screen(await press(clear))
    chk("«Отметить всех» и «Снять все» оставляют открытую страницу",
        on_page2 and any(d.startswith("cl:ds:1|") for _, d in buttons), [mark_all, clear, buttons[:3]])

    # п.2: «Назад» с уровня мимикрии — к выбору профиля, а не в список клиентов
    _, buttons = screen(await press("cl:mim:alice"))
    lvl = next(d for _, d in buttons if d.startswith("cl:lvl:ms|"))
    _, buttons = screen(await press(lvl))
    chk("уровень мимикрии клиента: «Назад» — к его мимикрии", ("◀️ Назад", "cl:mim:alice") in buttons, buttons)
    await press("cl:add")
    await say("lvlback")
    _, buttons = screen(await press("cl:ne:none"))
    lvl = next(d for _, d in buttons if d.startswith("cl:lvl:nm|"))
    _, buttons = screen(await press(lvl))
    back_to = next((d for t, d in buttons if t == "◀️ Назад"), "")
    text, buttons = screen(await press(back_to))
    chk("уровень мимикрии нового клиента: «Назад» — к выбору профиля мастера",
        back_to != "cl" and "lvlback" in text and "cl:nm:none" in [d for _, d in buttons], [back_to, text[:80]])
    await press("cl")

    # п.8: неверный формат и прошедшая дата — разные ответы, пример — через месяц
    await press("cl:ex:alice|date")
    text, _ = screen(await say("послезавтра"))
    example = time.strftime("%Y-%m-%d", time.localtime(time.time() + 30 * 86400))
    chk("дата не по формату — формат, пример через месяц и время сервера",
        "ГГГГ-ММ-ДД ЧЧ:ММ" in text and example in text and "время сервера" in text and "прошла" not in text, text)
    text, _ = screen(await say("2020-01-01 10:00"))
    chk("прошедшая дата — «уже прошла», а не «нужен формат»", "уже прошла" in text and "Формат" not in text, text)
    await press("cl:v:alice")

    # п.4: «Трафик» при сотнях клиентов — по страницам, никто не теряется
    real_call_a = botapi.call
    many = [{"name": f"m{i:03d}", "ip": f"10.23.{i // 250}.{i % 250 + 2}", "rx": 1, "tx": 1} for i in range(253)]

    async def many_clients(*args, **kw):
        if args[:2] == ("clients", "list"):
            return botapi.Result(True, data=many)
        return await real_call_a(*args, **kw)
    botapi.call = many_clients
    try:
        seen_names, data, pages = set(), "cl:activity", 0
        while data and pages < 50:
            text, buttons = screen(await press(data))
            seen_names |= set(re.findall(r"<b>(m\d{3})</b>", text))
            data = next((d for t, d in buttons if t.endswith("▶️")), "")
            pages += 1
    finally:
        botapi.call = real_call_a
    chk("«Трафик» при 253 клиентах — страницами, видны все", len(seen_names) == 253 and pages > 1,
        (len(seen_names), pages))
    text, buttons = screen(await press("tc::warp"))
    datas = [d for _, d in buttons]
    chk("длинный список клиентов туннеля — по страницам", "tc:pg:warp|1" in datas and len(buttons) <= 25, len(buttons))
    text, buttons = screen(await press("tc:pg:warp|1"))
    first = next(d for _, d in buttons if d.startswith("tc:t:"))
    text, buttons = screen(await press(first))
    chk("переключение клиента не сбрасывает страницу", "tc:pg:warp|0" in [d for _, d in buttons], buttons[:3])

    # ══ часть: b
    print("Сервер и туннели")
    text, buttons = screen(await press("srv"))
    chk("экран сервера", "AWG 2.0" in text and "srv:proto" in [d for _, d in buttons], text)
    real_call_ = botapi.call

    async def no_components(*args, **kw):
        if args[:2] == ("server", "info"):
            return botapi.Result(True, data={"installed": False, "exists": False})
        return await real_call_(*args, **kw)
    botapi.call = no_components
    text, buttons = screen(await press("srv:create"))
    botapi.call = real_call_
    chk("чистый сервер: «Создать сервер» сначала ставит компоненты, мастер не начинается",
        "Сначала нужны компоненты" in text and ("📦 Установить", "srv:installok") in buttons
        and not any(d.startswith("srv:w:") for _, d in buttons), [text, buttons])

    async def info_fails(*args, **kw):
        if args[:2] == ("server", "info"):
            return botapi.Result(False, 124, error="awg2 не ответил за 180 с")
        return await real_call_(*args, **kw)
    botapi.call = info_fails
    text, buttons = screen(await press("srv:create"))
    botapi.call = real_call_
    chk("сбой server info — ошибка, а не «нужны компоненты» с переустановкой",
        "не ответил" in text and "Сначала нужны компоненты" not in text
        and "srv:installok" not in [d for _, d in buttons] and not any(d.startswith("srv:w:") for _, d in buttons),
        [text, buttons])
    text, buttons = screen(await press("srv:create"))
    chk("мастер создания начинается с региона", "srv:w:region=ru" in [d for _, d in buttons], buttons)
    for step in ("region=ru", "profile=lite"):
        await press(f"srv:w:{step}")
    text, buttons = screen(await press("srv:w:mimicry=none"))
    chk("мастер: tools без 3.1 — так и сказано, кнопка «Модуль и tools», 3.1 не предлагается",
        "amneziawg-tools не умеют 3.1" in text and ("⬆️ Модуль и tools", "srv:upd31") in buttons
        and "srv:w:proto=3.1" not in [d for _, d in buttons], [text, buttons])
    text, buttons = screen(await press("srv:wr"))
    chk("возврат в мастер — тот же шаг с прежними ответами", "Версия протокола" in text, text)
    text, buttons = screen(await press("srv:w:proto=2.0"))
    chk("мастер: DNS клиентов — без Яндекса, с DNS4EU и OpenDNS, и «Вручную»",
        "Яндекс" not in text and "<code>86.54.11.1, 86.54.11.13</code>" in text and "208.67.222.222" in text
        and "DNS4EU" in [t for t, _ in buttons] and "Вручную…" in [t for t, _ in buttons], [text, buttons])
    await press("srv:w:dns=0")
    await press("srv:w:mtu=ask")
    text, _ = screen(await say("²"))
    chk("мастер: не-ASCII MTU — повторный вопрос, не исключение", "MTU — число 1280-1500" in text, text)
    text, buttons = screen(await press("srv:w:mtu=1280"))
    chk("мастер: подсеть — случайная или вручную", "Подсеть" in text and "srv:w:net=ask" in [d for _, d in buttons],
        [text, buttons])
    await press("srv:w:net=ask")
    text, _ = screen(await say("10.66.1.7/25"))
    chk("мастер: не /24 — повторный вопрос", "сеть /24" in text, text)
    text, buttons = screen(await say("10.66.1.7/24"))
    chk("мастер: после подсети — порт", "UDP-порт" in text, text)
    text, _ = screen(await press("srv:w:port=ask"))
    chk("мастер: вопрос про порт называет 443 (QUIC)", "443 или 1024-65535" in text, text)
    text, _ = screen(await say("80"))
    chk("мастер: порт 80 — повторный вопрос", "Порт — 443 или число 1024-65535" in text, text)
    text, _ = screen(await say("443"))
    chk("мастер: порт 443 принят — дальше адрес в конфигах", "Адрес в конфигах" in text, text)
    text, _ = screen(await press("srv:w:endpoint="))
    chk("мастер: итог с подсетью и портом 443", "Подсеть: 10.66.1.0/24" in text and "Порт: 443" in text, text)
    long_domain = "a" * 60 + ".example.com"
    await press("srv:epdom")
    text, buttons = screen(await say(long_domain))
    chk("длинный домен endpoint не ломает кнопки", btn(buttons, "srv:epgo:keep:") != "noop", [text, buttons])
    text, _ = screen(await press(btn(buttons, "srv:epgo:keep:")))
    chk("endpoint применён", "✅" in text and long_domain in text, text)

    SRV_CONF = os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")
    text, buttons = screen(await press("srv"))
    chk("кнопка «Параметры AWG» на экране сервера", "srv:par" in [d for _, d in buttons], buttons)
    text, buttons = screen(await press("srv:par"))
    datas = [d for _, d in buttons]
    chk("параметры: значения и кнопки ключей", "Jc" in text and "= 5" in text and "srv:pk:Jc" in datas
        and "srv:pk:H4" in datas and "srv:pk:RandomTrailers" not in datas and "srv:pgo" not in datas, [text, datas])
    text, _ = screen(await press("srv:pk:Jc"))
    chk("параметры: подсказка и текущее значение", "0-128" in text and "Сейчас: <code>5</code>" in text
        or "Сейчас: 5" in text, text)
    text, _ = screen(await say("много"))
    chk("параметры: не число — повторный вопрос", "Нужно число" in text, text)
    text, buttons = screen(await say("7"))
    chk("параметры: правка помечена, можно применить", "✎ Jc" in text and "srv:pgo" in [d for _, d in buttons], [text, buttons])
    await press("srv:pk:S2")
    text, buttons = screen(await say("96"))
    chk("параметры: ошибка видна сразу, применить нельзя", "❌" in text and "S1 и S2" in text
        and "srv:pgo" not in [d for _, d in buttons], [text, buttons])
    await press("srv:pk:S2")
    await say("61")
    text, buttons = screen(await press("srv:pgo"))
    chk("параметры: подтверждение с предупреждением про клиентов", "Меняются: Jc, S2" in text
        and "обязаны совпадать" in text and btn(buttons, "srv:pok:") != "noop", [text, buttons])
    text, buttons = screen(await press(btn(buttons, "srv:pok:")))
    conf_now = open(SRV_CONF).read()
    chk("параметры записаны", "✅" in text and "\nJc = 7\n" in conf_now and "\nS2 = 61\n" in conf_now
        and "cl:export" in [d for _, d in buttons], [text, buttons])
    text, buttons = screen(await press("srv:par"))
    chk("после записи правки сброшены", "✎" not in text and "= 7" in text, text)
    text, buttons = screen(await press("tun"))
    chk("экран туннелей", "warp" in [d for _, d in buttons] and "tun:panic" in [d for _, d in buttons], buttons)

    await press("cas:add")
    await press("cas:p:udp")
    text, _ = screen(await say("²"))
    chk("каскад: не-ASCII входной порт — повторный вопрос, не исключение", "Порт — число 1-65535" in text, text)
    await say("5555")
    await say("5.6.7.8")
    text, _ = screen(await say("²"))
    chk("каскад: не-ASCII порт назначения — повторный вопрос, не исключение", "Порт — число 1-65535" in text, text)
    await press("cas:out:5555")
    text, _ = screen(await press("cas:save"))
    chk("мастер каскада добавляет правило", "✅" in text, text)
    text, _ = screen(await press("cas"))
    chk("правило в списке", "UDP 5555 → 5.6.7.8:5555" in text, text)
    _, buttons = screen(await press("cas:del"))
    rule = next(d for t, d in buttons if t == "UDP 5555")
    text, buttons = screen(await press(rule))
    still = screen(await press("cas"))[0]
    chk("удаление правила каскада переспрашивает", "Удалить правило" in text
        and ("🗑 Удалить", "cas:delok:udp|5555") in buttons and ("✖️ Отмена", "cas:del") in buttons
        and "UDP 5555 → 5.6.7.8:5555" in still, [text, buttons, still[-80:]])
    _, buttons = screen(await press("t2s"))
    log_btn = next(d for t, d in buttons if t == "📜 Журнал")
    text, buttons = screen(await press(log_btn))
    chk("журнал из раздела: «Назад» — туда же, «Обновить» помнит откуда",
        "tun2socks" in text and ("◀️ Назад", "t2s") in buttons and ("🔄 Обновить", log_btn) in buttons,
        [log_btn, buttons])
    _, buttons = screen(await press("diag:log:manager"))
    chk("журнал из «Журналов» (и старые кнопки без «куда») — «Назад» в «Журналы»",
        ("◀️ Назад", "diag:logs") in buttons, buttons)
    no_hourglass("мастер каскада")

    print("Маршрут клиента")
    with open(LINKS, "a") as f:
        f.write("warp0\n")
    text, _ = screen(await press("cl:v:alice"))
    chk("маршрут через работающий WARP", "Маршрут: через WARP" in text, text)
    # WARP выключили, работают exit-ноды в режиме «все клиенты»
    awg_dir = os.path.join(ROOT, "etc/amnezia/amneziawg")
    with open(os.path.join(awg_dir, "awg-exit-n1.conf"), "w") as f:
        f.write("[Interface]\nPrivateKey = X\nTable = off\n\n[Peer]\nEndpoint = 1.2.3.4:51820\n")
    with open(os.path.join(awg_dir, "exits_state"), "w") as f:
        f.write("active\nmode=all\nbalancer=single\nsingle_exit=n1\n")
    with open(LINKS, "w") as f:
        f.write("awg-exit-n1\n")
    with open(ACTIVE, "w") as f:
        f.write("awg-exits-routing.service\n")
    text, _ = screen(await press("cl:v:alice"))
    chk("WARP выключен — в карточке его нет, маршрут через exit-ноды",
        "exit-ноды, общий выход" in text and "WARP" not in text, text)
    text, buttons = screen(await press("cl:tun:alice"))
    labels = [t for t, _ in buttons]
    chk("экран маршрута: выходы exit-нод без WARP",
        "🔘 Общий выход" in labels and "⚪️ Нода n1" in labels and not any("WARP" in t for t in labels), labels)
    text, buttons = screen(await press("cl:rt:exits|alice|n1"))
    chk("клиент переведён на ноду n1", "🔘 Нода n1" in [t for t, _ in buttons], [t for t, _ in buttons])
    text, _ = screen(await press("cl:v:alice"))
    chk("карточка показывает ноду", "Маршрут: exit-нода n1" in text, text)
    text, buttons = screen(await press("ex:cl"))
    chk("exit-ноды → клиенты: у alice нода, у bob общий выход",
        any(t == "alice → n1" for t, _ in buttons) and any(t == "bob → общий" for t, _ in buttons),
        [t for t, _ in buttons][:4])
    # Выход новых клиентов («выбранные»): по умолчанию напрямую, 🆕 — сразу на общий выход
    chk("«выбранные»: новые клиенты напрямую, кнопка «🆕 Новые → общий»",
        "Новые клиенты: <b>напрямую</b>" in text and ("🆕 Новые → общий", "ex:new:shared") in buttons, [text, buttons])
    text, buttons = screen(await press("ex:new:shared"))
    with open(os.path.join(awg_dir, "exits_state")) as f:
        exs = f.read()
    chk("🆕 → общий выход: new=shared, на экране — обратная кнопка",
        "new=shared" in exs and "Новые клиенты: <b>через общий выход</b>" in text
        and ("🆕 Новые напрямую", "ex:new:off") in buttons, [text, buttons, exs])
    await press("cl:add")
    await say("erin")
    await press("cl:ne:+1d")
    text, _ = screen(await press("cl:nm:none"))
    with open(os.path.join(awg_dir, "exits_peers.list")) as f:
        peers = f.read().split()
    erin = next((c for c in await botapi.data("clients", "list", default=[]) or [] if c.get("name") == "erin"), {})
    chk("новый клиент erin — сразу на общем выходе: в списке и в карточке",
        erin.get("ip") in peers and "Маршрут: exit-ноды, общий выход" in text, [erin.get("ip"), peers, text])
    await press("cl:del:erin")
    await press("cl:delok:erin")
    text, buttons = screen(await press("ex:new:off"))
    with open(os.path.join(awg_dir, "exits_state")) as f:
        exs = f.read()
    chk("🆕 → напрямую: new=off", "new=off" in exs and "Новые клиенты: <b>напрямую</b>" in text, [text, exs])
    _, buttons = screen(await press("ex:del"))
    node = next(d for t, d in buttons if t.endswith(" n1"))
    text, buttons = screen(await press(node))
    chk("удаление exit-ноды переспрашивает", "n1" in text and ("🗑 Удалить", "ex:delok:n1") in buttons
        and os.path.exists(os.path.join(awg_dir, "awg-exit-n1.conf")), [text, buttons])
    # Порядок нод: основная и запасные, ⬆️ меняет местами; упавшая нода — с меткой
    with open(os.path.join(awg_dir, "awg-exit-n2.conf"), "w") as f:
        f.write("[Interface]\nPrivateKey = X\nTable = off\n\n[Peer]\nEndpoint = 1.2.3.5:51820\n")
    _, buttons = screen(await press("ex"))
    chk("две ноды — на экране exit-нод кнопка «Порядок нод»", ("🪂 Порядок нод", "ex:ord") in buttons, buttons)
    text, buttons = screen(await press("ex:ord"))
    chk("порядок: n1 основная, n2 запасная, кнопка ⬆️ только у запасной",
        "1. <b>n1</b> — основная" in text and "2. <b>n2</b> — запасная 1" in text
        and [d for _, d in buttons if d.startswith("ex:ordup:")] == ["ex:ordup:n2"], [text, buttons])
    text, buttons = screen(await press("ex:ordup:n2"))
    with open(os.path.join(awg_dir, "exits_state")) as f:
        exs = f.read()
    chk("⬆️ n2 — основная: в состоянии single_exit=n2, n1 запасная",
        "✅ n2 — основная" in text and "1. <b>n2</b> — основная" in text and "single_exit=n2" in exs
        and "order=n1" in exs, [text, exs])
    hdir = os.path.join(ROOT, "run", "exits-health")
    os.makedirs(hdir, exist_ok=True)
    with open(os.path.join(hdir, "n2"), "w") as f:
        f.write("down 3 0 %d nonet\n" % int(time.time()))
    text, _ = screen(await press("ex:ord"))
    chk("упавшая n2 — «🔴 не отвечает с …»", "<b>n2</b> — основная · 🔴 не отвечает с" in text, text)
    os.remove(os.path.join(hdir, "n2"))
    os.remove(os.path.join(awg_dir, "awg-exit-n2.conf"))
    with open(os.path.join(awg_dir, "exits_state"), "w") as f:
        f.write("active\nmode=all\nbalancer=single\nsingle_exit=n1\n")

    print("Xray: свой выход клиенту")
    with open(LINKS) as f:
        links_saved = f.read()
    with open(ACTIVE) as f:
        active_saved = f.read()
    with open(LINKS, "w") as f:
        f.write("xray0\n")
    with open(ACTIVE, "w") as f:
        f.write("awg-xray.service\n")
    fake_xray()
    vless = ('{"protocol": "vless", "tag": "%s", "settings": {"vnext": [{"address": "127.0.0.1", "port": 9, '
             '"users": [{"id": "d342d11e-d424-4583-b36e-524ab1f0afa4", "encryption": "none"}]}]}}')
    bash('mkdir -p "$XRAY_DIR"; py xray-default "$XRAY_CONF"; '
         f"py xray-add \"$XRAY_CONF\" <<< '{vless % 'de'}'; py xray-add \"$XRAY_CONF\" <<< '{vless % 'nl'}'; "
         'py xray-prepare "$XRAY_CONF" native "$XRAY_PEERS"')
    text, buttons = screen(await press("cl:tun:alice"))
    labels = [t for t, _ in buttons]
    chk("маршрут через Xray: по умолчанию, каждый выход, напрямую",
        labels[:4] == ["🔘 По умолчанию", "⚪️ de", "⚪️ nl", "⚪️ Напрямую"] and "по умолчанию — de" in text, [text, labels])
    text, buttons = screen(await press(dict(buttons)["⚪️ nl"]))
    chk("клиенту закреплён выход nl", "🔘 nl" in [t for t, _ in buttons], [t for t, _ in buttons])
    with open(os.path.join(ROOT, "xray.peers")) as f:
        peers = f.read().split()
    with open(os.path.join(ROOT, "etc/xray/config.json")) as f:
        own = [r for r in json.load(f)["routing"]["rules"] if str(r.get("ruleTag")).startswith("client-out")]
    chk("в списке «IP|выход», в конфиге Xray — правило по адресу",
        "10.23.45.2|nl" in peers and own and own[0]["source"] == ["10.23.45.2"] and own[0]["outboundTag"] == "nl",
        [peers, own])
    text, _ = screen(await press("cl:v:alice"))
    chk("карточка: маршрут через Xray, выход nl", "Маршрут: через Xray, выход nl" in text, text)
    text, buttons = screen(await press("cl:rt:xray|alice|on"))
    with open(os.path.join(ROOT, "xray.peers")) as f:
        peers = f.read().split()
    chk("обратно на выход по умолчанию", "🔘 По умолчанию" in [t for t, _ in buttons] and "10.23.45.2" in peers, peers)
    # Серверы подписки — одной кнопкой «📡 название», выбор — на своём экране, по именам
    bash(f"py xray-add \"$XRAY_CONF\" <<< '{vless % 'sub_a_443'}'; py xray-add \"$XRAY_CONF\" <<< '{vless % 'sub_b_443'}'; "
         "printf 'sub_a_443\\t🇩🇪 Германия #1\\nsub_b_443\\t🇫🇮 Финляндия #1\\n' > \"$XRAY_SUB_LIST\"; "
         "printf 'URL=https://sub.example.org/x\\nNAME=Мой VPN\\n' > \"$XRAY_SUB_CONF\"; "
         'py xray-prepare "$XRAY_CONF" native "$XRAY_PEERS"')
    text, buttons = screen(await press("cl:tun:alice"))
    labels = [t for t, _ in buttons]
    chk("маршрут: свои выходы по одному, серверы подписки — одной кнопкой с названием",
        labels[:5] == ["🔘 По умолчанию", "⚪️ de", "⚪️ nl", "⚪️ 📡 Мой VPN ›", "⚪️ Напрямую"]
        and not any("sub_" in t for t in labels), labels)
    text, buttons = screen(await press("cl:rts:1|alice"))
    chk("экран подписки: серверы по именам, назад — в маршрут",
        [t for t, _ in buttons][:2] == ["⚪️ 🇩🇪 Германия #1", "⚪️ 🇫🇮 Финляндия #1"] and ("◀️ Назад", "cl:tun:alice") in buttons
        and "Мой VPN" in text, [text, buttons])
    text, buttons = screen(await press(buttons[1][1]))
    with open(os.path.join(ROOT, "xray.peers")) as f:
        peers = f.read().split()
    text2, _ = screen(await press("cl:v:alice"))
    chk("выбран сервер подписки: кнопка подписки отмечена с именем сервера, в карточке — имя, а не тег",
        "🔘 📡 Мой VPN: 🇫🇮 Финляндия #1 ›" in [t for t, _ in buttons] and "10.23.45.2|sub_b_443" in peers
        and "выход 🇫🇮 Финляндия #1" in text2, [[t for t, _ in buttons], peers, text2])
    await press("cl:rt:xray|alice|on")
    bash('rm -f "$XRAY_SUB_LIST" "$XRAY_SUB_CONF"; py xray-del "$XRAY_CONF" sub_a_443; py xray-del "$XRAY_CONF" sub_b_443; '
         'py xray-prepare "$XRAY_CONF" native "$XRAY_PEERS"')
    _, buttons = screen(await press("xr:del"))
    out = next(d for t, d in buttons if t == "nl")
    text, buttons = screen(await press(out))
    with open(os.path.join(ROOT, "etc/xray/config.json")) as f:
        tags_now = [o.get("tag") for o in json.load(f)["outbounds"]]
    chk("удаление выхода Xray переспрашивает", "nl" in text and any(d.startswith("xr:delok:") for _, d in buttons)
        and ("✖️ Отмена", "xr:del") in buttons and "nl" in tags_now, [text, buttons, tags_now])
    with open(LINKS, "w") as f:
        f.write(links_saved)
    with open(ACTIVE, "w") as f:
        f.write(active_saved)

    print("Прокси и перезапуск бота")
    with open(os.path.join(ROOT, "bot.conf"), "w") as f:
        f.write("BOT_TOKEN=1:A\nADMIN_ID=111\n")
    with open(ACTIVE, "a") as f:
        f.write("awg-bot.service\n")
    await press("botm:penter")
    text, _ = screen(await say("socks5://127.0.0.1:10808"))
    chk("прокси сохраняется без «awg2 ответил не JSON»", "Бот перезапускается" in text, text)
    chk("адрес прокси без пароля остаётся в чате", LAST_SAID[0] not in SESSION.deleted)

    with open(os.path.join(ROOT, "bot.conf")) as f:
        chk("BOT_PROXY записан", "BOT_PROXY=socks5://127.0.0.1:10808" in f.read())
    notice_msg = store.load(store.NOTICE).get("msg")
    chk("экран «перезапускаюсь» запомнен", notice_msg == max(SESSION.chat), store.load(store.NOTICE))
    mark = len(SESSION.sent)
    await botmod.restore(BOT)
    fixed = [m for n, m in SESSION.sent[mark:] if n == "EditMessageText" and m.message_id == notice_msg]
    chk("после перезапуска экран поправлен: бот на связи и каким путём",
        fixed and "Бот снова на связи" in fixed[0].text and "Telegram —" in fixed[0].text,
        fixed[0].text if fixed else [n for n, _ in SESSION.sent[mark:]])
    text, _ = screen(await press("botm:restart"))
    chk("перезапуск из меню — сразу, без ошибки", "Бот перезапускается" in text, text)
    await botmod.restore(BOT)
    chk("до сих пор бот ничего не удалял", not SESSION.deleted, SESSION.deleted)
    await press("botm:penter")
    await say("socks5://user:secret@127.0.0.1:10808")
    chk("адрес прокси с паролем удалён — единственное, что бот удаляет", SESSION.deleted == {LAST_SAID[0]},
        SESSION.deleted)
    await botmod.restore(BOT)
    with open(ACTIVE, "w") as f:
        f.write("awg-exits-routing.service\n")

    print("Мониторинг")
    from awgbot import monitor
    store.set_note("ghost", "старый клиент #ping")
    store.set_note("alice", "#ping")
    mark = len(SESSION.sent)
    await monitor.tick(BOT, {}, True)
    # Клиента нет один проход — его могли как раз переименовывать, заметка ждёт второго
    chk("заметка пропавшего клиента на первом проходе цела", store.note("ghost") != "", store.notes())
    await monitor.tick(BOT, {}, True)
    chk("заметка удалённого клиента убрана", store.note("ghost") == "", store.notes())
    chk("ни разу не подключавшийся клиент не даёт «офлайн»",
        not any(n == "SendMessage" and "офлайн" in (m.text or "") for n, m in SESSION.sent[mark:]))
    # Пустой список клиентов: сервера нет (сброс, восстановление) — заметки остаются;
    # сервер есть, но клиентов ноль (последнего удалили из меню awg2) — чистятся
    conf_path = os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")
    with open(conf_path) as f:
        saved_conf = f.read()
    store.set_note("ghost2", "#ping")
    os.remove(conf_path)
    await monitor.tick(BOT, {}, True)
    chk("без сервера заметки не трогаются", store.note("ghost2") == "#ping" and store.note("alice") == "#ping",
        store.notes())
    with open(conf_path, "w") as f:
        f.write(saved_conf[:saved_conf.index("[Peer]")])
    await monitor.tick(BOT, {}, True)
    await monitor.tick(BOT, {}, True)
    chk("сервер без клиентов — заметки удалённых убраны", store.note("ghost2") == "" and store.note("alice") == "",
        store.notes())
    with open(conf_path, "w") as f:
        f.write(saved_conf)
    store.set_note("alice", "#ping")

    print("Ссылка на конфиг без Mini App")
    text, _ = screen(await press("cl:shr:alice"))
    chk("ссылку отдавать некому (Mini App выключена, веб-панели нет) — так и сказано, ссылка не создана",
        "ни одна из них не работает" in text and "/s/" not in text, text)

    print("Шкала обновления")
    from awgbot import progress as prog
    chk("шкала: обновление awg2 и бота — да, прочее — нет",
        prog.kind(("update", "install")) == "update" and prog.kind(("update", "install", "force")) == "update"
        and prog.kind(("bot", "update")) == "bot" and prog.kind(("server", "install")) == "")
    chk("шкала: этап по журналу и следующий", prog.reached("bot", "→ Скачиваю код бота\n→ Зависимости Python...") == (30, 75)
        and prog.reached("update", "") == (0, 5) and prog.reached("update", "√ Установлено: v1") == (38, 45))
    chk("шкала «Обновить»: после awg2 — бот и панель тем же журналом",
        prog.reached("update", "√ Установлено: v1\n→ Бот и панель: 3.4.65 → 3.4.66\n→ Зависимости Python") == (62, 85)
        and prog.reached("update", "→ Бот и панель — уже последние (3.4.65)") == (96, 100))
    pct, steps = 0.0, []
    for _ in range(60):
        pct = prog.creep(pct, 30, 75)
        steps.append(pct)
    chk("шкала: к следующему этапу понемногу, не дальше него и не назад",
        steps[0] >= 30 and all(b >= a for a, b in zip(steps, steps[1:])) and max(steps) <= 74 and steps[-1] > 70, steps[-3:])
    chk("шкала текстом", prog.bar(50) == "▓▓▓▓▓▓░░░░░░ 50%" and prog.bar(100).startswith("▓" * 12), prog.bar(50))

    print("Обновление одной кнопкой")
    from awgbot.sections import system as sysmod
    UPD = {"version": "v1.2.0", "channel": "stable", "available": "v1.2.1", "code": "bot", "bot": "3.4.65",
           "bot_available": "3.4.66"}
    real_call_u, real_js, started_u = botapi.call, sysmod.jobs.start, []

    async def upd_call(*args, **kw):
        if args[:2] == ("update", "status"):
            return botapi.Result(True, 0, dict(UPD), "", "")
        return await real_call_u(*args, **kw)

    async def fake_js(target, title, *args, **kw):
        started_u.append((title, args, kw))
    botapi.call, sysmod.jobs.start = upd_call, fake_js
    try:
        botapi._cache.clear()
        text, buttons = screen(await press("upd"))
        chk("«Обновление»: awg2 и бот с панелью — установленные и новые, одна кнопка «⬆️ Обновить»",
            "awg2: <b>v1.2.0</b> → <b>v1.2.1</b>" in text and "Бот и панель: <b>3.4.65</b> → <b>3.4.66</b>" in text
            and ("⬆️ Обновить", "upd:go") in buttons and not any("бота" in t for t, _ in buttons), [text, buttons])
        await press("upd:go")
        chk("«⬆️ Обновить» — одна задача update install, без отдельного шага «обновить бота»",
            started_u and started_u[-1][0] == "Обновление AWG Toolza" and started_u[-1][1] == ("update", "install")
            and "ok_buttons" not in started_u[-1][2], started_u)
        UPD.update(available="", bot_available="3.4.66")
        botapi._cache.clear()
        text, buttons = screen(await press("upd"))
        chk("новее только бот — кнопка всё равно есть", ("⬆️ Обновить", "upd:go") in buttons and "→ <b>3.4.66</b>" in text,
            [text, buttons])
        UPD.update(bot_available="")
        botapi._cache.clear()
        _, buttons = screen(await press("upd"))
        chk("всё последнее — кнопки «Обновить» нет", ("⬆️ Обновить", "upd:go") not in buttons, buttons)
        chk("awg2 без счётчика установок (нет stats) — ни строки, ни кнопки",
            "Счётчик" not in text and not any(d.startswith("upd:st") for _, d in buttons), [text, buttons])
    finally:
        botapi.call, sysmod.jobs.start = real_call_u, real_js
        botapi._cache.clear()

    print("Счётчик установок")
    text, buttons = screen(await press("upd"))
    chk("«Обновление»: счётчик установок по умолчанию включён — что передаётся, кнопка выключить",
        "Счётчик установок: включён" in text and "только канал, версия и месяц" in text
        and ("📊 Выкл. счётчик", "upd:st:off") in buttons, [text, buttons])
    sent = await press("upd:st:off")
    text, buttons = screen(sent)
    chk("«📊 Выкл. счётчик» — выключен в awg2, подсказка, кнопка включить",
        "Счётчик установок: выключен" in text and ("📊 Вкл. счётчик", "upd:st:on") in buttons
        and "📊 Счётчик установок выключен" in alerts(sent)
        and (await botapi.data("update", "status", fresh=True) or {}).get("stats") is False, [text, buttons, alerts(sent)])
    text, buttons = screen(await press("upd:st:on"))
    chk("«📊 Вкл. счётчик» — снова включён", "Счётчик установок: включён" in text
        and (await botapi.data("update", "status", fresh=True) or {}).get("stats") is True, [text, buttons])

    print("Случайное имя клиента")
    from awgbot.sections import clients as clmod
    names = {clmod.rand_name({"alice"}) for _ in range(50)}
    chk("случайное имя — 6 букв и цифра, разные", all(re.fullmatch(r"[a-z]{6}[0-9]", n) for n in names) and len(names) > 45,
        sorted(names)[:5])
    text, buttons = screen(await press("cl:addrnd"))
    chk("«🎲 Случайное имя» в боте — новое имя по форме и выбор срока",
        re.search(r"<b>➕ [a-z]{6}[0-9]</b>", text) is not None and "Срок действия" in text, text)
    await press("cl")

    print("Лимит трафика и трафик по дням")
    text, buttons = screen(await press("cl:lim:alice"))
    chk("экран лимита: готовые размеры, свой, период", "Лимит трафика: alice" in text and "без лимита" in text
        and "cl:ls:alice|50G|month" in [d for _, d in buttons] and "cl:lp:alice|total" in [d for _, d in buttons],
        [text, buttons])
    text, buttons = screen(await press("cl:ls:alice|50G|month"))
    chk("лимит 50 ГБ в месяц — в карточке", "Лимит: 0 Б из 50.0 ГБ за месяц (0%)" in text, text)
    await press("cl:lp:alice|total")
    text, _ = screen(await press("cl:lim:bob"))
    chk("период, выбранный у одного клиента, другому не достаётся", "Период для новых значений: <b>за месяц</b>" in text, text)
    text, _ = screen(await press("cl:lim:alice"))
    chk("у своего клиента выбранный период остаётся", "Период для новых значений: <b>всего</b>" in text, text)
    text, buttons = screen(await press("cl:ls:alice|ask|total"))
    chk("свой размер — вопрос", "1.5T" in text, text)
    text, _ = screen(await say("1,5 тб"))
    chk("свой размер «всего»", "Лимит: 0 Б из 1.5 ТБ всего" in text, text)
    sent = await press("cl:lr:alice")
    chk("обнулить счётчик", "Счётчик обнулён" in alerts(sent), alerts(sent))
    text, _ = screen(await press("cl:ls:alice|off|month"))
    chk("снять лимит", "Лимит:" not in text and "📶 Лимит трафика" in [t for t, _ in screen(SESSION.sent)[1]], text)
    text, buttons = screen(await press("cl:lim:alice"))
    chk("экран лимита: что делать при исчерпании — блок (выбран) или замедлять до 1, 2, 5 Мбит/с",
        "Исчерпал лимит — <b>блокировать</b>" in text
        and [d for _, d in buttons if d.startswith("cl:lm:")] == ["cl:lm:alice|block", "cl:lm:alice|1", "cl:lm:alice|2",
                                                                   "cl:lm:alice|5"]
        and any(t.startswith("✅") and "Блокировать" in t for t, _ in buttons), [text, buttons])
    text, buttons = screen(await press("cl:lm:alice|2"))
    chk("«замедлять до 2» — выбрано, в тексте экрана", "Исчерпал лимит — <b>замедлять до 2 Мбит/с</b>" in text
        and any(t.startswith("✅") and "2 Мбит/с" in t for t, _ in buttons), [text, buttons])
    await press("cl:ls:alice|50G|month")
    text, _ = screen(SESSION.sent)
    chk("в карточке — лимит и что при исчерпании", "Лимит: 0 Б из 50.0 ГБ за месяц (0%) · исчерпал — 🐢 до 2 Мбит/с" in text,
        text)
    await press("cl:ls:alice|off|month")
    await press("cl:lm:alice|block")
    text, buttons = screen(await press("cl:spd:alice"))
    chk("экран скорости: без ограничения, готовые 5–100 Мбит/с, своя", "Скорость: alice" in text
        and "без ограничения" in text and "cl:ss:alice|20" in [d for _, d in buttons]
        and "cl:ss:alice|ask" in [d for _, d in buttons] and "cl:ss:alice|off" not in [d for _, d in buttons],
        [text, buttons])
    text, buttons = screen(await press("cl:ss:alice|20"))
    chk("скорость 20 — в карточке", "Скорость: 20 Мбит/с" in text and "cl:spd:alice" in [d for _, d in buttons], text)
    text, buttons = screen(await press("cl:spd:alice"))
    chk("экран скорости: выбранная отмечена, «Без лимита» появилась",
        any(t.startswith("✅") and "20 Мбит/с" in t for t, _ in buttons) and "cl:ss:alice|off" in [d for _, d in buttons],
        buttons)
    text, _ = screen(await press("cl:ss:alice|ask"))
    chk("своя скорость — вопрос", "Мбит/с" in text and "10000" in text, text)
    text, _ = screen(await say("много"))
    chk("своя скорость: не число — повтор вопроса с причиной", "Мбит/с" in text and "Скорость: 20" not in text, text)
    text, _ = screen(await say("35"))
    chk("своя скорость 35", "Скорость: 35 Мбит/с" in text, text)
    text, _ = screen(await press("cl:ss:alice|off"))
    chk("снять ограничение скорости", "Скорость:" not in text, text)
    text, buttons = screen(await press("cl:tday:alice"))
    chk("трафик клиента по дням — столбиками", "трафик по дням" in text and "<pre>" in text
        and text.count("\n", text.index("<pre>")) >= 14, text)
    chk("…период выбирается: 14 и 30 дней, 3 и 6 месяцев", [d for _, d in buttons if "tday" in d]
        == [f"cl:tday:alice|{n}" for n in (14, 30, 91, 182)] and any(t == "✅ 14 дней" for t, _ in buttons), buttons)
    text, buttons = screen(await press("cl:tday:alice|182"))
    chk("…6 месяцев — итог и столбики по неделям", "За 6 месяцев" in text and "По неделям" in text
        and any(t == "✅ 6 месяцев" for t, _ in buttons), text)
    text, _ = screen(await press("cl:tday:alice|777"))
    chk("…чужое число в кнопке — 14 дней", "<pre>" in text and "По неделям" not in text, text)
    text, _ = screen(await press("cl:tsrv"))
    chk("трафик сервера по дням", "Трафик сервера по дням" in text and "<pre>" in text, text)
    text, _ = screen(await press("cl:tsrv:91"))
    chk("трафик сервера за 3 месяца", "За 3 месяца" in text and "По неделям" in text, text)
    from awgbot.sections.clients import bars as tbars
    ds = [time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400 * i)) for i in range(181, -1, -1)]
    dd = {"days": ds, "rx": [1] * 182, "tx": [0] * 182, "since": ds[0]}
    rows = re.sub("<[^>]+>", "", tbars(dd, 182)).splitlines()
    chk("по неделям: 26 строк по 7 дней", len(rows) == 26 and all(r.endswith(" 7 Б") for r in rows), rows)
    rows = re.sub("<[^>]+>", "", tbars(dict(dd, rx=[0] * 172 + [1] * 10, since=ds[172]), 182)).splitlines()
    chk("…недели до начала учёта не печатаются", len(rows) == 2 and rows[0].endswith(" 3 Б"), rows)

    # ══ часть: c
    print("Уведомления о сервере")
    from pathlib import Path
    from awgbot import alerts as al
    real_data, real_disk = al.api.data, al.disk_pct
    al.BOOT_ID = Path(TMP) / "boot_id"
    al.BOOT_ID.write_text("boot-A\n")
    al.CERT_FULL = Path(TMP) / "alert-cert.pem"
    st = {}

    def said(mark):
        return [m.text or "" for n, m in SESSION.sent[mark:] if n == "SendMessage" and m.chat_id == 111]

    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    chk("первый проход: только запоминает загрузку, awg0 — первая неудача", not said(mark)
        and st.get("boot") == "boot-A" and st.get("down") == 1, [said(mark), st])
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    sent = said(mark)
    rep = [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "awg0 не работает" in (m.text or "")]
    chk("awg0 лежит две проверки — 🔴 с кнопкой «Починить»", len(sent) == 1 and "awg0 не работает" in sent[0]
        and rep and rep[0].reply_markup.inline_keyboard[0][0].callback_data == "srv:repair", sent)
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    chk("пока лежит — молчит", not said(mark), said(mark))
    with open(LINKS, "a") as f:
        f.write("awg0\n")
    al.BOOT_ID.write_text("boot-B\n")
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    sent = said(mark)
    chk("перезагрузка и awg0 вернулся — два сообщения", len(sent) == 2 and any("перезагрузился" in t for t in sent)
        and any("снова работает" in t and "Простой" in t for t in sent), sent)
    with open(LINKS) as f:
        links = f.read()
    with open(LINKS, "w") as f:
        f.write(links.replace("awg0\n", ""))
    # Сервер удалили (сброс), пока awg0 лежал: это не «снова работает»
    st2 = {"down": 2, "down_since": int(time.time()) - 60, "down_sent": True, "boot": "boot-B"}

    async def no_server(*args, **kw):
        if args[:1] == ("status",):
            return {"host": "vm1", "server": {"exists": False, "up": False}}
        return await real_data(*args, **kw)
    al.api.data = no_server
    mark = len(SESSION.sent)
    await al.tick(BOT, st2)
    chk("сервер удалён, пока awg0 лежал, — без ложного «снова работает»",
        not any("снова работает" in t for t in said(mark)) and "down_sent" not in st2, [said(mark), st2])
    # WARP: включён, а туннеля нет — две проверки подряд и кнопка «Включить»; вернулся — с простоем
    warp = {"failed": True, "state": "off", "probe": {"up": False, "health": False, "failover": False}}
    probes = []

    async def warp_status(*args, **kw):
        if args[:1] == ("status",):
            return {"host": "vm1", "server": {"exists": False, "up": False},
                    "tunnels": {"warp": warp["state"], "warp_failed": warp["failed"], "warp_block": warp.get("block", False)}}
        if args[:2] == ("warp", "probe"):
            probes.append(args)
            return dict(warp["probe"])
        return await real_data(*args, **kw)
    al.api.data = warp_status
    st3 = {"boot": "boot-B"}

    def warp_said(mark):
        return [t for t in said(mark) if "WARP" in t]
    mark = len(SESSION.sent)
    await al.tick(BOT, st3)
    chk("WARP упал: первая проверка — молчит", not warp_said(mark), warp_said(mark))
    mark = len(SESSION.sent)
    await al.tick(BOT, st3)
    rep = [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "WARP упал" in (m.text or "")]
    chk("WARP лежит две проверки — 🟠 с кнопкой «Включить WARP»", len(rep) == 1
        and rep[0].reply_markup.inline_keyboard[0][0].callback_data == "warp:up"
        and "Туннели → WARP → ▶️ Включить" in rep[0].text, warp_said(mark))
    mark = len(SESSION.sent)
    await al.tick(BOT, st3)
    chk("пока WARP лежит — молчит", not warp_said(mark), warp_said(mark))
    warp.update(failed=False, state="up", probe={"up": True, "health": False, "failover": False, "ok": True})
    mark = len(SESSION.sent)
    await al.tick(BOT, st3)
    chk("WARP снова работает — с простоем", any("WARP снова работает" in t and "Простой" in t for t in warp_said(mark))
        and "warp_sent" not in st3, [warp_said(mark), st3])
    # Выключили руками, пока лежал: это не «снова работает»
    st4 = {"boot": "boot-B", "warp_down": 2, "warp_since": int(time.time()) - 60, "warp_sent": True}
    warp.update(failed=False, state="off")
    mark = len(SESSION.sent)
    await al.tick(BOT, st4)
    chk("WARP выключили руками, пока лежал, — без ложного «снова работает»",
        not warp_said(mark) and "warp_sent" not in st4, [warp_said(mark), st4])
    # Клиентов увёл health-check (метка failover): он уже проверил трижды — сразу, и вернёт WARP сам
    st5 = {"boot": "boot-B"}
    warp.update(failed=True, state="off", probe={"up": False, "health": True, "failover": True})
    mark = len(SESSION.sent)
    await al.tick(BOT, st5)
    rep = [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "WARP упал" in (m.text or "")]
    chk("health-check увёл клиентов — уведомление с первой проверки: вернёт WARP сам",
        len(rep) == 1 and "Health-check вернёт его сам" in rep[0].text, warp_said(mark))
    warp.update(failed=False, state="up", probe={"up": True, "health": True, "failover": False, "ok": False})
    mark, n = len(SESSION.sent), len(probes)
    await al.tick(BOT, st5)
    chk("warp0 подняли, а Cloudflare молчит — не «снова работает»: пока сбой не закрыт, бот пингует и с health-check",
        not warp_said(mark) and st5.get("warp_sent") and probes[n:] == [("warp", "probe", "ping")], [warp_said(mark), probes[n:]])
    warp["probe"]["ok"] = True
    mark = len(SESSION.sent)
    await al.tick(BOT, st5)
    chk("health-check вернул WARP — «снова работает»", any("WARP снова работает" in t for t in warp_said(mark)), warp_said(mark))
    # «Если туннель упал → блокировать»: клиенты WARP ждут его, а не уходят напрямую
    st5b = {"boot": "boot-B"}
    warp.update(failed=True, state="off", block=True, probe={"up": False, "health": True, "failover": True})
    mark = len(SESSION.sent)
    await al.tick(BOT, st5b)
    rep = [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "WARP упал" in (m.text or "")]
    cbs = [b.callback_data for row in (rep[0].reply_markup.inline_keyboard if rep else []) for b in row]
    chk("режим «блокировать»: WARP упал — клиенты ждут без интернета, не «напрямую»; кнопки «Включить» и «Если упал»",
        len(rep) == 1 and "ждут его без интернета" in rep[0].text and "напрямую" not in rep[0].text
        and "warp:up" in cbs and "tf" in cbs, [warp_said(mark), cbs])
    warp.update(block=False)
    # Без health-check бот проверяет поднятый WARP сам: не отвечает — клиенты без интернета
    st6 = {"boot": "boot-B"}
    warp.update(failed=False, state="up", probe={"up": True, "health": False, "failover": False, "ok": False})
    mark = len(SESSION.sent)
    n = len(probes)
    await al.tick(BOT, st6)
    chk("WARP поднят, но не отвечает: бот проверил сам, первая проверка — молчит",
        len(probes) == n + 1 and not warp_said(mark), [probes[n:], warp_said(mark)])
    mark = len(SESSION.sent)
    await al.tick(BOT, st6)
    rep = [m for n_, m in SESSION.sent[mark:] if n_ == "SendMessage" and "WARP не отвечает" in (m.text or "")]
    cbs = [b.callback_data for row in (rep[0].reply_markup.inline_keyboard if rep else []) for b in row]
    chk("не отвечает две проверки — 🟠 «клиенты без интернета», перезапуск и health-check кнопками",
        len(rep) == 1 and "без интернета" in rep[0].text and cbs == ["warp:restart", "warp:health:on"], [warp_said(mark), cbs])
    warp["probe"]["ok"] = True
    mark = len(SESSION.sent)
    await al.tick(BOT, st6)
    chk("снова отвечает — «снова работает» с простоем",
        any("WARP снова работает" in t and "Простой" in t for t in warp_said(mark)) and "warp_sent" not in st6, warp_said(mark))
    # С health-check поднятый WARP бот не пингует: probe отвечает без ok
    warp.update(probe={"up": True, "health": True})
    mark, n = len(SESSION.sent), len(probes)
    await al.tick(BOT, st6)
    await al.tick(BOT, st6)
    chk("с health-check бот не тревожит, пока WARP поднят, и не просит пинг",
        not warp_said(mark) and "warp_down" not in st6 and probes[n:] == [("warp", "probe")] * 2, [warp_said(mark), st6, probes[n:]])
    # WARP выключен — не проверяет вовсе
    warp.update(failed=False, state="off")
    n = len(probes)
    await al.tick(BOT, st6)
    chk("WARP выключен — без проверок", len(probes) == n, probes[n:])
    # Exit-ноды: сторож awg2 выкинул ноду из общего выхода — 🔴 один раз, вернулась — 🟢
    ex = {"dead": "", "active": "de", "block": False}

    async def exits_status(*args, **kw):
        if args[:1] == ("status",):
            return {"host": "vm1", "server": {"exists": False, "up": False},
                    "tunnels": {"exits": "up", "exits_dead": ex["dead"], "exits_active": ex["active"],
                                "exits_block": ex["block"]}}
        return await real_data(*args, **kw)
    al.api.data = exits_status
    st7 = {"boot": "boot-B"}

    def ex_said(mark):
        return [t for t in said(mark) if "exit-нода" in t]
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    chk("exit-ноды живы — молчит", not ex_said(mark), ex_said(mark))
    ex.update(dead="de:nonet", active="nl")
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    rep = [m for n_, m in SESSION.sent[mark:] if n_ == "SendMessage" and "exit-нода de" in (m.text or "")]
    cbs = [b.callback_data for row in (rep[0].reply_markup.inline_keyboard if rep else []) for b in row]
    chk("нода de без интернета — 🔴 с причиной, новым общим выходом и кнопкой «Exit-ноды»",
        len(rep) == 1 and "без выхода в интернет" in rep[0].text and "Общий выход теперь: <b>nl</b>" in rep[0].text
        and cbs == ["ex"], [ex_said(mark), cbs])
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    chk("пока нода лежит — молчит", not ex_said(mark), ex_said(mark))
    ex.update(dead="de:nonet,nl:silent", active="", block=True)
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    chk("упала и вторая, живых нет, режим «блокировать» — только про nl: клиенты ждут без интернета",
        len(ex_said(mark)) == 1 and "exit-нода nl не отвечает" in ex_said(mark)[0]
        and "ждут их без интернета" in ex_said(mark)[0], ex_said(mark))
    ex.update(dead="nl:silent", active="de", block=False)
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    chk("de вернулась — 🟢 «снова работает» с общим выходом, про nl молчит",
        len(ex_said(mark)) == 1 and "exit-нода de снова работает" in ex_said(mark)[0]
        and "Общий выход: <b>de</b>" in ex_said(mark)[0], ex_said(mark))
    al.set_enabled("exits", False)
    ex.update(dead="", active="de + nl".replace(" + ", "+"))
    mark = len(SESSION.sent)
    await al.tick(BOT, st7)
    chk("уведомление «Exit-ноды» выключено — молчит, но состояние помнит",
        not ex_said(mark) and st7.get("exits_dead") == {}, [ex_said(mark), st7])
    al.set_enabled("exits", True)
    # Xray: включён, а через выход трафик не идёт (ссылка устарела) — 🟠 с «Диагностикой»
    xs = {"fail": "notraffic", "xray": "up", "block": False, "probe": {"up": True, "ok": True, "why": ""}}
    xprobes = []

    async def xray_status(*args, **kw):
        if args[:1] == ("status",):
            return {"host": "vm1", "server": {"exists": False, "up": False},
                    "tunnels": {"xray": xs["xray"], "xray_fail": xs["fail"], "xray_block": xs["block"],
                                "xray_why": xs.get("why", "")}}
        if args[:2] == ("xray", "probe"):
            xprobes.append(args)
            return dict(xs["probe"])
        return await real_data(*args, **kw)
    al.api.data = xray_status
    st8 = {"boot": "boot-B"}

    def xr_msgs(mark):
        return [m for n_, m in SESSION.sent[mark:] if n_ == "SendMessage" and "Xray" in (m.text or "")]
    mark = len(SESSION.sent)
    await al.tick(BOT, st8)
    chk("Xray: трафик не идёт — первая проверка молчит (перезапуск — не тревога)", not xr_msgs(mark), xr_msgs(mark))
    mark = len(SESSION.sent)
    await al.tick(BOT, st8)
    rep = xr_msgs(mark)
    cbs = [b.callback_data for row in (rep[0].reply_markup.inline_keyboard if rep else []) for b in row]
    chk("две проверки — 🟠 «через выход трафик не идёт», клиенты напрямую, проверь ссылку; кнопки «Диагностика» и «Перезапустить»",
        len(rep) == 1 and "через выход трафик не идёт" in rep[0].text and "напрямую, с IP сервера" in rep[0].text
        and "Проверь ссылку выхода" in rep[0].text and "устареть" in rep[0].text and cbs == ["xr:diag", "xr:restart"]
        and not xprobes, [[m.text for m in rep], cbs, xprobes])
    mark = len(SESSION.sent)
    await al.tick(BOT, st8)
    chk("пока Xray не работает — молчит", not xr_msgs(mark), [m.text for m in xr_msgs(mark)])
    xs.update(fail="")
    mark = len(SESSION.sent)
    await al.tick(BOT, st8)
    chk("Xray: один удачный ответ — ещё не «снова работает»", not xr_msgs(mark) and st8.get("xray_sent"),
        [[m.text for m in xr_msgs(mark)], st8])
    await al.tick(BOT, st8)
    chk("новая ссылка и перезапуск — 🟢 «Xray снова работает» с простоем, по ответу через выход",
        any("Xray снова работает" in m.text and "Простой" in m.text for m in xr_msgs(mark)) and xprobes
        and "xray_sent" not in st8, [[m.text for m in xr_msgs(mark)], xprobes])
    # Работал и отвалился на ходу: маршруты на месте, а выход не отвечает — клиенты без интернета
    st8.pop("xray_last")                            # прошлое восстановление — давно
    good, bad = {"up": True, "ok": True, "why": ""}, {"up": True, "ok": False, "why": "000"}
    mark = len(SESSION.sent)
    for probe in (bad, bad, good, bad, good, bad, bad, good):
        xs["probe"] = probe
        await al.tick(BOT, st8)
    chk("Xray: выход то отвечает, то нет (реже трёх неудач подряд) — тишина", not xr_msgs(mark),
        [m.text for m in xr_msgs(mark)])
    xs["probe"] = bad
    mark = len(SESSION.sent)
    for _ in range(3):
        await al.tick(BOT, st8)
    rep = xr_msgs(mark)
    chk("выход отвалился на ходу — бот проверил сам, три проверки: 🟠 «Xray не отвечает», клиенты без интернета",
        len(rep) == 1 and "Xray не отвечает" in rep[0].text and "без интернета" in rep[0].text, [m.text for m in rep])
    # Новый awg2 отдаёт причину и сам пробует вернуть — это в тексте тревоги
    st13: dict = {"boot": "boot-B"}
    xs.update(xray="off", fail="notraffic", block=True, why="через выход <трафик> не идёт (22.12 17:42)")
    mark = len(SESSION.sent)
    await al.tick(BOT, st13)
    await al.tick(BOT, st13)
    rep = xr_msgs(mark)
    chk("Xray включён, но лежит: в тревоге причина, «пробует вернуть сам» и как выключить",
        len(rep) == 1 and "через выход &lt;трафик&gt; не идёт" in rep[0].text and "раз в 5 минут" in rep[0].text
        and "⏹ Выключить" in rep[0].text, [m.text for m in rep])
    xs.pop("why")
    xs.update(xray="up", fail="", block=False)
    # Выключили руками, пока не работал: это не «снова работает»
    xs.update(xray="off", probe={"up": False, "ok": False, "why": ""})
    mark = len(SESSION.sent)
    await al.tick(BOT, st8)
    chk("Xray выключили руками, пока не работал, — без ложного «снова работает»",
        not xr_msgs(mark) and "xray_sent" not in st8, [[m.text for m in xr_msgs(mark)], st8])
    # Сразу после «снова работает» — опять не отвечает: три неудачи уже не повод
    st12: dict = {"boot": "boot-B"}
    xs.update(xray="up", fail="")
    for probe in (bad, bad, bad, good, good):
        xs["probe"] = probe
        await al.tick(BOT, st12)
    mark = len(SESSION.sent)
    xs["probe"] = bad
    for _ in range(al.XRAY_AGAIN - 1):
        await al.tick(BOT, st12)
    chk("Xray: сразу после восстановления короткий сбой — без новой тревоги", not xr_msgs(mark),
        [m.text for m in xr_msgs(mark)])
    await al.tick(BOT, st12)
    chk("а долгий (8 проверок) — тревога одна", len(xr_msgs(mark)) == 1, [m.text for m in xr_msgs(mark)])
    # «Блокировать»: клиенты ждут Xray; не запущен — своя строка
    st9 = {"boot": "boot-B"}
    xs.update(xray="up", fail="notraffic", block=True)
    await al.tick(BOT, st9)
    mark = len(SESSION.sent)
    await al.tick(BOT, st9)
    rep = xr_msgs(mark)
    chk("режим «блокировать»: клиенты Xray ждут его без интернета, а не напрямую",
        len(rep) == 1 and "ждут его без интернета" in rep[0].text and "напрямую" not in rep[0].text, [m.text for m in rep])
    st9 = {"boot": "boot-B"}
    xs.update(xray="off", fail="down", block=False)
    await al.tick(BOT, st9)
    mark = len(SESSION.sent)
    await al.tick(BOT, st9)
    rep = xr_msgs(mark)
    chk("Xray включён, а не запущен — 🟠 «Xray не запущен»: перезапусти, не поднимется — «Диагностика»",
        len(rep) == 1 and "Xray не запущен" in rep[0].text and "Диагностика" in rep[0].text, [m.text for m in rep])
    # Экран Xray: трафик не идёт — что делать, прямо на экране
    real_call = botapi.call

    async def xray_call(*args, **kw):
        if args[:2] == ("xray", "status"):
            return botapi.Result(True, 0, {"installed": True, "up": True, "tags": ["vl1"], "fail": "notraffic"},
                                 "  Туннель   : ▲ включён, но через выход трафик не идёт", "")
        return await real_call(*args, **kw)
    botapi.call = xray_call
    try:
        text, _ = screen(await press("xr"))
    finally:
        botapi.call = real_call
    chk("экран Xray: «Через выход трафик не идёт» — проверь ссылку: Диагностика, добавь новую, старую удали",
        "Через выход трафик не идёт" in text and "Диагностика" in text and "добавь новую" in text, text)

    async def xray_down_call(*args, **kw):
        if args[:2] == ("xray", "status"):
            return botapi.Result(True, 0, {"installed": True, "up": False, "enabled": True, "tags": ["vl1"],
                                           "fail": "down", "why": "Xray отверг конфиг (22.12 17:42)"},
                                 "  Туннель   : ▲ включён, но не запущен\n    Причина: Xray отверг конфиг (22.12 17:42). "
                                 "Тулза сама пробует вернуть его раз в 5 минут", "")
        return await real_call(*args, **kw)
    botapi.call = xray_down_call
    try:
        text, buttons = screen(await press("xr"))
    finally:
        botapi.call = real_call
    cbs = [d for _, d in buttons]
    chk("экран Xray: включён, но лежит — причина и «Выключить» с «Перезапустить», без «Включить»",
        text.count("Xray отверг конфиг") == 1 and "xr:down" in cbs and "xr:restart" in cbs and "xr:up" not in cbs, [text, cbs])
    # WARP (wg, настроен): кнопка «Обновить скаут» и версия сканера в подсказке
    async def warp_call(*args, **kw):
        if args[:2] == ("warp", "status"):
            return botapi.Result(True, 0, {"backend": "wg", "configured": True, "up": True, "scout": "0.13.2",
                                           "autopilot": WARP_AP[0], "country": "DE", "country_label": "Германия (DE)",
                                           "obfs": "Jc 6 · Jmin 10 · Jmax 50 · I1"},
                                 "  Туннель : ● WARP FRA", "")
        if args[:2] == ("warp", "autopilot"):
            WARP_AP[0] = args[2] == "on"
            return botapi.Result(True, 0, None, "Автопилот", "")
        return await real_call(*args, **kw)
    WARP_AP = [False]
    from awgbot.sections import tunnels as tunmod
    botapi.call = warp_call
    real_jobs_start = tunmod.jobs.start
    started = []

    async def fake_start(target, title, *args, **kw):
        started.append((title, args))
    tunmod.jobs.start = fake_start
    try:
        text, buttons = screen(await press("warp"))
        chk("экран WARP: «🔄 Обновить скаут» рядом с поиском endpoint, в подсказке — версия warpscout",
            ("🔄 Обновить скаут", "warp:scout") in buttons and "сейчас 0.13.2" in text, [text, buttons])
        chk("экран WARP: «🎭 Обфускация» и автопилот (выключен), в подсказке — страна поиска",
            ("🎭 Обфускация", "warp:obfs") in buttons and ("⬜️ Автопилот", "warp:ap:on") in buttons
            and "в стране Германия (DE)" in text, [text, buttons])
        text, buttons = screen(await press("warp:ap:on"))
        chk("автопилот включается кнопкой — экран обновлён", ("✅ Автопилот", "warp:ap:off") in buttons and WARP_AP[0], buttons)
        await press("warp:obfs")
        chk("«🎭 Обфускация» — задача «warp obfs auto»", started and started[-1][1] == ("warp", "obfs", "auto"), started)
        # Поиск endpoint: страна — названием, городом или кодом; прошлая — кнопкой с флагом
        text, buttons = screen(await press("warp:ep"))
        chk("страна endpoint: «Любая» и прошлая страна кнопкой (флаг и название)",
            ("🌍 Любая страна", "warp:epgo") in buttons and ("🇩🇪 Германия", "warp:epc:DE") in buttons
            and "Frankfurt" in text, [text, buttons])
        await say("франкф")
        chk("город по-русски (транслитом) — одна страна, поиск сразу", started[-1] == ("Поиск endpoint WARP (Германия)",
                                                                                    ("warp", "endpoint", "DE")), started[-1:])
        await press("warp:ep")
        text, buttons = screen(await say("ам"))
        chk("несколько стран — кнопки с флагами и «Искать иначе»",
            [b for b in buttons if b[1].startswith("warp:epc:")] == [("🇧🇷 Бразилия", "warp:epc:BR"), ("🇯🇴 Иордания", "warp:epc:JO"),
                                                                    ("🇳🇱 Нидерланды", "warp:epc:NL")]
            and ("🔎 Искать иначе", "warp:ep") in buttons and "Нашлось: 3" in text, [text, buttons])
        await press("warp:epc:NL")
        chk("кнопка страны — поиск в ней", started[-1] == ("Поиск endpoint WARP (Нидерланды)", ("warp", "endpoint", "NL")),
            started[-1:])
        await press("warp:ep")
        text, _ = screen(await say("zz"))
        chk("не нашлось — переспрашивает", "Не нашлось" in text and "Frankfurt" in text, text)
        await press("warp")
    finally:
        botapi.call = real_call
        tunmod.jobs.start = real_jobs_start
    al.api.data = real_data

    CL = {"newer": True, "sections": [{"version": "v1.2.1", "title": "2026-10-08",
                                        "body": "**Быстрее панель, понятнее бот.**\n\n### Панель\n\n- Переходы — сразу."}]}

    async def fake_data(*args, **kw):
        if args[:1] == ("status",):
            return {"version": "v1.2.0", "host": "vm1", "update": "v1.2.1", "channel": "beta",
                    "components": {"kernel_gap": "6.8.0-150-generic"}, "server": {"exists": True, "up": True}}
        if args[:2] == ("update", "changelog"):
            return CL
        return await real_data(*args, **kw)
    al.api.data = fake_data
    al.disk_pct = lambda: 95
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-days", "1",
                    "-nodes", "-subj", "/CN=alert", "-keyout", os.path.join(TMP, "alert-key.pem"), "-out", str(al.CERT_FULL)],
                   capture_output=True, check=True)
    al.set_enabled("disk", False)
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    sent = said(mark)
    btns = [b.callback_data for n, m in SESSION.sent[mark:] if n == "SendMessage" and m.reply_markup
            for row in m.reply_markup.inline_keyboard for b in row]
    chk("новая версия, ядро без модуля, сертификат — по сообщению с кнопкой; диск выключен",
        len(sent) == 3 and any("v1.2.1" in t for t in sent) and any("6.8.0-150-generic" in t for t in sent)
        and any("Сертификат Mini App" in t for t in sent) and not any("диск" in t for t in sent)
        and {"upd:go", "upd:notes", "mod:rebuild", "app"} <= set(btns), [sent, btns])
    upd_text = next(t for t in sent if "v1.2.1" in t)
    chk("о новой версии — одна строка для шторки: Тулза, канал, версия",
        upd_text == "🚀 AWG Toolza бета: есть обновление <b>v1.2.1</b>", upd_text)
    text = al.update_text({"version": "v1.2.0", "channel": "stable"}, "v1.2.5")
    chk("стабильный канал — без «бета»", text == "🚀 AWG Toolza: есть обновление <b>v1.2.5</b>", text)
    CL["sections"] = [{"version": "v1.2.1", "title": "2026-10-08",
                       "body": "**Быстрее панель, понятнее бот.**\n\n### Панель\n\n- Переходы — `сразу`."}]
    real_call_n = al.api.call

    async def notes_call(*args, **kw):
        if args[:2] == ("update", "changelog"):
            return al.api.Result(True, data=CL)
        return await real_call_n(*args, **kw)
    al.api.call = notes_call
    text, buttons = screen(await press("upd:notes"))
    al.api.call = real_call_n
    chk("«Что нового»: версия, суть, разделы и пункты; «Обновить» рядом",
        "📋 Что нового" in text and "<b>v1.2.1</b>" in text and "<i>Быстрее панель, понятнее бот.</i>" in text
        and "<b>Панель</b>" in text and "• Переходы — <code>сразу</code>." in text and "**" not in text
        and ("⬆️ Обновить", "upd:go") in buttons, [text, buttons])
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    chk("повторно о том же — молчит", not said(mark), said(mark))
    admins.add(333, 111)
    st.pop("cert", None)
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    certs = [(m.chat_id, m.reply_markup) for n, m in SESSION.sent[mark:]
             if n == "SendMessage" and "Сертификат" in (m.text or "")]
    chk("сертификат: кнопка «Mini App» (раздел владельца) — только владельцу, админу — текст",
        sorted(c for c, _ in certs) == [111, 333] and all((k is not None) == (c == 111) for c, k in certs), certs)
    admins.remove(333, removed_by=111)
    al.set_enabled("disk", True)
    al.disk_pct = lambda: 80
    await al.tick(BOT, st)
    al.disk_pct = lambda: 93
    mark = len(SESSION.sent)
    await al.tick(BOT, st)
    chk("диск: после спада ниже 85% — снова тревога", len(said(mark)) == 1 and "93%" in said(mark)[0], said(mark))
    al.api.data, al.disk_pct = real_data, real_disk

    # Пятничное напоминание о поддержке: время — по часам сервера
    fri = int(time.mktime((2026, 10, 16, 13, 0, 0, 0, 0, -1)))     # пятница, 13:00

    def support(mark):
        return [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "С пятницей" in (m.text or "")]
    admins.add(333, 111)
    sst = {"support_since": fri - 10 * 86400}
    mark = len(SESSION.sent)
    await al.support_tick(BOT, sst, fri - 86400)                     # четверг
    await al.support_tick(BOT, sst, fri - 2 * 3600)                  # пятница, 11:00
    chk("о поддержке — не в четверг и не до полудня пятницы", not support(mark) and "support" not in sst, sst)
    await al.support_tick(BOT, sst, fri)
    sup = support(mark)
    rows = sup[0].reply_markup.inline_keyboard if sup and sup[0].reply_markup else []
    chk("пятница после полудня — владельцу, не админу: «☕️ С пятницей!», одна кнопка «☕️ Поддержать» ссылкой, зелёная",
        [m.chat_id for m in sup] == [111] and "☕️ <b>С пятницей!</b>" in sup[0].text and "💚" in sup[0].text
        and len(rows) == 1 and len(rows[0]) == 1 and rows[0][0].text.endswith("Поддержать")
        and rows[0][0].url == "https://t.me/awgToolza/156/157" and rows[0][0].style == "success", [sup, rows])
    mark = len(SESSION.sent)
    await al.support_tick(BOT, sst, fri + 3 * 3600)
    chk("в ту же пятницу — один раз", not support(mark))
    await al.support_tick(BOT, sst, fri + 7 * 86400)
    chk("через неделю — снова", len(support(mark)) == 1, support(mark))
    fresh = {}
    mark = len(SESSION.sent)
    await al.support_tick(BOT, fresh, fri)
    await al.support_tick(BOT, fresh, fri + 2 * 86400 + 3600)
    chk("сразу после установки или обновления бота — не пишет (первые 3 дня)",
        not support(mark) and fresh.get("support_since") == fri, fresh)
    await press("ntf:t:support")
    mark = len(SESSION.sent)
    await al.support_tick(BOT, sst, fri + 14 * 86400)
    chk("выключено в «Уведомлениях» — напоминаний нет", not al.enabled("support") and not support(mark), al.config())
    al.set_enabled("support", True)
    admins.remove(333, removed_by=111)

    # Поздравление с Новым годом: 1 января в 00:01 по поясу получателя
    from awgbot import store as ststore
    tzo = datetime.timezone

    def ny(mark):
        return [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and "С Новым" in (m.text or "")]

    def at(hours, *a):
        return datetime.datetime(*a, tzinfo=tzo(datetime.timedelta(hours=hours))).timestamp()
    admins.add(333, 111)
    ststore.save(al.NEWYEAR_STATE, {})
    ststore.save(al.USER_TZ, {})
    al.remember_tz(333, "Asia/Vladivostok")          # админ открыл Mini App во Владивостоке (UTC+10)
    al.remember_tz(0, "Europe/Kaliningrad")          # веб-панель — пояс владельца (UTC+2)
    al.remember_tz(111, "Mars/Olympus")              # такого пояса нет — не запоминаем
    al.remember_tz(111, "../../etc/passwd")
    chk("пояс: из Mini App — свой, у владельца — из веб-панели; несуществующий не запоминается",
        str(al.user_zone(333)) == "Asia/Vladivostok" and str(al.user_zone(111)) == "Europe/Kaliningrad"
        and set(ststore.load(al.USER_TZ)) == {"333", "0"}, ststore.load(al.USER_TZ))
    mark = len(SESSION.sent)
    w = await al.newyear_tick(BOT, at(10, 2027, 1, 1, 0, 0, 30))
    chk("Владивосток 00:00:30 — ещё рано; проснуться через 30 с, ровно к 00:01", not ny(mark) and abs(w - 30) < 1, w)
    await al.newyear_tick(BOT, at(10, 2027, 1, 1, 0, 1))
    got = ny(mark)
    chk("00:01 во Владивостоке — поздравление админу (спасибо за поддержку и за Тулзу, без кнопок); у владельца ещё 2026",
        [m.chat_id for m in got] == [333] and "🎄 <b>С Новым 2027 годом!</b>" in got[0].text and "спасибо за поддержку" in got[0].text
        and "пользуешься AWG Toolza" in got[0].text and not got[0].reply_markup, got)
    mark = len(SESSION.sent)
    w = await al.newyear_tick(BOT, at(2, 2026, 12, 31, 23, 50))
    chk("владелец в Калининграде: 23:50 — ждём 11 минут", not ny(mark) and abs(w - 660) < 1, w)
    await al.newyear_tick(BOT, at(2, 2027, 1, 1, 0, 1))
    await al.newyear_tick(BOT, at(2, 2027, 1, 1, 15, 0))
    chk("владельцу — в 00:01 по Калининграду и один раз; админа второй раз не поздравляем",
        [m.chat_id for m in ny(mark)] == [111], [m.chat_id for m in ny(mark)])
    ststore.save(al.USER_TZ, {})
    ststore.save(al.NEWYEAR_STATE, {})
    mark = len(SESSION.sent)
    await al.newyear_tick(BOT, at(3, 2027, 12, 31, 23, 59))
    await al.newyear_tick(BOT, at(3, 2028, 1, 1, 0, 1))
    chk("панель не открывали — по Москве: в 00:01 MSK обоим, год — наступивший",
        sorted(m.chat_id for m in ny(mark)) == [111, 333] and all("2028" in m.text for m in ny(mark)), ny(mark))
    ststore.save(al.NEWYEAR_STATE, {})
    mark = len(SESSION.sent)
    await al.newyear_tick(BOT, at(3, 2028, 1, 2, 9, 0))
    chk("бот был выключен всё 1 января — 2-го уже не поздравляем", not ny(mark))
    await press("ntf:t:newyear")
    await al.newyear_tick(BOT, at(3, 2029, 1, 1, 0, 5))
    chk("выключено в «Уведомлениях» — без поздравления", not al.enabled("newyear") and not ny(mark), al.config())
    al.set_enabled("newyear", True)
    ststore.save(al.NEWYEAR_STATE, {})
    admins.remove(333, removed_by=111)

    print("Автобэкап")
    text, buttons = screen(await press("bk"))
    chk("в «Бэкапах» — строка и кнопка автобэкапа", "Автобэкап: выключен" in text and ("🕒 Автобэкап", "abk") in buttons,
        [text, buttons])
    text, buttons = screen(await press("abk"))
    chk("экран автобэкапа", "abk:m:day" in [d for _, d in buttons] and "abk:k:7" in [d for _, d in buttons], buttons)
    await press("abk:m:day")
    await press("abk:k:3")
    chk("режим и сколько хранить — сохранены", al.config()["backup"] == {"mode": "day", "keep": 3}, al.config())
    mark = len(SESSION.sent)
    done = await al.backup_due(BOT)
    d = [m for n, m in SESSION.sent[mark:] if n == "SendDocument"]
    chk("первый автобэкап — сразу, файлом владельцу", done and len(d) == 1 and d[0].chat_id == 111
        and "Автобэкап" in d[0].caption, [n for n, _ in SESSION.sent[mark:]])
    info = al.backup_info()
    chk("автобэкап записан: время, без ошибки, только архив", info["last"] and info["ok"] and not info["error"]
        and any(f.endswith("_auto.tar.gz") for f in os.listdir(os.path.join(ROOT, "awg_backup")))
        and not any(f.endswith("_auto") for f in os.listdir(os.path.join(ROOT, "awg_backup"))), info)
    mark = len(SESSION.sent)
    chk("до срока — не повторяется", not await al.backup_due(BOT) and not docs(SESSION.sent[mark:]))
    t0 = int(time.time()) - 86400 - 120
    al.store.save(al.BACKUP_STATE, {"last": t0, "slot": t0, "ok": True})
    res = await al.backup_due(BOT)
    bst = al.store.load(al.BACKUP_STATE)
    chk("расписание держится за слот, а не за момент проверки", res == "done" and bst["slot"] == t0 + 86400
        and bst["last"] > t0 + 86400, bst)
    real_deliver = al._deliver

    async def undelivered(fn, uid, kind=""):
        return False
    al._deliver = undelivered
    before = al.backup_info()["last"]
    res = await al.backup_due(BOT, force=True)
    info = al.backup_info()
    al._deliver = real_deliver
    chk("автобэкап не дошёл ни до кого — неудача; время последнего удачного не тронуто, повтор через час",
        res == "fail" and info["last"] == before and not info["ok"] and "не дошёл" in info["error"]
        and info["next"] >= time.time() + 3500, [res, info])
    chk("до повтора — не повторяется", await al.backup_due(BOT) == "")
    bst = al.store.load(al.BACKUP_STATE)
    year = int(time.time()) + 365 * 86400       # записано, когда часы ушли на год вперёд
    al.store.save(al.BACKUP_STATE, {**bst, "slot": year, "retry_at": year + 3600})
    res = await al.backup_due(BOT)
    bst = al.store.load(al.BACKUP_STATE)
    chk("слот и повтор «через год» (часы уходили вперёд) — не ждём, бэкап делается, слот — сейчас",
        res == "done" and bst["slot"] <= time.time() and not bst.get("retry_at"), [res, bst])
    # Бэкап делается до 300 с раньше слота, и следующий слот ложится чуть впереди:
    # это не скачок часов, повторного бэкапа быть не должно
    al.store.save(al.BACKUP_STATE, {**bst, "slot": int(time.time()) + 200, "last": int(time.time()) - 100})
    mark = len(SESSION.sent)
    chk("слот на 200 с впереди (бэкап был чуть раньше срока) — второго бэкапа нет",
        await al.backup_due(BOT) == "" and not docs(SESSION.sent[mark:]))
    real_call = al.api.call

    async def busy_call(*a, **kw):
        return al.api.Result(False, 75, error="Идёт другая операция")
    al.api.call = busy_call
    mark = len(SESSION.sent)
    await press("abk:now")
    busy_said = await until(lambda: any("другая операция" in t for t in said(mark)))
    al.api.call = real_call
    chk("«Сделать сейчас», пока идёт другая операция, — так и сказано", busy_said, said(mark))
    admin = User(id=333, is_bot=False, first_name="Admin")
    admins.add(333, 111)
    denied = [alerts(await press(x, admin)) for x in ("abk", "abk:m:off", "ntf", "ntf:t:iface")]
    chk("автобэкап и уведомления настраивает только владелец", all(a and "только владелец" in a[0] for a in denied)
        and al.config()["backup"]["mode"] == "day" and al.enabled("iface"), denied)
    text, buttons = screen(await press("bk", admin))
    chk("админу кнопки автобэкапа не видно", "abk" not in [d for _, d in buttons], buttons)
    admins.remove(333, removed_by=111)
    text, buttons = screen(await press("ntf"))
    chk("экран уведомлений", "Уведомления" in text and "ntf:t:kernel" in [d for _, d in buttons], buttons)
    await press("ntf:t:kernel")
    chk("выключение уведомления", not al.enabled("kernel") and al.enabled("update"), al.config())
    await press("ntf:t:kernel")
    await press("abk:m:off")

    print("Чистка уведомлений")
    from awgbot import sentlog
    sentlog.PATH.unlink(missing_ok=True)
    admins.add(333, 111)
    mark = len(SESSION.sent)
    await al.notify(BOT, "🔴 проверка чистки")
    out = [m for n, m in SESSION.sent[mark:] if n == "SendMessage"]
    rows = sentlog.read()
    chk("уведомление — в журнал чистки: каждому получателю, вид alert, id этого бота",
        len(out) == 2 and sorted(e[1] for e in rows if e[3] == "alert" and e[4] == BOT.id) == [111, 333], rows)
    sentlog.PATH.unlink(missing_ok=True)
    now = 2_000_000_000
    h, me = 3600, BOT.id
    for age, msg in ((1, 901), (24, 902), (26, 903), (27, 904), (28, 905), (29, 906), (30, 907)):
        sentlog.record(me, 111, msg, "ping", now - age * h)
    sentlog.record(me, 333, 950, "web", now - 40 * h)
    sentlog.record(me, 333, 951, "web", now - 47 * h)
    sentlog.record(me + 1, 111, 960, "web", now - 40 * h)        # прежний бот (токен сменили)
    with open(sentlog.PATH, "a") as f:
        f.write("мусор\n1\t2\n")
    chk("отбор: старше 25 ч, кроме трёх свежих из них, — по каждому чату",
        sorted(e[2] for e in sentlog.due([e for e in sentlog.read() if e[4] == me], now)) == [906, 907],
        sentlog.due(sentlog.read(), now))
    mark = len(SESSION.sent)
    n = await sentlog.clean(BOT, now)
    dels = [(m.chat_id, list(m.message_ids)) for x, m in SESSION.sent[mark:] if x == "DeleteMessages"]
    left = sorted(e[2] for e in sentlog.read())
    chk("чистка: одним deleteMessages на чат, из журнала — удалённые; записи другого бота — забыты, не удалены",
        n == 2 and dels == [(111, [906, 907])] and left == [901, 902, 903, 904, 905, 950, 951]
        and "мусор" not in sentlog.PATH.read_text(), [n, dels, left])
    mark = len(SESSION.sent)
    chk("повторный проход — ничего", await sentlog.clean(BOT, now) == 0
        and not [x for x, _ in SESSION.sent[mark:] if x == "DeleteMessages"])
    sentlog.record(me, 111, 908, "alert", now - 25 * h - 60)
    DELETE_FAIL[0] = lambda m: TelegramRetryAfter(method=m, message="Too Many Requests", retry_after=5)
    n = await sentlog.clean(BOT, now)
    chk("Telegram просит подождать — записи остаются до следующего прохода",
        n == 0 and 905 in [e[2] for e in sentlog.read()], sentlog.read())
    DELETE_FAIL[0] = lambda m: TelegramForbiddenError(method=m, message="Forbidden: bot was blocked by the user")
    n = await sentlog.clean(BOT, now)
    chk("чат закрыт — записи уходят из журнала", n == 1 and 905 not in [e[2] for e in sentlog.read()],
        sentlog.read())
    DELETE_FAIL[0] = None
    text, buttons = screen(await press("ntf"))
    chk("экран уведомлений: «Чистка чата» включена, с пояснением",
        ("✅ 🧹 Чистка чата", "ntf:cl") in buttons and "старше 25 часов" in text, [text[-300:], buttons])
    denied = alerts(await press("ntf:cl", User(id=333, is_bot=False, first_name="Admin")))
    chk("чистку переключает только владелец", denied and "только владелец" in denied[0] and sentlog.enabled(), denied)
    text, buttons = screen(await press("ntf:cl"))
    sentlog.record(me, 111, 909, "alert", now - 30 * h)
    sentlog.record(me, 111, 910, "alert", now - 31 * h)
    mark = len(SESSION.sent)
    chk("выключена — ничего не удаляет", not sentlog.enabled() and ("⬜️ 🧹 Чистка чата", "ntf:cl") in buttons
        and await sentlog.clean(BOT, now) == 0 and not [x for x, _ in SESSION.sent[mark:] if x == "DeleteMessages"],
        buttons)
    await press("ntf:cl")
    admins.remove(333, removed_by=111)
    sentlog.PATH.unlink(missing_ok=True)

    print("Кэш вызовов awg2")
    from awgbot import api as apimod
    runs = []
    real_run = apimod._run

    async def counting(*args, **kw):
        runs.append(args)
        return await real_run(*args, **kw)
    apimod._run, apimod.CACHE_TTL = counting, 5.0
    try:
        apimod.invalidate()
        a, b = await asyncio.gather(apimod.call("status"), apimod.call("status"))
        chk("одновременные одинаковые чтения — один вызов awg2", a.ok and b.ok and len(runs) == 1, runs)
        await apimod.call("status")
        chk("повторное чтение в пределах TTL — из кэша", len(runs) == 1, runs)
        await apimod.call("job", "status", "20990101-000000-0000")
        await apimod.call("status")
        chk("опрос задачи кэш не сбрасывает", sum(1 for x in runs if x[:1] == ("status",)) == 1, runs)
        await apimod.call("traffic", "now")
        await apimod.call("status")
        chk("живая скорость (traffic now) кэш не сбрасывает", sum(1 for x in runs if x[:1] == ("status",)) == 1, runs)
        await apimod.call("client", "limit", "nobody", "1G")
        await apimod.call("status")
        chk("изменение сбрасывает кэш — следующее чтение свежее", sum(1 for x in runs if x[:1] == ("status",)) == 2, runs)
        # Запись во время чтения: «свежий» вызов (после записи) заканчивается раньше
        # «старого». Без счётчика поколений старый результат лёг бы в кэш поверх
        # свежего; без сброса _inflight запрос после записи получил бы старый
        evs, nums = [], []

        async def numbered(*args, **kw):
            runs.append(args)
            n = len(nums) + 1
            nums.append(n)
            ev = asyncio.Event()
            evs.append(ev)
            await ev.wait()
            return apimod.Result(True, 0, {"n": n})
        apimod._run = numbered
        apimod.invalidate()
        runs.clear()
        t1 = asyncio.ensure_future(apimod.call("status"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        apimod.invalidate()                 # запись, пока чтение ещё идёт
        t2 = asyncio.ensure_future(apimod.call("status"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        for ev in reversed(evs):            # свежий — первым, старый — следом
            ev.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        r1, r2 = await asyncio.gather(t1, t2)
        try:                                # лишний вызов ждал бы события вечно — это провал, а не зависание
            r3 = await asyncio.wait_for(apimod.call("status"), 5)
        except asyncio.TimeoutError:
            r3 = apimod.Result(False, 124)
        for ev in evs:
            ev.set()
        chk("чтение, начатое до записи: после неё — свой вызов, старое в кэш не легло",
            (r1.data, r2.data, r3.data) == ({"n": 1}, {"n": 2}, {"n": 2}) and len(runs) == 2,
            [r1.data, r2.data, r3.data, runs])

        async def slow(*args, **kw):
            runs.append(args)
            if args[:1] == ("status",):
                await gate.wait()
            return await real_run(*args, **kw)
        apimod._run = slow
        gate = asyncio.Event()
        apimod.invalidate()
        t1 = asyncio.ensure_future(apimod.call("status"))
        t2 = asyncio.ensure_future(apimod.call("status"))
        await asyncio.sleep(0)
        t1.cancel()
        await asyncio.sleep(0)
        gate.set()
        try:
            ok2 = (await t2).ok
        except asyncio.CancelledError:
            ok2 = False
        chk("отмена одного из ждущих не отменяет вызов остальным", t1.cancelled() and ok2)
    finally:
        apimod._run, apimod.CACHE_TTL = real_run, 0.0
        apimod.invalidate()

    print("Все экраны")
    screens = ["srv", "mod", "srv:proto", "srv:par", "srv:ep", "srv:install", "srv:reset", "srv:reboot",
               "cl:activity", "cl:exp:alice", "cl:mim:alice", "cl:tun:alice", "cl:ren:alice",
               "cl:lim:alice", "cl:spd:alice", "cl:tday:alice", "cl:tsrv", "ntf", "abk",
               "diag", "diag:status", "diag:dpi", "diag:logs", "diag:log:manager", "diag:sniff",
               "bk", "bk:list", "tun", "tc::warp", "warp", "warp:backend", "xr", "t2s", "ex", "cas", "dns",
               "botm", "botm:proxy", "adm", "del", "del:all", "upd", "wo", "wo:install", "web", "ent", "cl:ent:alice",
               "rud", "rud:l:direct", "rud:l:tunnel", "tf", "diag:rt", "diag:rt:r"]
    broken = []
    for data in screens:
        sent = await press(data)
        text, buttons = screen(sent)
        if any("Ошибка" in a for a in alerts(sent)) or not text or not buttons:
            broken.append((data, text[:80]))
    chk(f"все {len(screens)} экранов открываются, у каждого есть кнопки", not broken, broken)
    # Подписи — в половину экрана: иначе Telegram режет их многоточием.
    # Имена клиентов, нод и тегов задаёт пользователь — их не считаем.
    wide = sorted({b.text for name, m in SESSION.sent if name in ("SendMessage", "EditMessageText")
                   and m.reply_markup for row in m.reply_markup.inline_keyboard for b in row
                   if ui.width(b.text) > ui.WIDE and not (b.callback_data or "").startswith(USER_NAMED)})
    chk("все кнопки влезают в два столбца", not wide, wide)
    rows = [len(row) for name, m in SESSION.sent if name in ("SendMessage", "EditMessageText") and m.reply_markup
            for row in m.reply_markup.inline_keyboard]
    chk("в два столбца, не одним списком", rows.count(2) >= rows.count(1), (rows.count(2), rows.count(1)))

    print("Пакетный вызов awg2")
    real_proc, seen = botapi._run_proc, []

    async def spy(args, stdin, timeout, env):
        seen.append(tuple(args))
        return await real_proc(args, stdin, timeout, env)
    botapi._run_proc = spy
    try:
        rs = await asyncio.gather(botapi.call("status", fresh=True), botapi.call("server", "info", fresh=True),
                                  botapi.call("clients", "list", fresh=True))
        chk("одновременные чтения — одним запуском awg2 (batch), ответы — каждому свой",
            [a[0] for a in seen] == ["batch"] and seen[0].count("--") == 2 and all(r.ok for r in rs)
            and isinstance(rs[2].data, list) and isinstance(rs[1].data, dict) and "proto" in rs[1].data, [seen, rs])
        seen.clear()
        await asyncio.gather(botapi.call("tunnels", "status", fresh=True), botapi.call("warp", "status", fresh=True),
                             botapi.call("xray", "status", fresh=True))
        chk("warp status — в том же пакете, что и остальные статусы «Туннелей» (Cloudflare он помнит сам)",
            [a[0] for a in seen] == ["batch"] and "warp" in seen[0] and seen[0].count("--") == 2, seen)
        seen.clear()
        r1 = await botapi.call("clients", "list", fresh=True)
        chk("одиночное чтение — без пакета", seen == [("clients", "list")] and r1.ok, seen)
        seen.clear()
        rs = await asyncio.gather(botapi.call("status", fresh=True), botapi.call("client", "del", "nobody"))
        chk("запись — не в пакете: идёт отдельно и сразу", ("client", "del", "nobody") in seen
            and not any(a[0] == "batch" and "del" in a for a in seen), seen)

        async def old_awg2(args, stdin, timeout, env):
            seen.append(tuple(args))
            if args[0] == "batch":
                return botapi.Result(False, 2, error="Неизвестная команда: batch — awg2 api help")
            return await real_proc(args, stdin, timeout, env)
        botapi._run_proc = old_awg2
        seen.clear()
        rs = await asyncio.gather(botapi.call("status", fresh=True), botapi.call("server", "info", fresh=True))
        on_after = botapi._batch_on
        seen.clear()
        await asyncio.gather(botapi.call("status", fresh=True), botapi.call("server", "info", fresh=True))
        chk("awg2 без batch (старый) — те же ответы по одному, дальше пакет не пробует",
            all(r.ok for r in rs) and on_after is False and not any(a[0] == "batch" for a in seen), [rs, seen])
    finally:
        botapi._run_proc = real_proc
        botapi._batch_on = True

    print("Маршрут клиентов: статус туннеля — в одном пакете с «tunnels status»")
    from awgbot.sections import clients as clmod
    real_data, ev, TUN = botapi.data, [], {"xray": "up", "exits": "off"}
    DETAIL = {("xray", "status"): {"tags": ["nl"], "main": "nl", "per_client": True},
              ("exits", "status"): {"mode": "peers", "nodes": [{"name": "n1"}]}}

    async def fake_data(*args, default=None, **kw):
        ev.append(("start", args))
        await asyncio.sleep(0.02)
        ev.append(("end", args))
        if args == ("tunnels", "status"):
            return dict(TUN) if TUN else default
        return DETAIL.get(args, default)

    def overlapped(a, b):        # b начат до конца a — одним пакетом
        return ev.index(("start", b)) < ev.index(("end", a))
    botapi.data = fake_data
    hint0 = store.setting("route_hint")
    try:
        store.set_setting("route_hint", "")
        r = await clmod.active_route()
        chk("без подсказки — как раньше: статус Xray после «tunnels status», подсказка запомнена",
            r == {"kind": "xray", "tags": ["nl"], "main": "nl", "per_client": True, "names": {}, "sub_name": "", "ms": {}, "subs": []}
            and not overlapped(("tunnels", "status"), ("xray", "status")) and store.setting("route_hint") == "xray", [r, ev])
        ev.clear()
        r = await clmod.active_route()
        chk("с подсказкой — статус Xray вместе с «tunnels status», ответ тот же",
            r["kind"] == "xray" and r["tags"] == ["nl"] and overlapped(("tunnels", "status"), ("xray", "status"))
            and len(ev) == 4, [r, ev])
        ev.clear()
        TUN.update(xray="off", exits="up")
        r = await clmod.active_route()
        chk("туннель сменился — статус exit-нод вторым вызовом, маршрут верный, подсказка новая",
            r == {"kind": "exits", "mode": "peers", "nodes": ["n1"]} and ev[-1] == ("end", ("exits", "status"))
            and not overlapped(("tunnels", "status"), ("exits", "status")) and store.setting("route_hint") == "exits",
            [r, ev])
        ev.clear()
        TUN.update(exits="off")
        r = await clmod.active_route()
        ev.clear()
        r2 = await clmod.active_route()
        chk("туннелей нет — подсказка пустая, дальше только «tunnels status»",
            r == r2 == {"kind": ""} and store.setting("route_hint") == "" and ev == [("start", ("tunnels", "status")),
                                                                               ("end", ("tunnels", "status"))], [r, ev])
        store.set_setting("route_hint", "xray")
        TUN.clear()
        r = await clmod.active_route()
        chk("«tunnels status» не ответил — подсказку не трогаем", r == {"kind": ""} and store.setting("route_hint") == "xray",
            [r, store.setting("route_hint")])
    finally:
        botapi.data = real_data
        store.set_setting("route_hint", hint0)
    seen = []

    async def spy_route(args, stdin, timeout, env):
        seen.append(tuple(args))
        return await real_proc(args, stdin, timeout, env)
    botapi._run_proc = spy_route
    try:
        botapi._cache.clear()
        store.set_setting("route_hint", "")
        kind = (await clmod.active_route())["kind"]          # подсказка — по настоящему туннелю
        botapi._cache.clear()
        seen.clear()
        r = await clmod.active_route()
        one = (len(seen) == 1 and seen[0][0] == "batch" and "tunnels" in seen[0] and kind in seen[0]
               if kind in ("xray", "exits") else seen == [("tunnels", "status")])
        chk("настоящий awg2: маршрут клиентов — одним запуском, статус туннеля по подсказке — в том же пакете",
            one and r["kind"] == kind and store.setting("route_hint") == kind, [kind, seen])
        botapi._cache.clear()
        seen.clear()
        store.set_setting("route_hint", "xray" if kind != "xray" else "exits")
        r2 = await clmod.active_route()
        chk("настоящий awg2: подсказка устарела — ответ тот же, что без неё",
            r2 == r and store.setting("route_hint") == kind, [r, r2, seen])
    finally:
        botapi._run_proc = real_proc
        botapi._cache.clear()
        store.set_setting("route_hint", hint0)

    print("Задачи")
    screen_before = SESSION.screen_id()
    sent = await press("bk:create")
    chk("задача идёт в том же экране, без новых сообщений",
        not any(n == "SendMessage" for n, _ in sent)
        and any(n == "EditMessageText" and "Бэкап" in (m.text or "") and m.message_id == screen_before
                for n, m in sent), [n for n, _ in sent])
    chk("задача завершилась", await wait_jobs())
    chk("архив бэкапа отправлен", any(n == "SendDocument" and "Бэкап" in (m.caption or "") for n, m in SESSION.sent))
    last = [m for n, m in SESSION.sent if n in ("SendMessage", "EditMessageText") and "Бэкап" in (m.text or "")][-1]
    chk("итог задачи — в том же сообщении", last.text.startswith("✅") and last.message_id == screen_before,
        last.text[:60])
    no_hourglass("после задачи")
    chk("незавершённых задач не осталось", store.jobs() == {}, store.jobs())
    # Поиск (подбор обфускации WARP) — по ходу «✖️ Отменить»: job stop, итог «отменено» в том же сообщении
    real_jstart, real_jstatus, real_jstop = botapi.job_start, botapi.job_status, botapi.job_stop
    jst = {"stopped": False, "ids": []}

    async def fake_jstart(*a, **kw):
        return botapi.Result(True, 0, data={"id": "20261204-000000-abcd", "cancel": True})

    async def fake_jstatus(job_id, offset=0):
        if jst["stopped"]:
            return botapi.Result(True, 0, data={"state": "done", "ok": False, "rc": 130, "error": "Отменено",
                                                "offset": 9, "log": "  ▲ Отменено\n"})
        return botapi.Result(True, 0, data={"state": "running", "offset": 5, "log": "сканирую\n"})

    async def fake_jstop(job_id):
        jst["stopped"] = True
        jst["ids"].append(job_id)
        return botapi.Result(True, 0)
    botapi.job_start, botapi.job_status, botapi.job_stop = fake_jstart, fake_jstatus, fake_jstop
    try:
        SESSION.sent.clear()
        await press("warp:obfs")
        for _ in range(50):
            await asyncio.sleep(0.1)
            if any(n == "EditMessageText" and m.reply_markup and "diag:jstop:20261204-000000-abcd" in
                   [b.callback_data for row in m.reply_markup.inline_keyboard for b in row] for n, m in SESSION.sent):
                break
        chk("подбор обфускации идёт — на сообщении «✖️ Отменить»", any(
            n == "EditMessageText" and m.reply_markup and ("✖️ Отменить", "diag:jstop:20261204-000000-abcd") in
            [(b.text, b.callback_data) for row in m.reply_markup.inline_keyboard for b in row] for n, m in SESSION.sent),
            [n for n, _ in SESSION.sent])
        await press("diag:jstop:20261204-000000-abcd")
        ok_done = await wait_jobs()
        last = [m for n, m in SESSION.sent if n in ("SendMessage", "EditMessageText") and "обфускации" in (m.text or "")][-1]
        chk("«Отменить» — job stop этой задачи, итог «отменено» в том же сообщении",
            ok_done and jst["ids"] == ["20261204-000000-abcd"] and last.text.startswith("✖️") and "отменено" in last.text,
            [jst, last.text[:80]])
    finally:
        botapi.job_start, botapi.job_status, botapi.job_stop = real_jstart, real_jstatus, real_jstop
    chk("после отмены незавершённых задач нет", store.jobs() == {}, store.jobs())

    # ══ часть: b
    print("WG + обфускатор")
    os.makedirs(os.path.join(ROOT, "etc/awg-wgobf"), exist_ok=True)
    with open(os.path.join(ROOT, "etc/awg-wgobf/state"), "w") as f:
        f.write("ENDPOINT=203.0.113.10\nPORT=45888\nKEY=obfkey\nMASKING=STUN\nMTU=1380\nDNS=1.1.1.1\n"
                "SERVER_PUB=SRVPUB=\nALLOW_CLEAN=0\n")
    os.makedirs(os.path.join(ROOT, "etc/wireguard"), exist_ok=True)
    with open(os.path.join(ROOT, "etc/wireguard/wgobf0.conf"), "w") as f:
        f.write("[Interface]\nPrivateKey = S\nListenPort = 45888\n\n[Peer]\n# client=clus\nPublicKey = CPUB=\n"
                "AllowedIPs = 10.77.1.2/32\n")
    cdir = os.path.join(ROOT, "root/wgobf/clus")
    os.makedirs(cdir, exist_ok=True)
    with open(os.path.join(cdir, "wg.conf"), "w") as f:
        f.write("[Interface]\nPrivateKey = CPRIV=\nAddress = 10.77.1.2/32\n\n[Peer]\nPresharedKey = PSK=\n")
    text, buttons = screen(await press("wo:v:clus"))
    datas = [d for _, d in buttons]
    chk("карточка клиента: IP и две кнопки выдачи", "10.77.1.2" in text and "wo:bundle:clus" in datas
        and "wo:zip:clus" in datas, [text, buttons])
    sent = await press("wo:bundle:clus")
    msgs = [m.text or "" for n, m in sent if n == "SendMessage"]
    d = docs(sent)
    chk("ссылка phobos:// и конфиг — текстом",
        any("phobos://" in t and "<pre>" in t and "[instance]" in t and "CPRIV=" in t for t in msgs), msgs)
    chk("и один файл .conf со всеми данными",
        len(d) == 1 and d[0].document.filename == "clus.conf" and b"[Interface]" in d[0].document.data
        and b"[instance]" in d[0].document.data and b"key = obfkey" in d[0].document.data,
        [x.document.filename for x in d])
    chk("файлы — после текста", [n for n, _ in sent if n in ("SendMessage", "SendDocument")]
        == ["SendMessage", "SendDocument"], [n for n, _ in sent])
    sent = await press("wo:zip:clus")
    chk("архив для Linux — отдельной кнопкой", docs(sent) and docs(sent)[0].document.filename == "wgobf-clus.zip",
        [n for n, _ in sent])

    # Выход клиентов обфускатора: на выбор — только настроенные туннели
    text, buttons = screen(await press("wo"))
    chk("обфускатор: «Выход клиентов: напрямую» и кнопка выбора выхода",
        "Выход клиентов: <b>напрямую</b>" in text and ("🌐 Выход клиентов", "wo:rt:*") in buttons, [text, buttons])
    text, buttons = screen(await press("wo:rt:*"))
    chk("на выбор — настроенные туннели (WARP не настроен — его нет), свои выходы Xray, какой туннель работает",
        ("🔘 Напрямую", "wo:rs:*|d") in buttons and not any(d == "wo:rs:*|w" for _, d in buttons)
        and ("⚪️ Xray: по умолчанию", "wo:rs:*|x") in buttons and ("⚪️ Xray: de", f"wo:rs:*|x{ui.tag_id('de')}") in buttons
        and "Работает туннель: exit-ноды." in text, [text, buttons])
    warp_conf, wl = os.path.join(ROOT, "etc/wireguard/warp0.conf"), os.path.join(ROOT, "warp.peers.wgobf")
    with open(warp_conf, "w") as f:
        f.write("[Interface]\nPrivateKey = P\nAddress = 172.16.0.2/32\n")
    text, buttons = screen(await press("wo:rt:*"))
    chk("WARP настроен — «Через WARP» на выбор", ("⚪️ Через WARP", "wo:rs:*|w") in buttons
        and ("🔘 Напрямую", "wo:rs:*|d") in buttons, buttons)
    text, buttons = screen(await press("wo:rs:*|w"))
    chk("«Через WARP» — адреса клиентов обфускатора в списке WARP, экран: выбрано, WARP выключен",
        os.path.exists(wl) and open(wl).read().split() == ["10.77.1.2"] and ("🔘 Через WARP", "wo:rs:*|w") in buttons
        and "через WARP</b> — WARP выключен, пока напрямую" in text, [text, buttons])
    chk("WARP выключен — кнопка «Включить WARP» прямо на экране выхода", ("▶️ Включить WARP", "wo:ton:*") in buttons, buttons)
    text, buttons = screen(await press("wo:ton:*"))
    chk("работают exit-ноды — сначала вопрос: одновременно один туннель, выключить их и включить WARP",
        "Сейчас работает <b>exit-ноды</b>" in text and "одновременно — только один туннель" in text
        and ("✅ Переключить", "wo:tsw:*") in buttons and any(d == "wo:rt:*" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("wo"))
    chk("главный экран: «через WARP — WARP выключен, пока напрямую»",
        "через WARP</b> — WARP выключен, пока напрямую" in text, text)
    text, buttons = screen(await press("wo:v:clus"))
    chk("карточка клиента: выход и кнопка «Маршрут»", "Выход: через WARP" in text
        and ("🌐 Маршрут", "wo:rt:clus") in buttons, [text, buttons])
    text, buttons = screen(await press("wo:list"))
    chk("в списке клиентов — выход, если не напрямую", "🌐 через WARP" in text, text)
    text, buttons = screen(await press("wo:rs:clus|d"))
    chk("свой выход клиенту — «напрямую»: из списка WARP, экран клиента", not open(wl).read().strip()
        and "Выход: clus" in text and ("🔘 Напрямую", "wo:rs:clus|d") in buttons, [text, buttons, open(wl).read()])
    text, buttons = screen(await press("wo:rs:clus|x3"))
    chk("устаревшая кнопка (выхода нет) — экран выбора заново, без записи", ("🔘 Напрямую", "wo:rs:clus|d") in buttons
        and not open(wl).read().strip(), [text, buttons])
    # Exit-ноды есть (две) — общий выход и каждая нода на выбор
    ex_dir = os.path.join(ROOT, "etc/amnezia/amneziawg")
    for n in ("q1", "q2"):
        open(os.path.join(ex_dir, f"awg-exit-{n}.conf"), "w").close()
    text, buttons = screen(await press("wo:rt:clus"))
    chk("exit-ноды на выбор: общий выход и каждая нода", ("⚪️ Exit-ноды: общий", "wo:rs:clus|e") in buttons
        and any(d.startswith("wo:rs:clus|e") and "Нода q2" in t for t, d in buttons), buttons)
    q2 = next(d for t, d in buttons if "Нода q2" in t)
    text, buttons = screen(await press(q2))
    el = os.path.join(ex_dir, "exits_peers.list.wgobf")
    chk("клиент → нода q2: в списке exit-нод обфускатора «адрес|нода», экран: выбрано (ноды работают)",
        open(el).read().split() == ["10.77.1.2|q2"] and "через exit-ноду q2</b>\n" in text
        and any(t.startswith("🔘 Нода q2") for t, _ in buttons), [text, buttons, open(el).read()])
    await press("wo:rs:clus|d")
    for n in ("q1", "q2"):
        os.remove(os.path.join(ex_dir, f"awg-exit-{n}.conf"))
    os.remove(warp_conf)

    # Трафик и мониторинг клиента обфускатора: dump wgobf0 — рукопожатие минуту назад
    import time as _t
    from awgbot import monitor as _mon

    def wg_dump(ago):
        with open(WG_DUMP, "w") as f:
            f.write(f"SRVPRIV=\tSRVPUB=\t45888\toff\nCPUB=\tPSK=\t127.0.0.1:40000\t10.77.1.2/32\t"
                    f"{int(_t.time()) - ago}\t1048576\t2097152\t25\n")
    wg_dump(60)
    text, buttons = screen(await press("wo:v:clus"))
    chk("карточка клиента обфускатора: трафик с запуска и мониторинг выключен",
        "↓ 1.0 МБ · ↑ 2.0 МБ" in text and "🔕 выкл" in text and ("🔔 Мониторинг", "wo:mon:clus") in buttons, [text, buttons])
    text, buttons = screen(await press("wo:mon:clus"))
    chk("мониторинг включается кнопкой — своя метка, не заметка AWG-клиента с тем же именем",
        "🔔 вкл" in text and store.monitored("wgobf:clus") and not store.monitored("clus"), [text, store.notes()])
    st = {}
    await _mon.tick(BOT, st, True)
    chk("клиент в сети — молчит, метка не стёрта чисткой AWG-заметок",
        "wgobf:clus" not in st and store.monitored("wgobf:clus"), [st, store.notes()])
    wg_dump(900)
    mark = len(SESSION.sent)
    from awgbot import sentlog as _sl
    _sl.PATH.unlink(missing_ok=True)
    await _mon.tick(BOT, st, True)
    off = [m.text or "" for n, m in SESSION.sent[mark:] if n == "SendMessage"]
    chk("пропал больше 5 минут — «офлайн» с пометкой обфускатора", any("офлайн" in t and "clus · WG + обфускатор" in t
                                                                        for t in off) and "wgobf:clus" in st, [off, st])
    chk("«офлайн» — в журнал чистки, вид ping", [e[3] for e in _sl.read()] == ["ping"] * len(off) and off,
        _sl.read())
    _sl.PATH.unlink(missing_ok=True)
    wg_dump(5)
    mark = len(SESSION.sent)
    await _mon.tick(BOT, st, True)
    back = [m.text or "" for n, m in SESSION.sent[mark:] if n == "SendMessage"]
    chk("вернулся — «снова онлайн»", any("снова онлайн" in t and "clus" in t for t in back) and "wgobf:clus" not in st,
        [back, st])
    # awg2 не ответил по обфускатору: состояние офлайн-клиента остаётся, второго 🔴 после ответа нет
    wg_dump(900)
    await _mon.tick(BOT, st, True)
    real_data = _mon.api.data

    async def no_wgobf(*a, **kw):
        return None if a[:2] == ("wgobf", "clients") else await real_data(*a, **kw)
    _mon.api.data = no_wgobf
    try:
        await _mon.tick(BOT, st, True)
    finally:
        _mon.api.data = real_data
    mark = len(SESSION.sent)
    await _mon.tick(BOT, st, True)
    again = [m.text or "" for n, m in SESSION.sent[mark:] if n == "SendMessage" and "офлайн" in (m.text or "")]
    chk("нет ответа по обфускатору — офлайн-клиент не даёт второго «офлайн»", not again and "wgobf:clus" in st,
        [again, st])
    os.remove(WG_DUMP)

    text, buttons = screen(await press("wo:v:clus"))
    chk("карточка клиента обфускатора: кнопка «Переименовать»", ("✏️ Переименовать", "wo:ren:clus") in buttons, buttons)
    text, _ = screen(await press("wo:ren:clus"))
    chk("переименование обфускатора: вопрос про новое имя", "Новое имя" in text and "clus" in text, text)
    text, _ = screen(await say("bad name"))
    chk("переименование: недопустимое имя — повторный вопрос", "латиница" in text, text)
    text, _ = screen(await say("clus2"))
    with open(os.path.join(ROOT, "etc/wireguard/wgobf0.conf")) as f:
        wgc = f.read()
    chk("переименование обфускатора: карточка с новым именем, мониторинг переехал, комплект — в новом каталоге",
        "clus2" in text and "# client=clus2\n" in wgc and "# client=clus\n" not in wgc
        and store.monitored("wgobf:clus2") and not store.monitored("wgobf:clus")
        and os.path.isfile(os.path.join(ROOT, "root/wgobf/clus2/wg.conf")), [text, wgc, store.notes()])
    await press("wo:ren:clus2")
    text, _ = screen(await say("clus"))
    chk("и обратно — карточка clus", "<b>🛡 clus</b>" in text and store.monitored("wgobf:clus"), text)

    # Профили обфускации, профиль клиента, IPv6, ссылка установки
    from awgbot import instlink
    from awgbot.sections import wgobf as wgobfmod
    with open(ACTIVE, "a") as f:
        f.write("awg-wgobf.service\n")
    text, buttons = screen(await press("wo"))
    chk("обфускатор: кнопки «Профили» и «IPv6»", ("🎛 Профили (1)", "wo:pl") in buttons and ("⬜️ IPv6", "wo:v6:on") in buttons,
        buttons)
    text, buttons = screen(await press("wo:pl"))
    chk("профили: основной в списке, кнопка «Новый профиль»", "основной" in text and "45888/udp · STUN" in text
        and any(d == "wo:pv:main" for _, d in buttons) and ("➕ Новый профиль", "wo:pa") in buttons, [text, buttons])
    text, buttons = screen(await press("wo:pv:main"))
    datas = [d for _, d in buttons]
    chk("основной профиль: маскировка → NONE (без MEDIA), max-dummy, idle, ключ; без obfuscate-bytes и удаления",
        "wo:pm:main|NONE" in datas and "wo:pm:main|MEDIA" not in datas and "wo:pd:main" in datas and "wo:pi:main" in datas
        and "wo:pk:main" in datas and "wo:pob:main" not in datas and "wo:pdel:main" not in datas
        and "max-dummy: 4" in text, [text, buttons])
    await press("wo:pd:main")
    text, _ = screen(await say("016"))
    chk("max-dummy: ведущий ноль — повторный вопрос", "без ведущих нулей" in text, text)
    text, buttons = screen(await say("40"))
    with open(os.path.join(ROOT, "etc/awg-wgobf/state")) as f:
        wst = f.read()
    chk("max-dummy основного сохранён — экран профиля", "max-dummy: 40" in text and "DUMMY=40" in wst, [text, wst])
    await press("wo:pi:main")
    text, _ = screen(await say("5"))
    chk("idle-timeout 5 — отказ awg2, вопрос заново", "10-86400" in text, text)
    text, buttons = screen(await press("wo:cp:clus"))
    chk("профиль клиента: список профилей, текущий отмечен", "Сейчас: <b>основной</b>" in text
        and ("🔘 основной", "wo:cps:clus|0") in buttons, [text, buttons])
    await press("wo:cps:clus|7")                      # устаревшая кнопка — без изменений
    text, buttons = screen(await press("wo:v:clus"))
    chk("карточка: профиль, «Ссылка установки» и «Профиль»", "Профиль: основной" in text
        and ("🔗 Ссылка установки", "wo:il:clus") in buttons and ("🎛 Профиль", "wo:cp:clus") in buttons, [text, buttons])
    text, buttons = screen(await press("wo:il:clus"))
    chk("ссылка установки без Mini App и открытой веб-панели — объяснение", "Включи Mini App" in text, text)
    real_base = wgobfmod.install_base

    async def fake_base():
        return "https://vpn.example:8443/"
    wgobfmod.install_base = fake_base
    try:
        text, buttons = screen(await press("wo:il:clus"))
    finally:
        wgobfmod.install_base = real_base
    m = re.search(r"<code>https://vpn\.example:8443/api/install/([A-Za-z0-9_-]{32})</code>", text)
    rid = next((d.split("|")[1] for _, d in buttons if d.startswith("wo:ilx:clus|")), "")
    chk("ссылка установки — только для AWG Manager (без curl | bash): ссылка, срок и «Отозвать»",
        m and "AWG Manager" in text and "Ссылка установки Phobos" in text and "один раз" in text
        and "curl" not in text and "sudo bash" not in text
        and instlink._peek(m.group(1)) and instlink._peek(m.group(1))["pub"] == "CPUB=" and rid, [text, buttons])
    if m:
        await press(f"wo:ilx:clus|{rid}")
        chk("ссылка установки отозвана", instlink._peek(m.group(1)) is None)
    text, buttons = screen(await press("wo:v6:on"))
    chk("IPv6: у сервера нет IPv6 — причина, без кнопки включения", "нет IPv6" in text
        and not any(d == "wo:v6ok:on" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("wo:pa"))
    text, _ = screen(await say("main"))
    chk("новый профиль: имя main — повторный вопрос", "заняты" in text, text)
    text, buttons = screen(await say("media"))
    chk("новый профиль: выбор маскировки MEDIA, STUN, NONE", ("🎭 MEDIA", "wo:pam:media|MEDIA") in buttons
        and ("🎭 STUN", "wo:pam:media|STUN") in buttons and "минута-две" in text, [text, buttons])

    text, buttons = screen(await press("wo:install"))
    chk("установка обфускатора: DNS по умолчанию Cloudflare", "DNS клиентов: Cloudflare" in text, text)
    text, buttons = screen(await press("wo:iopt:dns"))
    chk("кнопка DNS перебирает варианты", "DNS клиентов: Google" in text and ("🌐 Google", "wo:iopt:dns") in buttons,
        [text, buttons])

    # ══ часть: c
    print("Mini App")
    fake_acme()
    webapp.CONF_PATH = os.path.join(ROOT, "bot.conf")        # тот же файл, что пишет awg2
    ports = []
    for _ in range(2):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
    with open(os.path.join(ROOT, "bot.conf"), "a") as f:
        f.write(f"WEBAPP_PORT={ports[0]}\n")
    text, buttons = screen(await press("app"))
    chk("экран Mini App: сертификата нет, сервер не запущен",
        "Сертификата нет" in text and "не запущена" in text and ("🔐 На IP", "app:ip") in buttons
        and not any((d or "").startswith("webapp:") for _, d in buttons), [text, buttons])
    await press("app:ip")
    chk("сертификат на IP — задачей", await wait_jobs())
    url = f"https://203.0.113.10:{ports[0]}/"
    chk("после выпуска сервер Mini App поднялся по адресу сертификата",
        webapp.SERVER.running and webapp.SERVER.url == url, [webapp.SERVER.url, webapp.SERVER.error])

    def menus():
        return [(m.chat_id, m.menu_button.type, getattr(getattr(m.menu_button, "web_app", None), "url", None))
                for n, m in SESSION.sent if n == "SetChatMenuButton"]

    chk("кнопка «Меню» у владельца открывает панель", (111, "web_app", url) in menus(), menus())
    mark = len(SESSION.sent)
    await say("/start")
    chk("/start освежает кнопку «Меню» (приглашённым тоже)",
        any(n == "SetChatMenuButton" and m.chat_id == 111 for n, m in SESSION.sent[mark:]))
    mark = len(SESSION.sent)
    await say("/start", STRANGER)
    chk("чужому кнопку «Меню» не трогаем", not any(n == "SetChatMenuButton" for n, _ in SESSION.sent[mark:]))
    text, buttons = screen(await press("app"))
    chk("кнопка «Открыть панель» — Mini App по этому адресу",
        ("📱 Открыть панель", "webapp:" + url) in buttons and "Сертификат: <code>203.0.113.10</code> (IP)" in text,
        [text, buttons])

    token = BOT.token

    def init_data(uid, auth=None, tamper=False, signature=False, extra=None):
        fields = {"auth_date": str(int(auth or time.time())), "query_id": "AAHd",
                  "user": json.dumps({"id": uid, "first_name": "Max", **(extra or {})}, separators=(",", ":"))}
        if signature:
            fields["signature"] = "c2ln"
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        fields["hash"] = hmac.new(secret, "\n".join(f"{k}={v}" for k, v in sorted(fields.items())).encode(),
                                  hashlib.sha256).hexdigest()
        if tamper:
            fields["user"] = fields["user"].replace("Max", "Eve")
        return urlencode(fields)

    chk("подпись initData: верная — пользователь", (webapp.check_init_data(init_data(111), token) or {}).get("id") == 111)
    chk("подпись с полем signature тоже принимается",
        (webapp.check_init_data(init_data(111, signature=True), token) or {}).get("id") == 111)
    chk("подделка, чужой токен и старые данные — отказ",
        webapp.check_init_data(init_data(111, tamper=True), token) is None
        and webapp.check_init_data(init_data(111), "1:other") is None
        and webapp.check_init_data(init_data(111, auth=time.time() - 3 * 86400), token) is None
        and webapp.check_init_data("", token) is None)
    chk("подпись initData: hash не из ASCII — отказ, а не исключение (500 в журнале бота)",
        webapp.check_init_data(init_data(111).split("&hash=")[0] + "&hash=%D0%BF%D1%80", token) is None
        and webapp.check_init_data(init_data(111).split("&hash=")[0] + "&hash=\udcff", token) is None
        and webapp.check_init_data("user=\udcff&auth_date=1&hash=ab", token) is None)

    base = f"https://127.0.0.1:{ports[0]}"
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as http:
        async with http.get(base + "/") as r:
            page = await r.text()
        chk("страница Mini App отдаётся по HTTPS", r.status == 200 and "telegram-web-app.js" in page, r.status)

        async def post(path, data=None):
            headers = {"Authorization": "tma " + data} if data is not None else {}
            async with http.post(base + path, headers=headers) as r:
                return r.status, await r.json(content_type=None)

        st, body = await post("/api/me")
        chk("API без подписи Telegram — 401", st == 401, [st, body])
        st, body = await post("/api/me", init_data(111))
        chk("владелец входит", st == 200 and body.get("id") == 111 and body.get("owner") is True, [st, body])
        st, body = await post("/api/me", init_data(222))
        chk("чужой с настоящей подписью — 403", st == 403, [st, body])
        st, body = await post("/api/me", init_data(111, tamper=True))
        chk("подделанные данные — 401", st == 401, [st, body])
        st, body = await post("/api/status", init_data(111))
        chk("сводка сервера через Mini App", st == 200 and body.get("version") and "server" in body, [st, str(body)[:200]])

        # ── API панели ──
        async def api_(path, data, uid=111, extra=None):
            async with http.post(base + path, json=data, headers={"Authorization": "tma " + init_data(uid, extra=extra)}) as r:
                return r.status, await r.json(content_type=None)

        from awgbot import alerts as alz
        from awgbot import store as tzstore
        tzstore.save(alz.USER_TZ, {})
        st, body = await api_("/api/me", {"tz": "Asia/Yekaterinburg"})
        st2, _ = await api_("/api/me", {"tz": "No/Such_Zone"})
        st3, _ = await post("/api/me", init_data(111))
        chk("панель: /api/me запоминает часовой пояс браузера (поздравление в 00:01); чужой пояс и пустое тело — не мешают",
            st == st2 == st3 == 200 and tzstore.load(alz.USER_TZ) == {"111": "Asia/Yekaterinburg"}, [st, st2, st3, tzstore.load(alz.USER_TZ)])
        tzstore.save(alz.USER_TZ, {})
        async with http.get(base + "/app.js") as r:
            chk("скрипт панели отдаётся", r.status == 200 and "runJob" in await r.text(), r.status)
        # Скорость панели: Server-Timing у ответов API — вызовы awg2 запроса и весь ответ бота
        hdr = {"Authorization": "tma " + init_data(111)}
        async with http.post(base + "/api/clients", json={}, headers=hdr) as r:
            stm = r.headers.get("Server-Timing", "")
        chk("панель: Server-Timing у /api/clients — вызовы awg2 (clients list, server info) и бот",
            re.search(r'a\d;dur=\d+;desc="clients list', stm) and 'desc="server info' in stm and re.search(r"bot;dur=\d+", stm), stm)
        async with http.post(base + "/api/call", json={"args": ["clients", 'list"\r\nX-Bad: 1']}, headers=hdr) as r:
            stm, bad, code = r.headers.get("Server-Timing", ""), r.headers.get("X-Bad"), r.status
        chk("Server-Timing: второе слово команды от панели — только безопасные символы, без перевода строки",
            code < 500 and bad is None and 'desc="clients listX-Bad 1"' in stm, [code, stm])
        st, body = await api_("/api/perf", {})
        sysi = body.get("sys") or {}
        chk("панель: /api/perf — ядра, нагрузка, память и вызовы awg2 с запуска (без имён клиентов)",
            st == 200 and sysi.get("cpus", 0) >= 1 and len(sysi.get("load", [])) == 3 and sysi.get("mem_total", 0) > 0
            and any(r["cmd"] == "clients list" and r["n"] >= 1 for r in body.get("stats", [])), [st, sysi, body.get("stats", [])[:3]])
        st, body = await api_("/api/perf/run", {"mode": "each"})
        pr = body.get("prof") or {}
        chk("панель: «По одному» — каждая команда своим запуском (по убыванию), самая долгая — с разбором",
            st == 200 and len(body.get("rows", [])) == 8 and body["rows"][0]["ms"] >= body["rows"][-1]["ms"]
            and body.get("sum", 0) >= body["rows"][0]["ms"] and pr.get("cmd") == body["rows"][0]["cmd"]
            and pr.get("funcs") and pr.get("steps"), body)
        st, body = await api_("/api/perf/run", {})
        chk("панель: «Замерить» — один вызов awg2 и набор обзора разом, мимо кэша",
            st == 200 and body.get("one", 0) > 0 and body.get("wall", 0) > 0 and len(body.get("rows", [])) == 8
            and {r["cmd"] for r in body["rows"]} >= {"status", "clients list", "server info", "tunnels status"}, body)
        async with http.get(base + "/icons.js") as r:
            chk("иконки панели отдаются", r.status == 200 and "const ICONS" in await r.text(), r.status)
        async with http.get(base + "/fx.js") as r:
            chk("плавность панели (fx.js) отдаётся", r.status == 200 and 'classList.add("fx")' in await r.text(), r.status)
        async with http.get(base + "/") as r:
            page, hd = await r.text(), r.headers
        m = re.search(r'src="app\.js\?v=([0-9a-f]{16})"', page)
        chk("страница Mini App: сжата gzip, скрипты — с отпечатком версии, сама — со сверкой (ETag)",
            hd.get("Content-Encoding") == "gzip" and m is not None and re.search(r'src="icons\.js\?v=[0-9a-f]{16}"', page)
            and re.search(r'src="fx\.js\?v=[0-9a-f]{16}"', page)
            and hd.get("Cache-Control") == "no-cache" and hd.get("ETag"), dict(hd))
        async with http.get(base + "/", headers={"If-None-Match": hd.get("ETag", "")}) as r:
            chk("повторное открытие страницы — 304 без тела", r.status == 304 and not await r.read(), r.status)
        async with http.get(base + f"/app.js?v={m.group(1) if m else ''}") as r:
            chk("app.js с отпечатком — сжат и хранится браузером до новой версии", r.status == 200
                and r.headers.get("Content-Encoding") == "gzip" and "immutable" in r.headers.get("Cache-Control", ""),
                dict(r.headers))
        async with http.get(base + "/app.js?v=0123456789abcdef") as r:
            chk("чужой отпечаток — со сверкой, не «навсегда»", r.headers.get("Cache-Control") == "no-cache",
                dict(r.headers))
        # Встроенный браузер Telegram Desktop для Windows без WebView2 — Edge 18:
        # ES2017 и ни шагу дальше, иначе панель не запускается вовсе
        legacy = []
        for fn in ("app.js", "icons.js", "fx.js"):
            src = open(os.path.join(HERE, "..", "awg_bot", "awgbot", "webapp", fn), encoding="utf-8").read()
            code = re.sub(r'"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`|//[^\n]*|/\*.*?\*/', '""', src, flags=re.S)
            for what, pat in (("catch без переменной", r"catch\s*\{"), ("??", r"\?\?"), ("?.", r"\?\.[A-Za-z_$(\[]"),
                              ("разворот объекта", r"\{\s*\.\.\.|,\s*\.\.\.[\w.]+\s*\}"), ("\\p{} в регулярке", r"/[^/\n]*\\p\{")):
                legacy += [f"{fn}: {what}" for _ in re.findall(pat, code)]
        chk("панель — без синтаксиса новее ES2017 (Edge 18 в Telegram Desktop)", not legacy, legacy)
        async with http.get(base + "/fonts/plex-mono-latin-500.woff2") as r:
            chk("шрифт «Карточек» отдаётся: woff2, кэш на неделю", r.status == 200 and (await r.read())[:4] == b"wOF2"
                and r.headers.get("Content-Type") == "font/woff2" and r.headers.get("Cache-Control") == "public, max-age=604800",
                [r.status, dict(r.headers)])
        bad = []
        for path in ("/fonts/OFL.txt", "/fonts/none.woff2", "/fonts/..%2fapp.js", "/fonts/"):
            async with http.get(base + path) as r:
                bad += [path] if r.status != 404 else []
        chk("шрифты: только .woff2 из своего каталога", not bad, bad)
        async with http.get(base + "/panel.py") as r:
            chk("кроме страницы, скрипта, иконок и шрифтов — ничего", r.status == 404, r.status)
        print("Ссылка на конфиг на 5 минут")
        from awgbot import share as shmod
        st, d = await post("/api/client/share")
        chk("ссылку без подписи Telegram не создать", st == 401, [st, d])
        st, d = await api_("/api/client/share", {"name": "alice"})
        surl = d.get("url") or ""
        tok = surl.rsplit("/", 1)[-1]
        chk("ссылка: адрес панели без пути, 192 бита, id для отзыва, 5 минут",
            st == 200 and re.fullmatch(rf"https://127\.0\.0\.1:{ports[0]}/s/[A-Za-z0-9_-]{{32}}", surl) is not None
            and re.fullmatch(r"[0-9a-f]{12}", d.get("id") or "") and 290 <= d["exp"] - time.time() <= 300, d)
        raw = open(shmod._file()).read()
        chk("на диске — только отпечаток ссылки, права 600", tok and tok not in raw and len(json.loads(raw)) >= 1
            and oct(os.stat(shmod._file()).st_mode & 0o777) == "0o600", raw[:200])
        async with http.get(base + f"/s/{tok}") as r:
            page, hd = await r.text(), r.headers
        chk("страница по ссылке: оболочка без конфига (предпросмотр мессенджеров его не получит), без кэша, "
            "не индексируется, не во фрейм, строгий CSP, referrer — только своему адресу",
            r.status == 200 and "PrivateKey" not in page and "Показать QR и конфиг" in page
            and hd.get("Cache-Control") == "no-store" and "noindex" in hd.get("X-Robots-Tag", "")
            and hd.get("X-Frame-Options") == "DENY" and "default-src 'none'" in hd.get("Content-Security-Policy", "")
            and "frame-ancestors 'none'" in hd.get("Content-Security-Policy", "") and hd.get("Referrer-Policy") == "same-origin",
            [r.status, dict(hd)])
        chk("в шапке страницы ссылки — «Telegram» со значком слева и «Поддержать» справа, в новой вкладке, без referrer",
            'href="https://t.me/awgToolza" target="_blank" rel="noopener noreferrer"' in page
            and 'href="https://t.me/awgToolza/156/157" target="_blank" rel="noopener noreferrer"' in page
            and "Поддержать" in page and ">Telegram</a>" in page and "<svg" in page, page[:600])
        async with http.post(base + f"/s/{tok}/data", json={}) as r:
            sd = await r.json(content_type=None)
        chk("по кнопке — конфиг, QR и имя файла", r.status == 200 and "PrivateKey" in (sd.get("text") or "")
            and sd.get("file") == "alice.conf" and (sd.get("qr") is None or len(sd["qr"]) > 100), [r.status, str(sd)[:200]])
        async with http.post(base + f"/s/{tok}/file") as r:
            body_ = await r.text()
            cd = r.headers.get("Content-Disposition", "")
        chk("файл — alice.conf, вложением", r.status == 200 and cd == 'attachment; filename="alice.conf"'
            and body_ == sd.get("text"), [r.status, cd])
        # awg2 не ответил — ссылка цела: 503 и без счёта неверных попыток
        async def dead_call(*args, **kw):
            return botapi.Result(False, 124, error="awg2 не ответил")

        real_call_s, botapi.call = botapi.call, dead_call
        shmod._fails.clear()
        try:
            async with http.post(base + f"/s/{tok}/data", json={}) as r:
                sd2 = await r.json(content_type=None)
        finally:
            botapi.call = real_call_s
        async with http.post(base + f"/s/{tok}/data", json={}) as r2:
            chk("ссылка: сбой awg2 — 503 «попробуйте ещё раз», в счёт адреса не идёт; потом работает",
                r.status == 503 and "ещё раз" in sd2.get("error", "") and not shmod._fails and r2.status == 200,
                [r.status, sd2, shmod._fails, r2.status])
        from awgbot import instlink as inmod
        itok = inmod.create("clus", "CPUB=", "test")[0]
        try:
            answers = {}

            async def inst_call(*args, **kw):
                return answers[args[1]]
            botapi.call = inst_call
            got = []
            for rows in ([{"name": "clus", "pub": "CPUB="}], []):
                answers.update(bundle=botapi.Result(False, 1, error="x"), clients=botapi.Result(True, data=rows))
                shmod._fails.clear()
                async with http.get(base + f"/api/install/{itok}/package.tar.gz") as r:
                    got.append((r.status, bool(shmod._fails), inmod._peek(itok) is not None))
        finally:
            botapi.call = real_call_s
            shmod._fails.clear()
        chk("ссылка установки: сбой awg2 — 503, ссылка не потрачена; клиента нет — недействительна",
            got == [(503, False, True), (404, True, True)], got)
        chk("страница ссылки: остаток — от сервера, в секундах", re.search(r'data-left="(29\d|300)"', page) is not None, page[-900:])
        chk("имя и ссылка с переводом строки не проходят", shmod._lookup(tok + "\n") is None
            and inmod._peek(itok + "\n") is None and not shmod.NAME_RE.fullmatch("alice\n"))
        # Секрет — в stdin, если awg2 это умеет; прежнему awg2 — аргументом
        seen_run, real_run = [], botapi._run
        ver = {"api": 1}

        async def fake_run(*args, stdin=None, **kw):
            if args == ("version",):
                return botapi.Result(True, data=dict(ver))
            seen_run.append((args, stdin))
            return botapi.Result(True)
        botapi._run, was_flag, botapi._secret_stdin = fake_run, botapi._secret_stdin, False
        try:
            await botapi.call("warp", "license", "k-k-k")
            ver["secret_stdin"] = True
            await botapi.call("warp", "license", "k-k-k")
            await botapi.call("bot", "proxy", "set", "http://u:p@h:1", "force")
            await botapi.call("xray", "add", "vless://x")
            await botapi.call("t2s", "up", "u:p@1.2.3.4:1080")
            await botapi.call("job", "start", "t2s", "up", "u:p@1.2.3.4:1080")
            await botapi.call("t2s", "up")
            await botapi.call("bot", "proxy", "get")
        finally:
            botapi._run, botapi._secret_stdin = real_run, was_flag
        chk("секреты — через stdin, прежнему awg2 — по-старому", seen_run == [
            (("warp", "license", "k-k-k"), None), (("warp", "license", "-"), "k-k-k\n"),
            (("bot", "proxy", "set", "-", "force"), "http://u:p@h:1\n"), (("xray", "add", "-"), "vless://x\n"),
            (("t2s", "up", "-"), "u:p@1.2.3.4:1080\n"),
            (("job", "start", "t2s", "up", "-"), "u:p@1.2.3.4:1080\n"),
            (("t2s", "up"), None),
            (("bot", "proxy", "get"), None)], seen_run)
        r = await botapi.direct("status", "a\0b")
        chk("\\0 в аргументе — ошибка вызова, а не исключение", not r.ok and "недопустимые" in r.error, r)
        # Прокси в боте: «Сохранить всё равно» — только когда не прошла сама проверка
        from awgbot.sections import botself as bsmod
        got = []
        for rc_ in (75, 5):
            async def px_call(*args, _rc=rc_, **kw):
                return botapi.Result(False, _rc, error="причина")
            botapi.call = px_call
            try:
                await press("botm:penter")
                _, buttons = screen(await say("http://1.2.3.4:1"))
            finally:
                botapi.call = real_call_s
            got.append(any(dd.startswith("botm:pforce") for _, dd in buttons))
        chk("бот, прокси: awg2 занят — без «Сохранить», проверка не прошла — с ним", got == [False, True] and bsmod, [got, buttons])
        # Загруженные бэкапы старше суток убираются и без новой загрузки
        from awgbot.sections import backup as bkmod
        old_up, new_up = bkmod.save_upload(b"old"), bkmod.save_upload(b"new")
        os.utime(old_up, (time.time() - 90000,) * 2)
        bkmod.sweep_uploads()
        chk("загруженный бэкап старше суток удалён, свежий на месте", not old_up.exists() and new_up.exists(), [old_up, new_up])
        new_up.unlink()
        async with http.get(base + "/s.js") as r:
            chk("скрипт страницы ссылки отдаётся", r.status == 200 and "Скопировать" in await r.text(), r.status)
        async with http.get(base + "/s/" + "A" * 32) as r:
            gone = await r.text()
            chk("чужая ссылка — «недействительна», 404, шапка та же", r.status == 404 and "недействительна" in gone
                and "https://t.me/awgToolza/156/157" in gone, r.status)
        st, d2 = await api_("/api/client/share/revoke", {"id": d.get("id")})
        async with http.post(base + f"/s/{tok}/data", json={}) as r:
            chk("«Отозвать» — ссылка больше не отдаёт конфиг", st == 200 and d2.get("ok") is True and r.status == 404,
                [st, d2, r.status])
        # Истекла: 5 минут прошли
        st, d = await api_("/api/client/share", {"name": "alice"})
        tok = d["url"].rsplit("/", 1)[-1]
        recs = json.loads(open(shmod._file()).read())
        for v in recs.values():
            v["exp"] = int(time.time()) - 1
        with open(shmod._file(), "w") as f:
            json.dump(recs, f)
        async with http.get(base + f"/s/{tok}") as r:
            chk("через 5 минут — недействительна", r.status == 404, r.status)
        # Под тем же именем уже другой клиент (ключ не совпадает) — ничего
        st, d = await api_("/api/client/share", {"name": "alice"})
        tok = d["url"].rsplit("/", 1)[-1]
        recs = json.loads(open(shmod._file()).read())
        for v in recs.values():
            v["pub"] = "OTHERKEY="
        with open(shmod._file(), "w") as f:
            json.dump(recs, f)
        async with http.post(base + f"/s/{tok}/file") as r:
            chk("клиент с тем же именем, но другим ключом — конфиг не отдаётся", r.status == 404, r.status)
        st, d = await api_("/api/client/share", {"name": "nobody"})
        chk("ссылка на несуществующего клиента — отказ", st == 404, [st, d])
        async with http.post(base + "/api/client/share", json={"name": "alice"},
                             headers={"Authorization": "tma " + init_data(111), "Host": "evil.example/x"}) as r:
            chk("подставной Host в адрес ссылки не попадает", r.status == 400, r.status)
        shmod._fails.clear()
        codes = []
        for i in range(shmod.FAIL_MAX + 1):
            async with http.get(base + "/s/" + f"{i:032d}") as r:
                codes.append(r.status)
        shmod._fails.clear()
        chk("перебор ссылок с одного адреса — 429", codes[:shmod.FAIL_MAX] == [404] * shmod.FAIL_MAX and codes[-1] == 429,
            codes[-3:])

        text, buttons = screen(await press("cl:shr:alice"))
        m2 = re.search(r"<code>(https://[^<]+)/s/([A-Za-z0-9_-]{32})</code>", text)
        chk("бот: «🔗 Ссылка 5 мин» — адрес Mini App, срок и «Отозвать»",
            m2 is not None and m2.group(1) + "/" == webapp.SERVER.url and "Действует 5 минут" in text
            and any(d.startswith("cl:shx:alice|") for _, d in buttons), [text, buttons])
        rid = next((d for _, d in buttons if d.startswith("cl:shx:")), "|").split("|")[1]
        sent = await press(f"cl:shx:alice|{rid}")
        async with http.get(base + f"/s/{m2.group(2) if m2 else 'x'}") as r:
            chk("бот: «Отозвать» гасит ссылку", "Ссылка отозвана" in alerts(sent) and r.status == 404, [alerts(sent), r.status])


        st, body = await api_("/api/call", {"args": ["status"]})
        chk("панель: общий вызов awg2 api", st == 200 and body["ok"] and body["data"].get("version"), [st, str(body)[:200]])
        # Неверные типы в теле — отказ или игнор, а не 500 с трейсом
        st1, _ = await api_("/api/alerts", {"backup_mode": ["x"]})
        st2, _ = await api_("/api/alerts", {"kind": ["x"], "on": True})
        st3, _ = await api_("/api/settings", {"sort": ["x"]})
        st4, _ = await api_("/api/job/status", {"id": "20250101-000000-abcd", "offset": "²"})
        chk("панель: списки и «²» вместо строк/чисел — не 500", (st1, st2, st3, st4) == (400, 200, 200, 200), [st1, st2, st3, st4])
        from awgbot import sentlog as _sl2
        st5, b5 = await api_("/api/alerts", {"clean": False})
        st6, b6 = await api_("/api/alerts", {"clean": True})
        chk("панель: «Чистка чата» выключается и включается", st5 == st6 == 200 and b5.get("clean") is False
            and b6.get("clean") is True and _sl2.enabled(), [st5, b5.get("clean"), st6, b6.get("clean")])
        st, body = await api_("/api/call", {"args": ["job", "list"]})
        chk("панель: команды вне белого списка — 403", st == 403, [st, body])
        st, body = await api_("/api/call", {"args": "status"})
        chk("панель: кривые аргументы — 400", st == 400, [st, body])
        # Антисканер из панели: адрес соединения — в awg2 (AWG_CLIENT_IP), чтобы тот,
        # кто включает, не отрезал себя; подставной X-Forwarded-For не в счёт
        seen_env, real_call_e = [], botapi.call

        async def env_call(*args, **kw):
            seen_env.append((args, kw.get("env")))
            return botapi.Result(True)
        botapi.call = env_call
        try:
            for args in (["antiscan", "on"], ["antiscan", "allow", "del", "127.0.0.1"], ["status"]):
                async with http.post(base + "/api/call", json={"args": args},
                                     headers={"Authorization": "tma " + init_data(111), "X-Forwarded-For": "77.0.6.6"}) as r:
                    await r.read()
        finally:
            botapi.call = real_call_e
        chk("панель: включение антисканера получает адрес клиента панели (не X-Forwarded-For); "
            "удаление исключения и другие команды — нет (свой адрес иначе вернулся бы в исключения)",
            seen_env == [(("antiscan", "on"), {"AWG_CLIENT_IP": "127.0.0.1"}),
                         (("antiscan", "allow", "del", "127.0.0.1"), None), (("status",), None)], seen_env)
        admins.add(333, 111)
        st, body = await api_("/api/call", {"args": ["uninstall"]}, uid=333)
        chk("приглашённому админу владельческое закрыто", st == 403 and "владелец" in body.get("error", ""), [st, body])
        st, body = await api_("/api/call", {"args": ["cert", "remove"]}, uid=333)
        chk("…и сертификат тоже", st == 403, [st, body])
        st, body = await api_("/api/call", {"args": ["uninstall"]}, uid=333, extra={"owner": True, "web": True})
        chk("«owner» в данных Telegram не делает владельцем (метка только веб-панели)", st == 403, [st, body])
        st, body = await api_("/api/call", {"args": ["backup", "create", "auto", "1"]}, uid=333)
        chk("…и ротация автобэкапов («auto 1» стёрла бы все, кроме одного)", st == 403, [st, body])
        st, body = await api_("/api/call", {"args": ["log", "web", "500"]}, uid=333)
        st2, _ = await api_("/api/call", {"args": ["log", "manager", "5"]}, uid=333)
        chk("…и журнал входов веб-панели; прочие журналы — можно", (st, st2) == (403, 200), [st, st2, body])
        st, body = await api_("/api/bot/info", {}, uid=333)
        chk("панель: приглашённому — сводка бота без списка админов",
            st == 200 and body.get("owner") is False and "admins" not in body and body.get("invited") == 1, [st, body])
        st1, _ = await api_("/api/bot/invite", {}, uid=333)
        st2, _ = await api_("/api/bot/icons", {"action": "off"}, uid=333)
        st3, _ = await api_("/api/bot/webapp/restart", {}, uid=333)
        chk("панель: приглашения, иконки и сервер панели — только владельцу", (st1, st2, st3) == (403, 403, 403),
            (st1, st2, st3))
        st, body = await api_("/api/bot/info", {})
        chk("панель: владельцу — список админов с приглашённым",
            st == 200 and body["owner"] and [a["uid"] for a in body["admins"]["invited"]] == [333], [st, body])
        st, body = await api_("/api/bot/invite", {})
        chk("панель: приглашение — ссылка на бота с одноразовым токеном",
            st == 200 and f"?start={admins.INVITE_PREFIX}" in body.get("link", "") and admins.pending_invites() == 1,
            [st, body])
        st, body = await api_("/api/bot/invites/revoke", {})
        chk("панель: приглашения гасятся", st == 200 and body.get("revoked") == 1 and admins.pending_invites() == 0, body)
        st, body = await api_("/api/bot/admin/del", {"uid": "²"})
        chk("панель: не-ASCII uid — 400, не 500", st == 400 and "число" in body.get("error", ""), [st, body])
        st, body = await api_("/api/bot/admin/del", {"uid": 333})
        chk("панель: владелец отзывает доступ", st == 200 and 333 not in admins.invited_ids(), [st, body])
        st, body = await api_("/api/me", {})
        chk("панель: /api/me — время старта бота (панель по нему ждёт перезапуск)",
            isinstance(body.get("started"), int) and body["started"] > 0, body)
        mark = len(SESSION.sent)
        st, body = await api_("/api/bot/menu", {})
        menu = [m for n, m in SESSION.sent[mark:] if n == "SendMessage" and getattr(m, "chat_id", None) == 111]
        chk("панель: «Меню бота в чат» — главное меню новым сообщением",
            st == 200 and menu and "srv" in [b.callback_data for row in menu[-1].reply_markup.inline_keyboard for b in row],
            [st, [n for n, _ in SESSION.sent[mark:]]])
        st, body = await api_("/api/wgobf/bundle", {"name": "nobody"})
        chk("панель: комплект обфускатора без обфускатора — понятная ошибка",
            st == 200 and body["ok"] is False and body.get("error"), [st, body])

        st, body = await api_("/api/clients", {})
        alice = next((c for c in body.get("rows") or [] if c["name"] == "alice"), {})
        chk("панель: клиенты с заметками, мониторингом и маршрутом",
            st == 200 and {"note", "mon", "route"} <= set(alice) and body.get("sort"), [st, alice])
        await api_("/api/client/note", {"name": "alice", "text": "ноутбук"})
        await api_("/api/client/mon", {"name": "alice", "on": True})
        chk("панель: заметка и мониторинг — в хранилище бота",
            store.note("alice") == "ноутбук #ping" and store.monitored("alice"), store.note("alice"))
        await api_("/api/client/mon", {"name": "alice", "on": False})
        st, body = await api_("/api/client/qr", {"name": "alice"})
        chk("панель: QR картинкой и текст конфига",
            st == 200 and len(body.get("png") or "") > 100 and "[Interface]" in body.get("text", ""), [st, str(body)[:120]])
        st, body = await api_("/api/client/add", {"name": "panel1", "expire": "+1d"})
        chk("панель: новый клиент", st == 200 and body["ok"], [st, body])
        st, body = await api_("/api/client/rename", {"old": "panel1", "new": "panel2"})
        chk("панель: переименование", st == 200 and body["ok"] and os.path.exists(os.path.join(ROOT, "root", "panel2_awg2.conf")),
            [st, body])
        st, body = await api_("/api/client/add", {"name": "bad name"})
        chk("панель: имя проверяется до awg2", st == 400, [st, body])
        mark = len(SESSION.sent)
        st, body = await api_("/api/send", {"what": "conf", "name": "panel2"})
        chk("панель: «отправить в чат» — файл и QR владельцу",
            st == 200 and [n for n, m in SESSION.sent[mark:] if getattr(m, "chat_id", None) == 111]
            == ["SendDocument", "SendPhoto"], [n for n, _ in SESSION.sent[mark:]])
        st, body = await api_("/api/send", {"what": "conf_zip", "name": "panel2"})
        chk("панель: ZIP с конфигом — только скачиванием в веб-панели, не в чат", st == 400, [st, body])
        st, body = await api_("/api/job", {"args": ["clients", "bulk", "pj:2", "mimicry=none"]})
        jid = (body.get("data") or {}).get("id")
        for _ in range(100):
            st, body = await api_("/api/job/status", {"id": jid, "offset": 0})
            if (body.get("data") or {}).get("state") != "running":
                break
            await asyncio.sleep(0.3)
        chk("панель: задача с журналом — массовое создание",
            body["data"].get("ok") and body["data"].get("data") == ["pj-001", "pj-002"] and "pj-001" in body["data"].get("log", ""),
            body.get("data"))
        st, body = await api_("/api/client/del", {"names": ["panel2", "pj-001", "pj-002"]})
        chk("панель: удаление нескольких", st == 200 and body["ok"]
            and not os.path.exists(os.path.join(ROOT, "root", "pj-001_awg2.conf")), [st, body])

        # Бэкап: в чат — только из списка на сервере; архив с телефона — телом запроса
        st, body = await api_("/api/call", {"args": ["backup", "create"], "timeout": 300})
        bk_path = (body.get("data") or {}).get("path") or ""
        st, body = await api_("/api/send", {"what": "backup", "path": "/etc/passwd"})
        chk("панель: в чат уходит только бэкап из списка, не любой файл", st == 400, [st, body])
        mark = len(SESSION.sent)
        st, body = await api_("/api/send", {"what": "backup", "path": bk_path})
        chk("панель: бэкап — файлом в чат владельцу",
            st == 200 and [n for n, m in SESSION.sent[mark:] if getattr(m, "chat_id", None) == 111] == ["SendDocument"],
            [st, body, [n for n, _ in SESSION.sent[mark:]]])
        with open(bk_path, "rb") as f:
            archive = f.read()

        async def upload(data, uid=111):
            async with http.post(base + "/api/backup/upload", data=data,
                                 headers={"Authorization": "tma " + init_data(uid),
                                          "Content-Type": "application/octet-stream"}) as r:
                return r.status, await r.json(content_type=None)

        st, body = await upload(archive, uid=222)
        chk("панель: загрузка бэкапа чужим — 403", st == 403, [st, body])
        st, body = await upload(archive)
        up = body.get("path") or ""
        chk("панель: архив с телефона сохранён у бота, только для root",
            st == 200 and os.path.isfile(up) and oct(os.stat(up).st_mode & 0o777) == "0o600", [st, body])
        st, body = await api_("/api/call", {"args": ["backup", "inspect", up]})
        chk("панель: загруженный архив читается как бэкап", st == 200 and body["ok"] and body["data"]["clients"] >= 1,
            [st, str(body)[:200]])
        st, body = await upload(b"x" * (20 * 1024 * 1024 + 1))
        chk("панель: больше 20 МБ — отказ", st == 400 and "20 МБ" in body.get("error", ""), [st, body])

    await press("app:port")
    text, _ = screen(await say("²"))
    chk("Mini App: не-ASCII порт — повторный вопрос, не исключение", "Порт — число 1-65535" in text, text)
    text, _ = screen(await press(f"app:pset:{ports[1]}"))
    chk("смена порта перезапускает сервер", webapp.SERVER.running and webapp.SERVER.url.endswith(f":{ports[1]}/")
        and f"Порт Mini App: {ports[1]}" in text, [text[:200], webapp.SERVER.url])

    # Два перезапуска сервера разом (двойной тап «Перезапустить», порт + сертификат): оба
    # сносили сервер и поднимали свой — второй не мог занять порт, а первый слушал
    # без хозяина, и stop() его уже не закрывал
    res = await asyncio.gather(webapp.SERVER.start(BOT), webapp.SERVER.start(BOT), return_exceptions=True)
    chk("два перезапуска Mini App разом: оба прошли, сервер работает",
        all(r is None for r in res) and webapp.SERVER.running and not webapp.SERVER.error, [res, webapp.SERVER.error])
    port = int(webapp.SERVER.url.rsplit(":", 1)[1].strip("/"))
    await webapp.SERVER.stop()
    with socket.socket() as s:
        s.settimeout(2)
        listening = s.connect_ex(("127.0.0.1", port)) == 0
    chk("после stop() порт Mini App закрыт (нет бесхозного слушателя)", not listening)
    await webapp.SERVER.start(BOT)

    WEBAPP_REJECT[0] = True
    text, buttons = screen(await press("app"))
    chk("Telegram не принял адрес — понятно, что нужен домен, экран на месте",
        "Telegram не принял адрес" in text and "Нужен домен" in text and ("🌍 На домен…", "app:dom") in buttons
        and not any((d or "").startswith("webapp:") for _, d in buttons), [text[-300:], buttons])
    WEBAPP_REJECT[0] = False

    mark = len(SESSION.sent)
    await press("app:rmok")
    chk("удаление сертификата останавливает Mini App и возвращает обычное «Меню»",
        not webapp.SERVER.running and not os.path.exists(os.path.join(ROOT, "etc/awg2/cert/fullchain.pem"))
        and any(n == "SetChatMenuButton" and m.chat_id == 111 and m.menu_button.type == "default"
                for n, m in SESSION.sent[mark:]), menus()[-2:])

    print("Цвета кнопок")
    await say("/start")
    styles = {b.text: b.style for row in keyboard(SESSION.sent) for b in row}
    chk("главное меню: зелёная только «Поддержать», остальные — обычные",
        styles.get("Поддержать 💚") == "success" and all(v is None for k, v in styles.items() if k != "Поддержать 💚")
        and "🗑 Удаление" in styles and "⬆️ Обновление" in styles, styles)
    await press("cl")
    styles = {b.text: b.style for row in keyboard(SESSION.sent) for b in row}
    chk("клиенты: добавить и удалить — обычные", styles.get("➕ Добавить", "x") is None
        and styles.get("🗑 Удалить…", "x") is None and not any(styles.values()), styles)
    await press("cl:del:alice")
    styles = {b.text: b.style for row in keyboard(SESSION.sent) for b in row}
    chk("подтверждение удаления: обе кнопки обычные, в одной строке",
        styles == {"🗑 Да, удалить": None, "✖️ Отмена": None}
        and [len(r) for r in keyboard(SESSION.sent)] == [2], styles)

    # ══ часть: b                          # строка «🟢» — от работающих exit-нод части b
    print("Иконки")
    icons_mod = sys.modules["awgbot.icons"]
    text, buttons = screen(await press("look"))
    chk("экран оформления: иконки выключены, условие Premium названо",
        "выключены" in text and "Telegram Premium" in text and ("📥 Набор иконок", "look:pack") in buttons, text)
    text, buttons = screen(await press("look:pack"))
    chk("набор TgAndroidIcons — готовой кнопкой", ("📱 TgAndroidIcons", "look:pk:TgAndroidIcons") in buttons, buttons)
    text, _ = screen(await say("t.me/addemoji/SomeIcons"))
    chk("нет Premium — Telegram срезал иконки: выключены, набор сохранён",
        "не показал иконки" in text and not icons_mod.active() and icons_mod.mapping().get("🖥") == "111", text)
    chk("похожие эмодзи: 💾 — иконкой 💿; цветные значки набора не берутся",
        icons_mod.mapping().get("💾") == "666" and "🟢" not in icons_mod.mapping(), icons_mod.mapping())
    await say("/start")
    text, buttons = screen(SESSION.sent[-3:])
    rows = keyboard(SESSION.sent)
    chk("после отказа — обычные эмодзи", "<tg-emoji" not in text and rows[0][0].text == "🖥 Сервер"
        and rows[0][0].icon_custom_emoji_id is None, [text[:80], rows[0][0]])

    PREMIUM["mode"] = "ok"
    text, _ = screen(await press("look:pk:TgAndroidIcons"))
    chk("с Premium — проверка прошла, иконки включены, показано что подобралось",
        "Иконки включены: 5 из" in text and "Обычные эмодзи:" in text and icons_mod.active()
        and icons_mod.pack() == "TgAndroidIcons", text)
    sent = await say("/start")
    text, _ = screen(sent)
    rows = keyboard(sent)
    chk("иконки в тексте: эмодзи хоста — custom emoji, цветные точки — как есть",
        '<tg-emoji emoji-id="111">🖥</tg-emoji>' in text and "<tg-emoji emoji-id" in text
        and "🟢" in text and 'emoji-id="111">🟢' not in text, text[:300])
    chk("иконка на кнопке вместо эмодзи в подписи",
        rows[0][0].text == "Сервер" and rows[0][0].icon_custom_emoji_id == "111"
        and rows[0][1].text == "Клиенты" and rows[0][1].icon_custom_emoji_id == "222"
        and rows[1][0].text == "🩺 Диагностика", [rows[0], rows[1][0]])

    PREMIUM["mode"] = "reject"
    sent = await press("main")
    text, _ = screen(sent)
    chk("Telegram отклонил иконки — экран всё равно показан, с обычными эмодзи, иконки выключены",
        "AWG Toolza" in text and "<tg-emoji" not in text and not icons_mod.active()
        and keyboard(sent)[0][0].text == "🖥 Сервер", [n for n, _ in sent])

    PREMIUM["mode"] = "ok"
    await press("look:own")
    own = "🖥 🌐 👥"
    ents = [MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="901"),
            MessageEntity(type="custom_emoji", offset=6, length=2, custom_emoji_id="903")]
    text, _ = screen(await say(own, entities=ents))
    m = icons_mod.mapping()
    chk("свои иконки дополняют набор; обычное эмодзи на месте — оставить",
        "Иконки включены" in text and m.get("🖥") == "901" and m.get("🩺") == "903" and m.get("👥") == "222"
        and icons_mod.pack() == "TgAndroidIcons + свои", [icons_mod.pack(), m])
    admin = User(id=333, is_bot=False, first_name="Admin")
    admins.add(333, 111)
    denied = [alerts(await press(d, admin)) for d in ("look", "look:pk:TgAndroidIcons", "look:own", "look:off",
                                                       "adm:invite", "app:rm")]
    chk("приглашённому админу оформление, админы и Mini App закрыты — каждая кнопка",
        all(len(a) == 1 and "только владелец" in a[0] for a in denied)
        and icons_mod.active() and icons_mod.pack() == "TgAndroidIcons + свои" and admins.pending_invites() == 0, denied)
    admins.remove(333, removed_by=111)

    await press("look:off")
    chk("выключение иконок", not icons_mod.active() and icons_mod.mapping(), icons_mod.mapping())
    PREMIUM["mode"] = "strip"

    # ══ часть: d
    from awgbot import alerts as al     # часть идёт и без раздела уведомлений
    print("Веб-панель")
    text, buttons = screen(await press("web"))
    chk("веб-панель не установлена — «Установить», логин admin и пароль от бота",
        "Не установлена" in text and ("📦 Установить", "web:inst") in buttons, [text, buttons])
    admin = User(id=333, is_bot=False, first_name="Admin")
    admins.add(333, 111)
    denied = [alerts(await press(d, admin)) for d in ("web", "web:pwok", "web:inst", "web:rmok")]
    chk("приглашённому админу веб-панель закрыта — каждая кнопка",
        all(len(a) == 1 and "только владелец" in a[0] for a in denied), denied)
    _, buttons = screen(await press("diag:logs", admin))
    log_web = alerts(await press("diag:log:web", admin))
    chk("журнал входов веб-панели (адреса, введённые логины) — тоже только владельцу",
        "diag:log:web" not in [d for _, d in buttons] and "diag:log:manager" in [d for _, d in buttons]
        and len(log_web) == 1 and "только владельцу" in log_web[0], [buttons, log_web])
    admins.remove(333, removed_by=111)
    real_call_ = botapi.call
    WEBST = {"installed": False}
    URL = "https://203.0.113.10:41234/AbCdEfGh123456/"
    PW = "Qw3rTy7uI9oPaS2dF4"
    web_calls = []

    async def web_call(*args, **kw):
        if args[:1] != ("web",):
            return await real_call_(*args, **kw)
        web_calls.append(args[1])
        if args[1] == "status":
            return botapi.Result(True, data=dict(WEBST))
        if args[1] in ("install", "password"):
            WEBST.update(installed=True, active=True, url=URL, user="admin")
            return botapi.Result(True, data={"url": URL, "user": "admin", "password": PW})
        if args[1] == "stop":
            WEBST["active"] = False
        if args[1] == "access":
            web_calls.append(args[2:])
            if "300.1.1.1" in args:
                return botapi.Result(False, rc=1, error="Не адрес или слишком широкая подсеть: 300.1.1.1")
            WEBST["access"] = args[2]
            if args[2] == "ip":
                WEBST["allow"] = list(args[3:])
        return botapi.Result(True)
    botapi.call = web_call
    text, buttons = screen(await press("web:inst"))
    chk("установка из бота: адрес, логин и пароль под спойлером — один раз",
        URL in text and f"<tg-spoiler><code>{PW}</code></tg-spoiler>" in text and buttons == [("✅ Сохранил", "web")],
        [text, buttons])
    pw_msg = SESSION.screen_id()
    text, buttons = screen(await press("web"))
    chk("«Сохранил» — тот же экран без пароля: адрес, логин, кнопка «Открыть»",
        SESSION.screen_id() == pw_msg and PW not in SESSION.text.get(pw_msg, "") and URL in text
        and ("🌐 Открыть", URL) in buttons and ("🔑 Новый пароль", "web:pw") in buttons
        and ("📜 Журнал входов", "diag:log:web|web") in buttons, [text, buttons])
    text, buttons = screen(await press("web:pw"))
    chk("новый пароль — с подтверждением", "Прежний перестанет подходить" in text
        and ("🔑 Новый пароль", "web:pwok") in buttons and web_calls[-1] == "status", [text, buttons])
    text, _ = screen(await press("web:pwok"))
    chk("новый пароль выдан", PW in text and web_calls[-1] == "password", [text, web_calls])
    text, buttons = screen(await press("web:stop"))
    chk("остановка: статус и кнопка «Запустить», ссылки «Открыть» нет",
        "Остановлена" in text and ("▶️ Запустить", "web:start") in buttons
        and not any(d == URL for _, d in buttons), [text, buttons])

    WEBST.update(access="all", allow=[], vpn_url="https://10.8.0.1:41234/AbCdEfGh123456/", vpn_nets=["10.8.0.0/24"])
    text, buttons = screen(await press("web"))
    chk("веб-панель: строка «Доступ: для всех» и кнопка «🛡 Доступ»",
        "🛡 Доступ: для всех" in text and ("🛡 Доступ", "web:acc") in buttons, [text, buttons])
    text, buttons = screen(await press("web:acc"))
    chk("экран доступа: три режима, текущий отмечен, адрес изнутри VPN",
        "Сейчас: <b>для всех</b>" in text and "https://10.8.0.1:41234/AbCdEfGh123456/" in text
        and ("✅ 🌍 Для всех", "web:acc_all") in buttons and ("📍 По адресам", "web:acc_ip") in buttons
        and ("🔒 Только через VPN", "web:acc_vpn") in buttons, [text, buttons])
    text, buttons = screen(await press("web:acc_ip"))
    chk("вопрос про адреса: не обещает IPv6 — панель слушает IPv4", "IPv6 тоже" not in text and "IPv4" in text, text)
    text, buttons = screen(await say("300.1.1.1, 198.51.100.7"))
    chk("неверный адрес — ошибка awg2 и тот же вопрос снова", "300.1.1.1" in text and "⚠️" in text
        and ("✖️ Отмена", "web:acc") in buttons and WEBST["access"] == "all", [text, buttons])
    text, buttons = screen(await say("198.51.100.7, 203.0.113.0/24;2001:db8::/32"))
    chk("«По адресам»: список уходит в awg2 по одному, режим отмечен",
        web_calls[-2] == ("ip", "198.51.100.7", "203.0.113.0/24", "2001:db8::/32")
        and "✅ Доступ: по адресам и через VPN" in text and "<code>203.0.113.0/24</code>" in text
        and ("✅ 📍 По адресам", "web:acc_ip") in buttons, [web_calls[-3:], text, buttons])
    text, buttons = screen(await press("web:acc_vpn"))
    chk("«Только через VPN» — с подтверждением", "Снаружи порт панели закроется" in text
        and ("🔒 Закрыть снаружи", "web:acc_vpnok") in buttons and WEBST["access"] == "ip", [text, buttons])
    text, buttons = screen(await press("web:acc_vpnok"))
    chk("«Только через VPN» включён; прежние адреса — одной кнопкой",
        "Сейчас: <b>только через VPN</b>" in text and ("📍 Прежние адреса (3)", "web:acc_old") in buttons, [text, buttons])
    text, buttons = screen(await press("web:acc_old"))
    chk("прежние адреса — снова «по адресам» тем же списком",
        web_calls[-2] == ("ip", "198.51.100.7", "203.0.113.0/24", "2001:db8::/32") and WEBST["access"] == "ip", web_calls[-3:])
    text, buttons = screen(await press("web:acc_all"))
    chk("«Для всех» — одним нажатием (бот — путь назад, если адрес сменился)",
        web_calls[-2] == ("all",) and "Сейчас: <b>для всех</b>" in text, [web_calls[-3:], text])
    admin = User(id=333, is_bot=False, first_name="Admin")
    admins.add(333, 111)
    denied = [alerts(await press(d, admin)) for d in ("web:acc", "web:acc_all", "web:acc_vpnok", "web:acc_ip")]
    chk("приглашённому админу доступ к панели не менять", all(len(a) == 1 and "только владелец" in a[0] for a in denied), denied)
    admins.remove(333, removed_by=111)
    botapi.call = real_call_

    print("Антисканер")
    text, buttons = screen(await press("srv"))
    chk("в «Сервере» — кнопка «🛡 Антисканер»", ("🛡 Антисканер", "as") in buttons, buttons)
    ASST = {"enabled": True, "active": True, "v4": 3100, "v6": 29, "updated": 1791500000, "error": "",
            "dropped": 1234, "lists": [{"id": "scan", "name": "Сканеры", "on": True, "entries": 165},
                                       {"id": "skipa", "name": "СКИПА — сканеры РКН", "on": True, "entries": 145},
                                       {"id": "gov", "name": "Сети госорганов", "on": True, "entries": 2818}],
            "top": [{"packets": 30, "net": "77.0.3.0/24", "org": "Org <MVD>"}],
            "allow": ["77.0.7.7", "2a0c:a9c7:157::/48"], "ssh": ["77.0.7.7"]}
    as_calls = []

    async def as_call(*args, **kw):
        if args[:1] != ("antiscan",):
            return await real_call_(*args, **kw)
        as_calls.append((args[1:], kw.get("timeout")))
        if args[1] == "status":
            return botapi.Result(True, data=json.loads(json.dumps(ASST)))
        if args[1] == "on":
            ASST["enabled"] = True
        if args[1] == "off":
            ASST["enabled"] = False
        return botapi.Result(True)
    botapi.call = as_call
    text, buttons = screen(await press("as"))
    chk("экран: включён, подсетей и отбито, кто стучался (организация экранирована), списки и исключения",
        "🟢 Включён · подсетей 3 129" in text and "Отбито: 1 234" in text and "<code>77.0.3.0/24</code>" in text
        and "Org &lt;MVD&gt;" in text and "✅ Сети госорганов — 2 818" in text and "Исключения: 2" in text
        and "твой SSH не блокируется" in text, text)
    chk("счётчик «Отбито» — с установки правила (обновление списков его не сбрасывает), а не «с последнего применения»",
        "с установки правила" in text and "с последнего применения" not in text, text)
    chk("кнопки: выключить, обновить, списки переключателями, исключения, журнал, назад в «Сервер»",
        ("⏹ Выключить", "as:off") in buttons and ("🔄 Обновить списки", "as:upd") in buttons
        and ("✅ Сети госорганов", "as:l:gov") in buttons and ("📝 Исключения", "as:al") in buttons
        and ("📜 Журнал", "diag:log:antiscan|as") in buttons and ("◀️ Назад", "srv") in buttons, buttons)
    await press("as:l:gov")
    chk("снять список: остальные уходят в awg2, ждёт скачивания", (("lists", "scan,skipa"), 300) in as_calls,
        as_calls[-3:])
    ASST["lists"] = [dict(x, on=x["id"] == "gov") for x in ASST["lists"]]
    n = len(as_calls)
    sent = await press("as:l:gov")
    chk("последний список не снимается", "хотя бы один" in " ".join(alerts(sent))
        and not any(c[0][0] == "lists" for c in as_calls[n:]), [alerts(sent), as_calls[n:]])
    text, buttons = screen(await press("as:off"))
    chk("выключение — с подтверждением", ("⏹ Выключить", "as:offok") in buttons, buttons)
    text, buttons = screen(await press("as:offok"))
    chk("выключен: «Включить», без «Обновить списки»", "⚪️ Выключен" in text and ("✅ Включить", "as:on") in buttons
        and not any(d == "as:upd" for _, d in buttons), [text, buttons])
    n = len(as_calls)
    text, buttons = screen(await press("as:on"))
    chk("включение — с подтверждением и предупреждением (клиенты VPN и сам админ из сетей списков не войдут)",
        ("✅ Включить", "as:onok") in buttons and ("✖️ Отмена", "as") in buttons and "клиенты VPN" in text
        and "ты сам" in text and not any(c[0][0] == "on" for c in as_calls[n:]), [text, buttons, as_calls[n:]])
    text, _ = screen(await press("as:onok"))
    chk("включение: долгий вызов (списки качаются) и снова экран", as_calls[-2] == (("on",), 300)
        and "✅ Включён" in text, [as_calls[-3:], text])
    text, buttons = screen(await press("as:al"))
    chk("исключения: список и кнопки «убрать» — и для IPv6 с двоеточиями",
        "<code>2a0c:a9c7:157::/48</code>" in text and ("❌ 2a0c:a9c7:157::/48", "as:ad:2a0c:a9c7:157::/48") in buttons
        and ("➕ Добавить", "as:aa") in buttons, [text, buttons])
    await press("as:ad:2a0c:a9c7:157::/48")
    chk("убрать IPv6-исключение — адрес целиком", (("allow", "del", "2a0c:a9c7:157::/48"), None) in as_calls, as_calls[-3:])
    await press("as:aa")
    sent = await say("abc")
    chk("исключение: не адрес — переспрашивает", "⚠️" in screen(sent)[0] and not any(c[0][:2] == ("allow", "add")
                                                                                   for c in as_calls), screen(sent))
    await say("1.2.3.0/24")
    chk("исключение: подсеть уходит в awg2", (("allow", "add", "1.2.3.0/24"), None) in as_calls, as_calls[-3:])
    no_hourglass("антисканер")
    botapi.call = real_call_

    print("VK и Max мимо VPN")
    text, buttons = screen(await press("srv"))
    chk("в «Сервере» — кнопка «🚫 VK и Max»", ("🚫 VK и Max", "vk") in buttons, buttons)
    VKST = {"enabled": False, "active": False, "v4": 0, "v6": 0, "updated": 0, "error": "", "dropped": 0}
    vk_calls = []

    async def vk_call(*args, **kw):
        if args[:1] != ("vkblock",):
            return await real_call_(*args, **kw)
        vk_calls.append((args[1:], kw.get("timeout")))
        if args[1] == "status":
            return botapi.Result(True, data=json.loads(json.dumps(VKST)))
        if args[1] == "on":
            VKST.update(enabled=True, active=True, v4=204, v6=3, updated=1791500000, dropped=4321,
                        error="Список сетей VK: в ответе 3 записей <b>")
        if args[1] == "off":
            VKST.update(enabled=False, active=False)
        return botapi.Result(True)
    botapi.call = vk_call
    text, buttons = screen(await press("vk"))
    chk("выключено: что делает и чем грозит, «Включить», журнал, назад в «Сервер»",
        "⚪️ Выключено" in text and "Max" in text and "мимо туннеля" in text and ("✅ Включить", "vk:on") in buttons
        and ("📜 Журнал", "diag:log:vkblock|vk") in buttons and ("◀️ Назад", "srv") in buttons
        and not any(d == "vk:upd" for _, d in buttons), [text, buttons])
    n = len(vk_calls)
    text, buttons = screen(await press("vk:on"))
    chk("включение — с подтверждением и предупреждением про сервисы VK у клиентов",
        ("✅ Включить", "vk:onok") in buttons and ("✖️ Отмена", "vk") in buttons and "перестанут" in text
        and not any(c[0][0] == "on" for c in vk_calls[n:]), [text, buttons])
    text, buttons = screen(await press("vk:onok"))
    chk("включено: долгий вызов, подсети, счётчик, ошибка экранирована, «Обновить» и «Выключить»",
        (("on",), 180) in vk_calls and "🟢 Включено · подсетей 207" in text and "Отбито: 4 321 пакетов" in text
        and "&lt;b&gt;" in text and ("🔄 Обновить список", "vk:upd") in buttons and ("⏹ Выключить", "vk:off") in buttons,
        [vk_calls[-3:], text, buttons])
    await press("vk:upd")
    chk("обновить список — долгий вызов", (("update",), 180) in vk_calls, vk_calls[-3:])
    text, buttons = screen(await press("vk:off"))
    chk("выключение — с подтверждением", ("⏹ Выключить", "vk:offok") in buttons, buttons)
    text, buttons = screen(await press("vk:offok"))
    chk("выключено снова", (("off",), None) in vk_calls and "⚪️ Выключено" in text, [vk_calls[-3:], text])
    text, buttons = screen(await press("diag:log:vkblock|vk"))
    chk("журнал открывается, «Назад» — на экран VK", ("◀️ Назад", "vk") in buttons, [text, buttons])
    no_hourglass("VK и Max")
    botapi.call = real_call_

    print("РФ мимо VPN и почта (порт 25)")
    text, buttons = screen(await press("srv"))
    chk("в «Сервере» — кнопки «🇷🇺 РФ мимо VPN» и «✉️ Почта: порт 25»",
        ("🇷🇺 РФ мимо VPN", "rub") in buttons and ("✉️ Почта: порт 25", "smtp") in buttons, buttons)
    RBST = {"enabled": False, "active": False, "nets": 0, "updated": 0, "src": "", "error": "", "blocked": 0,
            "rudirect": True, "home": False}
    SMST = {"enabled": False, "active": False, "dropped": 0}
    rb_calls = []

    async def rb_call(*args, **kw):
        if args[:1] not in (("rublock",), ("smtpblock",)):
            return await real_call_(*args, **kw)
        rb_calls.append((args, kw.get("timeout")))
        st = RBST if args[0] == "rublock" else SMST
        if args[1] == "status":
            return botapi.Result(True, data=json.loads(json.dumps(st)))
        if args == ("rublock", "on") and RBST["rudirect"]:
            return botapi.Result(False, error="Включено «РФ напрямую» — это противоположный режим")
        if args == ("rublock", "on"):
            RBST.update(enabled=True, active=True, nets=8712, updated=1791500000, src="ipverse", blocked=1234,
                        home=True, error="Список <b> короткий")
        if args == ("smtpblock", "on"):
            SMST.update(enabled=True, active=True, dropped=56789)
        if args[1] == "off":
            st.update(enabled=False, active=False)
        return botapi.Result(True)
    botapi.call = rb_call
    text, buttons = screen(await press("rub"))
    chk("РФ мимо VPN выключено: что делает, подсказка про «РФ напрямую», «Включить», журнал, назад",
        "⚪️ Выключено" in text and "зарубежного сервера" in text and "противоположный режим" in text
        and ("✅ Включить", "rub:on") in buttons and ("📜 Журнал", "diag:log:rublock|rub") in buttons
        and ("◀️ Назад", "srv") in buttons and not any(d == "rub:upd" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("rub:on"))
    chk("включение — с подтверждением и предупреждением про российские сайты",
        ("✅ Включить", "rub:onok") in buttons and ("✖️ Отмена", "rub") in buttons and "перестанут" in text
        and not any(c[0] == ("rublock", "on") for c in rb_calls), [text, buttons])
    text, buttons = screen(await press("rub:onok"))
    chk("при «РФ напрямую» — отказ awg2 на экране, остаётся выключено",
        "противоположный режим" in text and "⚪️ Выключено" in text and ("✅ Включить", "rub:on") in buttons, text)
    RBST["rudirect"] = False
    await press("rub:on")
    text, buttons = screen(await press("rub:onok"))
    chk("включено: долгий вызов, сети, счётчик, источник, сервер в России — предупреждение, ошибка экранирована",
        (("rublock", "on"), 240) in rb_calls and "🟢 Включено · сетей России 8 712" in text
        and "Отказано: 1 234 пакетов" in text and "(ipverse)" in text and "Сервер в России" in text
        and "&lt;b&gt;" in text and ("🔄 Обновить список", "rub:upd") in buttons and ("⏹ Выключить", "rub:off") in buttons,
        [rb_calls[-3:], text, buttons])
    await press("rub:upd")
    chk("обновить список — долгий вызов", (("rublock", "update"), 240) in rb_calls, rb_calls[-3:])
    text, buttons = screen(await press("rub:off"))
    chk("выключение — с подтверждением", ("⏹ Выключить", "rub:offok") in buttons, buttons)
    text, buttons = screen(await press("rub:offok"))
    chk("выключено снова", (("rublock", "off"), 60) in rb_calls and "⚪️ Выключено" in text, [rb_calls[-3:], text])
    text, buttons = screen(await press("diag:log:rublock|rub"))
    chk("журнал «РФ мимо VPN» открывается, «Назад» — на его экран", ("◀️ Назад", "rub") in buttons, [text, buttons])
    text, buttons = screen(await press("smtp"))
    chk("почта: открыт, что делает (465 и 587 работают), «Закрыть», назад",
        "⚪️ Открыт" in text and "465 и 587" in text and ("🔒 Закрыть порт 25", "smtp:on") in buttons
        and ("◀️ Назад", "srv") in buttons, [text, buttons])
    text, buttons = screen(await press("smtp:on"))
    chk("закрыть — сразу, без подтверждения; счётчик",
        (("smtpblock", "on"), 60) in rb_calls and "🟢 Порт 25 закрыт" in text and "Отбито: 56 789" in text
        and ("🔓 Открыть порт 25", "smtp:off") in buttons, [text, buttons])
    text, buttons = screen(await press("smtp:off"))
    chk("открыть — с подтверждением", ("🔓 Открыть", "smtp:offok") in buttons and ("✖️ Отмена", "smtp") in buttons
        and not any(c[0] == ("smtpblock", "off") for c in rb_calls), buttons)
    text, buttons = screen(await press("smtp:offok"))
    chk("открыт снова", (("smtpblock", "off"), 60) in rb_calls and "⚪️ Открыт" in text, [rb_calls[-3:], text])
    no_hourglass("РФ мимо VPN и почта")
    botapi.call = real_call_

    print("Пароль бэкапов")
    PW = "S3cret-pass!"
    BKEY = os.path.join(ROOT, "var/lib/awg2/backup.key")
    BOUT = os.path.join(ROOT, "var/lib/awg2/backup-out")
    text, buttons = screen(await press("bk"))
    chk("в «Бэкапах» — строка пароля и кнопка «🔐 Пароль» у владельца",
        "🔓 Пароль: не задан" in text and ("🔐 Пароль", "bkp") in buttons, [text, buttons])
    text, buttons = screen(await press("bkp", user=STRANGER))
    chk("пароль бэкапов чужому недоступен", ("🔐 Пароль", "bkp") not in buttons and "Пароль бэкапов" not in text, text)
    text, buttons = screen(await press("bkp"))
    chk("экран пароля: что шифруется, команда для компьютера, «Задать»",
        "⚪️ Пароль не задан" in text and "openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -md sha256" in text
        and ("✏️ Задать пароль", "bkp:set") in buttons and not any(d == "bkp:clr" for _, d in buttons), [text, buttons])
    await press("bkp:set")
    sent = await say("short1")
    said = LAST_SAID[0]
    text, _ = screen(sent)
    chk("короткий пароль — переспрашивает с причиной сразу, сообщение с паролем удалено",
        "от 8 до 128" in text and said in SESSION.deleted and not os.path.exists(BKEY), text)
    text, _ = screen(await say("пароль-кириллицей"))
    chk("не латиница — причина сразу", "только латиница" in text and not os.path.exists(BKEY), text)
    sent = await say(PW)
    said = LAST_SAID[0]
    text, _ = screen(sent)
    chk("верный пароль — просит повторить, сообщение удалено, пароль ещё не записан",
        "ещё раз" in text and said in SESSION.deleted and not os.path.exists(BKEY), text)
    sent = await say(PW + "x")
    said = LAST_SAID[0]
    text, _ = screen(sent)
    chk("повтор не совпал — заново с первого шага, ничего не записано, сообщение удалено",
        "не совпали" in text and "Пришли пароль бэкапов" in text and said in SESSION.deleted and not os.path.exists(BKEY), text)
    fsm = await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))
    chk("первый ввод не остался в памяти бота", PW not in json.dumps(fsm, ensure_ascii=False), fsm)
    await say(PW)
    sent = await say(PW)
    said = LAST_SAID[0]
    text, buttons = screen(sent)
    fsm = await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))
    chk("пароль задан: сообщение удалено, на сервере — файл пароля, экран «задан», «Убрать», в памяти бота — нет",
        said in SESSION.deleted and open(BKEY).read() == PW + "\n" and "✅ Пароль задан" in text
        and "🟢 Пароль задан" in text and ("🗑 Убрать пароль", "bkp:clr") in buttons
        and PW not in json.dumps(fsm, ensure_ascii=False), [text, buttons, fsm])
    chk("пароля нет ни в одном сообщении бота",
        not any(PW in (getattr(m, "text", None) or "") + (getattr(m, "caption", None) or "") for _, m in SESSION.sent), "")
    text, _ = screen(await press("bk"))
    chk("в «Бэкапах» — пароль задан", "🔐 Пароль: задан" in text, text)
    mark = len(SESSION.sent)
    await press("bk:create")
    chk("бэкап с паролем: задача завершилась", await wait_jobs())
    d = docs(SESSION.sent[mark:])
    chk("бэкап с паролем — в чат зашифрованным .enc, подпись про пароль; файл выдачи убран",
        len(d) == 1 and d[0].document.filename.endswith(".tar.gz.enc") and d[0].document.data[:8] == b"Salted__"
        and "зашифрован" in d[0].caption and not [f for f in os.listdir(BOUT) if os.listdir(os.path.join(BOUT, f))],
        [[(m.document.filename, m.caption) for m in d], os.listdir(BOUT) if os.path.isdir(BOUT) else ""])
    dec = os.path.join(TMP, "bot-dec.tar.gz")
    enc_in = os.path.join(TMP, "bot-enc.tar.gz.enc")
    with open(enc_in, "wb") as f:
        f.write(d[0].document.data if d else b"")
    pr = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-md", "sha256",
                         "-in", enc_in, "-out", dec, "-pass", "stdin"], input=PW + "\n", text=True, capture_output=True)
    chk("файл из чата расшифровывается паролем — это архив бэкапа", pr.returncode == 0 and tarfile.is_tarfile(dec), pr.stderr)
    rows = await botapi.data("backup", "list", default=[])
    idx = next((i for i, b in enumerate(rows[:20]) if b["path"].endswith(".tar.gz") and not b["full"]), 0)
    await press("bk:list")
    mark = len(SESSION.sent)
    await press(f"bk:get:{idx}")
    d = docs(SESSION.sent[mark:])
    chk("«Скачать» из списка — тоже зашифрован", len(d) == 1 and d[0].document.data[:8] == b"Salted__"
        and d[0].document.filename.endswith(".enc"), [(m.document.filename, m.caption) for m in d])
    mark = len(SESSION.sent)
    res = await al.backup_due(BOT, force=True)
    d = [m for m in docs(SESSION.sent[mark:]) if m.chat_id == 111]
    chk("автобэкап — зашифрован, в подписи — про пароль", res == "done" and len(d) == 1
        and d[0].document.data[:8] == b"Salted__" and "Зашифрован паролем" in d[0].caption,
        [res, [(m.document.filename, m.caption) for m in d]])
    ENC = os.path.join(ROOT, "awg_backup", "awg2_backup_20990101_000000.tar.gz.enc")
    shutil.copy(enc_in, ENC)
    await press("bkp")
    text, buttons = screen(await press("bkp:clr"))
    chk("убрать пароль — с подтверждением", ("🗑 Убрать", "bkp:clrok") in buttons and os.path.exists(BKEY), buttons)
    text, buttons = screen(await press("bkp:clrok"))
    chk("пароль убран", "🗑 Пароль убран" in text and "⚪️ Пароль не задан" in text and not os.path.exists(BKEY), text)
    rows = await botapi.data("backup", "list", default=[])
    idx = next(i for i, b in enumerate(rows[:20]) if b["path"] == ENC)
    await press("bk:list")
    text, buttons = screen(await press(f"bk:rs:{idx}"))
    chk("восстановление зашифрованного без своего пароля — бот спрашивает пароль", "Бэкап зашифрован" in text
        and "удалю" in text, text)
    sent = await say("wrong-password")
    said = LAST_SAID[0]
    text, _ = screen(sent)
    chk("неверный пароль — переспрашивает «не подходит», сообщение удалено", "не подходит" in text
        and said in SESSION.deleted and text.count("⚠️") == 1, text)
    sent = await say("wrong-again1")
    text, _ = screen(sent)
    chk("второй неверный — предупреждение одно, не копятся", text.count("⚠️") == 1, text)
    sent = await say(PW)
    said = LAST_SAID[0]
    text, buttons = screen(sent)
    chk("верный пароль — экран восстановления с 🔐, сообщение удалено",
        said in SESSION.deleted and "♻️ Восстановление" in text and "🔐" in text and btn(buttons, "bk:go:") != "noop",
        [text, buttons])
    started = []
    real_job_start = botapi.job_start

    async def fake_job_start(*args, stdin=None):
        started.append((args, stdin))
        return botapi.Result(False, 1, error="тест: задача не запускается")
    botapi.job_start = fake_job_start
    await press(btn(buttons, "bk:go:"))
    botapi.job_start = real_job_start
    chk("восстановление: пароль — в stdin задачи и словом «pass», не аргументом",
        started and started[0][0][:3] == ("backup", "restore", ENC) and started[0][0][-1] == "pass"
        and started[0][1] == PW + "\n" and PW not in started[0][0], started)
    fsm = await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))
    chk("после запуска пароль в памяти бота не остаётся", PW not in json.dumps(fsm, ensure_ascii=False), fsm)
    os.remove(ENC)
    no_hourglass("Пароль бэкапов")

    print("Подписка Xray")
    XS = {"set": False, "site": "", "insecure": False, "title": "", "count": 0, "skipped": 0, "updated": 0, "checked": 0,
          "error": "", "every": 6, "next": 0, "up": 0, "down": 0, "total": 0, "expire": 0,
          "app": "auto", "got": "", "app_label": "Авто", "hwid": False, "headers": []}
    xs_jobs, xs_quick = [], []
    XS_LABELS = {"auto": "Авто", "incy": "INCY Android", "custom": "свои заголовки"}

    async def xs_call(*args, **kw):
        if args[:4] == ("xray", "sub", "1", "app") and not XS["set"]:
            xs_quick.append((args, kw.get("stdin")))
            XS.update(app=args[4], app_label=XS_LABELS.get(args[4], args[4]))
            return botapi.Result(True)
        if args[:3] == ("xray", "sub", "list"):
            return botapi.Result(True, data={"next": 2 if XS["set"] else 1, "subs": [
                {"id": 1, "name": XS.get("name") or XS["site"], "site": XS["site"], "count": XS["count"], "excluded": 0,
                 "expire": 0, "app_label": XS.get("app_label", ""), "error": XS["error"]}] if XS["set"] else []})
        if args[:4] == ("xray", "sub", "1", "status"):
            return botapi.Result(True, data=json.loads(json.dumps(XS)))
        if args[:2] == ("xray", "status"):
            return botapi.Result(True, log="  Версия    : 26.3.27", data={"installed": True, "up": False, "tags": ["sub_a_443"],
                                                                         "sub": XS["set"], "balancer": "off", "outs": []})
        return await real_call_(*args, **kw)

    async def xs_job(*args, stdin=None):
        xs_jobs.append((args, stdin))
        return botapi.Result(False, 1, error="тест: задача не запускается")
    botapi.call = xs_call
    real_job_start = botapi.job_start
    botapi.job_start = xs_job
    text, buttons = screen(await press("xr"))
    chk("Xray: кнопка «📡 Подписка» и подсказка", ("📡 Подписка", "xs") in buttons and "Подписка — серверы" in text, buttons)
    text, buttons = screen(await press("xs"))
    chk("подписки нет: что это, сначала «📱 Приложение», потом «➕ Задать адрес», назад в Xray",
        "⚪️ Подписка не задана" in text and ("➕ Задать адрес", "xs:set:s1") in buttons and ("◀️ Назад", "xr") in buttons
        and ("📱 Приложение", "xs:app:s1") in buttons and "Приложение:" not in text
        and buttons.index(("📱 Приложение", "xs:app:s1")) < buttons.index(("➕ Задать адрес", "xs:set:s1"))
        and not any(d in ("xs:upd:s1", "xs:off:s1") for _, d in buttons), [text, buttons])
    await press("xs:app:s1")
    text, buttons = screen(await press("xs:ap:s1|incy"))
    chk("новая подписка: приложение запоминается сразу, без задачи — ✅ на нём, экран тот же",
        not xs_jobs and xs_quick == [(("xray", "sub", "1", "app", "incy"), None)] and ("✅ INCY", "xs:ap:s1|incy") in buttons
        and "Сейчас: <b>INCY Android</b>" in text, [xs_quick, xs_jobs, buttons])
    await press("xs:hdr:s1")
    text, buttons = screen(await say("User-Agent: Test/1.0"))
    chk("новая подписка: свои заголовки — тоже сразу, сообщение удалено, ✅ на «Свои заголовки»",
        not xs_jobs and xs_quick[-1] == (("xray", "sub", "1", "app", "custom"), "User-Agent: Test/1.0\n")
        and LAST_SAID[0] in SESSION.deleted and ("✅ ✍️ Свои заголовки", "xs:hdr:s1") in buttons, [xs_quick, buttons])
    await press("xs:ap:s1|auto")
    xs_quick.clear()
    await press("xs:set:s1")
    TOKEN = "https://sub.example.org/sub/SECRETTOKEN42"
    text, _ = screen(await say("не адрес"))
    chk("не адрес — переспрашивает", "Нужен адрес подписки" in text and not xs_jobs, text)
    sent = await say(TOKEN)
    said = LAST_SAID[0]
    chk("адрес подписки: сообщение удалено, в awg2 — задачей, адрес через stdin, не аргументом",
        said in SESSION.deleted and xs_jobs and xs_jobs[-1][0] == ("xray", "sub", "1", "set") and xs_jobs[-1][1] == TOKEN + "\n",
        xs_jobs)
    chk("адреса подписки нет ни в одном сообщении бота",
        not any("SECRETTOKEN42" in (getattr(m, "text", None) or "") for _, m in SESSION.sent), "")
    await press("xs:set:s1")
    xs_jobs.clear()
    sent = await say("http://plain.example.org/sub/HTTPTOKEN")
    text, buttons = screen(sent)
    chk("адрес по http — сперва предупреждение, задача не запущена", "http" in text and ("⚠️ Использовать http", btn(buttons, "xs:http:")) in buttons
        and not xs_jobs and LAST_SAID[0] in SESSION.deleted, [text, buttons])
    await press(btn(buttons, "xs:http:"))
    fsm = await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))
    chk("подтвердил http — задача с insecure, адрес через stdin; в памяти бота не остался",
        xs_jobs == [(("xray", "sub", "1", "set", "insecure"), "http://plain.example.org/sub/HTTPTOKEN\n")]
        and "HTTPTOKEN" not in json.dumps(fsm, ensure_ascii=False), [xs_jobs, fsm])
    XS.update(set=True, site="sub.example.org", title="Мой <VPN>", name="Мой <VPN>", count=4, skipped=1, updated=1791500000, every=12,
              up=5 * 2 ** 30, down=5 * 2 ** 30, total=10 * 2 ** 30, expire=int(time.time()) + 86400,
              error="Подписка не скачалась: сервер ответил ошибкой 404")
    text, buttons = screen(await press("xs"))
    chk("подписка есть — список подписок: она и «➕ Добавить» (номер 2), назад — в Xray",
        ("📡 Мой <VPN>", "xs:o:1") in buttons and ("➕ Добавить", "xs:o:2") in buttons and ("◀️ Назад", "xr") in buttons
        and "Мой &lt;VPN&gt;" in text, [text, buttons])
    text, buttons = screen(await press("xs:o:1"))
    chk("подписка есть: сайт, название (экранировано), серверов и пропущено, обновление, трафик и срок с ⚠️, ошибка",
        "sub.example.org" in text and "Мой &lt;VPN&gt;" in text and "серверов 4 (пропущено 1)" in text
        and "раз в 12 ч" in text and "Трафик: 10.0 ГБ из 10.0 ГБ ⚠️" in text and "Действует до" in text and "⚠️" in text
        and "ответил ошибкой 404" in text and "SECRETTOKEN42" not in text, text)
    chk("кнопки: обновить, сменить адрес, приложение, название, балансировщик (серверов несколько), убрать",
        [d for _, d in buttons] == ["xs:upd:s1", "xs:set:s1", "xs:app:s1", "xs:nm:s1", "xs:ev:s1", "xr:bal", "xs:off:s1", "xs"], buttons)
    XS.update(app="auto", got="happ-hwid", app_label="Авто → Happ iOS + HWID", hwid=True,
              headers=["User-Agent: Happ/5.5.0/ios/1797000000", "X-Device-OS: iOS", "X-HWID: 1a2b…", "X-Tag: <b>"])
    text, buttons = screen(await press("xs:o:1"))
    chk("на экране подписки — чем она скачана", "📱 Приложение: Авто → Happ iOS + HWID" in text, text)
    text, buttons = screen(await press("xs:app:s1"))
    chk("экран приложения: что подобрано, заголовки (экранированы), про HWID; выбор с отметкой текущего, свои, назад",
        "Авто → Happ iOS + HWID" in text and "X-HWID: 1a2b…" in text and "&lt;b&gt;" in text and "HWID" in text
        and [d for _, d in buttons] == ["xs:ap:s1|auto", "xs:ap:s1|v2rayn", "xs:ap:s1|happ", "xs:ap:s1|incy", "xs:ap:s1|v2raytun", "xs:hdr:s1", "xs:o:1"]
        and buttons[0][0] == "✅ 🤖 Авто", [text, buttons])
    xs_jobs.clear()
    await press("xs:ap:s1|happ")
    await press("xs:ap:s1|evil")
    chk("выбор приложения — задачей awg2; чужой вариант — не уходит", xs_jobs == [(("xray", "sub", "1", "app", "happ"), None)], xs_jobs)
    await press("xs:hdr:s1")
    HDR = "User-Agent: MyApp/1.0\nX-Token: SECRETHDR"
    await say(HDR)
    chk("свои заголовки: сообщение удалено, в awg2 — задачей через stdin",
        LAST_SAID[0] in SESSION.deleted and xs_jobs[-1] == (("xray", "sub", "1", "app", "custom"), HDR + "\n"), xs_jobs)
    fsm = await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))
    chk("заголовки в памяти бота не остались", "SECRETHDR" not in json.dumps(fsm, ensure_ascii=False), fsm)
    XS.update(hwid_id="0123…ef")
    text, buttons = screen(await press("xs:app:s1"))
    chk("HWID приложения — коротко; своего HWID нет (ни кнопки, ни ввода)", "HWID: <code>0123…ef</code>" in text
        and not any(d in ("xs:hw", "xs:hwa") for _, d in buttons), [text, buttons])
    XS.update(app="auto", got="", app_label="Авто", hwid=False, headers=[], hwid_id="")
    xs_jobs.clear()
    await press("xs:upd:s1")
    text, buttons = screen(await press("xs:off:s1"))
    chk("убрать — с подтверждением", ("🗑 Убрать", "xs:offok:s1") in buttons and ("xray", "sub", "1", "off") not in [j[0] for j in xs_jobs],
        buttons)
    await press("xs:offok:s1")
    chk("обновить и убрать — задачами", [j[0] for j in xs_jobs] == [("xray", "sub", "1", "update"), ("xray", "sub", "1", "off")], xs_jobs)
    XS.update(only=True)
    text, buttons = screen(await press("xs:off:s1"))
    chk("туннель держится только на подписке — предупреждение, что он выключится", "выключится" in text
        and ("🗑 Убрать и выключить", "xs:offok:s1|down") in buttons, [text, buttons])
    await press("xs:offok:s1|down")
    chk("убрать вместе с туннелем — задачей с down", xs_jobs[-1][0] == ("xray", "sub", "1", "off", "down"), xs_jobs)
    XS.update(only=False)
    botapi.call = real_call_
    botapi.job_start = real_job_start

    print("Xray: проверка выходов (observatory)")
    chk("кэш: смена настроек проверки — запись (кэш сбрасывается), get — чтение",
        botapi._writes(("xray", "observatory", "interval", "30s")) and botapi._writes(("xray", "observatory", "url", "x"))
        and not botapi._writes(("xray", "observatory", "get")))
    OBS = {"balancer": "leastPing", "obs": {"on": True, "probeUrl": "https://www.google.com/generate_204",
                                            "probeInterval": "1m", "enableConcurrency": False}}
    obs_calls = []

    async def obs_call(*args, **kw):
        if args[:2] == ("xray", "status"):
            return botapi.Result(True, data={"installed": True, "tags": ["a", "b"], "balancer": OBS["balancer"],
                                             "obs": OBS["obs"]})
        if args[:2] == ("xray", "observatory"):
            obs_calls.append(args[2:])
            return botapi.Result(True, log="  √ готово")
        return await real_call_(*args, **kw)
    botapi.call = obs_call
    try:
        text, buttons = screen(await press("xr:obs"))
        chk("проверка выходов: URL, интервал, параллельно — кнопками",
            "generate_204" in text and "Интервал: <b>1m</b>" in text and ("🔗 URL проверки", "xr:obsurl") in buttons
            and ("⏱ Интервал", "xr:obsint") in buttons and ("⬜️ Параллельно", "xr:obsconc:on") in buttons, [text, buttons])
        await press("xr:obsintset:30s")
        await press("xr:obsintset:7s")
        await press("xr:obsurlset:2")
        await press("xr:obsurlset:9")
        await press("xr:obsconc:on")
        chk("интервал, URL из списка и параллельность — в awg2; чужие значения из старых кнопок — нет",
            obs_calls == [("interval", "30s"), ("url", "http://cp.cloudflare.com/generate_204"), ("concurrency", "on")],
            obs_calls)
        await press("xr:obsurlask")
        await say("ftp://bad")
        text, _ = screen(await say("https://probe.example.org/204"))
        chk("свой URL: не http(s) — повторный вопрос, http(s) — в awg2",
            obs_calls[-1] == ("url", "https://probe.example.org/204"), [obs_calls, text])
        OBS["balancer"] = "random"
        text, buttons = screen(await press("xr:obs"))
        chk("без leastPing/leastLoad — пояснение вместо настроек", "только при" in text
            and not any(d == "xr:obsint" for _, d in buttons), text)
    finally:
        botapi.call = real_call_

    print("Новое ядро: автосборка модуля и перезагрузка")
    KC = {"kernel_gap": "", "kernel_new": "", "kernel_auto": True, "kernel_fix": "", "kernel_fix_why": ""}
    k_real_data = al.api.data

    async def k_data(*args, **kw):
        if args[:1] == ("status",):
            return {"version": "v1.2.66", "host": "vm1", "components": dict(KC), "server": {"exists": True, "up": True}}
        return await k_real_data(*args, **kw)
    al.api.data = k_data
    kst = {}

    def kmsgs(mark):
        return [(m.text, [b.callback_data for row in (m.reply_markup.inline_keyboard if m.reply_markup else []) for b in row])
                for n, m in SESSION.sent[mark:] if n == "SendMessage" and m.chat_id == 111 and "ядро" in (m.text or "")]

    async def ktick():
        mark = len(SESSION.sent)
        await al.tick(BOT, kst)
        return kmsgs(mark)
    KC.update(kernel_gap="6.8.0-149-generic")
    got = await ktick()
    chk("ядро без модуля, автосборка включена — сразу не пишет: awg2 соберёт сам", not got, got)
    KC.update(kernel_gap="", kernel_new="6.8.0-149-generic")
    got = await ktick()
    chk("модуль собран — одно напоминание перезагрузиться, с кнопкой «Перезагрузить»",
        len(got) == 1 and "новое ядро 6.8.0-149-generic — модуль AWG к нему готов" in got[0][0]
        and "Перезагрузи сервер, когда удобно" in got[0][0] and got[0][1] == ["srv:reboot"], got)
    got = await ktick()
    chk("повторно о том же ядре — молчит", not got, got)
    text, buttons = screen(await press("srv:reboot"))
    chk("кнопка ведёт к подтверждению перезагрузки, без перезагрузки сразу", ("♻️ Перезагрузить", "srv:rebootok") in buttons, buttons)
    KC.update(kernel_new="")
    got = await ktick()
    chk("перезагрузились в новое ядро — молчит", not got and kst.get("kernel_new") == "", got)
    KC.update(kernel_gap="6.8.0-150-generic", kernel_fix="fail",
              kernel_fix_why="6.8.0-150-generic: сборка не удалась — socket.c:42:5: error: <b>implicit</b>")
    got = await ktick()
    chk("автосборка не справилась — сразу, с причиной (экранирована) и кнопками «Пересобрать» и «Модуль ядра»",
        len(got) == 1 and "ядро 6.8.0-150-generic без модуля AWG" in got[0][0] and "Автосборка не справилась" in got[0][0]
        and "&lt;b&gt;implicit" in got[0][0] and got[0][1] == ["mod:rebuild", "mod"], got)
    got = await ktick()
    chk("о том же ядре — один раз", not got, got)
    KC.update(kernel_gap="6.8.0-151-generic", kernel_fix="", kernel_fix_why="")
    await ktick()
    kst["kernel_seen"]["at"] -= 4 * 3600
    got = await ktick()
    chk("автосборка молчит больше трёх часов — сообщает и без её отчёта", len(got) == 1 and "6.8.0-151-generic" in got[0][0]
        and "Пересобери модуль заранее" in got[0][0], got)
    KC.update(kernel_gap="6.8.0-152-generic", kernel_auto=False)
    got = await ktick()
    chk("старый awg2 без автосборки — сразу, как раньше", len(got) == 1 and "6.8.0-152-generic" in got[0][0], got)
    KC.update(kernel_gap="", kernel_new="6.8.0-152-generic")
    al.set_enabled("kernel", False)
    got = await ktick()
    chk("уведомление выключено — молчит", not got, got)
    al.set_enabled("kernel", True)
    al.api.data = k_real_data

    print("РФ напрямую, если туннель упал, куда идёт адрес")
    text, buttons = screen(await press("tun"))
    chk("в «Туннелях» — «🇷🇺 РФ напрямую» и «🪂 Если упал», строки их состояния",
        ("🇷🇺 РФ напрямую", "rud") in buttons and ("🪂 Если упал", "tf") in buttons and "РФ напрямую — выключено" in text
        and "Если туннель упал — напрямую (как было)" in text, [text, buttons])
    RUDST = {"enabled": False, "active": False, "ru": 0, "mine": 0, "excl": 0, "updated": 0, "src": "", "error": "",
             "packets": 0, "bytes": 0, "direct": [], "tunnel": [], "xray_ru": False, "tg": False, "abroad": ""}
    TF = {"warp": "direct", "xray": "direct", "t2s": "direct", "exits": "direct"}
    TFL = {"warp": "WARP", "xray": "Xray", "t2s": "tun2socks", "exits": "Exit-ноды WG"}
    ROUTE = {"rows": []}
    rt_calls = []

    async def rt_call(*args, **kw):
        if args[:1] == ("rudirect",):
            rt_calls.append((args, kw.get("timeout")))
            a = args[1]
            if a == "status":
                return botapi.Result(True, data=json.loads(json.dumps(RUDST)))
            if a == "on":
                RUDST.update(enabled=True, active=True, ru=8673, updated=1791500000, src="ipverse", packets=12345,
                             error="ipdeny.com: не скачался <b>")
            if a == "off":
                RUDST.update(enabled=False, active=False)
            if a == "tg":
                RUDST["tg"] = args[2] == "on"
            if a == "add":
                if args[3] == "bad.example":
                    return botapi.Result(False, error="Нужен публичный IPv4, подсеть не шире /12 или домен")
                RUDST[args[2]].append(args[3])
            if a == "del":
                RUDST[args[2]] = [] if args[3] == "all" else [x for x in RUDST[args[2]] if x != args[3]]
            return botapi.Result(True)
        if args[:2] == ("tunnels", "fail"):
            rt_calls.append((args, kw.get("timeout")))
            if args[2:3] == ("set",):
                for n in (TF if args[3] == "all" else [args[3]]):
                    TF[n] = args[4]
                return botapi.Result(True)
            return botapi.Result(True, data=[{"name": n, "label": TFL[n], "mode": TF[n], "enabled": n in ("warp", "xray"),
                                              "up": n == "warp", "held": n == "xray" and TF[n] == "block"} for n in TF])
        if args[:2] == ("diag", "route"):
            rt_calls.append((args, kw.get("timeout")))
            if args[3] == "gone.example":
                return botapi.Result(False, error="Домен gone.example не разрешается в IPv4 с этого сервера")
            return botapi.Result(True, data={"client": args[2], "input": args[3], "ip": "10.8.1.2", "rows": ROUTE["rows"]})
        if args[:2] == ("tunnels", "status"):
            r = await real_call_(*args, **kw)
            if isinstance(r.data, dict):
                r.data.update(rudirect=RUDST["enabled"], fail_block="block" in TF.values(),
                              held="Xray" if TF["xray"] == "block" else "")
            return r
        return await real_call_(*args, **kw)
    botapi.call = rt_call

    text, buttons = screen(await press("rud"))
    chk("РФ напрямую выключено: что делает, «Включить», свои списки, «Куда идёт», журнал, назад в «Туннели»",
        "⚪️ Выключено" in text and "мимо него" in text and ("✅ Включить", "rud:on") in buttons
        and ("📝 Напрямую: 0", "rud:l:direct") in buttons and ("📝 В туннель: 0", "rud:l:tunnel") in buttons
        and ("🧭 Куда идёт", "diag:rt:r") in buttons and ("📜 Журнал", "diag:log:rudirect|rud") in buttons
        and ("◀️ Назад", "tun") in buttons and not any(d in ("rud:upd", "rud:fix") for _, d in buttons), [text, buttons])
    RUDST["abroad"] = "NL"
    text, buttons = screen(await press("rud:on"))
    chk("сервер не в России — в подтверждении включения предупреждение", "Сервер не в России (NL)" in text
        and "блокируют как раз за это" in text and ("✅ Включить", "rud:onok") in buttons, [text, buttons])
    RUDST["abroad"] = ""
    n = len(rt_calls)
    text, buttons = screen(await press("rud:on"))
    chk("включение — с подтверждением, без вызова до него",
        ("✅ Включить", "rud:onok") in buttons and ("✖️ Отмена", "rud") in buttons and "адреса сервера" in text
        and not any(c[0][1:2] == ("on",) for c in rt_calls[n:]), [text, buttons])
    text, buttons = screen(await press("rud:onok"))
    chk("включено: долгий вызов, сетей РФ, счётчик, источник, ошибка экранирована, «Обновить», «Починить», «Выключить»",
        (("rudirect", "on"), 240) in rt_calls and "🟢 Включено · сетей РФ 8 673" in text and "Мимо туннеля: 12 345" in text
        and "(ipverse)" in text and "&lt;b&gt;" in text and ("🔄 Обновить", "rud:upd") in buttons
        and ("🛠 Починить", "rud:fix") in buttons and ("⏹ Выключить", "rud:off") in buttons, [rt_calls[-2:], text, buttons])
    chk("Telegram через туннель: строка и кнопка «✈️ TG напрямую», подсказка, когда она нужна",
        "✈️ Telegram: через туннель" in text and "«Соединение…»" in text
        and ("✈️ TG напрямую", "rud:tg:on") in buttons, [text, buttons])
    text, buttons = screen(await press("rud:tg:on"))
    chk("Telegram напрямую: долгий вызов, итог, кнопка вернуть в туннель, подсказка ушла",
        (("rudirect", "tg", "on"), 240) in rt_calls and "✅ Telegram напрямую" in text
        and "✈️ Telegram: напрямую с адреса сервера" in text and "«Соединение…»" not in text
        and ("✈️ TG в туннель", "rud:tg:off") in buttons, [text, buttons])
    text, buttons = screen(await press("rud:tg:off"))
    chk("Telegram — снова через туннель", (("rudirect", "tg", "off"), 240) in rt_calls and "✅ Telegram — снова через туннель" in text
        and ("✈️ TG напрямую", "rud:tg:on") in buttons, [text, buttons])
    RUDST["abroad"] = "NL"
    text, _ = screen(await press("rud"))
    chk("включено на сервере не в России — предупреждение на экране и как поправить страну",
        "⚠️ Сервер не в России (NL)" in text and "флагом в шапке панели" in text, text)
    RUDST["abroad"] = ""
    text, _ = screen(await press("rud"))
    chk("сервер в России — без предупреждения", "не в России" not in text, text)
    await press("rud:upd")
    await press("rud:fix")
    chk("обновить и починить — долгие вызовы", (("rudirect", "update"), 240) in rt_calls
        and (("rudirect", "repair"), 240) in rt_calls, rt_calls[-3:])
    text, buttons = screen(await press("rud:l:direct"))
    chk("список «всегда напрямую»: что это, пусто, «Добавить», назад к РФ напрямую",
        "Всегда напрямую" in text and "пока пусто" in text and ("➕ Добавить", "rud:a:direct") in buttons
        and ("◀️ Назад", "rud") in buttons and not any(d.startswith("rud:x:") for _, d in buttons), [text, buttons])
    await press("rud:a:direct")
    text, _ = screen(await say("два слова"))
    chk("свой адрес: с пробелом — переспрашивает, в awg2 не уходит", "⚠️" in text
        and not any(c[0][1:2] == ("add",) for c in rt_calls), text)
    text, _ = screen(await say("bad.example"))
    chk("свой адрес: отказ awg2 — переспрашивает с причиной", "⚠️" in text and "публичный IPv4" in text, text)
    text, buttons = screen(await say("https://bank.example/login"))
    chk("свой адрес: ссылка уходит в awg2 как есть, список показан, запись можно убрать",
        (("rudirect", "add", "direct", "https://bank.example/login"), 240) in rt_calls and "✅ Добавлено" in text
        and ("❌ https://bank.example/login", "rud:d:d|https://bank.example/login") in buttons
        and ("🧹 Очистить", "rud:x:direct") in buttons, [text, buttons])
    text, buttons = screen(await press("rud:d:d|https://bank.example/login"))
    chk("убрать запись", (("rudirect", "del", "direct", "https://bank.example/login"), 240) in rt_calls and "✅ Убрано" in text,
        [rt_calls[-2:], text])
    await press("rud:a:tunnel")
    await say("77.88.8.0/24")
    text, buttons = screen(await press("rud:x:tunnel"))
    chk("очистить — с подтверждением", ("🧹 Очистить", "rud:xok:tunnel") in buttons and ("✖️ Отмена", "rud:l:tunnel") in buttons,
        buttons)
    text, buttons = screen(await press("rud:xok:tunnel"))
    chk("очищено", (("rudirect", "del", "tunnel", "all"), 240) in rt_calls and "пока пусто" in text, text)
    text, buttons = screen(await press("rud:off"))
    chk("выключение — с подтверждением", ("⏹ Выключить", "rud:offok") in buttons, buttons)
    text, buttons = screen(await press("rud:offok"))
    chk("выключено снова", (("rudirect", "off"), None) in rt_calls and "⚪️ Выключено" in text, text)
    text, buttons = screen(await press("diag:log:rudirect|rud"))
    chk("журнал РФ напрямую: подпись, «Назад» — на экран РФ напрямую", "РФ напрямую" in text and ("◀️ Назад", "rud") in buttons,
        [text, buttons])

    text, buttons = screen(await press("tf"))
    chk("если туннель упал: оба режима объяснены, четыре туннеля «напрямую», журнал, назад в «Туннели»",
        "Напрямую" in text and "Блокировать" in text and "адрес сервера не засветится" in text
        and [b for b in buttons if b[1].startswith("tf:t:")] == [("➡️ WARP", "tf:t:warp"), ("➡️ Xray", "tf:t:xray"),
                                                                  ("➡️ tun2socks", "tf:t:t2s"), ("➡️ Exit-ноды WG", "tf:t:exits")]
        and "🟢 работает" in text and "⚪️ выключен" in text and ("📜 Журнал", "diag:log:tunfail|tf") in buttons
        and ("◀️ Назад", "tun") in buttons and not any(d == "tf:all" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("tf:t:warp"))
    chk("работающему WARP — «блокировать» сразу, без подтверждения",
        (("tunnels", "fail", "set", "warp", "block"), None) in rt_calls and ("🛑 WARP", "tf:t:warp") in buttons
        and ("↪️ Всем напрямую", "tf:all") in buttons, [text, buttons])
    n = len(rt_calls)
    text, buttons = screen(await press("tf:t:xray"))
    chk("включённому, но лежащему Xray — сначала подтверждение: клиенты сразу без интернета",
        ("🛑 Блокировать", "tf:bok:xray") in buttons and ("✖️ Отмена", "tf") in buttons and "сразу останутся без интернета" in text
        and not any(c[0][2:3] == ("set",) for c in rt_calls[n:]), [text, buttons])
    text, buttons = screen(await press("tf:bok:xray"))
    chk("Xray «блокировать»: удерживает клиентов — видно в строке", (("tunnels", "fail", "set", "xray", "block"), None) in rt_calls
        and "🔴 упал — клиенты ждут его без интернета" in text, text)
    text, buttons = screen(await press("tun"))
    chk("в «Туннелях» видно удержание: строка и кнопка 🔴", "удерживает клиентов: Xray" in text
        and ("🔴 Если упал", "tf") in buttons, [text, buttons])
    text, buttons = screen(await press("tf:t:xray"))
    chk("удержанному — «напрямую» сразу (отпустить)", (("tunnels", "fail", "set", "xray", "direct"), None) in rt_calls, rt_calls[-2:])
    text, buttons = screen(await press("tf:all"))
    chk("«Всем напрямую» — как было", (("tunnels", "fail", "set", "all", "direct"), None) in rt_calls
        and all(v == "direct" for v in TF.values()) and not any(d == "tf:all" for _, d in buttons), [TF, buttons])
    sent = await press("tf:t:nope")
    chk("неизвестный туннель — «кнопка устарела»", any("устарела" in a for a in alerts(sent)), alerts(sent))
    text, buttons = screen(await press("diag:log:tunfail|tf"))
    chk("журнал «если упал»: «Назад» — туда же", "Если туннель упал" in text and ("◀️ Назад", "tf") in buttons, [text, buttons])

    text, buttons = screen(await press("diag"))
    chk("в «Диагностике» — «🧭 Куда идёт»", ("🧭 Куда идёт", "diag:rt") in buttons, buttons)
    text, buttons = screen(await press("diag:rt:r"))
    chk("куда идёт адрес из РФ напрямую: список клиентов, «Назад» — в РФ напрямую",
        ("alice", "diag:rtc:alice|r") in buttons and ("◀️ Назад", "rud") in buttons, buttons)
    text, buttons = screen(await press("diag:rtc:alice|r"))
    chk("вопрос адреса; «Отмена» — к списку клиентов", "ya.ru" in text and ("✖️ Отмена", "diag:rt:r") in buttons, [text, buttons])
    text, _ = screen(await say("ya ru"))
    chk("адрес с пробелом — переспрашивает", "⚠️" in text and not any(c[0][:2] == ("diag", "route") for c in rt_calls), text)
    text, _ = screen(await say("gone.example"))
    chk("домен не разрешается — переспрашивает с причиной", "⚠️" in text and "не разрешается" in text, text)
    ROUTE["rows"] = [{"ip": "1.1.1.1", "kind": "held", "dev": "", "note": "туннель лежит, режим «блокировать» <b>"},
                     {"ip": "77.88.8.8", "kind": "rudirect", "dev": "eth0", "note": "напрямую с сервера — сеть России"},
                     {"ip": "8.8.8.8", "kind": "warp", "dev": "warp0", "note": "через WARP"}]
    text, buttons = screen(await say("https://ya.ru/x"))
    chk("итог: каждый адрес с видом и пояснением (экранировано), подсказки «Если упал» и «В туннель», ещё раз и назад",
        (("diag", "route", "alice", "https://ya.ru/x"), None) in rt_calls and "alice</b> (10.8.1.2)" in text
        and "🔴 <code>1.1.1.1</code>" in text and "🇷🇺 <code>77.88.8.8</code>" in text and "🟢 <code>8.8.8.8</code> — через WARP" in text
        and "&lt;b&gt;" in text and "Если упал" in text and "В туннель" in text
        and ("🔄 Другой адрес", "diag:rtc:alice|r") in buttons and ("◀️ Назад", "rud") in buttons, [text, buttons])
    text, buttons = screen(await press("cl:tun:alice"))
    chk("маршрут клиента — кнопка «🧭 Куда идёт»", ("🧭 Куда идёт", "diag:rtc:alice|t") in buttons, buttons)
    ROUTE["rows"] = [{"ip": "149.154.167.51", "kind": "rudirect", "dev": "eth0",
                      "note": "напрямую с сервера — Telegram («Telegram напрямую»)"}]
    text, buttons = screen(await press("diag:rtc:alice|t"))
    chk("из маршрута клиента: «Отмена» — обратно в маршрут", ("✖️ Отмена", "cl:tun:alice") in buttons, buttons)
    text, buttons = screen(await say("8.8.8.8"))
    chk("итог из маршрута клиента: «Назад» — в маршрут клиента", ("◀️ Назад", "cl:tun:alice") in buttons, buttons)
    chk("Telegram напрямую в итоге — подсказка вернуть Telegram в туннель, а не «В туннель»",
        "✈️ TG в туннель" in text and "→ В туннель»" not in text, text)
    no_hourglass("РФ напрямую")
    botapi.call = real_call_

    print("Точки входа (каскад)")
    text, buttons = screen(await press("srv"))
    chk("в «Сервере» — кнопка «📍 Точки входа»", ("📍 Точки входа", "ent") in buttons, buttons)
    text, buttons = screen(await press("srv:ep"))
    chk("в «Endpoint» — про каскад и кнопка «📍 Точки входа»", ("📍 Точки входа", "ent") in buttons and "каскад" in text, [text, buttons])
    text, buttons = screen(await press("cl:v:alice"))
    chk("без точек входа в карточке клиента нет ни строки «Вход», ни кнопки",
        "Вход:" not in text and not any(d == "cl:ent:alice" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("ent"))
    chk("экран входов: что это, «напрямую» с адресом сервера, «Добавить», назад в «Сервер»",
        "каскад" in text and "Напрямую" in text and ("➕ Добавить", "ent:add") in buttons and ("◀️ Назад", "srv") in buttons,
        [text, buttons])
    await press("ent:add")
    text, _ = screen(await say("a|b"))
    chk("название с «|» — переспрашивает", "⚠️" in text, text)
    text, _ = screen(await say("Каскад NL"))
    chk("после названия — спрашивает адрес", "Вход «Каскад NL»" in text and "203.0.113.5:443" in text, text)
    text, _ = screen(await say("abc"))
    chk("адрес без порта — переспрашивает", "⚠️" in text, text)
    text, buttons = screen(await say("203.0.113.5:443"))
    chk("вход добавлен — итог awg2 и назад к списку входов",
        "✅" in text and "Каскад NL" in text and "203.0.113.5:443" in text and ("◀️ Назад", "ent") in buttons, [text, buttons])
    text, buttons = screen(await press("ent"))
    chk("в списке — новый вход кнопкой и итог проверки",
        any(t.endswith("Каскад NL") and d == "ent:e:1" for t, d in buttons) and "✅ работает" in text, [text, buttons])
    text, buttons = screen(await press("cl:v:alice"))
    chk("с точками входа — в карточке «Вход: напрямую» и кнопка «📍 Вход»",
        "Вход: напрямую" in text and ("📍 Вход", "cl:ent:alice") in buttons, [text, buttons])
    text, buttons = screen(await press("cl:ent:alice"))
    chk("выбор входа клиента: напрямую отмечено, вход — кнопкой с номером",
        ("🔘 Напрямую", "cl:ents:0|alice") in buttons and ("⚪️ Каскад NL", "cl:ents:1|alice") in buttons
        and "203.0.113.5:443" in text, [text, buttons])
    text, buttons = screen(await press("cl:ents:1|alice"))
    chk("вход клиента сменён: новый Endpoint и кнопка «Конфиг и QR»",
        "alice" in text and "Каскад NL" in text and "Endpoint: <code>203.0.113.5:443</code>" in text
        and ("📄 Конфиг и QR", "cl:conf:alice") in buttons, [text, buttons])
    text, buttons = screen(await press("cl:v:alice"))
    chk("в карточке — вход и его адрес", "Вход: «Каскад NL» — <code>203.0.113.5:443</code>" in text, text)
    await press("ent")
    text, buttons = screen(await press("ent:e:1"))
    chk("карточка входа: адрес, клиентов 1, действия",
        "203.0.113.5:443" in text and "Клиентов: 1" in text and ("🩺 Проверить", "ent:chk:1") in buttons
        and ("⭐ Для новых", "ent:def:1") in buttons and ("👥 Всех сюда", "ent:all:1") in buttons
        and ("🗑 Удалить", "ent:del:1") in buttons, [text, buttons])
    text, buttons = screen(await press("ent:def:1"))
    chk("«Для новых» — отмечен, кнопка пропала", "⭐ да" in text and not any(d == "ent:def:1" for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("ent:e:0"))
    chk("«напрямую»: без проверки, адреса и удаления", not any(d.startswith(("ent:chk:", "ent:del:", "ent:addr:")) for _, d in buttons)
        and ("⭐ Для новых", "ent:def:0") in buttons, buttons)
    await press("ent:def:0")
    # Выбрать клиентов: отметка, «Всех», «Выдать», конфиги в чат
    text, buttons = screen(await press("ent:pick:1"))
    chk("выбор клиентов: alice уже на входе (📍), никто не отмечен",
        "Никто не отмечен" in text and any(t == "⬜️ alice 📍" and d == "ent:t:1|0|alice" for t, d in buttons)
        and ("☑️ Всех", "ent:pa:1|0|all") in buttons, [text, buttons])
    text, buttons = screen(await press("ent:t:1|0|bob"))
    chk("отметка клиента", "Отмечено: 1" in text and ("✅ Выдать: 1", "ent:go:1") in buttons, [text, buttons])
    text, buttons = screen(await press("ent:go:1"))
    chk("выдача — с подтверждением и адресом", ("✅ Выдать", btn(buttons, "ent:gook:")) in buttons and "203.0.113.5:443" in text, [text, buttons])
    text, buttons = screen(await press(btn(buttons, "ent:gook:")))
    chk("выдано: кому, Endpoint, «Конфиги» в чат", "✅" in text and "bob" in text and ("📨 Конфиги: 1", "ent:send") in buttons,
        [text, buttons])
    sent = await press("ent:send")
    chk("конфиги выбранных — в чат файлами", any(n == "SendDocument" and m.document.filename == "bob_awg2.conf" for n, m in sent),
        [n for n, _ in sent])
    text, _ = screen(await press("ent"))
    chk("на входе теперь двое", "клиентов 2" in text, text)
    # Новый адрес проверку не проходит — выдача заперта
    await press("ent:addr:1")
    text, buttons = screen(await say("198.51.100.9:8443"))
    chk("новый адрес не доходит — предупреждение", "✅" in text and "не дошли" in text, text)
    await press("ent")
    text, buttons = screen(await press("ent:e:1"))
    chk("запертый вход: итог проверки и 🔒 на выдаче",
        "❌" in text and "🔒" in text and ("🔒 Выбрать", "ent:lock:1") in buttons and ("🔒 Всех сюда", "ent:lock:1") in buttons,
        [text, buttons])
    sent = await press("ent:lock:1")
    chk("🔒 — объяснение во всплывающем окне", any("не прошёл проверку" in a for a in alerts(sent)), alerts(sent))
    sent = await press("ent:pick:1")
    chk("выбор клиентов на запертом входе не открывается", any("не прошёл проверку" in a for a in alerts(sent)), alerts(sent))
    await press("cl:ents:0|alice")
    text, buttons = screen(await press("cl:ent:alice"))
    chk("в карточке клиента запертый вход — 🔒, нажатие объясняет",
        ("🔒 Каскад NL", "cl:entl") in buttons and "❌" in text, [text, buttons])
    sent = await press("cl:entl")
    chk("🔒 в карточке — окно с причиной", any("не прошёл проверку" in a for a in alerts(sent)), alerts(sent))
    await press("ent")
    text, buttons = screen(await press("ent:del:1"))
    chk("удаление входа с клиентами — с подтверждением и предупреждением",
        ("🗑 Удалить", btn(buttons, "ent:delok:")) in buttons and "клиенты (1) перейдут" in text, [text, buttons])
    text, buttons = screen(await press(btn(buttons, "ent:delok:")))
    chk("вход удалён", "✅" in text and "удалена" in text, text)
    text, buttons = screen(await press("cl:v:alice"))
    chk("после удаления последнего входа в карточке снова нет «Вход»", "Вход:" not in text, text)
    with open(os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")) as f:
        conf = f.read()
    chk("в awg0.conf не осталось меток входа", "AWG_ENTRY" not in conf and "entry=" not in conf, conf[:300])
    no_hourglass("точки входа")

    print("IPv6 сервера — точкой входа")
    text, buttons = screen(await press("ent"))
    chk("у сервера есть IPv6 — в «Точках входа» адрес и кнопка «🌐 IPv6 сервера»",
        "2a01:4f8:c0c:1234::1" in text and ("🌐 IPv6 сервера", "ent:v6") in buttons, [text, buttons])
    text, buttons = screen(await press("ent:v6"))
    chk("IPv6 сервера добавлен: вход «IPv6» на [IPv6]:порт AWG, проверка пройдена",
        "✅" in text and "[2a01:4f8:c0c:1234::1]:51820" in text and "Вход работает" in text and ("◀️ Назад", "ent") in buttons,
        [text, buttons])
    text, buttons = screen(await press("ent"))
    v6 = [d for t, d in buttons if t.endswith("IPv6") and d.startswith("ent:e:")]
    chk("после добавления — вход в списке, кнопки «🌐» нет", v6 and not any(d == "ent:v6" for _, d in buttons), [text, buttons])
    idx = v6[0].rsplit(":", 1)[-1] if v6 else "1"
    _, buttons = screen(await press(f"ent:del:{idx}"))
    text, _ = screen(await press(btn(buttons, "ent:delok:")))
    with open(os.path.join(ROOT, "etc/amnezia/amneziawg/awg0.conf")) as f:
        conf = f.read()
    chk("вход IPv6 удаляется, меток не осталось", "удалена" in text and "AWG_ENTRY" not in conf, [text, conf[:200]])
    no_hourglass("IPv6 сервера")

    print("WARP: кнопки из уведомлений")
    started, real_job_w = [], botapi.job_start

    async def warp_job(*args, **kw):
        started.append(args)
        return botapi.Result(False, error="тест: задачу не запускаем")
    botapi.job_start = warp_job
    await press("warp:restart")
    chk("«Перезапустить WARP» — задача awg2 warp restart", ("warp", "restart") in started, started)
    botapi.job_start = real_job_w
    health_calls = []

    async def warp_health_call(*args, **kw):
        if args[:2] == ("warp", "health"):
            health_calls.append(args)
            return botapi.Result(True)
        return await real_call_(*args, **kw)
    botapi.call = warp_health_call
    await press("warp:health:on")
    chk("«Включить health-check» — awg2 warp health on", ("warp", "health", "on") in health_calls, health_calls)
    botapi.call = real_call_

    print("Перенос из Amnezia")
    AMZ = {"container": "amnezia-awg2", "running": True, "migrated": False, "proto": "3.1", "port": 51888,
           "net": "10.8.1.0/24", "clients": [{"name": "Petr", "orig": "Пётр <b>", "ip": "10.8.1.1"},
                                             {"name": "cat", "orig": "cat", "ip": "10.8.1.2"}],
           "errors": [], "warnings": ["не переносится: PostUp"], "blockers": []}
    amz_calls, amz_jobs = [], []
    real_job_ = botapi.job_start

    async def amz_call(*args, **kw):
        if args[:1] != ("amnezia",):
            return await real_call_(*args, **kw)
        amz_calls.append(args[1:])
        if args[1] in ("status", "scan"):
            return botapi.Result(True, data=json.loads(json.dumps(AMZ)))
        return botapi.Result(True, log="Контейнер amnezia-awg2 удалён")

    async def amz_job(*args, **kw):
        amz_jobs.append(args)
        return botapi.Result(False, error="тест: задачу не запускаем")
    botapi.call = amz_call
    botapi.job_start = amz_job
    text, buttons = screen(await press("srv"))
    chk("в «Сервере» — кнопка переноса, когда найден контейнер", ("🐳 Перенос из Amnezia", "amz") in buttons, buttons)
    text, buttons = screen(await press("amz"))
    chk("экран переноса: протокол, порт, клиенты с исходными именами (экранированы), предупреждения",
        "AWG 3.1 · порт 51888/udp" in text and "Petr ← Пётр &lt;b&gt;" in text and "cat ←" not in text
        and "⚠️ не переносится: PostUp" in text and "Клиентов: 2" in text, text)
    chk("кнопки: перенести, обновить, назад", ("🚚 Перенести", "amz:go") in buttons and ("◀️ Назад", "srv") in buttons, buttons)
    text, buttons = screen(await press("amz:go"))
    chk("перенос — с вопросом: контейнер остановится, вернётся сам при ошибке", "остановлен (не удалён)" in text
        and "вернётся автоматически" in text and ("🚚 Перенести", "amz:gook") in buttons, text)
    await press("amz:gook")
    chk("перенос — задачей awg2 amnezia migrate", ("amnezia", "migrate") in amz_jobs, amz_jobs)
    AMZ["blockers"] = ["components"]
    text, buttons = screen(await press("amz"))
    chk("нет компонентов — причина и кнопка установки вместо «Перенести»", "Сначала установи компоненты" in text
        and ("📦 Компоненты", "srv:install") in buttons and not any(d == "amz:go" for _, d in buttons), buttons)
    AMZ.update(migrated=True)
    text, buttons = screen(await press("amz"))
    chk("после переноса: вернуть или удалить контейнер", "Перенос сделан" in text and ("↩️ Вернуть Amnezia", "amz:rev") in buttons
        and ("🗑 Удалить контейнер", "amz:rm") in buttons, buttons)
    await press("amz:revok")
    chk("возврат — задачей amnezia revert", ("amnezia", "revert") in amz_jobs, amz_jobs)
    text, _ = screen(await press("amz:rmok"))
    chk("удаление контейнера — awg2 amnezia remove", ("remove",) in amz_calls and "удалён" in text, [amz_calls[-2:], text])
    AMZ.clear()
    AMZ.update(container="", migrated=False)
    text, buttons = screen(await press("srv"))
    chk("контейнера нет — кнопки переноса нет", not any(d == "amz" for _, d in buttons), buttons)
    botapi.job_start = real_job_

    async def imp_call(*args, **kw):
        r = await real_call_(*args, **kw)
        if args[:2] == ("clients", "list") and r.ok and isinstance(r.data, list):
            for c in r.data:
                if c.get("name") == "alice":
                    c["amnezia"] = "Алиса"
        if args[:2] == ("client", "reissue"):
            amz_calls.append(args)
            return botapi.Result(False, error="тест: перевыпуск")
        return r
    botapi.call = imp_call
    text, buttons = screen(await press("cl:v:alice"))
    chk("карточка перенесённого: пометка и исходное имя, «Перевыпустить» вместо конфига, ссылки и мимикрии",
        "Перенесён из Amnezia («Алиса»)" in text and ("🔁 Перевыпустить конфиг", "cl:rei:alice") in buttons
        and not any(d in ("cl:conf:alice", "cl:shr:alice", "cl:mim:alice") for _, d in buttons), [text, buttons])
    text, buttons = screen(await press("cl:rei:alice"))
    chk("перевыпуск — с вопросом: прежний конфиг перестанет подключаться", "перестанет" in text
        and ("🔁 Перевыпустить", "cl:reiok:alice") in buttons, text)
    text, _ = screen(await press("cl:reiok:alice"))
    chk("перевыпуск — awg2 client reissue, ошибка — экраном", ("client", "reissue", "alice") in amz_calls
        and "тест: перевыпуск" in text, text)
    text, _ = screen(await press("cl:shr:alice"))
    chk("ссылку на 5 минут перенесённому не создать — карточка", "Перенесён из Amnezia" in text, text)
    no_hourglass("перенос из Amnezia")
    botapi.call = real_call_

    print("Устаревшие экраны, повторы и память бота")
    from awgbot import monitor as mon, sentlog as slog
    world = {}              # начало команды awg2 → ответ (данные, Result или функция)
    calls, started_j = [], []
    real_c, real_js_, real_jst = botapi.call, botapi.job_start, botapi.job_status
    real_mr, real_poll = SESSION.make_request, jobs.POLL
    fail_net = {"on": None}         # какую ошибку отдаёт Telegram на отправку

    async def w_call(*args, stdin=None, **kw):
        a = tuple(str(x) for x in args)
        calls.append((a, stdin))
        for i in range(len(a), 0, -1):
            if a[:i] in world:
                v = world[a[:i]]
                v = v(*a) if callable(v) else v
                return v if isinstance(v, botapi.Result) else botapi.Result(True, 0, data=json.loads(json.dumps(v)))
        return botapi.Result(True, 0, data={})

    async def w_job(*args, stdin=None):
        started_j.append((args, stdin))
        return botapi.Result(False, 1, error="тест: задача не запускается")

    async def w_request(bot, method, timeout=None):
        if fail_net["on"] and type(method).__name__ in ("SendMessage", "SendDocument"):
            raise fail_net["on"](method)
        return await real_mr(bot, method, timeout)

    def no_net(method):                     # так падает SOCKS-прокси: aiogram его ошибку не оборачивает
        return ConnectionError("proxy")

    def did(*head):
        return [a for a, _ in calls if a[:len(head)] == head]

    def stale(sent):
        return any("устарел" in a for a in alerts(sent))

    def said_(mark):
        return [m.text or "" for n, m in SESSION.sent[mark:] if n == "SendMessage" and m.chat_id == OWNER.id]

    def reset():
        world.clear()
        calls.clear()
        started_j.clear()
        fail_net["on"] = None

    async def fsm_data():
        return await DP.storage.get_data(key=StorageKey(bot_id=BOT.id, chat_id=OWNER.id, user_id=OWNER.id))

    def peer(name, hs=0, **kw):
        return {"name": name, "ip": "10.0.0.9", "handshake": hs, "pub": name.upper() + "=", "blocked": False, **kw}

    async def t_confirm_clients():
        reset()
        world[("clients", "list")] = [peer("aa"), peer("bb")]
        world[("clients", "del")] = ["aa"]
        await press("cl:dsel")
        await press("cl:ds:0|aa")
        _, b1 = screen(await press("cl:dsgo"))
        await press("cl:dsel")
        await press("cl:ds:0|bb")
        _, b2 = screen(await press("cl:dsgo"))
        sent = await press(btn(b1, "cl:dsok"))
        chk("старое «Да, удалить» (отмечены уже другие) — «экран устарел», никто не удалён",
            stale(sent) and not did("clients", "del"), [alerts(sent), did("clients", "del")])
        await press(btn(b2, "cl:dsok"))
        chk("свежее «Да, удалить» удаляет показанных", did("clients", "del") == [("clients", "del", "bb")], did("clients", "del"))
        sent = await press(btn(b2, "cl:dsok"))
        chk("второе нажатие того же «Да» — ничего не делает", stale(sent) and len(did("clients", "del")) == 1, alerts(sent))

    async def t_confirm_backup():
        reset()
        world[("backup", "list")] = [{"path": f"/root/awg_backup/{x}.tar.gz", "at": 1, "size": 1} for x in ("one", "two")]
        world[("backup", "inspect")] = {"wgobf": True, "tunnels": True}
        await press("bk:list")
        _, b1 = screen(await press("bk:rs:0"))
        _, b2 = screen(await press("bk:rs:1"))
        sent = await press(btn(b1, "bk:go"))
        chk("«Восстановить» на старом экране не восстанавливает другой бэкап", stale(sent) and not started_j,
            [alerts(sent), started_j])
        _, b3 = screen(await press(btn(b2, "bk:opt")))
        await press(btn(b3, "bk:go"))
        chk("«Восстановить» на свежем экране — его бэкап и отметки",
            [j[0] for j in started_j] == [("backup", "restore", "/root/awg_backup/two.tar.gz", "tunnels")], started_j)

    async def t_confirm_other():
        reset()
        world[("xray", "status")] = {"installed": True, "up": True, "tags": ["de", "nl"]}
        await press("xr:del")
        _, b1 = screen(await press("xr:delq:0"))
        _, b2 = screen(await press("xr:delq:1"))
        sent = await press(btn(b1, "xr:delok:"))
        chk("старое «Удалить» выхода Xray — «экран устарел»", stale(sent) and not did("xray", "del"), [alerts(sent), calls[-4:]])
        _, b2 = screen(await press("xr:delq:1"))
        # Список выходов тем временем сменился — удаляется тот, что назван в вопросе
        world[("xray", "status")] = {"installed": True, "up": True, "tags": ["nl", "de"]}
        await ui.remember(DP.fsm.get_context(BOT, OWNER.id, OWNER.id), "xtags", ["nl", "de"])
        await press(btn(b2, "xr:delok:"))
        await until(lambda: did("xray", "del"), 1)
        chk("удаляется выход, названный в вопросе", did("xray", "del") == [("xray", "del", "nl")], did("xray", "del"))
        for data in ("ent:delok:1", "ent:gook:1", "ent:allok:1", "srv:pok", "srv:epgo:all", "mod:tagok:0", "mod:rbok:0",
                     "xr:delok:0", "bk:go", "cl:dsok", "botm:pforce", "del:allok", "del:allgo"):
            calls.clear()
            await DP.fsm.get_context(BOT, OWNER.id, OWNER.id).update_data({
                "list:entry": ["", "cas"], "list:tags": ["v1"], "list:modbk": ["/x"], "list:xtags": ["de"], "ent_sel": ["aa"],
                "params": {"Jc": "9"}, "endpoint": "ip", "del_sel": ["aa"], "proxy_pending": "http://x:1",
                "restore": {"path": "/b", "has_wgobf": False, "has_tunnels": False}})
            sent = await press(data)
            wrote = [a for a, _ in calls if a[1:2] in (("del",), ("all",), ("clients",), ("endpoint",)) or "set" in a]
            chk(f"кнопка прежней версии «{data}» — «экран устарел», без действия", stale(sent) and not wrote and not started_j,
                [alerts(sent), wrote, started_j])
        await DP.fsm.get_context(BOT, OWNER.id, OWNER.id).set_data({})
        _, b1 = screen(await press("del:all"))
        _, b2 = screen(await press(btn(b1, "del:opt:bot")))
        _, b3 = screen(await press(btn(b2, "del:allgo")))
        await press("del:all")                  # открыли заново — отметок нет, а старый вопрос ещё в чате
        await press(btn(b3, "del:allok"))
        chk("«Удалить всё»: удаляется то, что было отмечено на этом экране",
            [j[0] for j in started_j] == [("uninstall", "bot")], started_j)

    def xs_world():
        def st(i, names):
            return {"set": True, "site": f"s{i}", "count": 2, "app": "auto", "every": 6, "filter": "", "servers": [
                {"tag": f"{i}_{n}", "name": n, "skip": n == "c"} for n in names]}
        world.update({("xray", "sub", "1", "status"): st(1, "abc"), ("xray", "sub", "2", "status"): st(2, "xy"),
                      ("xray", "sub", "list"): {"next": 3, "subs": [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]}})

    async def t_xs_id():
        reset()
        xs_world()
        await press("xs:o:1")
        _, b1 = screen(await press(btn(screen(SESSION.sent)[1], "xs:off")))
        await press("xs:o:2")
        await press(btn(b1, "xs:offok"))
        chk("«Убрать» первой подписки, пока открыта вторая, — убирает первую",
            [j[0] for j in started_j] == [("xray", "sub", "1", "off")], started_j)
        started_j.clear()
        _, b2 = screen(await press("xs:o:2"))
        await DP.fsm.get_context(BOT, OWNER.id, OWNER.id).set_data({})        # бот перезапустился
        await press(btn(b2, "xs:upd"))
        chk("после перезапуска бота кнопка второй подписки — всё ещё про вторую",
            [j[0] for j in started_j] == [("xray", "sub", "2", "update")], started_j)
        started_j.clear()
        sent = await press("xs:offok")
        chk("«Убрать» от прежней версии бота (без номера) — «экран устарел», а не подписка №1",
            stale(sent) and not started_j, [alerts(sent), started_j])
        await press(btn(screen(await press("xs:o:2"))[1], "xs:nm"))
        await say("Имя")
        chk("название уходит подписке, чей вопрос", did("xray", "sub", "2", "name") == [("xray", "sub", "2", "name", "Имя")],
            did("xray", "sub", "2", "name"))

    async def t_xs_skip():
        reset()
        xs_world()
        _, b = screen(await press(btn(screen(await press("xs:o:1"))[1], "xs:srv")))
        _, b = screen(await press(btn(b, "xs:sk")))                 # сняли «a»
        await DP.fsm.get_context(BOT, OWNER.id, OWNER.id).set_data({})
        sent = await press(btn(b, "xs:ska"))
        chk("«Применить» после перезапуска бота не затирает исключения — экран заново", not started_j
            and any("устарел" in a for a in alerts(sent)), [started_j, alerts(sent)])
        _, b = screen(sent)
        _, b = screen(await press(btn(b, "xs:sk")))
        await press(btn(b, "xs:ska"))
        chk("«Применить» — снятый сервер и прежнее исключение", started_j and started_j[0][0] == ("xray", "sub", "1", "skip")
            and sorted(started_j[0][1].split()) == ["1_a", "1_c"], started_j)
        # Выбор первой подписки не достаётся второй
        started_j.clear()
        _, b1 = screen(await press(btn(screen(await press("xs:o:1"))[1], "xs:srv")))
        _, b2 = screen(await press(btn(screen(await press("xs:o:2"))[1], "xs:srv")))
        sent = await press(btn(b1, "xs:ska"))
        chk("«Применить» первой подписки с выбором второй — не уходит", not started_j and alerts(sent), [started_j, alerts(sent)])

    async def t_route_tag():
        reset()
        world[("clients", "list")] = [peer("aa")]
        world[("tunnels", "status")] = {"xray": "up"}
        world[("xray", "status")] = {"up": True, "tags": ["de", "nl"], "main": "de", "per_client": True}
        _, b = screen(await press("cl:tun:aa"))
        world[("xray", "status")] = {"up": True, "tags": ["fr", "de", "nl"], "main": "de", "per_client": True}
        await press(dict(b)["⚪️ nl"])
        chk("список выходов сменился — клиенту закрепляется выход с кнопки", did("xray", "client") == [("xray", "client", "aa", "nl")],
            did("xray", "client"))
        calls.clear()
        sent = await press("cl:rt:xray|aa|x1")
        chk("кнопка маршрута с номером (прежняя версия) — просьба выбрать заново", alerts(sent)
            and "заново" in alerts(sent)[0] and not did("xray", "client"), [alerts(sent), did("xray", "client")])
        world[("clients", "list")] = [peer("aa", xray_out="a<b")]
        world[("xray", "status")] = {"up": True, "tags": ["de", "a<b"], "main": "de", "per_client": True}
        text, _ = screen(await press("cl:v:aa"))
        chk("имя выхода Xray в карточке экранировано", "a&lt;b" in text and "a<b" not in text, text)

    async def t_backup_retry():
        reset()
        made = os.path.join(TMP, "auto-retry.tar.gz")
        with open(made, "wb") as f:
            f.write(b"x" * 10)
        world[("backup", "create")] = {"path": made}
        real_pack = botapi.pack_backup

        async def pack(path):
            return botapi.Packed(b"x" * 10, os.path.basename(path), False)
        botapi.pack_backup = pack
        al.set_backup(mode="day")
        try:
            store.save(al.BACKUP_STATE, {})
            fail_net["on"] = no_net
            r1 = await al.backup_due(BOT)
            store.save(al.BACKUP_STATE, {**store.load(al.BACKUP_STATE), "retry_at": 1})
            r2 = await al.backup_due(BOT)
            store.save(al.BACKUP_STATE, {**store.load(al.BACKUP_STATE), "retry_at": 1})
            fail_net["on"] = None
            mark = len(SESSION.sent)
            r3 = await al.backup_due(BOT)
            st = store.load(al.BACKUP_STATE)
            chk("автобэкап не дошёл — повторы шлют тот же архив, новых не создают (ротация не вытесняет копии)",
                [r1, r2, r3] == ["fail", "fail", "done"] and len(did("backup", "create")) == 1 and docs(SESSION.sent[mark:])
                and st.get("ok") and "made" not in st, [r1, r2, r3, did("backup", "create"), st])
            # Кнопка: архив делается в фоне, другие нажатия не ждут
            gate = asyncio.Event()

            async def slow(bot, force=False):
                await gate.wait()
                return "done"
            real_due, al.backup_due = al.backup_due, slow
            try:
                done_now = True
                try:
                    await asyncio.wait_for(press("abk:now"), 1)
                except asyncio.TimeoutError:
                    done_now = False
                chk("«Сделать сейчас» не держит обработчик", done_now)
            finally:
                gate.set()
                al.backup_due = real_due
                await wait_jobs(5)
        finally:
            botapi.pack_backup = real_pack
            al.set_backup(mode="off")

    async def t_alert_lost():
        reset()
        status = {"host": "vm1", "server": {"exists": True, "up": False}, "update": "v9.9.9"}
        world[("status",)] = lambda *a: status
        st = {"boot": al._read(al.BOOT_ID), "support": 1, "disk": True}
        fail_net["on"] = no_net
        for _ in range(3):
            await al.tick(BOT, st)
        chk("Telegram недоступен — ни сбой awg0, ни новая версия не считаются сообщёнными",
            not st.get("down_sent") and st.get("update") != "v9.9.9", st)
        fail_net["on"] = None
        mark = len(SESSION.sent)
        await al.tick(BOT, st)
        chk("связь вернулась — 🔴 и новая версия доходят, один раз", sum("awg0 не работает" in t for t in said_(mark)) == 1
            and any("v9.9.9" in t for t in said_(mark)) and st.get("down_sent") is True and st.get("update") == "v9.9.9",
            [said_(mark), st])
        status["server"]["up"] = True
        fail_net["on"] = no_net
        await al.tick(BOT, st)
        fail_net["on"] = None
        mark = len(SESSION.sent)
        await al.tick(BOT, st)
        chk("«снова работает» не дошло — повторяется", any("снова работает" in t for t in said_(mark))
            and "down_sent" not in st and "down_back" not in st, [said_(mark), st])
        # Сбой начался и кончился, пока Telegram молчал
        status["server"]["up"] = False
        fail_net["on"] = no_net
        await al.tick(BOT, st)
        await al.tick(BOT, st)
        fail_net["on"] = None
        status["server"]["up"] = True
        mark = len(SESSION.sent)
        await al.tick(BOT, st)
        chk("о сбое сообщить не вышло — «снова работает» говорит и об этом",
            any("снова работает" in t and "не дошло" in t for t in said_(mark)) and "down_lost" not in st, [said_(mark), st])

        # Проба не ответила — это не «снова работает»
        for kind, probe in (("warp", ("warp", "probe")), ("xray", ("xray", "probe"))):
            for unknown in (botapi.Result(False, 124, error="время вышло"), {"up": False}):
                reset()
                status = {"host": "vm1", "server": {"exists": False}, "tunnels": {kind: "up"}}
                world[("status",)] = lambda *a: status
                world[probe] = unknown
                st = {"boot": al._read(al.BOOT_ID), "support": 1, "disk": True, f"{kind}_down": 2,
                      f"{kind}_since": int(time.time()) - 600, f"{kind}_sent": True}
                mark = len(SESSION.sent)
                await al.tick(BOT, st)
                quiet = not any("снова работает" in t for t in said_(mark)) and st.get(f"{kind}_sent")
                world[probe] = {"up": True, "ok": True}
                mark = len(SESSION.sent)
                await al.tick(BOT, st)
                await al.tick(BOT, st)          # Xray: «снова работает» — после двух удачных
                chk(f"{kind}: проба без ответа — молчит, «снова работает» только по ответу", quiet
                    and any("снова работает" in t for t in said_(mark)) and f"{kind}_sent" not in st, [quiet, said_(mark), st])

        # Новый год: не дошло — не помечен
        reset()
        ny = store.STATE_DIR / "newyear.json"
        saved_ny = store.load(ny)
        jan1 = datetime.datetime(datetime.datetime.now().year + 1, 1, 1, 0, 1, tzinfo=al.user_zone(OWNER.id)).timestamp()
        fail_net["on"] = no_net
        wait_ny = await al.newyear_tick(BOT, jan1)
        fail_net["on"] = None
        mark = len(SESSION.sent)
        await al.newyear_tick(BOT, jan1 + 300)
        chk("поздравление не дошло — повтор через несколько минут", wait_ny <= 300 and len(said_(mark)) == 1, [wait_ny, said_(mark)])
        if saved_ny:
            store.save(ny, saved_ny)

    async def t_monitor():
        reset()
        now = int(time.time())
        rows = [peer("mm", now - 10)]
        world[("clients", "list")] = lambda *a: rows
        world[("server", "info")] = {"exists": True, "up": True}
        world[("wgobf", "clients")] = []
        store.set_note("mm", "#ping")
        state = {}
        await mon.tick(BOT, state, True)
        rows[0]["handshake"] = now - 3600
        fail_net["on"] = no_net
        await mon.tick(BOT, state, True)
        fail_net["on"] = None
        mark = len(SESSION.sent)
        await mon.tick(BOT, state, True)
        chk("🔴 об офлайне не дошло — повторяется", sum("Клиент офлайн" in t for t in said_(mark)) == 1, said_(mark))
        # Переименовали: заметка ещё под старым именем — проход монитора её не удаляет
        rows[0]["name"] = "mm2"
        await mon.tick(BOT, state, True)
        chk("заметка переименованного клиента переживает проход монитора", store.note("mm") == "#ping", store.notes())
        store.set_note("mm2", "#ping")
        state["mm"] = {"since": now - 3600, "notified": True, "pub": "MM="}
        state.pop("mm2", None)
        mark = len(SESSION.sent)
        await mon.tick(BOT, state, True)
        chk("переименованный офлайн-клиент — без второго 🔴", not said_(mark) and set(state) == {"mm2"}, [said_(mark), state])
        # Перезапуск awg0: рукопожатие обнулилось
        rows[0]["handshake"] = now - 5
        fail_net["on"] = no_net
        await mon.tick(BOT, state, True)
        fail_net["on"] = None
        mark = len(SESSION.sent)
        await mon.tick(BOT, state, False)
        chk("🟢 не дошло — повторяется, и после перезапуска бота тоже",
            any("снова онлайн" in t for t in said_(mark)) and not state, [said_(mark), state])
        rows[0]["handshake"] = 0
        mark = len(SESSION.sent)
        await mon.tick(BOT, state, True)
        quiet = not said_(mark)
        real_time = mon.time.time
        mon.time.time = lambda: real_time() + mon.OFFLINE_AFTER + 60
        try:
            await mon.tick(BOT, state, True)
        finally:
            mon.time.time = real_time
        chk("после перезапуска awg0 клиент не вернулся — сперва ждём, потом 🔴",
            quiet and any("Клиент офлайн" in t for t in said_(mark)), [quiet, said_(mark), state])
        store.set_note("mm", "")
        store.set_note("mm2", "")

    async def t_jobs():
        reset()
        jid = "20261222-000000-aaaa"
        status_ = {"state": "running", "offset": 1, "log": "x\n"}

        async def ok_job(*args, stdin=None):
            started_j.append((args, stdin))
            return botapi.Result(True, 0, data={"id": jid})

        async def job_st(job_id, offset=0):
            return botapi.Result(True, 0, data=dict(status_))
        botapi.job_start, botapi.job_status, jobs.POLL = ok_job, job_st, 0.05
        try:
            await press("mod:tools")
            sent = await press("mod:tools")
            chk("вторая такая же задача, пока первая идёт, не запускается", len(started_j) == 1
                and any("уже идёт" in a for a in alerts(sent)), [started_j, alerts(sent)])
            status_.update(state="done", ok=True, rc=0)
            await wait_jobs(10)
            await press("mod:tools")
            await wait_jobs(10)
            chk("задача кончилась — запускается снова", len(started_j) == 2, started_j)
            # Сеть пропала сразу после запуска — за задачей всё равно следят
            status_.update(state="running")
            down = {"on": True}

            async def edit_fails(bot, method, timeout=None):
                if down["on"] and type(method).__name__ in ("SendMessage", "EditMessageText"):
                    raise ConnectionError("нет сети")
                return await real_mr(bot, method, timeout)
            SESSION.make_request = edit_fails
            await press("mod:tools")
            kept = jid in store.jobs()
            down["on"] = False
            status_.update(state="done")
            mark = len(SESSION.sent)
            await wait_jobs(15)
            chk("экран задачи не показался — задача записана, итог всё равно приходит", kept and any(
                (getattr(m, "text", None) or "").startswith("✅") for _, m in SESSION.sent[mark:]), [kept, SESSION.sent[mark:]])
        finally:
            botapi.job_start, botapi.job_status, jobs.POLL = w_job, real_jst, real_poll
            SESSION.make_request = w_request
            store.job_done(jid)

    async def t_messages():
        reset()
        world[("clients", "list")] = [peer("aa")]
        world[("client", "reissue")] = {}
        # awg2 перевыпускал дольше, чем Telegram ждёт ответа на нажатие
        world[("client", "config")] = {}
        sent_cfg = []

        async def late(bot, method, timeout=None):
            if type(method).__name__ == "AnswerCallbackQuery":
                raise TelegramBadRequest(method=method, message="Bad Request: query is too old and response timeout "
                                                                "expired or query ID is invalid")
            return await real_mr(bot, method, timeout)

        async def fake_send(bot, chat_id, name):
            sent_cfg.append(name)
        real_send, clmod_.send_config = clmod_.send_config, fake_send
        SESSION.make_request = late
        try:
            await press("cl:reiok:aa")
        finally:
            clmod_.send_config = real_send
            SESSION.make_request = w_request
        chk("ответ на нажатие опоздал — новый конфиг всё равно отправлен", sent_cfg == ["aa"], sent_cfg)
        # Уведомление, ставшее экраном, чистка чата не трогает
        await press("main")
        mid = SESSION.screen_id()
        slog.note(OWNER.id, Message(message_id=mid, date=datetime.datetime.now(), chat=Chat(id=OWNER.id, type="private")),
                  "alert", BOT)
        noted = any(e[1:3] == (OWNER.id, mid) for e in slog.read())
        await press("cl")
        chk("экран на месте уведомления — вычеркнут из журнала чистки",
            noted and not any(e[1:3] == (OWNER.id, mid) for e in slog.read()), [noted, slog.read()])
        # Архив конфигов на сервере не остаётся
        arc = os.path.join(TMP, "awg_clients_x.zip")
        with open(arc, "wb") as f:
            f.write(b"zip")
        world[("clients", "export")] = {"file": arc}
        sent = await press("cl:export")
        chk("архив всех конфигов отправлен и удалён с сервера", docs(sent) and not os.path.exists(arc), [n for n, _ in sent])
        # awg2 не ответил — это не «клиента нет»
        world[("clients", "list")] = botapi.Result(False, 124, error="время вышло")
        text, buttons = screen(await press("cl:v:aa"))
        chk("список клиентов не получен — так и сказано, с «Повторить»", "не получен" in text
            and "cl:v:aa" in [d for _, d in buttons], [text, buttons])
        # Бот перезапустился, пока ждал пароль
        world[("backup", "key")] = {"set": False}
        await press("bkp:set")
        ctx = DP.fsm.get_context(BOT, OWNER.id, OWNER.id)
        await ctx.clear()
        text, _ = screen(await say("my-secret-pass"))
        chk("пароль, присланный после перезапуска бота, удалён и не принят", LAST_SAID[0] in SESSION.deleted
            and "перезапускался" in text, text)
        await say("просто текст")
        chk("следующее сообщение — уже обычное", LAST_SAID[0] not in SESSION.deleted)
        await press("bkp:set")
        await press("main")
        await say("ещё текст")
        chk("ввод отменён кнопкой — сообщения не удаляются", LAST_SAID[0] not in SESSION.deleted)

    from awgbot.sections import clients as clmod_
    botapi.call, botapi.job_start, SESSION.make_request = w_call, w_job, w_request
    botapi._cache.clear()
    hint_, bst_ = store.setting("route_hint"), store.load(al.BACKUP_STATE)
    try:
        for fn in (t_confirm_clients, t_confirm_backup, t_confirm_other, t_xs_id, t_xs_skip, t_route_tag, t_backup_retry,
                   t_alert_lost, t_monitor, t_jobs, t_messages):
            try:
                await fn()
            except Exception as e:                              # noqa: BLE001
                chk(f"{fn.__name__} дошёл до конца", False, repr(e))
    finally:
        fail_net["on"] = None
        botapi.call, botapi.job_start, SESSION.make_request = real_c, real_js_, real_mr
        botapi._cache.clear()
        store.set_setting("route_hint", hint_)
        store.save(al.BACKUP_STATE, bst_)

    print("Ширина экрана")
    short = ui.fit("<b>🛡 alice</b>", ui.kb(("📦 Комплект", "a"), ("🗑 Удалить", "b")))
    chk("короткий текст дополняется до ширины кнопок", short.startswith("<b>🛡 alice</b>")
        and ui.width(short.replace("<b>", "").replace("</b>", "")) >= 2 * (ui.width("📦 Комплект") + 4), short)
    long_text = "<b>Заголовок</b>\n" + "очень длинная строка текста экрана"
    chk("длинный текст не трогается", ui.fit(long_text, ui.kb(("📦 Комплект", "a"))) == long_text)

    print("Порт AWG и обфускатора")
    chk("ui.awg_port_ok: 443 и 1024-65535 — да; 80, 1023, 65536, мусор — нет",
        all(ui.awg_port_ok(v) for v in ("443", "1024", "51820", "65535"))
        and not any(ui.awg_port_ok(v) for v in ("80", "53", "1023", "0", "65536", "", "44x", "١٠٢٤", "000443000")))


# ══ часть: общее
asyncio.run(run())
asyncio.run(BOT.session.close())
summary()
