"""Time from launch until a NEW app window is visible (ignores windows already open).
Usage: time_open.py <runs> <cmd...>. Runs with a scratch APPDATA so it never talks to the user's open copy."""
import ctypes, ctypes.wintypes as wt, os, subprocess, sys, time
user32 = ctypes.windll.user32
TITLE = "Taildrop GUI Sender"
env = dict(os.environ, APPDATA=os.path.join(os.path.dirname(os.path.abspath(__file__)), "appdata_timing"))

def windows():
    found = set()
    buf = ctypes.create_unicode_buffer(256)
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, _):
        user32.GetWindowTextW(h, buf, 256)
        if buf.value == TITLE and user32.IsWindowVisible(h):
            found.add(h)
        return True
    user32.EnumWindows(cb, 0)
    return found

runs, cmd = int(sys.argv[1]), sys.argv[2:]
times = []
for i in range(runs):
    before = windows()
    t0 = time.perf_counter()
    p = subprocess.Popen(cmd, env=env)
    new = set()
    while time.perf_counter() - t0 < 30 and not new:
        new = windows() - before
        time.sleep(0.005)
    times.append(time.perf_counter() - t0)
    time.sleep(0.5)
    for h in new:
        user32.PostMessageW(h, 0x0010, 0, 0)
    try:
        p.wait(timeout=15)
    except subprocess.TimeoutExpired:
        p.kill()
    time.sleep(1.0)
print("runs:", " ".join(f"{t:.2f}s" for t in times), "| median:", f"{sorted(times)[len(times)//2]:.2f}s")
