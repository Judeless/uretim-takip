# -*- coding: utf-8 -*-
"""Veritabanı yedeği, sunucu izleme, bildirim anahtarı, iş talimatı."""
import io
import sqlite3
import unittest
import zipfile
from datetime import datetime, timedelta
from ortak import *  # noqa: F403
import db_yedek
import is_talimati
from forge import bildirim, sistem
sys.path.insert(0, os.path.join(KOK, 'sunucu'))
import izleme


class Yedek(unittest.TestCase):
    def setUp(self):
        self.k = tempfile.mkdtemp(dir=GECICI)
        self.db = {'uretim.db': database.DB_PATH, 'pilot.db': PILOT}

    def test_yedek_acilir_ve_ayni_veriyi_tasir(self):
        ikinci = os.path.join(self.k, 'ikinci')
        s = db_yedek.al(self.db, {'klasor': self.k, 'ikinci_klasor': ikinci})
        self.assertEqual(s['icerik'], ['uretim.db', 'pilot.db'])
        self.assertTrue(os.path.isfile(s['ikinci']))
        with zipfile.ZipFile(s['dosya']) as z:
            z.extractall(self.k)
        c = sqlite3.connect(os.path.join(self.k, 'uretim.db'))
        self.assertEqual(c.execute('SELECT COUNT(*) FROM operatorler').fetchone()[0],
                         sql('SELECT COUNT(*) FROM operatorler')[0][0])
        c.close()
        self.assertFalse([a for a in os.listdir(self.k) if a.startswith('_yedek_')])

    def test_ikinci_klasor_yoksa_ana_yedek_yine_alinir(self):
        engel = os.path.join(self.k, 'dosya')
        open(engel, 'w').close()
        s = db_yedek.al(self.db, {'klasor': self.k, 'ikinci_klasor': os.path.join(engel, 'x')})
        self.assertTrue(os.path.isfile(s['dosya']))
        self.assertTrue(s['ikinci_hata'])

    def test_eski_yedekler(self):
        b = datetime(2026, 12, 24)
        adlar = [f'forge_db_{b - timedelta(days=i):%Y-%m-%d}.zip' for i in range(100)] + ['baska.zip']
        kal = db_yedek.saklanacaklar(adlar, b)
        self.assertEqual(len([a for a in kal if a >= 'forge_db_2026-12-11']), 14)
        for a in ('forge_db_2026-12-01.zip', 'forge_db_2026-11-01.zip', 'forge_db_2026-10-01.zip'):
            self.assertIn(a, kal)
        self.assertNotIn('forge_db_2026-11-15.zip', kal)

    def test_gece_isi_hata_verirse_mail(self):
        eski = yama('_oto_config', lambda: {'db_yedek': {'etkin': True, 'klasor': self.k}})
        yol, MAILLER[:] = sistem._yedek_dbleri, []
        try:
            self.assertFalse(sistem.db_yedek_job().get('hata'))
            self.assertEqual(MAILLER, [])
            self.assertFalse(sistem._db_yedek_kacirildi())
            sistem._yedek_dbleri = lambda: {'uretim.db': os.path.join(self.k, 'yok.db')}
            self.assertTrue(sistem.db_yedek_job()['hata'])
            self.assertEqual(len(MAILLER), 1)
        finally:
            yama('_oto_config', eski)
            sistem._yedek_dbleri = yol


class Izleme(unittest.TestCase):
    def test_bir_kez_haber_verir(self):
        eski, izleme.DURUM = izleme.DURUM, os.path.join(GECICI, 'izleme.json')
        gercek, disk, yd = izleme.kontroller, izleme._disk, izleme._yedek
        hal, mailler = {'n': 'yanıt yok'}, []
        izleme.kontroller = lambda a: {'Uygulama': lambda: hal['n']}
        izleme._disk = lambda: None
        izleme._yedek = lambda s: None
        t = datetime(2026, 12, 24, 10, 0)

        def tur(dk, cevap=''):
            izleme.calistir(simdi=t + timedelta(minutes=dk), bekle=0, gonder=lambda k, g: mailler.append(k) or cevap)
            return len(mailler)
        try:
            self.assertEqual(tur(0, 'mail sunucusu yok'), 1)   # gidemedi → sonraki turda yeniden
            self.assertEqual(tur(10), 2)
            self.assertEqual(tur(20), 2)
            self.assertEqual(tur(10 + 361), 3)                 # 6 saatte bir hatırlatma
            hal['n'] = None
            self.assertEqual(tur(400), 4)
            self.assertIn('düzeldi', mailler[-1])
            self.assertEqual(tur(410), 4)
        finally:
            izleme.DURUM, izleme.kontroller, izleme._disk, izleme._yedek = eski, gercek, disk, yd


class Bildirim(unittest.TestCase):
    def test_anahtar_bir_kez_yenilenir(self):
        bildirim._vapid_cache.clear()
        sql("DELETE FROM genel_ayarlar WHERE anahtar='push_vapid_surum'")
        for k in ('priv', 'pub'):
            sql("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES (?, 'eski')", f'push_vapid_{k}')
        yeni = dict(bildirim._vapid_keys())
        self.assertNotEqual(yeni['pub'], 'eski')
        bildirim._vapid_cache.clear()                                 # sunucu yeniden başladı
        self.assertEqual(dict(bildirim._vapid_keys()), yeni)


class Talimat(unittest.TestCase):
    def setUp(self):
        is_talimati.KLASOR = os.path.join(GECICI, 'talimat')
        self.p, self.c = istemci(YONETICI), istemci()

    def yukle(self, veri, ad):
        return self.p.post('/api/is_talimati/dosya', data={'referans': 'test-9', 'dosya': (io.BytesIO(veri), ad)})

    def test_operator_gorur(self):
        self.assertEqual(self.p.post('/api/is_talimati', json={'referans': 'test-9', 'uyari': 'Ters takma', 'metin': 'M'}).status_code, 200)
        self.assertEqual(self.yukle(b'%PDF-1.4 deneme', 'talimat.pdf').status_code, 201)
        d = self.c.get('/api/is_talimati?ref=TEST-9', headers=pin()).get_json()
        self.assertEqual((d['uyari'], d['dosyalar'][0]['ad']), ('Ters takma', 'talimat.pdf'))
        r = self.c.get(f'/api/is_talimati/dosya/{d["dosyalar"][0]["id"]}', headers=pin())
        self.assertEqual((r.status_code, r.mimetype), (200, 'application/pdf'))
        r.close()

    def test_tehlikeli_dosya_girmez(self):
        self.assertEqual(self.yukle(b'<html><script>1</script>', 'resim.jpg').status_code, 400)

    def test_baska_referansin_resmi_acilmaz(self):
        self.assertEqual(self.c.get('/api/is_talimati/resim/1?ref=TEST-9', headers=pin()).status_code, 404)


if __name__ == '__main__':
    unittest.main()
