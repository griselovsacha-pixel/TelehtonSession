from aiohttp import web


async def start_health_server(port: int, setup=None) -> web.AppRunner:
    """/health для Render; setup(app) — подключает дополнительные маршруты (веб-админка)."""
    app = web.Application(client_max_size=12 * 1024 * 1024)
    app.router.add_get("/health", lambda request: web.Response(text="ok"))
    if setup:
        setup(app)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    return runner
