# -*- coding: utf-8 -*-
"""forge/ modülleri: karşılıklı import yok, tanımsız ad yok, her modül app.py'de yükleniyor."""
import ast
import builtins
import glob
import symtable
import unittest
from ortak import *  # noqa: F403

DOSYALAR = {os.path.basename(f)[:-3]: open(f, encoding='utf-8').read()
            for f in glob.glob(os.path.join(KOK, 'forge', '*.py')) if not f.endswith('__init__.py')}


def _genel_adlar(tablo):
    ad = {s.get_name() for s in tablo.get_symbols() if s.is_global()} if tablo.get_type() != 'module' else set()
    for c in tablo.get_children():
        ad |= _genel_adlar(c)
    return ad


class Yapi(unittest.TestCase):
    def test_karsilikli_import_yok(self):
        bag = {m: {n.module[6:] for n in ast.walk(ast.parse(s)) if isinstance(n, ast.ImportFrom)
                   and (n.module or '').startswith('forge.')} for m, s in DOSYALAR.items()}
        while bag:
            uc = [m for m, b in bag.items() if not b & set(bag)]
            self.assertTrue(uc, f'karşılıklı import: {sorted(bag)}')
            for m in uc:
                bag.pop(m)

    def test_tanimsiz_ad_yok(self):
        """Fonksiyon içinde import'u unutulan ad ancak çalışınca patlar — burada yakalanır."""
        for m, s in dict(DOSYALAR, app=open(os.path.join(KOK, 'app.py'), encoding='utf-8').read()).items():
            t = symtable.symtable(s, m, 'exec')
            tanimli = {x.get_name() for x in t.get_symbols() if x.is_assigned() or x.is_imported() or x.is_namespace()}
            eksik = _genel_adlar(t) - tanimli - set(dir(builtins)) - {'__file__', '__name__'}
            self.assertEqual(eksik, set(), m)

    def test_hepsi_yukleniyor(self):
        self.assertEqual({m for m in DOSYALAR if f'forge.{m}' not in sys.modules}, set())


if __name__ == '__main__':
    unittest.main()
