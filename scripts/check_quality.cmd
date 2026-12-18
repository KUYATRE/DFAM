@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" -m ruff check . || exit /b 1
"%PY%" scripts\metrics.py --output metrics.json %* || exit /b 1
"%PY%" -m coverage run -m unittest discover -s tests -v || exit /b 1
"%PY%" -m coverage report || exit /b 1
"%PY%" -m coverage json -o coverage.json || exit /b 1
