@echo off
title Cofle Forge - Testler
cd /d "%~dp0"
echo    Testler calisiyor (gercek veriye dokunmaz, 10-15 saniye)...
set PYTHONIOENCODING=utf-8
python -m unittest discover -s testler > "%TEMP%\forge_test.txt" 2>&1
set SONUC=%errorlevel%
if %SONUC%==0 (
  echo    [OK] Tum testler gecti.
) else (
  echo.
  echo    [HATA] Testler gecmedi:
  findstr /B /C:"FAIL" /C:"ERROR" /C:"AssertionError" /C:"SyntaxError" /C:"Ran " "%TEMP%\forge_test.txt"
  echo    Ayrinti: %TEMP%\forge_test.txt
)
if "%1"=="" pause
exit /b %SONUC%
