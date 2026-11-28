@echo off
title FE14 Live Editor
cd /d "%~dp0"
where py >nul 2>&1
if %errorlevel%==0 (py -3 fe14_editor.py) else (python fe14_editor.py)
pause
