# -*- coding: utf-8 -*-
"""OTOMATİK VERİTABANI YEDEĞİ (kullanıcı 2026-12-24).

Her gece uretim.db ve pilot.db'nin tutarlı kopyası (SQLite backup API — yazım sürerken de
bozulmaz) kontrol edilip tek zip'e konur:
    <uygulamanın üst klasörü>/yedek/db/forge_db_2026-12-24.zip     (Cofle: C:\\cofle\\yedek\\db)
Son 14 gün + her ayın ilk yedeği (12 ay) saklanır. 'ikinci_klasor' verilirse zip oraya da
kopyalanır — asıl koruma odur: aynı diskteki yedek, disk giderse birlikte gider.
Yalnız kendi ürettiği forge_db_*.zip dosyalarını siler."""
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime, timedelta

KOK = os.path.dirname(os.path.abspath(__file__))
_AD = re.compile(r'^forge_db_(\d{4}-\d{2}-\d{2})\.zip$')
_KILIT = threading.Lock()


def ana_klasor(cfg):
    ust = os.path.dirname(KOK)
    if os.path.dirname(ust) == ust:      # uygulama doğrudan C:\\ altında (Aspanda) → kendi klasörü
        ust = KOK
    return (cfg.get('klasor') or '').strip() or os.path.join(ust, 'yedek', 'db')


def _kopya(kaynak, hedef):
    """Tutarlı kopya + bütünlük kontrolü."""
    k = sqlite3.connect(f'file:{kaynak}?mode=ro', uri=True, timeout=30)
    try:
        h = sqlite3.connect(hedef)
        try:
            k.backup(h)
            sonuc = h.execute('PRAGMA quick_check').fetchone()[0]
            if sonuc != 'ok':
                raise RuntimeError(f'{os.path.basename(kaynak)} kopyası bozuk: {sonuc}')
        finally:
            h.close()
    finally:
        k.close()


def saklanacaklar(adlar, bugun, gun=14, ay=12):
    """Silinmeyecek dosya adları: son `gun` gün + son `ay` ayın İLK yedeği."""
    t = sorted((m.group(1), a) for a in adlar for m in [_AD.match(a)] if m)
    sinir = (bugun - timedelta(days=gun - 1)).strftime('%Y-%m-%d')
    ilkler = {}
    for gunu, ad in t:
        ilkler.setdefault(gunu[:7], ad)
    return {ad for gunu, ad in t if gunu >= sinir} | {ilkler[a] for a in sorted(ilkler)[-ay:]}


def _temizle(klasor, bugun, cfg):
    adlar = [a for a in os.listdir(klasor) if _AD.match(a)]
    kal = saklanacaklar(adlar, bugun, int(cfg.get('gun') or 14), int(cfg.get('ay') or 12))
    for a in adlar:
        if a not in kal:
            os.remove(os.path.join(klasor, a))


def al(dbler, cfg, simdi=None):
    """dbler: {zip içindeki ad: yol}. Sonuç sözlüğü döner; ana yedek alınamazsa istisna."""
    simdi = simdi or datetime.now()
    klasor = ana_klasor(cfg)
    ad = f'forge_db_{simdi:%Y-%m-%d}.zip'
    with _KILIT:
        os.makedirs(klasor, exist_ok=True)
        gerek = sum(os.path.getsize(y) for y in dbler.values() if os.path.exists(y))
        if shutil.disk_usage(klasor).free < gerek * 2 + 200 * 1024 ** 2:
            raise RuntimeError(f'Diskte yer az — yedek için en az {gerek * 2 // 1024 ** 2 + 200} MB boş alan gerekli')
        gecici = tempfile.mkdtemp(prefix='_yedek_', dir=klasor)
        try:
            zip_g = os.path.join(gecici, ad)
            with zipfile.ZipFile(zip_g, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for ic_ad, yol in dbler.items():
                    if not os.path.exists(yol):
                        continue
                    k = os.path.join(gecici, ic_ad)
                    _kopya(yol, k)
                    z.write(k, ic_ad)
                    os.remove(k)
                icerik = z.namelist()
            if 'uretim.db' not in icerik:
                raise RuntimeError('uretim.db bulunamadı')
            hedef = os.path.join(klasor, ad)
            os.replace(zip_g, hedef)
        finally:
            shutil.rmtree(gecici, ignore_errors=True)
        _temizle(klasor, simdi, cfg)
        sonuc = {'zaman': simdi.strftime('%Y-%m-%d %H:%M:%S'), 'dosya': hedef, 'icerik': icerik,
                 'boyut_mb': round(os.path.getsize(hedef) / 1024 ** 2, 1), 'ikinci': '', 'ikinci_hata': '', 'hata': ''}
        ikinci = (cfg.get('ikinci_klasor') or '').strip()
        if ikinci:
            try:
                os.makedirs(ikinci, exist_ok=True)
                y = os.path.join(ikinci, ad)
                shutil.copyfile(hedef, y + '.tmp')
                if os.path.getsize(y + '.tmp') != os.path.getsize(hedef):
                    raise OSError('kopya boyutu tutmuyor')
                os.replace(y + '.tmp', y)
                _temizle(ikinci, simdi, cfg)
                sonuc['ikinci'] = y
            except Exception as e:
                sonuc['ikinci_hata'] = f'{type(e).__name__}: {e}'
        return sonuc


def liste(cfg):
    k = ana_klasor(cfg)
    if not os.path.isdir(k):
        return []
    return [{'ad': a, 'gun': _AD.match(a).group(1), 'mb': round(os.path.getsize(os.path.join(k, a)) / 1024 ** 2, 1)}
            for a in sorted(os.listdir(k), reverse=True) if _AD.match(a)]


def bugun_alindi(cfg):
    return os.path.exists(os.path.join(ana_klasor(cfg), f'forge_db_{datetime.now():%Y-%m-%d}.zip'))


def durum_yaz(conn, sonuc):
    conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('db_yedek_son', ?)",
                 (json.dumps(sonuc, ensure_ascii=False),))
    conn.commit()


def durum_oku(conn):
    r = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar='db_yedek_son'").fetchone()
    try:
        return json.loads(r[0]) if r else None
    except ValueError:
        return None
