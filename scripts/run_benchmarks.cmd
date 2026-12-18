@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" benchmarks\desktop_benchmark.py %*
exit /b %errorlevel%
