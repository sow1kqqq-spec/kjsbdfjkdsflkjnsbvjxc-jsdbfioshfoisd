@rem Batch | Telegram group_bot | Windows cmd, Python 3.13 | engine N/A
@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
".venv\Scripts\python.exe" -B bot.py
:failed
pause
