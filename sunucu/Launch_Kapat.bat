@echo off
chcp 65001 >nul
REM ============================================================
REM   ACIK LAUNCH TEMIZLIGI (2026-12-25) - TK2
REM   Kalani 15 adetten az olan ve 01.12.2026 oncesi alinmis
REM   launchlari 0 adet + S ile kapatir.
REM   ONCE LISTEYI GOSTERIR, onay yazilmadan AS400'e yazmaz.
REM   promanage (RDP) oturumunda calistirin (AS400 sifresi kasada).
REM   ONCE Guncelle.bat calismis olmali.
REM ============================================================
cd /d C:\cofle\uretim_takip || (echo [HATA] C:\cofle\uretim_takip yok & pause & exit /b 1)
set "PY=C:\Program Files\Python313\python.exe"
if not exist "as400\launch_kapat.py" (echo [HATA] as400\launch_kapat.py yok - once Guncelle.bat & pause & exit /b 1)

"%PY%" as400\launch_kapat.py
echo.
pause
