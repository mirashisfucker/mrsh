"""Проверяет, свободен ли юзернейм в Telegram (MTProto, Telethon),
и присылает уведомление через обычного бота, когда он освободится.

Секреты (переменные окружения):
  API_ID, API_HASH   - с https://my.telegram.org (для твинка)
  SESSION_STRING     - строка сессии из gen_session.py
  BOT_TOKEN          - токен бота от @BotFather
  CHAT_ID            - твой числовой ID (куда бот пришлёт уведомление)
Необязательно:
  TARGET_USERNAME    - какой юзернейм проверять (по умолчанию neuvilletteirl)
  TEST_NOTIFY=true   - только отправить тестовое сообщение и выйти
  AUTO_CLAIM=true    - автоматически занять юзернейм, когда он освободится
  TARGET_CHANNEL     - (для AUTO_CLAIM) твой канал: числовой ID или @юзернейм.
                       Если пусто, скрипт создаст новый канал
  NEW_CHANNEL_TITLE  - название нового канала (по умолчанию = юзернейм)
"""
import asyncio
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from telethon import TelegramClient, errors, utils
from telethon.sessions import StringSession
from telethon.tl import functions, types

USERNAME = os.environ.get("TARGET_USERNAME", "neuvilletteirl").strip().lstrip("@")


def log(msg):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now} UTC] {msg}", flush=True)


def need(name):
    value = os.environ.get(name, "").strip()
    if not value:
        log(f"ОШИБКА: не задан секрет {name}")
        sys.exit(1)
    return value


def error_kind(exc):
    """Определяет тип ошибки Telegram по имени класса и тексту (устойчиво к версиям Telethon)."""
    text = f"{type(exc).__name__} {getattr(exc, 'message', '')} {exc}"
    norm = re.sub(r"[^A-Z]", "", text.upper())
    if "USERNAMENOTOCCUPIED" in norm:
        return "not_occupied"
    if "USERNAMEOCCUPIED" in norm:
        return "occupied"
    if "USERNAMEPURCHASEAVAILABLE" in norm:
        return "fragment"
    if "USERNAMEINVALID" in norm:
        return "invalid"
    return "other"


def describe(res):
    try:
        if res.chats:
            return f"канал/группа «{getattr(res.chats[0], 'title', '?')}»"
        if res.users:
            return "бот" if getattr(res.users[0], "bot", False) else "пользователь"
    except Exception:
        pass
    return ""


async def check(client):
    """Возвращает (статус, пояснение). Статусы: free, taken, fragment, invalid."""
    # Шаг 1: пробуем найти владельца юзернейма.
    try:
        res = await client(functions.contacts.ResolveUsernameRequest(username=USERNAME))
        return "taken", describe(res)
    except errors.FloodWaitError:
        raise
    except errors.RPCError as e:
        kind = error_kind(e)
        if kind == "invalid":
            return "invalid", ""
        if kind != "not_occupied":
            raise

    # Шаг 2: владельца нет - проверяем, можно ли юзернейм реально занять.
    try:
        ok = await client(functions.account.CheckUsernameRequest(username=USERNAME))
    except errors.FloodWaitError:
        raise
    except errors.RPCError as e:
        kind = error_kind(e)
        if kind == "occupied":
            return "taken", "занят/зарезервирован"
        if kind == "fragment":
            return "fragment", ""
        if kind == "invalid":
            return "invalid", ""
        raise
    return ("free", "") if ok else ("taken", "недоступен для занятия")


async def find_channel(client, target):
    """Ищет канал по @юзернейму или числовому ID среди диалогов аккаунта."""
    if re.fullmatch(r"-?\d+", target):
        real_id, _ = utils.resolve_id(int(target))
        async for dialog in client.iter_dialogs():
            ent = dialog.entity
            if isinstance(ent, types.Channel) and ent.id == real_id:
                return ent
        raise ValueError(f"канал с ID {target} не найден среди диалогов аккаунта")
    return await client.get_entity(target.lstrip("@"))


async def claim(client):
    """Занимает юзернейм на указанном или новом канале. Возвращает (успех, описание)."""
    target = os.environ.get("TARGET_CHANNEL", "").strip()
    created = None
    try:
        if target:
            channel = await find_channel(client, target)
        else:
            title = os.environ.get("NEW_CHANNEL_TITLE", "").strip() or USERNAME
            res = await client(
                functions.channels.CreateChannelRequest(title=title, about="", broadcast=True)
            )
            channel = created = res.chats[0]
        await client(
            functions.channels.UpdateUsernameRequest(
                channel=utils.get_input_channel(channel), username=USERNAME
            )
        )
        return True, f"канал «{getattr(channel, 'title', '?')}»"
    except Exception as e:
        if created is not None:  # не оставляем пустой канал-сироту
            try:
                await client(
                    functions.channels.DeleteChannelRequest(
                        channel=utils.get_input_channel(created)
                    )
                )
            except Exception:
                pass
        return False, f"{type(e).__name__}: {e}"


def notify(text):
    """Отправляет сообщение через Bot API. True - если отправлено."""
    token = need("BOT_TOKEN")
    chat_id = need("CHAT_ID")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    ).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
            body = json.load(r)
        return body.get("ok") is True
    except Exception as e:
        log(f"ОШИБКА отправки уведомления: {type(e).__name__}: {e}")
        return False


async def main():
    if os.environ.get("TEST_NOTIFY", "").strip().lower() == "true":
        ok = notify(f"✅ Тест: бот-уведомитель для @{USERNAME} работает.")
        log("Тестовое сообщение отправлено" if ok else "Тестовое сообщение НЕ отправлено")
        return 0 if ok else 1

    try:
        api_id = int(need("API_ID"))
    except ValueError:
        log("ОШИБКА: API_ID должен быть числом")
        return 1
    api_hash = need("API_HASH")
    session = need("SESSION_STRING")
    need("BOT_TOKEN")
    need("CHAT_ID")

    claim_result = None
    client = TelegramClient(
        StringSession(session), api_id, api_hash,
        connection_retries=3, retry_delay=5, request_retries=3,
    )
    try:
        await client.connect()
        if not await client.is_user_authorized():
            log("ОШИБКА: сессия недействительна. Сгенерируй новую через gen_session.py")
            return 1
        status, info = await check(client)
        if status == "free" and os.environ.get("AUTO_CLAIM", "").strip().lower() == "true":
            log("Юзернейм свободен, пробую занять...")
            claim_result = await claim(client)
    except errors.FloodWaitError as e:
        log(f"FloodWait: Telegram просит подождать {e.seconds} с. Пропускаю эту проверку.")
        return 0
    except (ConnectionError, OSError, asyncio.TimeoutError) as e:
        log(f"Сетевая ошибка ({type(e).__name__}), повторю при следующем запуске.")
        return 0
    finally:
        await client.disconnect()

    suffix = f" ({info})" if info else ""
    log(f"@{USERNAME}: {status}{suffix}")

    if status == "free":
        claimed = bool(claim_result and claim_result[0])
        if claimed:
            text = f"✅ Юзернейм @{USERNAME} был свободен и теперь ЗАНЯТ: {claim_result[1]}\nhttps://t.me/{USERNAME}"
        elif claim_result:
            text = (
                f"🔔 Юзернейм @{USERNAME} СВОБОДЕН, но занять автоматически не вышло:\n"
                f"{claim_result[1]}\nЗанимай вручную: https://t.me/{USERNAME}"
            )
        else:
            text = f"🔔 Юзернейм @{USERNAME} СВОБОДЕН!\nСкорее занимай: https://t.me/{USERNAME}"
        log(f"Результат автозахвата: {claim_result}" if claim_result else "Автозахват выключен")
        sent = notify(text)
        # слежку останавливаем, если юзернейм занят нами или уведомление ушло;
        # иначе (не ушло и не заняли) попробуем снова на следующем запуске
        if sent or claimed:
            out = os.environ.get("GITHUB_OUTPUT")
            if out:
                with open(out, "a", encoding="utf-8") as f:
                    f.write("free=true\n")
        return 0 if sent else 1

    if status == "invalid":
        log("ОШИБКА: Telegram считает юзернейм недопустимым. Проверь TARGET_USERNAME.")
        return 1

    if status == "fragment":
        log("Юзернейм выставлен на Fragment: занять его обычным способом нельзя.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
