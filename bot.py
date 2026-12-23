# Python 3.13 | Telegram group_bot | asyncio, Telethon 1.x | engine N/A
import asyncio
import ctypes
import json
import sys
import tempfile
import getpass
import io
import os
import re
from pathlib import Path

from telethon import Button, TelegramClient, errors, events, functions, types, utils


class Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def protect(data, decrypt=False):
    raw = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.addressof(raw))
    result = Blob()
    lib = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def save_config(path, settings):
    payload = protect(json.dumps(settings).encode())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(payload)
    try:
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def settings_for(path, configure=False):
    saved = {}
    if path.exists() and not configure:
        saved = json.loads(protect(path.read_bytes(), decrypt=True))
        print("Настройки загружены из", path)
    api_id = int(os.getenv("TG_API_ID") or saved.get("api_id") or input("api_id: ").strip())
    api_hash = os.getenv("TG_API_HASH") or saved.get("api_hash") or getpass.getpass("api_hash: ").strip()
    token = os.getenv("TG_BOT_TOKEN") or saved.get("token") or getpass.getpass("BotFather token: ").strip()
    operator = saved.get("operator", 0)
    if not saved:
        operator = int(input("ID для управления с другого своего аккаунта (Enter — только аккаунт чтения): ").strip() or 0)
    if api_id <= 0 or not api_hash or ":" not in token or operator < 0:
        raise ValueError("Проверь api_id, api_hash, токен и ID.")
    return dict(api_id=api_id, api_hash=api_hash, token=token, operator=operator)

help_text = "введите юзернейм группы"


def parse_target(text):
    value = re.sub(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/",
                   "", text.strip(), flags=re.I).rstrip("/")
    invite = re.fullmatch(r"(?:\+|joinchat/)([\w-]+)", value, re.ASCII)
    if invite:
        return True, invite[1]
    public = re.fullmatch(r"@?([a-zA-Z][a-zA-Z0-9_]{0,31})(?:/\d+){0,2}", value)
    if public:
        return False, public[1]
    raise ValueError(help_text)


async def resolve_group(reader, text):
    private, name = parse_target(text)
    if private:
        result = await reader(functions.messages.CheckChatInviteRequest(name))
        if not isinstance(result, types.ChatInviteAlready):
            raise ValueError("Аккаунт ещё не состоит в этой группе. Автоматического входа нет.")
        group = result.chat
    else:
        try:
            group = await reader.get_entity("@" + name)
        except ValueError:
            raise ValueError("Группа не найдена. Проверь ссылку.") from None
    if not (isinstance(group, types.Chat) or
            isinstance(group, types.Channel) and group.megagroup):
        raise ValueError("Нужна группа или супергруппа. Профили и каналы не подходят.")
    return group


async def author(message):
    if not isinstance(message, types.Message):
        return None
    sender = message.sender
    if sender is None and isinstance(message.from_id, types.PeerUser):
        sender = await message.get_sender()
    if not isinstance(sender, types.User) or sender.bot or sender.deleted:
        return None
    username = sender.username or next((u.username for u in sender.usernames or [] if u.active), None)
    return sender.id, "@" + username if username else None


async def collect(messages):
    count = latest = 0
    seen, names, unique = set(), {}, set()
    async for msg in messages:
        latest = max(latest, msg.id)
        if not isinstance(msg, types.Message):
            continue
        count += 1
        item = await author(msg)
        if not item:
            continue
        uid, name = item
        seen.add(uid)
        if name and uid not in names and name.lower() not in unique:
            names[uid] = name
            unique.add(name.lower())
            if len(names) == 1000:
                break
    return count, sorted(names.values(), key=str.lower), seen, latest


async def deliver(event, count, names):
    summary = f"Уникальных @username — {len(names)}. Проверено сообщений — {count}."
    if len(names) < 1000:
        summary += " Доступная история закончилась."
    listing = "\n".join(names)
    if len(summary) + len(listing) < 4000:
        await event.respond((summary + "\n" + listing).rstrip(), parse_mode=None)
    else:
        document = io.BytesIO(listing.encode("utf-8"))
        document.name = "usernames.txt"
        await event.respond(summary, file=document, force_document=True, parse_mode=None)


def keys(*rows):
    green = {"Добавить группу", "Выдать доступ", "Отслеживать"}
    return [[Button.inline(label, data="ui:" + label,
                           style="success" if label in green else "primary")
             for label in row] for row in rows]


class App:
    def __init__(self, reader, bot, owner, operator, path):
        self.reader, self.bot, self.path = reader, bot, path
        self.managers = {owner, operator} - {0}
        self.state = json.loads(protect(path.read_bytes(), True)) if path.exists() else {"users": {}, "watch": {}}
        self.users, self.watch = self.state["users"], self.state["watch"]
        self.mode, self.pending, self.tasks = {}, {}, {}
        self.lock = asyncio.Lock()
        for key, sub in list(self.watch.items()):
            if not self.allowed(sub["uid"]):
                del self.watch[key]

    def save(self):
        save_config(self.path, self.state)

    def allowed(self, uid):
        return uid in self.managers or str(uid) in self.users

    def menu(self, uid):
        row = ["Добавить группу"]
        if uid in self.managers:
            row.append("Админ права")
        extra = [["Отслеживание"]] if any(s["uid"] == uid for s in self.watch.values()) else []
        return keys(row, *extra)

    async def access(self, event, text, remove):
        if event.sender_id not in self.managers:
            raise ValueError("Недостаточно прав.")
        if text.isascii() and text.isdecimal() and 0 < int(text) < 2**63:
            target, label = int(text), ""
        else:
            if not re.fullmatch(r"@?[A-Za-z][A-Za-z0-9_]{0,31}", text):
                raise ValueError("Введи @username или числовой ID.")
            person = await self.reader.get_entity("@" + text.lstrip("@"))
            if not isinstance(person, types.User) or person.bot or person.deleted:
                raise ValueError("Нужен аккаунт человека.")
            target, label = person.id, "@" + text.lstrip("@")
        if target in self.managers:
            raise ValueError("Это управляющий аккаунт. Его права задаются при запуске.")
        if remove:
            self.users.pop(str(target), None)
            for key, sub in list(self.watch.items()):
                if sub["uid"] == target:
                    del self.watch[key]
            self.pending.pop(target, None)
            self.mode.pop(target, None)
            if target in self.tasks:
                self.tasks[target].cancel()
        else:
            self.users[str(target)] = label
        self.save()
        self.mode.pop(event.sender_id, None)
        await event.respond(("Доступ отозван" if remove else "Доступ выдан") + f" · ID {target}",
                            buttons=self.menu(event.sender_id))

    async def scan(self, event, text):
        uid = event.sender_id
        if self.lock.locked():
            return await event.respond("Идёт другой анализ. Попробуй позже.")
        async with self.lock:
            self.pending.pop(uid, None)
            self.tasks[uid] = asyncio.current_task()
            status = None
            try:
                status = await event.respond("анализирую...", buttons=keys(["Отмена"]))
                if parse_target(text)[0] and uid not in self.managers:
                    raise ValueError("Для приглашённых пользователей доступны только публичные группы.")
                group = await resolve_group(self.reader, text)
                count, names, seen, latest = await collect(self.reader.iter_messages(group, limit=None, wait_time=1))
                if not self.allowed(uid):
                    return
                await deliver(event, count, names)
            finally:
                self.tasks.pop(uid, None)
                if status:
                    try:
                        await status.delete()
                    except Exception as exc:
                        print("Не удалось удалить статус:", type(exc).__name__)
            if not self.allowed(uid):
                return
            self.mode.pop(uid, None)
            gid = utils.get_peer_id(group)
            key = f"{uid}:{gid}"
            if key in self.watch:
                return await event.respond("Отслеживание уже включено.", buttons=self.menu(uid))
            peer = await event.get_input_chat()
            self.pending[uid] = dict(uid=uid, gid=gid, title=group.title, last=latest,
                                     seen=list(seen), peer_hash=peer.access_hash,
                                     group_hash=getattr(group, "access_hash", None))
            await event.respond(f"Отслеживать новых авторов в «{group.title}»?", parse_mode=None,
                                buttons=keys(["Отслеживать", "Нет"]))

    async def process(self, event, action=None):
        uid = event.sender_id
        if not event.is_private or not uid:
            return
        text = action if action is not None else (event.raw_text or "").strip()
        cmd = (text.split() or [""])[0].split("@")[0].lower()
        if cmd == "/id":
            return await event.respond(f"Твой Telegram ID — {uid}.")
        if not self.allowed(uid):
            return await event.respond(f"У этого аккаунта нет доступа. Твой ID — {uid}.")
        if uid in self.tasks:
            if text in ("Отмена", "/cancel"):
                self.tasks[uid].cancel()
            else:
                return await event.respond("Анализ ещё идёт.", buttons=keys(["Отмена"]))
        if cmd in ("/start", "/help", "/menu", "/cancel") or text in ("Меню", "Нет", "Отмена"):
            self.mode.pop(uid, None)
            self.pending.pop(uid, None)
            return await event.respond("меню", buttons=self.menu(uid))
        if text == "Добавить группу":
            self.mode[uid] = "group"
            self.pending.pop(uid, None)
            return await event.respond("введите юзернейм группы", buttons=keys(["Отмена"]))
        if text in ("Админ права", "Выдать доступ", "Отозвать доступ", "Список"):
            if uid not in self.managers:
                return await event.respond("Недостаточно прав.")
            self.mode.pop(uid, None)
            if text == "Админ права":
                return await event.respond("Админ права", buttons=keys(["Выдать доступ", "Отозвать доступ"], ["Список", "Меню"]))
            if text == "Список":
                lines = [f"{v} · {k}" if v else k for k, v in self.users.items()]
                for i in range(0, len(lines), 60):
                    await event.respond("\n".join(lines[i:i+60]), parse_mode=None)
                if not lines:
                    await event.respond("Список пуст.")
                return
            self.mode[uid] = "remove" if text == "Отозвать доступ" else "add"
            return await event.respond("Введите @username или ID пользователя", buttons=keys(["Отмена"]))
        if text == "Отслеживать":
            sub = self.pending.pop(uid, None)
            if not sub:
                return await event.respond("Сначала добавь группу.", buttons=self.menu(uid))
            self.watch[f"{uid}:{sub['gid']}"] = sub
            self.save()
            return await event.respond("Отслеживание включено.", buttons=self.menu(uid))
        if text == "Отслеживание":
            rows = [[f"Отключить {s['gid']}"] for s in self.watch.values() if s["uid"] == uid]
            lines = [f"{s['title']} · {s['gid']}" for s in self.watch.values() if s["uid"] == uid]
            return await event.respond("\n".join(lines) or "Нет активных групп.", parse_mode=None, buttons=keys(*rows, ["Меню"]))
        if text.startswith("Отключить "):
            self.watch.pop(f"{uid}:{text.split()[-1]}", None)
            self.save()
            return await event.respond("Отслеживание отключено.", buttons=self.menu(uid))
        if self.mode.get(uid) in ("add", "remove"):
            return await self.access(event, text, self.mode[uid] == "remove")
        return await self.scan(event, text)

    async def on_button(self, event):
        if not event.is_private or not event.data.startswith(b"ui:"):
            return
        await event.answer()
        await self.handle(event, event.data[3:].decode("utf-8"))

    async def handle(self, event, action=None):
        try:
            await self.process(event, action)
            return
        except asyncio.CancelledError:
            return
        except errors.FloodWaitError as exc:
            reason = f"Лимит Telegram. Повтори через {exc.seconds} с."
        except ValueError as exc:
            reason = str(exc)
        except Exception as exc:
            reason = f"Ошибка обработки ({type(exc).__name__}). Проверь доступ и связь."
        print(reason, flush=True)
        await event.respond(reason, parse_mode=None, buttons=self.menu(event.sender_id))

    async def poll(self, key, sub):
        uid, gid = sub["uid"], sub["gid"]
        group = (types.InputPeerChannel(utils.resolve_id(gid)[0], sub["group_hash"])
                 if sub["group_hash"] is not None else types.InputPeerChat(-gid))
        peer = types.InputPeerUser(uid, sub["peer_hash"])
        seen = set(sub["seen"])
        last, lines, added = sub["last"], [], []
        async for message in self.reader.iter_messages(group, min_id=last, reverse=True, limit=100):
            last = max(last, message.id)
            item = await author(message)
            if item and item[0] not in seen:
                seen.add(item[0])
                added.append(item[0])
                lines.append(item[1] or f"ID {item[0]} (без username)")
        if self.watch.get(key) is not sub or not self.allowed(uid) or last == sub["last"]:
            return
        if lines:
            await self.bot.send_message(peer, f"Новые авторы · {sub['title']}\n" + "\n".join(lines), parse_mode=None)
        sub["seen"].extend(added)
        sub["last"] = last
        self.save()

    async def monitor(self):
        while True:
            for key, sub in list(self.watch.items()):
                if self.watch.get(key) is not sub:
                    continue
                try:
                    await self.poll(key, sub)
                except errors.FloodWaitError as exc:
                    await asyncio.sleep(exc.seconds)
                except Exception as exc:
                    print("Отслеживание:", sub["gid"], type(exc).__name__, flush=True)
                await asyncio.sleep(1)
            await asyncio.sleep(15)


async def main():
    folder = Path(os.getenv("LOCALAPPDATA") or Path.home()) / "GroupAuthorsBot"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "config.dat"
    settings = settings_for(path, "--configure" in sys.argv)
    if "--operator" in sys.argv:
        value = int(input("ID второго своего аккаунта (0 — отключить): "))
        if value < 0:
            raise ValueError("Нужен ID пользователя.")
        settings["operator"] = value
    api_id, api_hash, token = settings["api_id"], settings["api_hash"], settings["token"]
    reader = TelegramClient(str(folder / "reader"), api_id, api_hash, receive_updates=False)
    bot = TelegramClient(None, api_id, api_hash)
    try:
        await reader.start()
        owner = await reader.get_me()
        if owner.bot:
            raise RuntimeError("Для чтения истории нужен личный аккаунт.")
        await bot.start(bot_token=token)
        identity = await bot.get_me()
        app = App(reader, bot, owner.id, settings["operator"], folder / f"groups_{owner.id}_{identity.id}.dat")
        bot.add_event_handler(app.handle, events.NewMessage(incoming=True))
        bot.add_event_handler(app.on_button, events.CallbackQuery(pattern=b"^ui:"))
        save_config(path, settings)
        print("Настройки сохранены:", path)
        print(f"Владелец: {owner.id}. Дополнительный ID: {settings['operator'] or 'нет'}.")
        print(f"Готово. Открой https://t.me/{identity.username}?start=check и нажми Старт. Остановка Ctrl+C.", flush=True)
        monitor = asyncio.create_task(app.monitor())
        try:
            await bot.run_until_disconnected()
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
    finally:
        await bot.disconnect()
        await reader.disconnect()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
