# POLARIS Desktop Agent

Windows desktop telemetry, distraction blocking, and focus companion for **POLARIS (LifeOS)**.

## Features

- **Foreground Window Tracking** (`main.py`): Polls active Windows applications via `pywin32` (`win32gui`, `win32process`), tracks idle time via `GetLastInputInfo`, and batches active sessions to the FastAPI backend.
- **Process Resolution & App Classification** (`app_resolver.py`, `classifier.py`): Maps raw Windows `.exe` names to readable labels and classifies apps as `productive`, `distracting`, `neutral`, or `unknown`.
- **Focus App Blocker & Overlay** (`blocker.py`, `block_overlay.py`): Terminates distracting apps during active focus/blocked periods, fires Windows toast notifications (`winotify`), and renders a full-screen CustomTkinter focus overlay.
- **Desktop GUI, Tray & Command Dock** (`gui_app.py`, `tray.py`, `command_dock.py`): Monochrome dark CustomTkinter interface, persistent `pystray` system tray icon, and global `Alt+Space` Spotlight-style Command Dock.
- **Standalone Build & Windows Installer** (`build.py`, `LifeOS_Tracker.spec`, `installer.iss`): Packages the app with PyInstaller (`LifeOS_Tracker.exe`) and Inno Setup (`POLARIS_Setup_v1.0.0.exe`).

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with LIFEOS_API_URL, LIFEOS_EMAIL, and LIFEOS_PASSWORD
python gui_app.py
```

## Build Standalone Executable

```bash
python build.py
```
