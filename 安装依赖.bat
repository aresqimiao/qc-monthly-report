@echo off
chcp 936 >nul
cd /d "%~dp0"
title 检验科室内质控月报 - 安装运行环境 V1.00

where python >nul 2>&1
if errorlevel 1 (
    echo 未检测到 Python。
    echo 请先安装 Python 3.12 或更高版本，并在安装时勾选“加入 PATH”。
    pause
    exit /b 1
)

python -c "import sys; exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 (
    echo 当前 Python 版本低于 3.12，请升级后重试。
    pause
    exit /b 1
)

echo 正在创建虚拟环境 .venv ...
python -m venv .venv
if errorlevel 1 (
    echo 虚拟环境创建失败。
    pause
    exit /b 1
)

echo 正在安装依赖 ...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo 依赖安装失败。请检查网络连接，或配置国内镜像源后重试。
    pause
    exit /b 1
)

echo 运行环境安装完成，请运行 运行.bat 启动程序。
pause
