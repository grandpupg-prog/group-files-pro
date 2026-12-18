@echo off
setlocal
cd /d %~dp0
echo === Group Files Pro - building Windows EXE ===
py -3 --version || (echo Python 3.11+ is required & pause & exit /b 1)
if not exist .venv py -3 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements-build.txt
python tools\restore_assets.py
python -m unittest discover -s tests -v || (echo Tests failed & pause & exit /b 1)
pyinstaller --clean --noconfirm GroupFilesPro.spec || (echo Build failed & pause & exit /b 1)
echo.
echo Done: dist\GroupFilesPro.exe
pause
