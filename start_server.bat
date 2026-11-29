@echo off
REM ---------------------------------------------------------------
REM Start the platform server (FastAPI, default http://0.0.0.0:8000)
REM
REM Usage:
REM   start_server.bat           run in foreground (Ctrl+C to stop)
REM   start_server.bat detach    run in background, detached from the
REM                              current terminal (survives its close)
REM   start_server.bat stop      stop whatever is listening (port from
REM                              SENSOR_PORT, default 8000)
REM
REM Logs when detached: server\server_out.log / server\server_err.log
REM Env overrides: SENSOR_HOST / SENSOR_PORT / SENSOR_DB / SENSOR_TOKEN
REM
REM NOTE: "detach" does NOT inherit env vars of the calling shell (the process
REM is created by WMI, so it gets the host's environment). If you rely on
REM SENSOR_TOKEN / SENSOR_PORT set only in your shell, use foreground mode, or
REM set them as system/user environment variables first.
REM ---------------------------------------------------------------
REM Remember the caller's CWD: a batch file runs in the *caller's* cmd, so a bare
REM "cd /d" would silently move the caller's working directory as well.
set "CALLER_DIR=%CD%"
cd /d "%~dp0server"

if /i "%~1"=="detach" goto detach
if /i "%~1"=="stop" goto stop
python -u main.py
set "RC=%errorlevel%"
cd /d "%CALLER_DIR%"
exit /b %RC%

:detach
REM WMI creates the process, so it is NOT a child of this shell / terminal:
REM closing the terminal (or the IDE recycling it) will not kill the server.
echo Starting server in background (detached)...
powershell -NoProfile -Command "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine='cmd.exe /c python -u main.py 1> server_out.log 2> server_err.log'; CurrentDirectory='%~dp0server'}; if ($r.ReturnValue -eq 0) { 'detached pid=' + $r.ProcessId } else { 'FAILED ReturnValue=' + $r.ReturnValue }"
cd /d "%CALLER_DIR%"
exit /b 0

:stop
if not defined SENSOR_PORT set "SENSOR_PORT=8000"
echo Stopping process listening on port %SENSOR_PORT% ...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %SENSOR_PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Stop-Process -Id $_ -Force; 'stopped pid=' + $_ }"
cd /d "%CALLER_DIR%"
exit /b 0