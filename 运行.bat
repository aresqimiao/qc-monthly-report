@echo off
chcp 936 >nul
cd /d "%~dp0"
title 检验科室内质控月报 V1.00（源码运行）

if not exist ".venv\Scripts\python.exe" (
    echo 未检测到虚拟环境 .venv。
    echo 请先运行 安装依赖.bat 创建运行环境。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "import docx, openpyxl, PIL, numpy, pandas, matplotlib, webview" >nul 2>&1
if errorlevel 1 (
    echo 运行环境缺少依赖。
    echo 请先运行 安装依赖.bat 重新安装依赖。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" main.py
if errorlevel 1 pause
