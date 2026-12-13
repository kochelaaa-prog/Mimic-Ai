@echo off
cd /d "%~dp0"
echo ===== Building Mimic.exe =====
where py >nul 2>nul
if errorlevel 1 (set PY=python) else (set PY=py)
%PY% -m pip install --upgrade pip
%PY% -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto err
%PY% -m pip install --upgrade edge-tts aiohttp certifi
set VOICEOPT=
%PY% -m pip install screen-brightness-control wmi
if not errorlevel 1 set VOICEOPT=--collect-all screen_brightness_control --collect-all wmi
%PY% -m pip install rhvoice-wrapper rhvoice-wrapper-bin rhvoice-wrapper-data
if errorlevel 1 (
  echo.
  echo WARNING: RHVoice engine packages were not installed. Mimic will use a backup voice.
  echo.
) else (
  set VOICEOPT=%VOICEOPT% --collect-all rhvoice_wrapper --collect-all rhvoice_wrapper_bin --collect-all rhvoice_wrapper_data
)
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --name Mimic --icon mimic.ico --add-data "mimic.ico;." --collect-all speech_recognition --collect-all sounddevice --collect-all _sounddevice_data --collect-all edge_tts --collect-all pycaw --collect-all comtypes --collect-data certifi %VOICEOPT% mimic.py
if errorlevel 1 goto err
copy /y dist\Mimic.exe Mimic.exe >nul
echo.
echo DONE! Mimic.exe is in this folder. Keep the "voices" folder next to it.
pause
exit /b 0
:err
echo.
echo BUILD FAILED. Make sure Python 3.9+ is installed with "Add Python to PATH".
pause
exit /b 1
