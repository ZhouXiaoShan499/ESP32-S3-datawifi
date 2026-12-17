@echo off
REM Run the local inference worker: vision + ASR inference on this PC,
REM results written back to the VPS (VPS only stores and aggregates data).
REM
REM Usage:
REM   run_worker.bat              keep running (20 s per round)
REM   run_worker.bat --once       single round, for troubleshooting
REM   run_worker.bat --status     print the inference status seen by the VPS
REM
REM Python: the project uses D:\anaconda\python.exe (torch / vosk / numpy are
REM installed there). Falls back to "python" on PATH when that path is absent.
REM Credentials come from sdkconfig (CONFIG_SENSOR_BASIC_USER / _PASS) or
REM the VPS_USER / VPS_PASS environment variables.
cd /d "%~dp0"

set "PY=D:\anaconda\python.exe"
if not exist "%PY%" set "PY=python"

echo [worker] python  = %PY%
echo [worker] endpoint = VPS_BASE or the default in server\remote_worker.py
"%PY%" server\remote_worker.py %*
echo [worker] exit=%errorlevel%

REM Keep the window open when launched by double click.
if "%~1"=="" pause
