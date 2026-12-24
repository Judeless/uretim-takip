# -*- coding: utf-8 -*-
"""Testlerin ortak zemini (2026-12-24): GEÇİCİ boş veritabanı + deneme kayıtları.

Gerçek uretim.db / pilot.db açılmaz, dış ağ (AS400, mail, bakım) kapalıdır, yazılan
ayar dosyaları geçici klasöre gider. Çalıştırmak için: Test_Et.bat"""
import os
import shutil
import socket
import sys
import tempfile
import atexit
from datetime import datetime
from urllib.parse import quote

KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KOK)
os.chdir(KOK)
GECICI = tempfile.mkdtemp(prefix='forge_test_')
atexit.register(shutil.rmtree, GECICI, ignore_errors=True)

import database  # noqa: E402
database.DB_PATH = os.path.join(GECICI, 'uretim.db')
import app as A  # noqa: E402


def _ag_kapali(self, adres):
    raise OSError(f'test: ağ kapalı {adres!r}')


socket.socket.connect = _ag_kapali
PILOT = os.path.join(GECICI, 'pilot.db')


def yama(ad, deger):
    """Bir adı onu kullanan HER modülde değiştirir (modüller birbirinden adla import eder).
    Eski değeri döndürür. Ad hiçbir yerde yoksa hata verir: adı değişen fonksiyon testte
    sessizce gerçek hâliyle çalışmasın."""
    moduller = [m for n, m in list(sys.modules.items()) if n.startswith('forge.') and hasattr(m, ad)]
    if not moduller:
        raise AttributeError(f'{ad} forge modüllerinde yok')
    eski = getattr(moduller[0], ad)
    for m in moduller:
        setattr(m, ad, deger)
    return eski


yama('_pilot_db_yolu', lambda: PILOT)
yama('_OTO_CONFIG_YOL', os.path.join(GECICI, 'oto_config.json'))
MAILLER = []
yama('_teknik_uyari_mail', lambda konu, govde: MAILLER.append((konu, govde)))
yama('_gelistirme_kopyasi', lambda: None)
yama('_otonom_kapanis_sonrasi', lambda v: None)
A.app.config['TESTING'] = True
sys.path.insert(0, os.path.join(KOK, 'pilot'))
import pilot_app  # noqa: E402
pilot_app.DB_PATH = PILOT
pilot_app.init_db()
database.init_db()

DIS = {'CF-Connecting-IP': '203.0.113.9'}       # internetten (tünelden) gelen istek
BUGUN = datetime.now().strftime('%Y-%m-%d')
_c = database.get_db()
_c.execute("INSERT INTO operatorler (ad, bolum, pin, lokasyon) VALUES ('TEST OPERATOR','montaj','4821','TK2')")
_c.execute("INSERT INTO operatorler (ad, bolum, pin, lokasyon) VALUES ('BASKA OPERATOR','montaj','5930','TK2')")


def _kullanici(ad, rol, izinler):
    return _c.execute("INSERT INTO panel_kullanicilari (kullanici_adi, ad_soyad, sifre_hash, rol, aktif, izinler) "
                      "VALUES (?,?,'x',?,1,?)", (ad, ad, rol, izinler)).lastrowid


YONETICI = _kullanici('test.yonetici', 'admin', '[]')
IZINSIZ = _kullanici('test.izinsiz', 'kullanici', '["ozet"]')
_c.commit()
_c.close()


def istemci(uid=None):
    c = A.app.test_client()
    if uid:
        with c.session_transaction() as s:
            s['panel_uid'] = uid
    return c


def pin(ad='TEST OPERATOR', no='4821'):
    return dict(DIS, **{'X-Operator': quote(ad), 'X-Operator-Pin': no})


def sql(sorgu, *prm):
    c = database.get_db()
    try:
        r = c.execute(sorgu, prm).fetchall()
        c.commit()
        return r
    finally:
        c.close()


def vardiya_ac(c, saat='07:00', hat='M12', **ek):
    r = c.post('/api/vardiya', headers=pin(), json=dict(
        {'tarih': BUGUN, 'vardiya_turu': 'Sabah', 'robot_no': hat, 'operator_adi': 'TEST OPERATOR',
         'baslangic_saati': saat, 'bolum': 'montaj', 'lokasyon': 'TK2'}, **ek))
    assert r.status_code in (200, 201), r.get_data(as_text=True)
    d = r.get_json()
    return d.get('id') or d.get('vardiya_id')
