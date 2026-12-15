"""Checks that a built app starts on this system: run it with a fake Tailscale CLI and scratch settings folders,
wait until it has fully started (it writes instance.json), check it keeps running, then stop it.
No real Tailscale, nothing sent, no window needed (Qt's offscreen platform), so it runs on build machines.

    python dev/smoke_test.py <app>
<app> is the .exe, the program inside the Linux folder, the .app on macOS, or an AppImage.
"""

import json
import os
import subprocess
import sys
import tempfile
import time

TARGETS = "100.64.0.1\tlaptop\t\n100.64.0.2\tphone\toffline; last seen 2h ago\n"


def fake_tailscale(folder):
    """A `tailscale` that lists two devices and fails everything else (as if Tailscale were busy)."""
    if sys.platform == "win32":
        path = os.path.join(folder, "tailscale.cmd")
        lines = "".join(f"echo {line}\n" for line in TARGETS.splitlines())
        with open(path, "w") as f:
            f.write('@echo off\nif "%1 %2 %3"=="file cp --targets" (\n' + lines + "exit /b 0\n)\nexit /b 1\n")
    else:
        path = os.path.join(folder, "tailscale")
        with open(path, "w") as f:
            f.write('#!/bin/sh\nif [ "$1 $2 $3" = "file cp --targets" ]; then\n'
                    f"printf '{TARGETS.replace(chr(9), chr(92) + 't').replace(chr(10), chr(92) + 'n')}'\n"
                    "exit 0\nfi\nsleep 2\nexit 1\n")
        os.chmod(path, 0o755)


def main():
    app = os.path.abspath(sys.argv[1])
    if app.endswith(".app"):
        name = os.path.splitext(os.path.basename(app))[0]
        app = os.path.join(app, "Contents", "MacOS", name)
    scratch = tempfile.mkdtemp(prefix="tgs-smoke-")
    bin_dir = os.path.join(scratch, "bin")
    home = os.path.join(scratch, "home")
    os.makedirs(bin_dir)
    os.makedirs(os.path.join(home, "Downloads"))
    fake_tailscale(bin_dir)
    env = dict(os.environ)
    env.update({
        "PATH": bin_dir + os.pathsep + env.get("PATH", ""),
        "HOME": home,  # macOS and Linux settings live under the home folder
        "APPDATA": os.path.join(scratch, "appdata"),
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "TEMP": os.path.join(scratch, "temp"),
        "TMP": os.path.join(scratch, "temp"),
        "TMPDIR": os.path.join(scratch, "temp"),
        "QT_QPA_PLATFORM": "offscreen",
        "APPIMAGE_EXTRACT_AND_RUN": "1",  # an AppImage runs without FUSE
    })
    os.makedirs(env["TEMP"])
    if sys.platform == "win32":
        app_dir = os.path.join(env["APPDATA"], "TaildropGUISender")
    elif sys.platform == "darwin":
        app_dir = os.path.join(home, "Library", "Application Support", "TaildropGUISender")
    else:
        app_dir = os.path.join(env["XDG_CONFIG_HOME"], "TaildropGUISender")
    instance = os.path.join(app_dir, "instance.json")

    log = open(os.path.join(scratch, "app.log"), "w+")
    start = time.time()
    proc = subprocess.Popen([app], env=env, stdout=log, stderr=subprocess.STDOUT, cwd=scratch)
    ok = False
    try:
        while time.time() - start < 60:
            if proc.poll() is not None:
                break
            if os.path.exists(instance):
                try:
                    with open(instance) as f:
                        ok = "port" in json.load(f)
                except (OSError, ValueError):
                    pass
                if ok:
                    break
            time.sleep(0.2)
        if ok:
            print(f"started in {time.time() - start:.2f} s")
            time.sleep(5)  # devices load, timers run: it must still be running
            ok = proc.poll() is None
            print("still running after 5 s" if ok else f"exited with code {proc.returncode}")
        else:
            print("did not start" if proc.poll() is None else f"exited with code {proc.returncode}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        log.seek(0)
        output = log.read().strip()
        if output:
            print("app output:\n" + output)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
