"""Measure isolated public-library import; no project code or credentials."""
import os
import subprocess
import sys
import time
from pathlib import Path

def cg(filename):
    try:
        return Path("/sys/fs/cgroup", filename).read_text().strip()
    except OSError:
        return "unavailable"

print("MEM_PROBE_STARTED", flush=True)
print("MEM_LIMIT_BYTES", cg("memory.max"), flush=True)
before = cg("memory.events")
print("MEM_EVENTS_BEFORE", before.replace("\n", ";"), flush=True)
print("CPU_STAT_BEFORE", cg("cpu.stat").replace("\n", ";"), flush=True)
child_code = "import aiogram; import resource; print('AI_IMPORT_SUCCESS', round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024,1), flush=True)"
child = subprocess.Popen([sys.executable, "-I", "-u", "-c", child_code], env={"PATH":os.defpath,"LANG":"C.UTF-8"}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
peak = 0
started = time.monotonic()
deadline = started + 120
next_report = started + 5
while child.poll() is None and time.monotonic() < deadline:
    try:
        for line in Path("/proc", str(child.pid), "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                peak=max(peak,int(line.split()[1]))
    except (OSError,ValueError):
        pass
    now = time.monotonic()
    if now >= next_report:
        print('IMPORT_PROGRESS', round(now-started,1), 'peak_mib', round(peak/1024,1), flush=True)
        next_report = now + 5
    time.sleep(0.25)
if child.poll() is None:
    print("IMPORT_TIMED_OUT", flush=True)
    child.kill()
output,_ = child.communicate(timeout=5)
if output.startswith("AI_IMPORT_SUCCESS"):
    print(output.strip(), flush=True)
print("CHILD_EXIT", child.returncode, "PEAK_RSS_MIB", round(peak/1024,1), flush=True)
print("MEM_EVENTS_AFTER", cg("memory.events").replace("\n",";"), flush=True)
print("CPU_STAT_AFTER", cg("cpu.stat").replace("\n",";"), flush=True)
while True:
    print("MEM_PROBE_ALIVE", flush=True)
    time.sleep(15)
