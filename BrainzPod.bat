@echo off
title BrainzPod
cd /d "%~dp0"

python brainzpod_gui.py
if errorlevel 1 (
    echo.
    echo BrainzPod exited with an error. See the message above.
    pause
)
