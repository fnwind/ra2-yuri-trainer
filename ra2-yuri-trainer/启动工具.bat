@echo off
cd /d "%~dp0"

rem --- Locate Python 3: system PATH -> uv shims -> uv installs -> WorkBuddy bundled ---
set "PY="

rem 1) plain python on PATH
where python >nul 2>nul && set "PY=python"

rem 2) uv generated shims (python3.14.exe / python3.13.exe / ...)
if not defined PY for %%V in (14 13 12 11 10) do (
  if exist "%USERPROFILE%\.local\bin\python3.%%V.exe" set "PY=%USERPROFILE%\.local\bin\python3.%%V.exe"
)

rem 3) uv managed interpreters under AppData\Roaming\uv\python
if not defined PY (
  for /d %%D in ("%APPDATA%\uv\python\cpython-3.*-windows-x86_64-none") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
)

rem 4) WorkBuddy bundled python (fallback)
if not defined PY (
  for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do if exist "%%D\python.exe" set "PY=%%D\python.exe"
)

rem 5) conventional install locations
if not defined PY if exist "C:\Python313\python.exe" set "PY=C:\Python313\python.exe"
if not defined PY if exist "C:\Python312\python.exe" set "PY=C:\Python312\python.exe"

if not defined PY (
  echo [ERROR] Python 3 not found. Install Python or add it to PATH.
  pause
  exit /b 1
)

echo Using Python: %PY%
echo Starting server, browser will open shortly.
echo Keep this window open while using the tool.
echo.

"%PY%" server.py
