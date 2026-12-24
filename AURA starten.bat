@echo off
setlocal
cd /d "%~dp0"
title AURA - Musik in Bestform

where python >nul 2>nul
if errorlevel 1 (
  echo Python wurde nicht gefunden.
  echo Bitte installiere Python 3.10 oder neuer von https://www.python.org/downloads/
  pause
  exit /b 1
)

echo Abhaengigkeiten werden geprueft ...
python -m pip install -q -r requirements.txt
if errorlevel 1 (
  echo Die Abhaengigkeiten konnten nicht installiert werden.
  echo Bitte pruefe deine Internetverbindung und versuche es erneut.
  pause
  exit /b 1
)

set AURA_OPEN_BROWSER=1
echo.
echo AURA startet auf http://127.0.0.1:5000
echo Der Browser oeffnet sich automatisch.
echo Zum Beenden dieses Fenster schliessen oder Strg+C druecken.
echo.
python app.py
if errorlevel 1 pause
