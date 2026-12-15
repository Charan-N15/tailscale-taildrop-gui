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
- Windows 10 or 11 (64 bit). macOS and Linux support to be added later
- Tailscale installed and logged in
- Taildrop turned on for your tailnet

## Install
Download the latest zip from [Releases](../../releases) and unzip it to run `Taildrop GUI Sender.exe`.

## How to Use
1. Tick devices you want to send to
2. Add files however you want to
3. Press **Send to X devices**.

Once finished, the **To** column will indicate whether the transfer to each device succeeded or failed (only if `Clear the list after sending` is disabled in settings)
If something fails, press the **Retry** button that will pop up to resend only the failed files to only the failed devices. 


Press the **History** button to view your history
- View the files you have sent using the **Sent** button.
- You can also view the files you have received ONLY while the app is running with the **Received** button.

## Settings

**This is not all of the settings but some that might require a little explanation.**

- `Clear the list after sending` - This will clear up files that have completed being sent to all devices successfully. If it fails to at least one device, the file will not be cleared and you will have a chance to retry sending.
- `Zip folders automatically` - This allows folders to be sent over Taildrop
- `Save received files to` - By default, Taildrop saves files you receive to your Download folder. This allows you to change that, but it only works while the app is running. This is because the app moves each received file after Tailscale drops it into downloads.
- `Add to the explorer Send To menu` - This adds the app to the context menu when you right click on a file in File Explorer, so you can open the app once you hover over `Send to`


## Build from source
Needs Python 3.15. From the project folder, run
```powershell
.\build.ps1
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
license texts are included in the release zip, in the `licenses` folder.

## Not affiliated with Tailscale

This is an independent project. It is not made, endorsed or supported by Tailscale Inc.
Tailscale and Taildrop are trademarks of Tailscale Inc.

