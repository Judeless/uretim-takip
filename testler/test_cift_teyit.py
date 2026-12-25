# -*- coding: utf-8 -*-
"""AS400 teyidi: çok operasyonlu parça ERP'ye iki kez gitmesin (2026-12-25).
AS400'e bağlanılmaz; gönderim kuyruğu yakalanıp adetlerine bakılır."""
import unittest
from ortak import *  # noqa: F403
sys.path.insert(0, os.path.join(KOK, 'as400'))
import launch_esle as le
from forge import as400_import, as400_oto

le.URETIM_DB = database.DB_PATH
KOD = '10.300.0541W'


class CokOperasyon(unittest.TestCase):
    def setUp(self):
        for t in ('uretim_kayitlari', 'vardiyalar', 'as400_teyit_log', 'as400_teyit_isaret'):
            sql(f'DELETE FROM {t}')
        as400_import._gun_ref_uretim.__defaults__[0].clear()      # 60 sn'lik önbellek

    def uretim(self, *kayitlar, bolum='kaynak', lokasyon='TK2', istasyon=1):
        sql("INSERT INTO vardiyalar (tarih, vardiya_turu, robot_no, operator_adi, baslangic_saati, bitis_saati, toplam_sure_dk, bolum, lokasyon) "
            "VALUES (?,'Gunduz','ABB1','TEST OPERATOR','07:00','15:00',480,?,?)", BUGUN, bolum, lokasyon)
        v = sql('SELECT MAX(id) FROM vardiyalar')[0][0]
        for ref, adet in kayitlar:
            sql('INSERT INTO uretim_kayitlari (vardiya_id, referans_kodu, ok_adet, istasyon) VALUES (?,?,?,?)',
                v, ref, adet, istasyon)

    def teyit(self, adet, ref=KOD):
        sql("INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, sonuc) "
            "VALUES (?,'26','288814',?,?,?,'ok')", BUGUN, ref, ref, adet)

    def mutabakat(self):
        """Mutabakatın göndereceği adetler + rapora yazdığı farklar."""
        giden = []
        satir = {'referans': KOD, 'launchlar': [{'durum': 40, 'red2': '26', 'renu': '288814', 'article': KOD,
                                                 'launch': '20-26-288814', 'qty': 9999, 'teyitli': 0, 'kalan': 9999}]}
        eski = le.esle_coklu
        le.esle_coklu = lambda t: {BUGUN: {'ACIK': [satir]}}
        gonder = yama('_teyit_gonder_calistir', lambda c, k, ku: giden.extend(x['adet'] for x in k) or [])
        c = database.get_db()
        try:
            rapor = as400_oto._mutabakat_uygula(c, BUGUN)[1]
        finally:
            c.close()
            le.esle_coklu = eski
            yama('_teyit_gonder_calistir', gonder)
        return giden, [r['fark'] for r in rapor]

    def fren(self):
        return as400_import._gun_ref_uretim(BUGUN, KOD)

    def test_iki_operasyon_toplanmaz(self):
        self.uretim((KOD + ' 1.ist', 489), (KOD + ' 2.ist', 486))
        self.teyit(486)
        self.assertEqual(self.mutabakat(), ([], []))
        self.assertEqual(self.fren(), 486)

    def test_hazirlik_toplanmaz(self):
        self.uretim((KOD, 52), (KOD + '(hazırlık)', 52))
        self.teyit(52)
        self.assertEqual(self.mutabakat(), ([], []))

    def test_eksik_kalan_yine_gonderilir(self):
        self.uretim((KOD + ' 1.op', 130), (KOD + ' 2.op', 120))
        self.teyit(100)
        self.assertEqual(self.mutabakat(), ([20], [20]))

    def test_iki_operatorun_isi_toplanir(self):
        self.uretim((KOD, 12))
        self.uretim((KOD.replace('.', '', 1), 12))                 # nokta farkı aynı iştir
        self.teyit(12)
        self.assertEqual(self.mutabakat(), ([12], [12]))
        self.assertEqual(self.fren(), 24)

    def test_fazla_teyit_gorunur(self):
        self.uretim((KOD + ' 1. op', 309), (KOD + ' 2. op', 308))
        self.teyit(308)
        self.teyit(309)
        c = database.get_db()
        f = as400_oto._fazla_teyit_bul(c, 1)
        c.close()
        self.assertEqual([(x['uretim'], x['teyit'], x['fazla']) for x in f], [(308, 617, 309)])

    def test_yalniz_ara_operasyon(self):
        self.uretim((KOD + ' 1.op', 40))
        self.teyit(40)
        self.assertEqual(self.mutabakat(), ([], []))               # elle onaylanan ara op 'fazla' sayılmaz
        self.assertEqual(self.fren(), 40)

    def test_teyit_ver_isaretli_ara_operasyon_sayilir(self):
        self.uretim((KOD + ' 1.op', 40), (KOD, 100))
        sql("INSERT INTO as400_teyit_isaret (kapsam, uretim_tarihi, referans, durum) VALUES ('gun',?,?,'teyit_ver')",
            BUGUN, le.isaret_anahtari(KOD + ' 1.op'))
        self.assertEqual(self.fren(), 140)

    def test_tk1_plastik_fazla_sayilmaz(self):
        self.uretim((KOD, 70), bolum='plastik', lokasyon='TK1')
        self.teyit(70)
        self.assertEqual(self.mutabakat(), ([], []))


if __name__ == '__main__':
    unittest.main()
