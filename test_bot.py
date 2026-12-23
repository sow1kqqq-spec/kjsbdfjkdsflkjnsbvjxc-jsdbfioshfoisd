# Python 3.13 | Telegram group_bot | unittest | engine N/A
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from bot import settings_for, save_config
from unittest.mock import AsyncMock, Mock
from bot import collect, deliver, App, parse_target, resolve_group, types


async def stream():
    yield types.MessageService(id=1, peer_id=types.PeerChat(1), action=types.MessageActionPinMessage(), date=None)
    for i in range(1001):
        user = types.User(id=1, username="Example")
        if i == 1:
            user = types.User(id=2, username="Other_bot", bot=True)
        if i == 2:
            user = types.User(id=3)
        if i == 3:
            user = types.User(id=4, username="Removed", deleted=True)
        if i == 999:
            user = types.User(id=5, username="Last_one")
        if i == 1000:
            user = types.User(id=6, username="Outside")
        msg = types.Message(id=i+2, peer_id=types.PeerChat(1), from_id=types.PeerUser(user.id))
        msg._sender = user
        yield msg


class Checks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.dat"
        self.app = App(AsyncMock(), AsyncMock(), 1, 2, self.path)

    def test_links(self):
        for value in ("@example", "https://t.me/example/13", "t.me/example/"):
            self.assertEqual(parse_target(value), (False, "example"))
        self.assertEqual(parse_target("https://t.me/+a-b_C"), (True, "a-b_C"))
        with self.assertRaises(ValueError):
            parse_target("https://example.org/group")

    async def test_limit(self):
        self.assertEqual((await collect(stream()))[:2], (1001, ["@Example", "@Last_one", "@Outside"]))

    async def test_access(self):
        event = Mock(is_private=True, sender_id=3, raw_text="/start", respond=AsyncMock())
        reader = self.app.reader
        await self.app.handle(event)
        event.respond.assert_awaited_once()
        self.assertIn("нет доступа", event.respond.await_args.args[0])
        reader.get_entity.assert_not_awaited()

    async def test_start(self):
        for sender in (1, 2):
            event = Mock(is_private=True, sender_id=sender, raw_text="/start@mybot check", respond=AsyncMock())
            await self.app.handle(event)
            self.assertEqual("меню", event.respond.await_args.args[0])

    async def test_id(self):
        event = Mock(is_private=True, sender_id=345, raw_text="/id", respond=AsyncMock())
        await self.app.handle(event)
        self.assertIn("345", event.respond.await_args.args[0])

    async def test_inline_menu(self):
        from telethon import TelegramClient
        event = Mock(is_private=True, sender_id=1, raw_text="/start", respond=AsyncMock(), answer=AsyncMock())
        await self.app.handle(event)
        event.respond.assert_awaited_once()
        self.assertEqual(event.respond.await_args.args, ("меню",))
        markup = TelegramClient.build_reply_markup(event.respond.await_args.kwargs["buttons"])
        self.assertIsInstance(markup, types.ReplyInlineMarkup)
        self.assertTrue(bytes(markup))
        add, admin = markup.rows[0].buttons
        self.assertTrue(add.style.bg_success)
        self.assertTrue(admin.style.bg_primary)
        for button, expected in [(add, "введите юзернейм группы"), (admin, "Админ права")]:
            event.data = button.type.data
            await self.app.on_button(event)
            self.assertEqual(event.respond.await_args.args[0], expected)
        self.assertEqual(event.answer.await_count, 2)

    async def test_group_ignored(self):
        event = Mock(is_private=False, sender_id=1, raw_text="/start", respond=AsyncMock())
        await self.app.handle(event)
        event.respond.assert_not_awaited()

    def test_config(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {}, clear=True):
            path = Path(folder) / "config.dat"
            sample = dict(api_id=123, api_hash="test_hash", token="123:test_token", operator=12)
            save_config(path, sample)
            self.assertNotIn(b"test_token", path.read_bytes())
            with patch("builtins.input", side_effect=AssertionError), patch("getpass.getpass", side_effect=AssertionError):
                self.assertEqual(settings_for(path), sample)

    async def test_reject_profile(self):
        reader = AsyncMock()
        reader.get_entity.return_value = types.User(id=1)
        with self.assertRaises(ValueError):
            await resolve_group(reader, "@example")

    async def test_file(self):
        event = AsyncMock()
        names = [f"@example_{i}" for i in range(1000)]
        await deliver(event, 1000, names)
        data = event.respond.await_args.kwargs["file"].getvalue()
        self.assertEqual(data.decode().splitlines(), names)

    async def test_short(self):
        event = AsyncMock()
        await deliver(event, 1, ["@a_b_c"])
        self.assertTrue(event.respond.await_args.args[0].endswith("\n@a_b_c"))

    async def test_thousand_authors(self):
        async def repeated():
            for i in range(2200):
                msg = types.Message(id=3000-i, peer_id=types.PeerChat(1))
                msg._sender = types.User(id=1+i//2, username=f"user_{i//2}")
                yield msg
        count, names, seen, latest = await collect(repeated())
        self.assertEqual((count, len(names), len(seen), latest), (1999, 1000, 1000, 3000))

    async def test_rights(self):
        e = Mock(is_private=True, sender_id=1, respond=AsyncMock())
        self.app.reader.get_entity.return_value = types.User(id=44, username="tester")
        for text in ["Админ права", "Выдать доступ", "@tester"]:
            e.raw_text = text
            await self.app.process(e)
        app = App(self.app.reader, self.app.bot, 1, 2, self.path)
        self.assertTrue(app.allowed(44))
        e.sender_id, e.raw_text = 44, "Админ права"
        await app.process(e)
        self.assertIn("Недостаточно", e.respond.await_args.args[0])
        e.sender_id = 1
        for text in ["Отозвать доступ", "44"]:
            e.raw_text = text
            await app.process(e)
        self.assertFalse(app.allowed(44))

    async def test_flow(self):
        e = Mock(is_private=True, sender_id=1, respond=AsyncMock(),
                 get_input_chat=AsyncMock(return_value=types.InputPeerUser(1, 25)))
        self.app.reader.iter_messages = Mock(return_value=stream())
        group = types.Channel(id=33, title="Example", photo=types.ChatPhotoEmpty(),
                              date=None, megagroup=True, access_hash=42)
        self.app.reader.get_entity.return_value = group
        for text in ["Добавить группу", "@example", "Отслеживать"]:
            e.raw_text = text
            await self.app.process(e)
        e.respond.return_value.delete.assert_awaited_once()
        self.assertEqual(e.respond.await_args_list[1].args[0], "анализирую...")
        self.assertIn("Отслеживать", e.respond.await_args_list[3].args[0])
        async def updates(start):
            for i, uid in enumerate([1, 7, 7]):
                msg = types.Message(id=start+i, peer_id=types.PeerChannel(33))
                msg._sender = types.User(id=uid, username=f"user_{uid}")
                yield msg
        for i in range(2):
            app = App(self.app.reader, self.app.bot, 1, 2, self.path)
            app.reader.iter_messages = Mock(return_value=updates(1100+i*10))
            key, sub = next(iter(app.watch.items()))
            await app.poll(key, sub)
        app.bot.send_message.assert_awaited_once()
        self.assertEqual(app.bot.send_message.await_args.args[1].splitlines()[1:], ["@user_7"])
        e.raw_text = "Отключить -1000000000033"
        await app.process(e)
        self.assertFalse(app.watch)
