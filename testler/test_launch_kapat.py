# -*- coding: utf-8 -*-
"""Açık launch temizliği (0 adet + S). AS400 yerine sahte bağlantı kullanılır."""
import sqlite3
import tempfile
import unittest
from datetime import date
from ortak import *  # noqa: F403
sys.path.insert(0, os.path.join(KOK, 'as400'))
import as400_teyit_import as TI
import launch_kapat as LK


class SahteAS400:
    """XPRO90 / BPROF0 / BPRCF0I'yi taklit eder; yazılan satırı program gibi işler."""
    KOL = ['Q0RED1', 'Q0RED2', 'Q0RENU', 'Q0ARTI', 'Q0AVAN', 'Q0QTOR', 'Q0QTRI', 'Q0MGPR',
           'Q0LPD1', 'Q0LPD2', 'Q0LPD3', 'Q0LPD4', 'Q0IPD1', 'Q0IPD2', 'Q0IPD3', 'Q0IPD4', 'URUN_TANIMI']

    def __init__(self, red=(), kapanmaz=()):
        self.l, self.yazilan, self.red, self.kapanmaz = {}, [], set(red), set(kapanmaz)

    def launch(self, no, kod, adet, teyitli, tarih, depo='01D', durum='40'):
        t = [20, int(tarih[2:4]), int(tarih[5:7]), int(tarih[8:10])]
        self.l[no] = [20, 26, no, kod, durum, adet, teyitli, depo] + t + t + ['TANIM']

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sorgu, p=()):
        self.description, p = None, list(p)
        if 'SYSCOLUMNS' in sorgu:
            self.r = [(k, 'DECIMAL', 15) for k in TI.ZORUNLU + (TI.REFERANS_KOLONU,) + TI.DURUM_KOLONLARI]
        elif sorgu.startswith('INSERT'):
            self.yazilan.append(p)
            no = p[2]
            if no not in self.red and no not in self.kapanmaz and p[4] == 'S':
                self.l[no][4] = '70'
                self.l[no][6] += p[3]
            self.r = []
        elif 'J0STAT' in sorgu and 'WHERE RRN' in sorgu:
            red = self.yazilan[p[0] - 1][2] in self.red
            self.r = [('2' if red else '1', '[04E-Incorrect qty]' if red else '', '', '', '', '', '', '')]
        elif 'J0STAT' in sorgu:                              # mükerrer freni
            self.r = []
        elif 'RRN(x)' in sorgu:
            self.r = [(len(self.yazilan),)]
        elif 'XPRO90' in sorgu:
            self.r = [tuple(x[:3]) for x in self.l.values() if x[4] == '40']
        elif 'p.*' in sorgu:
            self.description = [(k,) for k in self.KOL]
            self.r = [tuple(x) for x in self.l.values() if x[4] == '40']
        else:
            x = self.l.get(p[2])
            self.r = [(x[4], x[6])] if x else []
        return self

    def fetchall(self):
        return self.r

    def fetchone(self):
        return self.r[0] if self.r else None


class LaunchKapat(unittest.TestCase):
    def setUp(self):
        TI._KOLON_ONBELLEK.clear()
        self.a = SahteAS400()

    def aday(self, uretilen=None):
        return LK.sec(LK.acik_launchlar(self.a), uretilen or {})

    def calistir(self, aday):
        son = {}
        say = LK.hepsini_kapat(
            aday, lambda k: LK.durum_oku(self.a, k),
            lambda k: TI.teyit_yaz(k, 0, flsa='S', cn=self.a, kalan_kontrol=False, sifir_kapat=True, bekleme_sn=0),
            lambda l, s, m: son.__setitem__(l['anahtar'][2], (s, m)), bekle=lambda s: None, yaz_ekran=lambda *x: None)
        return say, son

    def test_kurallar(self):
        self.a.launch(1, 'A', 100, 86, '2026-12-10')                  # kalan 14
        self.a.launch(2, 'B', 100, 85, '2026-12-10')                  # kalan 15 → kalır
        self.a.launch(3, 'C', 500, 0, '2026-11-30')                   # kasım
        self.a.launch(4, 'D', 500, 0, '2026-12-01')                   # aralık → kalır
        self.a.launch(5, 'E', 100, 120, '2026-12-05')                 # fazla teyitli → kalan 0
        self.a.launch(6, 'F', 100, 99, '2026-06-01', depo='01')       # TK1
        self.a.launch(7, 'G', 100, 99, '2026-06-01', depo='02M')      # fason
        aday, disi = self.aday()
        self.assertEqual(sorted(l['anahtar'][2] for l in aday), [1, 3, 5])
        self.assertEqual(disi, {'01': 1, '02M': 1})
        self.assertEqual([l['dikkat'] for l in aday], ['', '', ''])

    def test_dikkat(self):
        self.a.launch(1, '94.LTK.1', 100, 50, '2026-11-01')           # üretimde, tek launch
        self.a.launch(2, '94.LTK.2', 100, 50, '2026-11-01')           # üretimde ama yenisi açık kalıyor
        self.a.launch(3, '94.LTK.2', 100, 0, '2026-12-15')
        self.a.launch(4, '94.LTK.3', 10, 0, '2026-12-20')             # yeni küçük launch
        aday, _ = self.aday({'94LTK1': '2026-12-24', '94LTK2': '2026-12-24'})
        self.assertEqual({l['anahtar'][2]: bool(l['dikkat']) for l in aday}, {1: True, 2: False, 4: True})

    def test_sifir_adet_ve_s_yazar_teyitli_degismez(self):
        self.a.launch(1, 'A', 100, 95, '2026-11-01')
        say, son = self.calistir(self.aday()[0])
        self.assertEqual(say, {'kapandi': 1}, son)
        self.assertEqual(self.a.yazilan[0][:5], [20, 26, 1, 0.0, 'S'])
        self.assertEqual((self.a.l[1][4], self.a.l[1][6]), ('70', 95))

    def test_arada_teyit_girilen_ya_da_kapanan_atlanir(self):
        self.a.launch(1, 'A', 100, 95, '2026-11-01')
        self.a.launch(2, 'B', 100, 95, '2026-11-01')
        aday = self.aday()[0]
        self.a.l[1][6], self.a.l[2][4] = 97, '70'
        self.assertEqual(self.calistir(aday)[0], {'atlandi': 2})
        self.assertEqual(self.a.yazilan, [])

    def test_red_ve_kapanmama_hata_sayilir_ucuncude_durur(self):
        for no in range(1, 6):
            self.a.launch(no, f'K{no}', 100, 95, '2026-11-01')
        self.a.red, self.a.kapanmaz = {1, 2}, {3}
        say, son = self.calistir(self.aday()[0])
        self.assertEqual(say, {'hata': 3})
        self.assertIn('04E', son[1][1])
        self.assertIn('kapanmadı', son[3][1])
        self.assertEqual(len(self.a.yazilan), 3)

    def ekrandan(self, *yanitlar, canli=True, kapali=''):
        """Aracı baştan sona, kullanıcının yazacağı yanıtlarla çalıştırır → ekran çıktısı."""
        import contextlib
        import io
        from unittest import mock
        import as400_config as CFG
        import forge.as400_ortak as FO
        gecici = tempfile.mkdtemp()
        os.makedirs(os.path.join(gecici, 'Desktop'))
        cikti = io.StringIO()
        with mock.patch.object(CFG, 'baglan', lambda **k: self.a), \
                mock.patch.object(FO, '_import_canli', lambda *k: canli), \
                mock.patch.object(FO, '_import_program_kapali', lambda: kapali), \
                mock.patch.object(LK, 'DB', os.path.join(gecici, 'd.db')), \
                mock.patch.object(LK, 'son_uretim', lambda: self.uretilen), \
                mock.patch.object(LK.os.path, 'expanduser', lambda x: gecici), \
                mock.patch.object(LK.os, 'startfile', lambda x: None, create=True), \
                mock.patch.object(LK.time, 'sleep', lambda x: None), \
                mock.patch.object(LK.sys, 'stdin', io.StringIO(''.join(y + '\n' for y in yanitlar))), \
                contextlib.redirect_stdout(cikti):
            LK.main()
        self.liste = os.listdir(os.path.join(gecici, 'Desktop'))
        c = sqlite3.connect(os.path.join(gecici, 'd.db'))
        self.kayit = dict(c.execute('SELECT emir, sonuc FROM as400_launch_kapat').fetchall())
        c.close()
        return cikti.getvalue()

    def ornek(self):
        self.a.launch(11111, '94.LTK.1', 100, 50, '2026-11-01')       # DİKKAT: üretimde
        self.a.launch(22222, '94.LTK.2', 100, 100, '2026-12-10')
        self.a.launch(33333, '94.LTK.3', 100, 95, '2026-12-10')
        self.a.launch(44444, '94.LTK.4', 100, 0, '2026-11-01')
        self.uretilen = {'94LTK1': '2026-12-24'}
        return lambda: sorted(p[2] for p in self.a.yazilan)

    def test_ekran_onaysiz_hicbir_sey_yazmaz(self):
        yazilan = self.ornek()
        for y in ([], [''], ['3'], ['2', '', 'evet'], ['1', '', '']):
            self.ekrandan(*y)
            self.assertEqual(yazilan(), [], y)
        self.ekrandan('2', '', 'KAPAT', 'DEVAM', canli=False)
        self.ekrandan('2', '', 'KAPAT', 'DEVAM', kapali='program kapalı')
        self.assertEqual(yazilan(), [])
        self.assertTrue(self.liste[0].startswith('Kapatilacak_Launchlar_'))

    def test_ekran_once_tek_sonra_kalanlar(self):
        yazilan = self.ornek()
        self.ekrandan('1', '', 'kapat', '')                            # deneme → kalanı durdur
        self.assertEqual(yazilan(), [22222])                          # adedi tamam olan ilk denenir
        self.ekrandan('1', '26-33333', 'KAPAT', 'DEVAM')               # biri elle hariç
        self.assertEqual(yazilan(), [22222, 44444])
        self.assertEqual(self.kayit, {'26-11111': '', '26-33333': '', '26-44444': 'kapandi'})
        self.ekrandan('2', '', 'KAPAT', 'DEVAM')                       # DİKKAT dahil hepsi
        self.assertEqual(yazilan(), [11111, 22222, 33333, 44444])

    def test_ekran_deneme_reddedilirse_digerlerine_dokunmaz(self):
        yazilan = self.ornek()
        self.a.red = {22222}
        self.assertIn('DOKUNULMADI', self.ekrandan('2', '', 'KAPAT', 'DEVAM'))
        self.assertEqual(yazilan(), [22222])

    def test_normal_teyitte_sifir_adet_yazilamaz(self):
        for ek in ({'flsa': 'S'}, {'flsa': 'A', 'sifir_kapat': True}):
            self.assertEqual(TI.teyit_yaz('26-1', 0, cn=self.a, **ek)['durum'], 'hata')
        self.assertEqual(TI.teyit_yaz('26-1', 'x', cn=self.a, flsa='S', sifir_kapat=True)['durum'], 'hata')
        self.assertEqual(self.a.yazilan, [])


if __name__ == '__main__':
    unittest.main()
