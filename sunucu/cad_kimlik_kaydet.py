# -*- coding: utf-8 -*-
"""CAD paylaşım kimliğini kaydeder (2026-12-15) — Kod Sorgu › R=Resim için.

Sunucuda cofle-app LocalSystem olarak çalışır; \\\\192.168.1.17\\pccad ise etki alanı hesabı ister.
Bu betik kullanıcı adı + şifreyi SORAR (ekranda görünmez), önce paylaşıma gerçekten bağlanarak
dener, başarılıysa data\\cad_kimlik.dat'a MAKİNE kapsamlı DPAPI ile şifreli yazar (yalnız bu
sunucu çözer) ve dosyayı yalnız SYSTEM + Yöneticiler okuyabilecek şekilde kilitler.
Uygulama yeniden başlatma istemez: panelde R=Resim → F5=Dizini yenile (ya da 10 dk içinde kendisi)."""
import getpass
import json
import os
import subprocess
import sys

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KOK)
import teknik_resim as TR  # noqa: E402


def kokler():
    try:
        with open(os.path.join(KOK, 'as400', 'oto_config.json'), encoding='utf-8') as f:
            v = (json.load(f).get('teknik_resim') or {}).get('kokler') or []
        v = [str(k).strip() for k in v if str(k).strip()]
        if v:
            return v
    except (OSError, ValueError):
        pass
    return list(TR.VARSAYILAN_KOKLER)


def main():
    kl = kokler()
    paylar = sorted({TR.paylasim(k) for k in kl if TR.paylasim(k)})
    print('=' * 60)
    print('  CAD paylaşım kimliği — Kod Sorgu teknik resim')
    print('=' * 60)
    print('  Resim klasörü:', ', '.join(kl))
    if not paylar:
        print('  [HATA] Klasör \\\\sunucu\\paylasim biçiminde değil.')
        return 1
    mevcut = TR.kimlik_kullanici()
    if mevcut:
        print('  Şu an kayıtlı kullanıcı:', mevcut)
    print()
    print('  Laptopta Z: sürücüsünü açan etki alanı hesabını yazın (örn. coflenew\\ad).')
    for deneme in range(3):
        kullanici = input('  Kullanıcı: ').strip()
        if not kullanici:
            print('  Boş geçildi — çıkılıyor.')
            return 1
        sifre = getpass.getpass('  Şifre (yazarken görünmez): ')
        hepsi = True
        for pay in paylar:
            rc = TR.ag_baglan(pay, kullanici, sifre)
            if rc:
                import ctypes
                print(f'  [HATA] {pay}: {ctypes.FormatError(rc).strip()} ({rc})')
                hepsi = False
        acik = [k for k in kl if os.path.isdir(k)]
        if hepsi and len(acik) == len(kl):
            TR.kimlik_yaz(kullanici, sifre)
            sifre = None
            # Yalnız SYSTEM (S-1-5-18) + Yöneticiler (S-1-5-32-544) okuyabilsin
            subprocess.run(['icacls', TR.KIMLIK_DOSYA, '/inheritance:r', '/grant:r', '*S-1-5-18:F', '*S-1-5-32-544:F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            print()
            print('  [OK] Bağlantı başarılı, kimlik şifreli kaydedildi:', TR.KIMLIK_DOSYA)
            print('  Panelde Kod Sorgu › R=Resim › F5=Dizini yenile (ilk tarama birkaç dakika sürer).')
            return 0
        if hepsi:
            print('  [HATA] Bağlanıldı ama klasör açılmadı:', ', '.join(k for k in kl if k not in acik))
        print('  Tekrar deneyin.' if deneme < 2 else '  Kaydedilmedi.')
    return 1


if __name__ == '__main__':
    kod = main()
    print()
    input('  Kapatmak için Enter...')
    sys.exit(kod)
