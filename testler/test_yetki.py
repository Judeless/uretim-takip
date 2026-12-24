# -*- coding: utf-8 -*-
import unittest
from ortak import *  # noqa: F403
from forge import bildirim, sayfalar


class Yetki(unittest.TestCase):
    def test_internetten_oturumsuz_yazma_yok(self):
        c = istemci()
        for m, y in (('POST', '/api/ayarlar'), ('POST', '/api/uretim/ct_guncelle'), ('POST', '/api/import_excel'),
                     ('PATCH', '/api/referans/sureler'), ('POST', '/api/andon/mesaj'), ('POST', '/api/vardiya'),
                     ('DELETE', '/api/vardiya/999999'), ('PUT', '/api/vardiya/999999'), ('POST', '/api/uretim'),
                     ('DELETE', '/api/uretim/999999'), ('POST', '/api/durus'), ('DELETE', '/api/durus/999999'),
                     ('GET', '/api/is_talimati?ref=X'), ('GET', '/api/is_talimati/resimler?ref=X'),
                     ('GET', '/api/kayit_gecmisi'), ('GET', '/api/hurda_analiz'), ('GET', '/api/sistem/durum'),
                     ('POST', '/api/sistem/yedek_al')):
            r = c.open(y, method=m, json={} if m != 'GET' else None, headers=DIS)
            self.assertEqual(r.status_code, 401, f'{m} {y}')

    def test_izinsiz_kullanici(self):
        c = istemci(IZINSIZ)
        for m, y in (('GET', '/api/kayit_gecmisi'), ('GET', '/api/hurda_analiz'), ('POST', '/api/hurda_sebebi'),
                     ('GET', '/api/is_talimati/liste'), ('POST', '/api/is_talimati'), ('GET', '/api/sistem/durum'),
                     ('POST', '/api/sistem/yedek_al'), ('POST', '/api/kayit_gecmisi/1/geri_al')):
            r = c.open(y, method=m, json={} if m != 'GET' else None, headers=DIS)
            self.assertEqual(r.status_code, 403, f'{m} {y}')

    def test_gizli_ayar_sizmaz(self):
        c = istemci()
        bildirim._vapid_keys()
        for y in ('/api/ayarlar', '/api/andon?bolum=kaynak&lokasyon=TK2'):
            metin = c.get(y, headers=DIS).get_data(as_text=True)
            for g in ('vapid', 'yedek_anahtar', 'db_yedek'):
                self.assertNotIn(g, metin, y)

    def test_baskasinin_vardiyasi(self):
        c = istemci()
        v = vardiya_ac(c)
        baska = pin('BASKA OPERATOR', '5930')
        self.assertEqual(c.delete(f'/api/vardiya/{v}', headers=baska).status_code, 403)
        self.assertEqual(c.delete(f'/api/vardiya/{v}', headers=pin()).status_code, 200)

    def test_sayfalar_ve_eski_adresler(self):
        c = istemci(YONETICI)
        for y in ('/dashboard', '/', '/tk1', '/andon', '/andon_montaj', '/andon_metal', '/andon_tk1', '/kaynak_eoq'):
            self.assertEqual(c.get(y).status_code, 200, y)
            c.get('/tk2')
        for eski, yeni in sayfalar._ESKI_EKRANLAR.items():
            r = c.get(eski)
            self.assertEqual((r.status_code, r.headers['Location']), (302, yeni), eski)


if __name__ == '__main__':
    unittest.main()
