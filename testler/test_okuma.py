# -*- coding: utf-8 -*-
"""Okuma kapısı (forge/okuma.py): internetten tanınmadan veri okunmaz; andon TV'leri, telefon
ve paylaşılan rapor çalışmaya devam eder."""
import re
import unittest
from ortak import *  # noqa: F403
from forge import okuma


def kapi(acik):
    sql("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('ekran_kapisi', ?)", '1' if acik else '0')


class Okuma(unittest.TestCase):
    def setUp(self):
        kapi(False)
        self.son, okuma.AD_LISTESI_ACIK_SON = okuma.AD_LISTESI_ACIK_SON, '2000-01-01'

    def tearDown(self):
        kapi(False)
        okuma.AD_LISTESI_ACIK_SON = self.son

    def test_girissiz_hicbir_okuma_ucu_acik_degil(self):
        kapi(True)
        c, acik = istemci(), set()
        for r in A.app.url_map.iter_rules():
            if 'GET' in r.methods and r.rule.startswith('/api/'):
                y = re.sub(r'<[^>]+>', '1', r.rule)
                if c.get(y, headers=DIS).status_code != 401:
                    acik.add(y)
        self.assertEqual(acik, set(okuma._ACIK_OKUMA))

    def test_operator_panel_ve_fabrika_agi_okur(self):
        for y in ('/api/vardiya/bugun', '/api/robotlar', '/api/durus_sebepleri?bolum=montaj', '/api/operatorler',
                  f'/api/rapor/vardiya_listesi?tarih={BUGUN}&bolum=montaj&lokasyon=TK2'):
            self.assertEqual(istemci().get(y, headers=DIS).status_code, 401, y)
            self.assertEqual(istemci().get(y, headers=pin()).status_code, 200, y)
            self.assertEqual(istemci(YONETICI).get(y, headers=DIS).status_code, 200, y)
            self.assertEqual(istemci().get(y).status_code, 200, y)
        # başka tesisin adresinde de okur (yazma ayrıca denetlenir); yanlış PIN okuyamaz
        self.assertEqual(istemci().get('/api/robotlar?lokasyon=TK1', headers=pin()).status_code, 200)
        self.assertEqual(istemci().get('/api/robotlar', headers=pin(no='0001')).status_code, 403)

    def test_ad_listesi_taninan_telefona(self):
        c = istemci()
        self.assertEqual(c.get('/api/operatorler', headers=DIS).status_code, 401)
        r = c.post('/api/operator/oturum_ac', headers=DIS, json={'operator_adi': 'test  operatör', 'pin': '4821'})
        self.assertEqual((r.status_code, r.get_json()['operator_adi']), (200, 'TEST OPERATOR'))
        self.assertEqual(c.get('/api/operatorler', headers=DIS).status_code, 200)       # PIN'siz, çerezle
        self.assertEqual(c.get('/api/vardiya/bugun', headers=DIS).status_code, 401)     # yalnız ad listesi
        sahte = istemci()
        sahte.set_cookie('forge_telefon', '1.sahte')
        self.assertEqual(sahte.get('/api/operatorler', headers=DIS).status_code, 401)
        okuma.AD_LISTESI_ACIK_SON = '2999-01-01'                                        # geçiş süresi
        self.assertEqual(istemci().get('/api/operatorler', headers=DIS).status_code, 200)

    def test_iki_yazilisla_kayitli_kisi(self):
        """Aynı kişi iki yazılışla ve iki ayrı PIN'le kayıtlı: listeden seçilen yazılış geçerlidir
        (2026-12-25: 'İbrahim Nak' eski büyük harfli kaydın PIN'iyle denenip reddediliyordu)."""
        kisiler = (('ÇİFT YAZILIŞ', '7391'), ('Çift Yazılış', '2846'))
        for ad, no in kisiler:
            sql("INSERT INTO operatorler (ad, bolum, pin, lokasyon) VALUES (?, 'montaj', ?, 'TK2')", ad, no)
        try:
            ac = lambda ad, no: istemci().post('/api/operator/oturum_ac', headers=DIS, json={'operator_adi': ad, 'pin': no})
            for ad, no in kisiler:
                r = ac(ad, no)
                self.assertEqual((r.status_code, r.get_json().get('operator_adi')), (200, ad))
                r = ac('çift  yazılış', no)                       # elle yazan: PIN hangisini tutuyorsa o
                self.assertEqual((r.status_code, r.get_json().get('operator_adi')), (200, ad))
            self.assertEqual(ac(*(kisiler[0][0], kisiler[1][1])).status_code, 403)
            self.assertEqual(ac('çift yazılış', '1111').status_code, 403)
        finally:
            sql("DELETE FROM operatorler WHERE ad IN (?, ?)", *(ad for ad, _ in kisiler))

    def test_andon_ekrani_onayi(self):
        tv, y = istemci(), istemci(YONETICI)
        self.assertEqual(tv.get('/andon', headers=DIS).status_code, 200)
        self.assertEqual(tv.get('/api/andon?bolum=kaynak&lokasyon=TK2', headers=DIS).status_code, 200)  # anahtar kapalı
        kapi(True)
        r = tv.get('/api/andon?bolum=kaynak&lokasyon=TK2', headers=DIS)
        self.assertEqual((r.status_code, r.get_json()['ekran_onay']), (401, True))
        e = next(x for x in y.get('/api/ekran_izinleri').get_json()['ekranlar'] if x['kod'] == r.get_json()['ekran_kod'])
        self.assertEqual((e['sayfa'], e['onayli'], e['canli']), ('/andon', False, True))
        self.assertEqual(istemci(IZINSIZ).post(f"/api/ekran_izinleri/{e['id']}/onayla", headers=DIS).status_code, 403)
        self.assertEqual(y.post(f"/api/ekran_izinleri/{e['id']}/onayla").status_code, 200)
        for u in ('/api/andon?bolum=kaynak&lokasyon=TK2', '/api/saha_cihazlari', '/api/andon_robot_ayarlari'):
            self.assertEqual(tv.get(u, headers=DIS).status_code, 200, u)
            self.assertEqual(istemci().get(u, headers=DIS).status_code, 401, u)
        self.assertEqual(tv.get('/api/vardiya/bugun', headers=DIS).status_code, 401)     # ekran yalnız andon görür
        self.assertEqual(istemci().get('/api/andon?bolum=kaynak&lokasyon=TK2').status_code, 200)  # fabrika ağı
        y.delete(f"/api/ekran_izinleri/{e['id']}")
        self.assertEqual(tv.get('/api/andon?bolum=kaynak&lokasyon=TK2', headers=DIS).status_code, 401)

    def test_acik_kalmis_eski_sayfa_da_listeye_duser(self):
        """Güncelleme anında açık olan TV sayfayı yenilemeden de çerez alır; tek kayıt açılır."""
        tv, n = istemci(), len(sql('SELECT id FROM ekran_izinleri'))
        for _ in range(3):
            tv.get('/api/andon?bolum=montaj&lokasyon=TK2', headers=DIS)
        self.assertEqual(len(sql('SELECT id FROM ekran_izinleri')), n + 1)

    def test_bekleyen_liste_sismez(self):
        for _ in range(okuma._BEKLEYEN_SINIR + 15):
            istemci().get('/andon', headers=DIS)
        self.assertLessEqual(len(sql("SELECT id FROM ekran_izinleri WHERE durum<>'onayli'")), okuma._BEKLEYEN_SINIR)


if __name__ == '__main__':
    unittest.main()
