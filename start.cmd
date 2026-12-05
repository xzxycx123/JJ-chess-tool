@echo off
cd /d "%~dp0"
python -B app.py
if errorlevel 1 (
    echo.
    echo Run "python -m pip install -r requirements.txt" to install the Python dependency.
    pause
)
