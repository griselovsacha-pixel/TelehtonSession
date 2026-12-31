import asyncio
import json
from datetime import datetime, timezone
from html.parser import HTMLParser
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText, SendMessage, SendRichMessage
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User, WidgetQuery

from app import buyer, ui, widgets
from app.access import register_access_admin


@pytest.fixture(autouse=True)
def reset_ui(monkeypatch):
    old = ui.icons.verified
    ui.icons.verified = {}
    monkeypatch.setenv('UI_LAYOUT', 'rich')
    monkeypatch.setenv('PREMIUM_EMOJI_ENABLED', '1')
    yield
    ui.icons.verified = old


def verified_icons():
    return {item['id']: NS(custom_emoji_id=item['id'], emoji=item['alternative'], set_name='tgiosicons')
            for item in ui.CATALOG['roles'].values()}


def test_catalog_not_presented_as_verified_before_telegram_check():
    assert not ui.icons.verified
    assert ui.icon('account') == ''
    assert ui.button('Аккаунты', 'my:l').icon_custom_emoji_id is None


def test_validated_emoji_uses_alternative_returned_by_telegram():
    async def run():
        found = verified_icons()
        eid = ui.CATALOG['roles']['account']['id']
        found[eid].emoji = '🙂'
        bot = NS(get_custom_emoji_stickers=AsyncMock(return_value=list(found.values())))
        await ui.icons.validate(bot)
        assert ui.icon('account') == f'<tg-emoji emoji-id="{eid}">🙂</tg-emoji>'
        assert ui.button('📦 Аккаунт', 'my:v:7').text == 'Аккаунт'
        assert ui.button('📦 Аккаунт', 'my:v:7').icon_custom_emoji_id == eid
    asyncio.run(run())


def test_missing_emoji_fails_validation():
    async def run():
        with pytest.raises(ValueError):
            await ui.icons.validate(NS(get_custom_emoji_stickers=AsyncMock(return_value=[])))
        assert not ui.icons.verified
    asyncio.run(run())


def test_public_inline_does_not_inherit_owner_premium():
    ui.icons.verified = verified_icons()
    text, kb = buyer.claim_card(NS(id=7, country='UA', phone='+12345678901', telegram_id=1234))
    assert not kb.inline_keyboard[0][0].icon_custom_emoji_id
    assert 'tg-emoji' not in text and '+12345678901' not in text and '1234' not in text


def test_card_escapes_external_fields_and_keeps_guide_collapsed():
    acc = NS(id=7, country='<script>x</script>&', phone='<b>phone</b>', telegram_id=1234)
    text = buyer.card_text(acc, '<secret&>', datetime.now(timezone.utc), False)
    body = ui.payload(text, buyer.card_kb(7, False, True, False)).html
    assert '<script>' not in body and '&lt;script&gt;' in body
    assert '<tg-spoiler>&lt;secret&amp;&gt;</tg-spoiler>' in body
    assert '<details><summary>Как войти в аккаунт</summary>' in body
    assert '<table bordered striped compact>' in body
    assert 'data="my:code:7"' in body and 'Вернуть' not in body
    ended = ui.payload(buyer.card_text(acc, '', datetime.now(timezone.utc), True), buyer.card_kb(7, True, False, False)).html
    assert 'data="my:code:7"' not in ended and 'data="my:end:7"' not in ended


def test_callback_attribute_escape_does_not_change_original_data():
    data = 'test:"<&'
    kb = InlineKeyboardMarkup(inline_keyboard=[[ui.button('Проверить <&>', data)]])
    body = ui.rich_keyboard(kb)
    class Parser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == 'tg-button':
                self.callback = dict(attrs)['data']
    parser = Parser(); parser.feed(body)
    assert parser.callback == data
    assert 'Проверить &lt;&amp;&gt;' in body
    with pytest.raises(ValueError):
        ui.button('Длинный', 'я' * 33)


class Session(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.failure = None

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if self.failure:
            raise self.failure
        return Message(message_id=900, date=datetime.now(timezone.utc), chat=Chat(id=123, type='private'))

    async def stream_content(self, *args, **kwargs):
        if False:
            yield b''


def message(bot, uid=123):
    return Message(message_id=15, date=datetime.now(timezone.utc), chat=Chat(id=uid, type='private'),
                   from_user=User(id=uid, is_bot=False, first_name='Test')).as_(bot)


def test_send_uses_real_rich_method_and_edit_keeps_message_id():
    async def run():
        session = Session(); bot = Bot('123456:LOCAL_TEST_ONLY', session=session)
        m = message(bot)
        kb = InlineKeyboardMarkup(inline_keyboard=[[ui.button('Открыть', 'my:v:7')]])
        await ui.send(m, ui.ScreenText('<b>Аккаунты</b>', '<h2>Аккаунты</h2>'), kb)
        assert isinstance(session.calls[-1], SendRichMessage)
        assert 'tg-button' in session.calls[-1].rich_message.html
        assert session.calls[-1].reply_markup is None
        await ui.edit(m, 'Обновлено', kb)
        call = session.calls[-1]
        assert isinstance(call, EditMessageText) and call.message_id == 15
        assert call.rich_message and call.text is None
    asyncio.run(run())


def test_classic_mode_never_sends_rich_tags_as_plain_message(monkeypatch):
    monkeypatch.setenv('UI_LAYOUT', 'classic')
    async def run():
        session = Session(); bot = Bot('123456:LOCAL_TEST_ONLY', session=session)
        await ui.send(message(bot), ui.ScreenText('<b>Аккаунты</b>', '<table><tr><td>private</td></tr></table>'))
        assert isinstance(session.calls[-1], SendMessage)
        assert session.calls[-1].text == '<b>Аккаунты</b>'
    asyncio.run(run())


def test_edit_only_suppresses_unchanged_message():
    async def run():
        session = Session(); bot = Bot('123456:LOCAL_TEST_ONLY', session=session)
        method = EditMessageText(chat_id=123, message_id=15, text='x')
        session.failure = TelegramBadRequest(method=method, message='Bad Request: message is not modified')
        await ui.edit(message(bot), 'x')
        session.failure = TelegramBadRequest(method=method, message='Bad Request: unsupported rich message')
        with pytest.raises(TelegramBadRequest):
            await ui.edit(message(bot), 'x')
    asyncio.run(run())


def test_buyer_callback_checks_ownership_before_render_or_effect():
    async def run():
        session = Session(); bot = Bot('123456:LOCAL_TEST_ONLY', session=session)
        m = message(bot)
        db = NS(buyer_row=AsyncMock(return_value={'user_id':999}), get_account=AsyncMock(return_value=NS(id=7)))
        query = CallbackQuery(id='test', from_user=m.from_user, chat_instance='c', data='my:v:7', message=m).as_(bot)
        await buyer.my_cb(query, NS(clear=AsyncMock()), bot, db, None, NS(), False)
        assert not any(isinstance(call, (SendRichMessage, EditMessageText)) for call in session.calls)
    asyncio.run(run())


def widget_query(uid=1, chat_id=1, data='v1:overview'):
    return WidgetQuery(id='q', from_user=User(id=uid, is_bot=False, first_name='Test'), chat_instance='c',
                       type={'type':'data'}, data=data, chat=Chat(id=chat_id, type='private'), message_id=20)


def test_widget_rejects_another_user_and_wrong_chat_without_reading_db():
    async def run():
        bot = NS(answer_widget_query=AsyncMock(), edit_message_widget_data=AsyncMock())
        db = NS(panel_stats=AsyncMock())
        for q in [widget_query(uid=2,chat_id=2), widget_query(chat_id=2), widget_query(data='v1:other')]:
            await widgets.refresh(q, bot, db, NS(admin_id=1))
        db.panel_stats.assert_not_awaited()
        assert bot.answer_widget_query.await_count == 3
    asyncio.run(run())


def test_widget_refresh_reads_only_owner_stats_and_updates_same_message():
    async def run():
        bot = NS(answer_widget_query=AsyncMock(), edit_message_widget_data=AsyncMock())
        db = NS(panel_stats=AsyncMock(return_value=dict(total=5,ok=3,dead=1,sold=2)))
        await widgets.refresh(widget_query(), bot, db, NS(admin_id=1))
        result = json.loads(bot.answer_widget_query.await_args.kwargs['data'])
        assert result['total'] == 5 and result['ok'] == 3
        assert bot.edit_message_widget_data.await_args.kwargs['message_id'] == 20
        assert bot.edit_message_widget_data.await_args.kwargs['chat_id'] == 1
        assert set(result) == {'v','r','total','ok','dead','sold'}
    asyncio.run(run())


def test_widget_denial_is_reported_and_never_retried():
    async def run():
        from aiogram.methods import SendWidget
        err = TelegramBadRequest(method=SendWidget(chat_id=1,html='<p>x</p>'), message='INPUT_MEDIA_WIDGET_NOT_ALLOWED')
        bot = NS(send_widget=AsyncMock(side_effect=err))
        m = NS(chat=NS(type='private',id=1),from_user=NS(id=1),answer=AsyncMock())
        await widgets.show_widget(m,bot,NS(panel_stats=AsyncMock(return_value=dict(total=5,ok=3,dead=1,sold=2))),NS(admin_id=1))
        bot.send_widget.assert_awaited_once()
        assert 'не пройдена' in m.answer.await_args.args[0]
    asyncio.run(run())


def test_widget_database_failure_returns_error_without_secrets():
    async def run():
        bot = NS(answer_widget_query=AsyncMock(), edit_message_widget_data=AsyncMock())
        db = NS(panel_stats=AsyncMock(side_effect=RuntimeError('PRIVATE_DATABASE_DETAIL')))
        await widgets.refresh(widget_query(),bot,db,NS(admin_id=1))
        assert bot.answer_widget_query.await_args.kwargs['data'] == '{"error":"unavailable"}'
        bot.edit_message_widget_data.assert_not_awaited()
    asyncio.run(run())


def test_widget_payload_within_documented_limits():
    import zlib
    from pathlib import Path
    raw = Path(widgets.__file__).with_name('assets').joinpath('accounts-widget.html').read_bytes()
    assert len(raw) <= 32768 and len(zlib.compress(raw,9)) <= 4096
    assert len(widgets.snapshot(dict(total=0,ok=0,dead=0,sold=0)).encode()) <= 1024


def test_widget_middleware_denies_other_users_even_if_staff():
    from dataclasses import dataclass
    from app.access import AccessMiddleware
    @dataclass(frozen=True)
    class Config:
        admin_id: int = 1
        allowed_user_ids: frozenset = frozenset({1,2})
    async def run():
        middleware = AccessMiddleware()
        handler = AsyncMock()
        bot = NS(answer_widget_query=AsyncMock())
        db = NS(get_access_overrides=AsyncMock(return_value={}))
        await middleware(handler, widget_query(uid=2, chat_id=2), {'bot':bot,'db':db,'settings':Config()})
        handler.assert_not_awaited()
        bot.answer_widget_query.assert_awaited_once()
        await middleware(handler, widget_query(), {'bot':bot,'db':db,'settings':Config()})
        handler.assert_awaited_once()
    asyncio.run(run())
