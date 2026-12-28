"""Independent read-only startup diagnostic. No imports from the application."""
import json
import os
import re
import time
import urllib.request
import urllib.error

print("SAFE_DIAGNOSTIC_STARTED", flush=True)
token = os.environ.get("BOT_TOKEN", "").strip()
if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
    print("BOT_TOKEN_MISSING_OR_INVALID_FORMAT", flush=True)
else:
    try:
        request = urllib.request.Request("https://api.telegram.org/bot" + token + "/getMe")
        with urllib.request.urlopen(request, timeout=12) as response:
            result = json.load(response)
            print("BOT_API_AUTH_OK" if result.get("ok") else "BOT_API_AUTH_FAILED", flush=True)
    except urllib.error.HTTPError as exc:
        print("BOT_API_HTTP_STATUS", exc.code, flush=True)
    except Exception as exc:
        print("BOT_API_CONNECTION_ERROR", type(exc).__name__, flush=True)
    finally:
        del token
while True:
    print("SAFE_DIAGNOSTIC_ALIVE", flush=True)
    time.sleep(15)
