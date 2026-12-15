@echo off
REM ============================================================
REM   CAD PAYLASIM KIMLIGI (2026-12-15) - Kod Sorgu > R=Resim
REM   cofle-app servisi (LocalSystem) \\192.168.1.17\pccad'a kimliksiz giremiyor.
REM   Bu betik etki alani kullanici + sifresini sorar, paylasima baglanarak dener,
REM   basariliysa data\cad_kimlik.dat'a SIFRELI yazar (yalniz bu sunucu cozer).
REM   Sifre ekranda gorunmez, dosyada duz metin olmaz. Servis restart GEREKMEZ.
REM   ONCE Guncelle.bat calismis olmali (betik oradan gelir).
REM ============================================================
net session >nul 2>&1 || (powershell -Command "Start-Process '%~f0' -Verb RunAs" & exit /b)
cd /d C:\cofle\uretim_takip || (echo [HATA] C:\cofle\uretim_takip yok & pause & exit /b 1)
set "PY=C:\Program Files\Python313\python.exe"
if not exist "sunucu\cad_kimlik_kaydet.py" (echo [HATA] sunucu\cad_kimlik_kaydet.py yok - once Guncelle.bat & pause & exit /b 1)
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
"%PY%" sunucu\cad_kimlik_kaydet.py
