import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from app.miniapp import setup_miniapp, verified_user, public_username


def test_username_rejects_urls_and_markup():
    assert public_username('@HarledyShop_bot') == 'HarledyShop_bot'
    for value in ('https://evil.test', '<script>', 'a/b', 'a?token=secret'):
        assert public_username(value) == ''


def test_real_validator_rejects_unsigned_data():
    with pytest.raises(ValueError):
        verified_user('user=%7B%22id%22%3A42%7D', '123:dummy')


@pytest.mark.parametrize('age', [301, -31])
def test_launch_age_limits(age):
    now = datetime.now(timezone.utc)
    data = SimpleNamespace(auth_date=now-timedelta(seconds=age), user=SimpleNamespace(id=42))
    with patch('app.miniapp.safe_parse_webapp_init_data', return_value=data):
        with pytest.raises(ValueError):
            verified_user('signed-data', 'dummy', now=now)


def test_oversize_launch_rejected_before_validation():
    with patch('app.miniapp.safe_parse_webapp_init_data') as validator:
        with pytest.raises(ValueError):
            verified_user('a'*17000, 'dummy')
        validator.assert_not_called()


class FakeDB:
    def __init__(self):
        self.requested = []

    async def buyer_list(self, uid):
        self.requested.append(uid)
        return [{'id': 7, 'country': 'Канада', 'phone': 'PRIVATE',
                 'session_ended_at': None, 'encrypted_session': 'PRIVATE'}]


async def client_for(settings=None, db=None):
    app = web.Application(client_max_size=20000)
    setup_miniapp(app, settings=settings, db=db)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def test_assets_routes_and_guest_protection():
    async def scenario():
        client = await client_for()
        try:
            for path in ('/miniapp/', '/miniapp/styles.css', '/miniapp/app.js',
                         '/miniapp/assets/avatar.webp', '/miniapp/assets/catalog.webp',
                         '/miniapp/assets/support.webp', '/miniapp/assets/welcome.webp'):
                response = await client.get(path)
                assert response.status == 200, path
                assert response.headers['X-Content-Type-Options'] == 'nosniff'
                assert len(await response.read()) > 100
            response = await client.get('/miniapp/api/catalog')
            assert await response.json() == {'items': [], 'status': 'unpublished'}
            response = await client.post('/miniapp/api/profile', json={'user_id': 42})
            assert response.status == 401
            assert response.headers['Cache-Control'] == 'no-store'
            for path in ('/miniapp/.env', '/miniapp/app/main.py', '/miniapp/emoji/anything.json'):
                assert (await client.get(path)).status == 404
        finally:
            await client.close()
    asyncio.run(scenario())


def test_profile_binds_verified_user_and_omits_credentials():
    async def scenario():
        db = FakeDB()
        client = await client_for(SimpleNamespace(bot_token='dummy', bot_username='HarledyShop_bot'), db)
        try:
            with patch('app.miniapp.verified_user', return_value=SimpleNamespace(id=42, first_name='Аля', username='alya')):
                response = await client.post('/miniapp/api/profile', json={'init_data': 'signed', 'user_id': 999})
                assert response.status == 200
                data = await response.json()
                assert db.requested == [42]
                assert data['accounts'] == [{'id': 7, 'country': 'Канада', 'ended': False}]
                assert 'PRIVATE' not in str(data)
            response = await client.post('/miniapp/api/profile', json={'init_data': 'forged'})
            assert response.status == 401
        finally:
            await client.close()
    asyncio.run(scenario())


def test_db_failure_does_not_leak_error():
    async def scenario():
        class Broken:
            async def buyer_list(self, uid):
                raise RuntimeError('SECRET_DATABASE_PASSWORD')
        client = await client_for(SimpleNamespace(bot_token='dummy'), Broken())
        try:
            with patch('app.miniapp.verified_user', return_value=SimpleNamespace(id=42)):
                response = await client.post('/miniapp/api/profile', json={'init_data': 'signed'})
                assert response.status == 503
                assert 'SECRET' not in await response.text()
        finally:
            await client.close()
    asyncio.run(scenario())


def test_shop_is_public_in_private_chat_but_admin_is_not():
    from unittest.mock import AsyncMock
    from aiogram import Bot
    from aiogram.types import Message, Chat, User
    from app.access import AccessMiddleware
    from app.config import Settings

    async def scenario():
        settings = Settings('123456:DUMMY', 'HarledyShop_bot', 1, 'dummy', 1, {1}, 'dummy', 'dummy', 10000)
        db = SimpleNamespace(get_access_overrides=AsyncMock(return_value={}), has_accounts=AsyncMock(return_value=False))
        handler = AsyncMock()
        bot = Bot('123456:DUMMY')
        middleware = AccessMiddleware()
        message = Message(message_id=1, date=datetime.now(timezone.utc), chat=Chat(id=42,type='private'),
                          from_user=User(id=42,first_name='Test',is_bot=False), text='/shop').as_(bot)
        await middleware(handler, message, {'settings':settings,'db':db,'bot':bot})
        handler.assert_awaited_once()
        assert not handler.await_args.args[1]['is_staff']
        await bot.session.close()
    asyncio.run(scenario())
