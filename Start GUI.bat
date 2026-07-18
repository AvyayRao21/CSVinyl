@echo off
title CSVinyl - GUI server
cd /d "%~dp0"
echo Starting the CSVinyl GUI...
echo Keep THIS window open while you use the page - closing it stops the tool.
echo (Downloads already finished are always safe.)
echo.
py web_gui.py
pause
