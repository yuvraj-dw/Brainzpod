@echo off
title BrainzPod
cd /d "%~dp0"

where pythonw >nul 2>nul
if errorlevel 1 (
    echo Starting BrainzPod with a console window...
    python brainzpod_gui.py
    if errorlevel 1 pause
) else (
    start "" pythonw brainzpod_gui.py
)
