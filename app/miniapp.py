"""Read-only Mini App shell. Credentials and account actions stay in the bot."""
from __future__ import annotations

import asyncio
import gzip
import io
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web
from aiogram.utils.web_app import safe_parse_webapp_init_data
from aiogram.filters import Command
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

STATIC = Path(__file__).parent / 'static'
USERNAME = re.compile(r'^[A-Za-z][A-Za-z0-9_]{3,31}$')
EMOJI_IDS = (
    '5362005440555165523', '5364271293501844416', '5361924531961247694',
    '5361755297364882112', '5361797731641764545', '5362071638886104603',
)
LOGGER = logging.getLogger(__name__)


def register_miniapp(router):
    @router.message(Command('shop'))
    async def open_shop(message):
        if message.chat.type != 'private':
            return
        url = os.getenv('MINIAPP_URL', '')
        parsed = urlparse(url)
        if parsed.scheme != 'https' or not parsed.netloc or parsed.username or parsed.fragment:
            await message.answer('Магазин ещё не подключён. Администратору нужно указать MINIAPP_URL.')
            return
        await message.answer_photo(
            FSInputFile(STATIC / 'assets' / 'welcome.webp'),
            caption='Harledy Shop\nКаталог и ваши покупки.',
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text='Открыть магазин', web_app=WebAppInfo(url=url))
            ]]),
        )


def verified_user(raw: str, bot_token: str, *, now: datetime | None = None):
    """Use aiogram's established validator; this module does not implement crypto."""
    if not isinstance(raw, str) or not raw or len(raw.encode()) > 16384:
        raise ValueError('Invalid launch data')
    data = safe_parse_webapp_init_data(token=bot_token, init_data=raw)
    if not data.user:
        raise ValueError('User required')
    age = ((now or datetime.now(timezone.utc)) - data.auth_date).total_seconds()
    if age < -30 or age > 300:
        raise ValueError('Expired launch data')
    return data.user


def public_username(value: str) -> str:
    value = (value or '').lstrip('@')
    return value if USERNAME.fullmatch(value) else ''


@web.middleware
async def miniapp_headers(request, handler):
    response = await handler(request)
    if request.path.startswith('/miniapp'):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Cache-Control'] = 'no-store' if '/api/' in request.path else 'public, max-age=300'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "media-src 'self' blob:; connect-src 'self'; font-src 'self'; "
            "object-src 'none'; base-uri 'self'; form-action 'none'; "
            "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
        )
    return response


def setup_miniapp(app: web.Application, settings=None, db=None, bot=None) -> None:
    """Mount onto the same aiohttp/Render service as /health. No DB migrations."""
    app.middlewares.append(miniapp_headers)
    manifest: dict = {}
    files: dict[str, Path] = {}
    emoji_directory = tempfile.TemporaryDirectory(prefix='harledy-emoji-')

    async def index(request):
        return web.FileResponse(STATIC / 'index.html')

    async def redirect(request):
        raise web.HTTPFound('/miniapp/')

    async def config(request):
        return web.json_response({
            'brand': 'Harledy Shop',
            'bot_username': public_username(getattr(settings, 'bot_username', '')),
            'support_username': public_username(os.getenv('SUPPORT_USERNAME', '')),
            'catalog_status': 'unpublished',
        })

    async def catalog(request):
        # Account storage is not a public product catalog. No prices/stock are inferred.
        return web.json_response({'items': [], 'status': 'unpublished'})

    async def profile(request):
        if settings is None or db is None:
            return web.json_response({'error': 'Open from Telegram'}, status=401)
        try:
            if request.content_length and request.content_length > 20000:
                raise ValueError('Payload too large')
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError('Invalid body')
            user = verified_user(body.get('init_data'), settings.bot_token)
        except (ValueError, TypeError, KeyError):
            return web.json_response({'error': 'Open from Telegram again'}, status=401)
        try:
            async with asyncio.timeout(8):
                rows = await db.buyer_list(user.id)
        except Exception:
            # Do not put incoming initData, DB exceptions or records in logs/responses.
            return web.json_response({'error': 'Purchases temporarily unavailable'}, status=503)
        return web.json_response({
            'user': {'first_name': user.first_name, 'username': user.username},
            'accounts': [{'id': r['id'], 'country': r['country'],
                          'ended': r['session_ended_at'] is not None} for r in rows],
        })

    async def emoji(request):
        return web.json_response(manifest)

    async def emoji_file(request):
        path = files.get(request.match_info['name'])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def prepare_emoji():
        if bot is None or os.getenv('MINIAPP_EMOJI_ENABLED', '1') != '1':
            return
        try:
            stickers = await bot.get_custom_emoji_stickers(custom_emoji_ids=list(EMOJI_IDS))
            for sticker in stickers:
                emoji_id = str(sticker.custom_emoji_id)
                if emoji_id not in EMOJI_IDS or (sticker.file_size or 0) > 2 * 1024 * 1024:
                    continue
                buffer = io.BytesIO()
                await bot.download(sticker.file_id, destination=buffer, timeout=15)
                raw = buffer.getvalue()
                if len(raw) > 2 * 1024 * 1024:
                    continue
                if sticker.is_animated:
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        raw = stream.read(4 * 1024 * 1024 + 1)
                    if len(raw) > 4 * 1024 * 1024:
                        continue
                    animation = json.loads(raw)
                    if any(a.get('u') or str(a.get('p', '')).startswith(('http:', 'https:', '//'))
                           for a in animation.get('assets', [])):
                        continue
                    extension = 'json'
                elif sticker.is_video and raw.startswith(b'\x1aE\xdf\xa3'):
                    extension = 'webm'
                elif not sticker.is_video and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
                    extension = 'webp'
                else:
                    continue
                name = f'{emoji_id}.{extension}'
                path = Path(emoji_directory.name) / name
                path.write_bytes(raw)
                files[name] = path
                manifest[emoji_id] = {'url': f'./emoji/{name}', 'format': extension,
                                      'needs_repainting': bool(sticker.needs_repainting)}
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.warning('Mini App emoji could not be prepared; local icons remain available')

    async def emoji_context(application):
        task = asyncio.create_task(prepare_emoji())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        emoji_directory.cleanup()

    app.cleanup_ctx.append(emoji_context)
    app.router.add_get('/', redirect)
    app.router.add_get('/miniapp', redirect)
    app.router.add_get('/miniapp/', index)
    app.router.add_get('/miniapp/api/config', config)
    app.router.add_get('/miniapp/api/catalog', catalog)
    app.router.add_post('/miniapp/api/profile', profile)
    app.router.add_get('/miniapp/api/emoji', emoji)
    app.router.add_get('/miniapp/emoji/{name}', emoji_file)
    # aiohttp prevents traversal and serves only this directory, never bot source/config.
    app.router.add_static('/miniapp/', STATIC, show_index=False, follow_symlinks=False)


async def preview_main():
    """Run an isolated visual preview, without bot polling, secrets or DB access."""
    from app.health import start_health_server
    import argparse
    parser = argparse.ArgumentParser(description='Harledy visual preview')
    parser.add_argument('--port', type=int, default=int(os.getenv('PORT', '8080')))
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--strictPort', action='store_true')
    port = parser.parse_args().port
    runner = await start_health_server(port, setup=lambda app: setup_miniapp(app))
    print(f'Harledy preview: http://127.0.0.1:{port}/miniapp/', flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == '__main__':
    asyncio.run(preview_main())
