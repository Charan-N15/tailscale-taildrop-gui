# Taildrop GUI Sender

A small desktop app for sending files, images, text, and folders to your own Tailscale devices with Taildrop.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshot-dark.png">
  <img src="docs/screenshot-light.png" alt="Taildrop GUI Sender sending files to two devices">
</picture>

## Features
- Automatic discovery of your Tailnet
- Ctrl+V, upload, drag and drop, or just type text directly
- Send as many files to one or more of your devices at once
- Easy to use interface

## Requirements
- Windows 10 or 11 (64 bit), macOS 14 or later (Apple Silicon or Intel), or Linux (64 bit, x64 or arm64)
- Tailscale installed and logged in
- Taildrop turned on for your tailnet

## Install
Download from the latest release in [Releases](../../releases).

### Windows
- **Installer:** run `Taildrop-GUI-Sender-Windows-Setup.exe`.
- **No install:** download `Taildrop-GUI-Sender-Windows.zip`, unzip it, and run `Taildrop GUI Sender.exe`.

### macOS
Use `Taildrop-GUI-Sender-macOS.dmg`

> [!NOTE]
> I don't own a Mac, so the macOS version is only built and checked automatically on GitHub. If something doesn't work, please open an issue.

### Linux
1. Download `Taildrop-GUI-Sender-Linux-x64.AppImage` (most PCs) or `Taildrop-GUI-Sender-Linux-arm64.AppImage` (Raspberry Pi and other ARM devices).
2. Make it executable and run it:
   ```bash
   chmod +x Taildrop-GUI-Sender-Linux-*.AppImage
   ./Taildrop-GUI-Sender-Linux-*.AppImage
   ```
3. Tailscale only lets root use Taildrop by default. Run this once so the app can use it:
   ```bash
   sudo tailscale set --operator=$USER
   ```

Needs a fairly recent distro (Ubuntu 22.04 or newer, Debian 12 or newer). The arm64 version needs Raspberry Pi OS Trixie (64 bit), not Bookworm.
On GNOME, the tray icon needs the AppIndicator extension.

**Receiving on Linux:** unlike Windows and macOS, Tailscale on Linux holds received files until something collects them. While the app is running, it automatically collects them into your Downloads folder (or the folder set in settings). When the app is closed, files wait until the app opens again, or until you run `tailscale file get ~/Downloads`.

## How to Use
1. Check devices you want to send to
2. Add files however you want to
3. Press **Send to X devices**.

Once finished, the **To** column will indicate whether the transfer to each device succeeded or failed (**only if `Clear the list after sending` is disabled in settings**)
If something fails, press the **Retry** button that will pop up to resend only the failed files to only the failed devices. 


The **History** button allows you to:
- View the files you have sent using the **Sent** button.
- View the files you have received ONLY while the app is running with the **Received** button.

## Settings

**This is not all of the settings but some that might require a little explanation.**

- `Clear the list after sending` - This will clear up files that have completed being sent to all devices successfully. If it fails to at least one device, the file will not be cleared and you will have a chance to retry sending.
- `Zip folders automatically` - This allows folders to be sent over Taildrop
- `Save received files to` - By default, Taildrop saves files you receive to your Download folder. This allows you to change that, but it only works while the app is running. This is because the app moves each received file after Tailscale drops it into downloads.
- `Add to the Explorer "Send to" menu` (Windows) - This adds the app to the context menu when you right click on a file in File Explorer, so you can open the app once you hover over `Send to`
- `Add to the "Open with" menu` (Linux) - Adds the app to the "Open with" menu when you right click a file in your file manager.
On macOS there is no menu setting.

## Build from source
Needs Python 3.15. From the project folder, run
```
python build.py
```

## License

Taildrop GUI Sender is released under the MIT License. See [LICENSE](LICENSE).


### Third-party software

The app is built with these, each under its own license:

| Software | License | Source |
|---|---|---|
| [Qt for Python (PySide6)](https://doc.qt.io/qtforpython-6/) and Qt 6 | GNU LGPL v3 | [code.qt.io](https://code.qt.io/) |
| [Python](https://www.python.org/) | Python Software Foundation License | [python.org](https://www.python.org/downloads/source/) |
| [PyInstaller](https://pyinstaller.org/) | GPL v2 with a special exception that allows building apps under any license | [github.com/pyinstaller](https://github.com/pyinstaller/pyinstaller) |

Qt and PySide6 are used unmodified under the GNU Lesser General Public License v3. The full
license texts are included with every download, in the `licenses` folder.

## Not affiliated with Tailscale

This is an independent project. It is not made, endorsed or supported by Tailscale Inc.
Tailscale and Taildrop are trademarks of Tailscale Inc.

