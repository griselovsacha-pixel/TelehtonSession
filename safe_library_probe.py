"""Independent runtime budget check, no application imports or credentials."""
import sys
import resource
import time

def rss():
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)

print("LIBRARY_PROBE_STARTED", "peak_mib", rss(), flush=True)
try:
    import aiogram
    print("AIOGRAM_IMPORT_OK", "peak_mib", rss(), flush=True)
    # Only constructs a neutral dispatcher; no bot token or real updates.
    dispatcher = aiogram.Dispatcher()
    print("DISPATCHER_INIT_OK", "peak_mib", rss(), flush=True)
except Exception as exc:
    print("LIBRARY_PROBE_ERROR", type(exc).__name__, flush=True)
while True:
    print("LIBRARY_PROBE_ALIVE", "peak_mib", rss(), flush=True)
    time.sleep(15)
