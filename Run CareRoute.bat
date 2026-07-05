@echo off
REM Run CareRoute.bat - double-click launcher for the CareRoute demo.
REM Uses the project's own venv interpreter ONLY (never a system/global
REM Python), from this .bat's own folder, so it works regardless of the
REM current working directory it's launched from. python -m careroute demo
REM opens a browser tab itself once the server is confirmed healthy - that's
REM the desired experience for a double-click launch, so this script doesn't
REM open one itself.

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo.
    echo CareRoute's virtual environment is missing: .venv\Scripts\python.exe not found.
    echo From this folder, run:
    echo     python -m venv .venv
    echo     .venv\Scripts\pip install -e .
    echo.
    pause
    exit /b 1
)

echo CareRoute - home-care nurse routing demo
echo Starting up... a browser tab opens automatically once it's ready.
echo Close this window (or press Ctrl+C) to stop the demo.
echo.

".venv\Scripts\python.exe" -m careroute demo
if errorlevel 1 (
    echo.
    echo CareRoute exited with an error - see the messages above for details.
    pause
)
