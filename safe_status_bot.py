"""Owner-only lightweight status bot. No original application code is imported."""
import json
import os
import resource
import time
import urllib.request
import urllib.error

def reply_for(update, owner_id, started):
    msg = update.get("message") or {}
    sender = msg.get("from") or {}
    chat = msg.get("chat") or {}
    if chat.get("type") != "private" or sender.get("id") != owner_id or chat.get("id") != owner_id:
        return None
    if msg.get("date", 0) < started:
        return None
    text = msg.get("text")
    if not isinstance(text, str):
        return None
    command = text.split(maxsplit=1)[0] if text.strip() else ""
    command = command.split("@", 1)[0]
    if command == "/start":
        return "✅ Бот запущен в диагностическом режиме. Доступна команда /status."
    if command == "/status":
        return "✅ Python и Telegram Bot API работают. Режим диагностики."
    return None

def main():
    token = os.environ.get("BOT_TOKEN", "").strip()
    owner_id = int(os.environ.get("DIAGNOSTIC_OWNER_ID", "0"))
    if not token or owner_id <= 0:
        print("DIAG_CONFIG_MISSING", flush=True)
        return
    def api(method, payload=None, timeout=25):
        url = "https://api.telegram.org/bot" + token + "/" + method
        req = urllib.request.Request(url, data=json.dumps(payload or {}).encode(), headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as res:
            data = json.load(res)
        if not data.get("ok"):
            raise RuntimeError("Bot API returned failure")
        return data.get("result")
    started = int(time.time())
    try:
        api("getMe")
        print("DIAG_AUTH_OK", flush=True)
        if api("getWebhookInfo").get("url"):
            print("DIAG_WEBHOOK_CONFIGURED", flush=True)
            return
    except urllib.error.HTTPError as exc:
        print("DIAG_BOOT_HTTP",exc.code,flush=True)
        return
    except Exception as exc:
        print("DIAG_BOOT_ERROR",type(exc).__name__,flush=True)
        return
    offset = None
    print("DIAG_POLLING_STARTED", flush=True)
    while True:
        try:
            payload = {"timeout":15,"allowed_updates":["message"],"limit":30}
            if offset is not None:
                payload["offset"] = offset
            updates = api("getUpdates",payload,timeout=25) or []
            for update in updates:
                offset = max(offset or 0, update["update_id"]+1)
                response = reply_for(update,owner_id,started)
                if response:
                    try:
                        api("sendMessage",{"chat_id":owner_id,"text":response})
                        print("DIAG_OWNER_REPLY_OK",flush=True)
                    except Exception as exc:
                        print("DIAG_REPLY_ERROR",type(exc).__name__,flush=True)
            print("DIAG_POLL_OK",round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1),"MiB",flush=True)
        except urllib.error.HTTPError as exc:
            print("DIAG_POLL_HTTP",exc.code,flush=True)
            time.sleep(10)
        except Exception as exc:
            print("DIAG_POLL_ERROR",type(exc).__name__,flush=True)
            time.sleep(5)

if __name__ == "__main__":
    main()
