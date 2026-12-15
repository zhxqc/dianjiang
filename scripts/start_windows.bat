@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0.."
set PYTHONUTF8=1
if exist ".venv\Scripts\dianjiang.exe" (
    ".venv\Scripts\python.exe" -c "import ruamel.yaml, pywinauto, pyperclip, websockets" >nul 2>nul && goto launch
)
where uv >nul 2>nul
if errorlevel 1 goto usepip
if not exist ".venv\Scripts\python.exe" (
    uv venv --python 3.11 || goto fail
)
uv pip install --python ".venv\Scripts\python.exe" -e ".[windows,cdp]" || goto fail
goto launch
:usepip
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -m pip install -e ".[windows,cdp]" || goto fail
:launch
".venv\Scripts\dianjiang.exe"
if errorlevel 1 goto fail
exit /b 0
:fail
echo 请确认已安装 Git、Python 3.11+ 或 uv，且 8765 端口可用。
pause
exit /b 1
