@echo off
chcp 65001 >nul
title PDF 解析（框架内置版）
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_pdf.ps1" %*
echo.
pause
