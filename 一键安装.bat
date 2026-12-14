@echo off
chcp 65001 >nul
title PDF 解析框架 - 一键安装环境
echo ============================================================
echo   PDF Parsing Framework 环境安装
echo   建独立 venv + 装依赖（pymupdf / PyYAML / Pillow / openpyxl）
echo   已存在则只补装依赖，可重复运行
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1"
echo.
if errorlevel 1 (
  echo [失败] 安装未成功，常见原因：本机没有 Python 3.10+。
  echo        安装 Python 后重试；或用 -Python 指定解释器：
  echo        powershell -ExecutionPolicy Bypass -File bootstrap.ps1 -Python "C:\Python313\python.exe"
) else (
  echo [完成] 环境就绪。现在双击「解析PDF.bat」即可解析。
)
echo.
pause
