# -*- coding: utf-8 -*-
"""Açık launch temizliği (0 adet + S). AS400 ve ekran robotu yerine sahteleri kullanılır."""
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from datetime import date
from ortak import *  # noqa: F403
sys.path.insert(0, os.path.join(KOK, 'as400'))
import as400_teyit_import as TI
import launch_kapat as LK


class SahteAS400:
    """XPRO90 / BPROF0'ı ve 0 + S ile kapatan ekran robotunu taklit eder."""
    KOL = ['Q0RED1', 'Q0RED2', 'Q0RENU', 'Q0ARTI', 'Q0AVAN', 'Q0QTOR', 'Q0QTRI', 'Q0MGPR',
           'Q0LPD1', 'Q0LPD2', 'Q0LPD3', 'Q0LPD4', 'Q0IPD1', 'Q0IPD2', 'Q0IPD3', 'Q0IPD4', 'URUN_TANIMI']

    def __init__(self, red=(), kapanmaz=()):
        self.l, self.yazilan, self.red, self.kapanmaz, self.gecikme = {}, [], set(red), set(kapanmaz), set()

    def launch(self, no, kod, adet, teyitli, tarih, depo='01D', durum='40'):
        t = [20, int(tarih[2:4]), int(tarih[5:7]), int(tarih[8:10])]
        self.l[no] = [20, 26, no, kod, durum, adet, teyitli, depo] + t + t + ['TANIM']

    def robot(self, script, args, sure):
        assert script == 'teyit_gir.js' and [str(x) for x in args[3:]] == ['0', 'S', 'SIFIR'], args
        no = args[1]
        assert args[0] == '26' and args[2] == self.l[no][3]
        self.yazilan.append(args)
        if no in self.red:
            return 'OK: ozet\nHATA: Ekran 0 adedi kabul etmedi\nSONUC=IPTAL\n', None
        if no not in self.kapanmaz:
            self.l[no][4] = '70'
        return ('', 'Robot zaman aşımı') if no in self.gecikme else ('OK\nSONUC=OK\n', None)

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sorgu, p=()):
        self.description, p = None, list(p)
        if 'XPRO90' in sorgu:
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
        self.a = SahteAS400()

    def aday(self, uretilen=None):
        return LK.sec(LK.acik_launchlar(self.a), uretilen or {})

    def calistir(self, aday):
        son = {}
        say = LK.hepsini_kapat(
            aday, lambda k: LK.durum_oku(self.a, k),
            lambda l: LK.robot_sonucu(*self.a.robot('teyit_gir.js', ['26', l['anahtar'][2], l['kod'], 0, 'S', 'SIFIR'], 1)),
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
        self.assertIn('kabul etmedi', son[1][1])
        self.assertIn('kapanmadı', son[3][1])
        self.assertEqual(len(self.a.yazilan), 3)

    def ekrandan(self, *yanitlar, oturum='ZATEN', gelistirme=False):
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
                mock.patch.object(FO, '_as400_robot_calistir', self.a.robot), \
                mock.patch.object(FO, '_as400_oturum_hazirla', lambda: (oturum, 'oturum')), \
                mock.patch.object(LK, 'GELISTIRME', gecici if gelistirme else os.path.join(gecici, 'yok')), \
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
        return lambda: sorted(p[1] for p in self.a.yazilan)

    def test_ekran_onaysiz_hicbir_sey_yazmaz(self):
        yazilan = self.ornek()
        for y in ([], [''], ['3'], ['2', '', 'evet'], ['1', '', '']):
            self.ekrandan(*y)
            self.assertEqual(yazilan(), [], y)
        self.ekrandan('2', '', 'KAPAT', '', oturum=None)                # robot oturumu hazır değil
        self.assertEqual(yazilan(), [])
        self.assertTrue(self.liste[0].startswith('Kapatilacak_Launchlar_'))
        with self.assertRaises(sqlite3.OperationalError):               # laptopta AS400'e hiç bağlanmaz
            self.ekrandan('2', '', 'KAPAT', 'DEVAM', gelistirme=True)
        self.assertEqual(yazilan(), [])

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
        for bayrak in 'AS':
            self.assertEqual(TI.teyit_yaz('26-1', 0, cn=self.a, flsa=bayrak)['durum'], 'hata')

    def test_robot_hata_dese_de_kapanmissa_kapandi_sayilir(self):
        self.a.launch(1, 'A', 100, 95, '2026-11-01')
        self.a.gecikme = {1}
        self.assertEqual(self.calistir(self.aday()[0])[0], {'kapandi': 1})

    def test_deneme_hata_almis_launchla_baslamaz(self):
        a = [{'emir': '1', 'kalan': 5}, {'emir': '2', 'kalan': 0}, {'emir': '3', 'kalan': 0}]
        self.assertEqual([l['emir'] for l in LK.deneme_sirasi(a, {'2'})], ['3', '1', '2'])

    @unittest.skipUnless(shutil.which('node'), 'node yok')
    def test_ekran_robotu_sahte_5250de(self):
        r = subprocess.run(['node', os.path.join(KOK, 'testler', 'robot_dene.js'), os.path.join(KOK, 'as400', 'teyit_gir.js')],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == '__main__':
    unittest.main()
