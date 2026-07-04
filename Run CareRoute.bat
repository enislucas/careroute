@echo off
REM Run CareRoute.bat - double-click launcher for the CareRoute demo.
REM Uses the project's own venv interpreter, from this .bat's own folder,
REM so it works regardless of the current working directory it's launched from.
REM This intentionally opens a browser tab (python -m careroute demo does that
REM by default) - that's the desired experience for a double-click launch.

cd /d "%~dp0"
".venv\Scripts\python.exe" -m careroute demo
pause
