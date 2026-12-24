# -*- coding: utf-8 -*-
"""Sayfa kodunda yazım hatası var mı? (05.10'da tek tırnak canlı paneli boşaltmıştı)"""
import re
import subprocess
import unittest
from ortak import *  # noqa: F403


@unittest.skipUnless(shutil.which('node'), 'node kurulu değil')
class Sablon(unittest.TestCase):
    def test_sayfa_kodlari(self):
        c, f = istemci(YONETICI), os.path.join(GECICI, 'sayfa.js')
        for y in ('/dashboard', '/', '/andon', '/andon_montaj', '/andon_metal', '/andon_tk1', '/kaynak_eoq'):
            t = c.get(y).get_data(as_text=True)
            for i, m in enumerate(re.finditer(r'<script(?![^>]*\bsrc=)([^>]*)>(.*?)</script>', t, re.S)):
                if 'json' in m[1]:
                    continue
                with open(f, 'w', encoding='utf-8') as h:
                    h.write(m[2])
                r = subprocess.run(['node', '--check', f], capture_output=True, text=True, encoding='utf-8')
                self.assertEqual(r.returncode, 0, f'{y} script {i}: {r.stderr[:500]}')

    def test_panel_sayfa_kimlikleri(self):
        """Menüdeki her sayfanın bölümü var ve id'ler tekil."""
        t = istemci(YONETICI).get('/dashboard').get_data(as_text=True)
        for s in ('hurda-analizi', 'kayit-gecmisi', 'is-talimati', 'sistem'):
            self.assertEqual(t.count(f'id="page-{s}"'), 1, s)
            self.assertEqual(t.count(f'data-sayfa="{s}"'), 1, s)
        idler = re.findall(r'<[a-z][^>]*\sid="([\w-]+)"', re.sub(r'<script.*?</script>', '', t, flags=re.S))
        tekrar = {x for x in idler if idler.count(x) > 1 and re.match(r'(ha|kg|it|sd)-', x)}
        self.assertEqual(tekrar, set())


if __name__ == '__main__':
    unittest.main()
