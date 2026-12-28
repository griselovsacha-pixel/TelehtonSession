"""Standalone hosting probe. Does not import or execute the application."""
import faulthandler
import os
import sys
import time
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

faulthandler.enable()
print("PROBE_STARTED", sys.version.split()[0], flush=True)

def heartbeat():
    while True:
        print("PROBE_OK", flush=True)
        time.sleep(10)

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"Pella Python probe OK\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

try:
    port = int(os.environ.get("PORT", "8080"))
    threading.Thread(target=heartbeat, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("PROBE_LISTENING", port, flush=True)
    server.serve_forever()
except Exception:
    traceback.print_exc()
    raise
