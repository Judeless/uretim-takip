# -*- coding: utf-8 -*-
"""Üretim kaydı, hurda sebebi, kayıt geçmişi ve geri alma."""
import unittest
from ortak import *  # noqa: F403


class Kayit(unittest.TestCase):
    def setUp(self):
        self.c, self.p = istemci(), istemci(YONETICI)
        self.v = vardiya_ac(self.c)
        sql('DELETE FROM kayit_gecmisi')

    def uretim(self, beklenen=201, **ek):
        r = self.c.post('/api/uretim', headers=pin(), json=dict(
            {'vardiya_id': self.v, 'referans_kodu': 'TEST-1', 'ok_adet': 50, 'nok_adet': 5}, **ek))
        self.assertEqual(r.status_code, beklenen, r.get_data(as_text=True))
        return sql('SELECT MAX(id) FROM uretim_kayitlari')[0][0]

    def hurda(self, u):
        return [(x['sebep'], x['adet']) for x in self.c.get(f'/api/uretim/{u}/hurda').get_json()['hurda_sebepleri']]

    def gecmis(self, **ek):
        return self.p.get('/api/kayit_gecmisi', query_string=dict({'islem': 'hepsi'}, **ek)).get_json()['kayitlar']

    def test_adet_sinirlari(self):
        self.uretim(400, ok_adet=-5)
        self.uretim(400, ok_adet=1030000)

    def test_hurda_sebebi(self):
        u = self.uretim(hurda_sebepleri=[{'sebep': 'Ölçü dışı', 'adet': 3}, {'sebep': 'Diğer', 'adet': 2}])
        self.assertEqual(self.hurda(u), [('Ölçü dışı', 3), ('Diğer', 2)])
        self.uretim(400, hurda_sebepleri=[{'sebep': 'Diğer', 'adet': 6}])
        # alanı göndermeyen eski sayfa: sebepler korunur, hurda azalınca sondan kırpılır
        r = self.c.put(f'/api/uretim/{u}', headers=pin(), json={'referans_kodu': 'TEST-1', 'ok_adet': 50, 'nok_adet': 4})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.hurda(u), [('Ölçü dışı', 3), ('Diğer', 1)])
        self.c.put(f'/api/uretim/{u}', headers=pin(), json={'referans_kodu': 'TEST-1', 'ok_adet': 50, 'nok_adet': 0, 'hurda_sebepleri': []})
        self.assertEqual(self.hurda(u), [])
        self.uretim()                                     # sebepsiz kayıt da kabul edilir

    def test_hurda_analizi(self):
        sql('DELETE FROM uretim_kayitlari')
        self.uretim(hurda_sebepleri=[{'sebep': 'Ölçü dışı', 'adet': 3}])
        d = self.p.get(f'/api/hurda_analiz?tarih_bas={BUGUN}&tarih_bit={BUGUN}&lokasyon=TK2').get_json()
        self.assertEqual((d['ozet']['hurda'], d['ozet']['sebepli'], d['ozet']['sebepsiz']), (5, 3, 2))
        self.assertEqual(d['ozet']['oran'], 9.09)
        self.assertEqual(sum(x['adet'] for x in d['sebepler']), 5)
        self.assertEqual(d['sebepler'][-1]['kumulatif'], 100)

    def test_sebep_listesi(self):
        def liste():
            return self.c.get('/api/hurda_sebepleri?bolum=montaj&lokasyon=TK2').get_json()['sebepler']
        self.assertEqual(liste()[-1], 'Diğer')
        for ad, aktif in (('Yeni sebep', 1), ('Eksik parça', 0)):
            r = self.p.post('/api/hurda_sebebi', json={'bolum': 'montaj', 'lokasyon': 'TK2', 'sebep': ad, 'aktif': aktif})
            self.assertEqual(r.status_code, 200)
        self.assertIn('Yeni sebep', liste())
        self.assertNotIn('Eksik parça', liste())

    def test_gecmis_degisiklik(self):
        u = self.uretim()
        self.c.put(f'/api/uretim/{u}', headers=pin(), json={'referans_kodu': 'TEST-1', 'ok_adet': 45, 'nok_adet': 5})
        g = self.gecmis()
        self.assertEqual([x['islem'] for x in g], ['degistir', 'ekle'])
        self.assertEqual(g[0]['kim'], 'TEST OPERATOR')
        self.assertIn({'alan': 'OK adet', 'eski': '50', 'yeni': '45'}, g[0]['fark'])
        self.assertEqual(len(self.gecmis(islem='onemli')), 1)
        # reddedilen istek geçmişe yazılmaz
        self.c.delete(f'/api/uretim/{u}', headers=pin('BASKA OPERATOR', '5930'))
        self.assertEqual(len(self.gecmis()), 2)

    def test_silinen_uretim_geri_gelir(self):
        u = self.uretim(hurda_sebepleri=[{'sebep': 'Diğer', 'adet': 5}])
        once = dict(sql('SELECT * FROM uretim_kayitlari WHERE id=?', u)[0])
        self.assertEqual(self.c.delete(f'/api/uretim/{u}', headers=pin()).status_code, 200)
        g = self.gecmis(islem='sil')[0]
        self.assertTrue(g['alinabilir'])
        self.assertEqual(self.p.post(f'/api/kayit_gecmisi/{g["id"]}/geri_al').status_code, 200)
        self.assertEqual(dict(sql('SELECT * FROM uretim_kayitlari WHERE id=?', u)[0]), once)
        self.assertEqual(self.hurda(u), [('Diğer', 5)])
        self.assertEqual(self.p.post(f'/api/kayit_gecmisi/{g["id"]}/geri_al').status_code, 409)

    def test_silinen_vardiya_icindekilerle_gelir(self):
        u = self.uretim()
        r = self.c.post('/api/durus', headers=pin(), json={'vardiya_id': self.v, 'durus_sebebi': 'Setup Süresi', 'sure_dk': 20})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.c.delete(f'/api/vardiya/{self.v}', headers=pin()).status_code, 200)
        self.assertFalse(sql('SELECT 1 FROM uretim_kayitlari WHERE id=?', u))
        g = self.gecmis(islem='sil')
        self.assertEqual(len(g), 1)
        self.assertEqual(self.p.post(f'/api/kayit_gecmisi/{g[0]["id"]}/geri_al').status_code, 200)
        self.assertEqual(len(sql('SELECT 1 FROM uretim_kayitlari WHERE vardiya_id=?', self.v)), 1)
        self.assertEqual(len(sql('SELECT 1 FROM duruslar WHERE vardiya_id=?', self.v)), 1)

    def test_sayac_artisi_gecmise_yazilmaz(self):
        import kayit_gecmisi as K
        a = {'id': 1, 'referans_kodu': 'X', 'ok_adet': 5, 'sayac_otomatik': 1}
        once = {'vardiyalar': {}, 'uretim_kayitlari': {1: a}, 'duruslar': {}}
        sonra = {'vardiyalar': {}, 'uretim_kayitlari': {1: dict(a, ok_adet=9)}, 'duruslar': {}}
        self.assertEqual(K.karsilastir(once, sonra), [])
        sonra['uretim_kayitlari'][1]['sayac_otomatik'] = 0      # operatör elle sabitledi
        self.assertEqual(len(K.karsilastir(once, sonra)), 1)

    def test_oee_hesabi(self):
        import oee
        u = self.uretim(ok_adet=100, nok_adet=0)
        sql("UPDATE uretim_kayitlari SET cycle_time_sn=60 WHERE id=?", u)
        sql("UPDATE vardiyalar SET durum='kapali', bitis_saati='16:30', toplam_sure_dk=570 WHERE id=?", self.v)
        o = oee.hesapla_oee(self.v)
        self.assertTrue(0 < o['oee'] <= 100, o['oee'])


if __name__ == '__main__':
    unittest.main()
