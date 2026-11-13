@echo off
REM MIRA — development launcher (console visible, logs on screen).
REM For normal use launch MIRA.vbs or the desktop shortcut instead.

chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" main.py %*
) else (
    py -3.12 main.py %*
)

if errorlevel 1 (
    echo.
    echo MIRA sonlandi ^(kod %errorlevel%^).
    pause
)
