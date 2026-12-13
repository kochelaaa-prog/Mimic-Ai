@echo off
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (set PY=python) else (set PY=py)
%PY% -m pip install -r requirements.txt
%PY% -m pip install --upgrade edge-tts aiohttp certifi
%PY% -m pip install rhvoice-wrapper rhvoice-wrapper-bin rhvoice-wrapper-data
%PY% mimic.py
pause
