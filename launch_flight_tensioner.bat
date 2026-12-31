@echo off
if not defined _IS_MINIMIZED (
    set "_IS_MINIMIZED=1"
    start "" /min "%~f0" %*
    exit /b
)
cd /d "%~dp0"
echo Starting MAIRA FlightTensioner (DCS Warbird G-Tensioner)...
echo Dashboard will open at http://127.0.0.1:8765 (minimizes to Windows system tray)
python -m flight_tensioner.main %*
if errorlevel 1 (
    echo.
    echo FlightTensioner exited with an error. Press any key to close.
    pause >nul
)
