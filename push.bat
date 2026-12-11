@echo off
cd /d "%~dp0"
if "%~1"=="" (
  echo.
  echo   Usage:  push.bat  https://github.com/YOURNAME/douyin-scheduler.git
  echo.
  echo   Step 1: create an EMPTY repo on github.com (no README, no .gitignore)
  echo   Step 2: run this bat with the repo URL
  echo.
  pause
  exit /b
)
git remote remove origin 2>nul
git remote add origin %~1
git branch -M main
git push -u origin main
echo.
echo   Done. Open %~1 in browser.
pause
