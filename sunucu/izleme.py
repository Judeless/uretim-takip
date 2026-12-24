# -*- coding: utf-8 -*-
"""SUNUCU İZLEME (kullanıcı 2026-12-24): uygulama / sayaç servisi / internet adresi yanıt
veriyor mu, disk doluyor mu, gece yedeği alınmış mı? Sorun çıkınca ve düzelince mail atar.

Saglik_Izle.ps1 (Görev Zamanlayıcı, 10 dakikada bir) çağırır; uygulamadan AYRI süreçtir —
uygulama çökünce de çalışır. Yalnız OKUR: servis başlatmaz, durdurmaz.
Sınırı: sunucu tamamen kapanır ya da internetsiz kalırsa mail de gidemez."""
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DURUM = os.path.join(KOK, 'data', 'izleme.json')
HATIRLAT_SAAT = 6


def _http(url):
    """None = sağlam, metin = sorun. 4xx de 'ayakta' demektir (uygulama yanıt verdi)."""
    try:
        istek = urllib.request.Request(url, headers={'User-Agent': 'forge-izleme'})
        with urllib.request.urlopen(istek, timeout=20) as r:
            r.read(200)
        return None
    except urllib.error.HTTPError as e:
        return None if e.code < 500 else f'HTTP {e.code}'
    except Exception as e:
        return f'{type(e).__name__}: {getattr(e, "reason", e)}'[:160]


def kontroller(genel_adres):
    k = {'Uygulama (5000)': lambda: _http('http://127.0.0.1:5000/api/ayarlar'),
         'Sayaç servisi (5001)': lambda: _http('http://127.0.0.1:5001/')}
    if genel_adres:
        k['İnternet adresi'] = lambda: _http(genel_adres.rstrip('/') + '/api/ayarlar')
    return k


def _disk():
    bos = shutil.disk_usage(KOK).free / 1024 ** 3
    return f'yalnız {bos:.1f} GB boş yer kaldı' if bos < 10 else None


def _yedek(simdi):
    sys.path.insert(0, KOK)
    import db_yedek
    cfg = _oto().get('db_yedek') or {}
    if cfg.get('etkin') is False:
        return None
    k = db_yedek.ana_klasor(cfg)
    y = [os.path.getmtime(os.path.join(k, a)) for a in (os.listdir(k) if os.path.isdir(k) else [])
         if db_yedek._AD.match(a)]
    if not y:
        return None                      # ilk yedek henüz alınmadı (kurulum günü)
    saat = (simdi.timestamp() - max(y)) / 3600
    return f'son yedek {saat:.0f} saat önce alındı' if saat > 30 else None


def _oto():
    try:
        with open(os.path.join(KOK, 'as400', 'oto_config.json'), encoding='utf-8-sig') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _oku():
    try:
        with open(DURUM, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'acik': {}, 'olaylar': []}


def mail(konu, govde):
    sys.path.insert(0, KOK)
    import mail_raporu as mr
    cfg = mr.config_yukle()
    if not cfg or not cfg.get('etkin') or not mr.host_uygun(cfg):
        return 'mail yapılandırılmamış'
    kime = [a for a in ((_oto().get('agent_nobeti') or {}).get('alicilar') or []) if a] \
        or [a for a in [cfg.get('gonderen')] if a]
    if not kime:
        return 'alıcı yok'
    (mr._outlook_gonder(kime, konu, govde, None, None) if mr.yontem_al(cfg) == 'outlook'
     else mr._smtp_gonder(cfg, kime, konu, govde, None, None))
    return ''


def degerlendir(durum, sorunlar, simdi):
    """Mail gerektiren olayları çıkarır; durum['acik']i günceller. (yeni/süren, düzelen)"""
    zaman = simdi.strftime('%Y-%m-%d %H:%M:%S')
    acik, bildir, duzelen = durum.setdefault('acik', {}), [], []
    for ad, neden in sorunlar.items():
        a = acik.setdefault(ad, {'basladi': zaman, 'son_mail': ''})
        a['neden'] = neden
        son = datetime.strptime(a['son_mail'], '%Y-%m-%d %H:%M:%S') if a['son_mail'] else None
        if son is None or (simdi - son).total_seconds() >= HATIRLAT_SAAT * 3600:
            bildir.append((ad, neden, a['basladi']))
    for ad in [x for x in acik if x not in sorunlar]:
        duzelen.append((ad, acik.pop(ad)))
    return bildir, duzelen


def calistir(uyari='', simdi=None, bekle=30, gonder=mail):
    simdi = simdi or datetime.now()
    try:
        with open(os.path.join(KOK, 'data', 'kurulum.json'), encoding='utf-8-sig') as f:
            adres = ((json.load(f) or {}).get('marka') or {}).get('alan_adi') or ''
    except Exception:
        adres = 'https://coflemanage.online'
    k = kontroller(adres)
    sorun = {ad: n for ad, n in ((ad, f()) for ad, f in k.items()) if n}
    if sorun:                            # yeniden başlama anı yanlış alarm olmasın: bekle, bir daha sor
        time.sleep(bekle)
        sorun = {ad: n for ad, n in ((ad, k[ad]()) for ad in sorun) if n}
    for ad, f in (('Disk', _disk), ('Veritabanı yedeği', lambda: _yedek(simdi))):
        try:
            n = f()
        except Exception as e:
            n = None
            print(f'{ad} kontrol edilemedi: {e}')
        if n:
            sorun[ad] = n
    if uyari.strip():
        sorun['Sunucu kaynakları'] = uyari.strip()[:400]
    d = _oku()
    bildir, duzelen = degerlendir(d, sorun, simdi)
    zaman = simdi.strftime('%Y-%m-%d %H:%M:%S')
    satir = [f'SORUN  {ad}: {n} (başladı {b[11:16]})' for ad, n, b in bildir] \
        + [f'DÜZELDİ  {ad} (başlamıştı {a["basladi"]})' for ad, a in duzelen if a['son_mail']]
    mail_hata = ''
    if satir:
        konu = 'Cofle Forge — ' + ('SORUN: ' + ', '.join(ad for ad, _, _ in bildir) if bildir else 'sunucu düzeldi')
        try:
            mail_hata = gonder(konu, '\n'.join(satir) + f'\n\nKontrol: {zaman}\n'
                               'Yanıt vermeyen servis için sunucuda: nssm start cofle-app / cofle-pilot\n')
        except Exception as e:
            mail_hata = f'{type(e).__name__}: {e}'
        if not mail_hata:                # gitmeyen mail bir sonraki turda yeniden denenir
            for ad, _, _ in bildir:
                d['acik'][ad]['son_mail'] = zaman
        d['olaylar'] = ([{'zaman': zaman, 'metin': s, 'mail': mail_hata or 'gönderildi'} for s in satir]
                        + d.get('olaylar', []))[:60]
    d.update(son=zaman, saglam=sorted(set(k) | {'Disk', 'Veritabanı yedeği'} - set(sorun)), mail_hata=mail_hata)
    d['saglam'] = [x for x in d['saglam'] if x not in sorun]
    os.makedirs(os.path.dirname(DURUM), exist_ok=True)
    with open(DURUM + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(DURUM + '.tmp', DURUM)
    return d


if __name__ == '__main__':
    sys.stdout.reconfigure(errors='replace')
    calistir(' '.join(sys.argv[1:]))
