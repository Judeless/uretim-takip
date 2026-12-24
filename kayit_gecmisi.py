# -*- coding: utf-8 -*-
"""KAYIT GEÇMİŞİ (kullanıcı 2026-12-24): vardiya / üretim / duruş kaydını kim, ne zaman,
neyi neye çevirdi; silinen kayıt geri alınabilir.

Uçlara tek tek dokunulmaz: yazma isteğinden ÖNCE ve SONRA vardiyanın kayıtları okunur,
fark yazılır. Yeni eklenen bir /api/uretim… ucu da kendiliğinden izlenir. İzleme hatası
isteği ASLA düşürmez.

Sayaçtan gelen adet artışı değişiklik SAYILMAZ (kayıt önce de sonra da otomatikse)."""
import json
import re

from flask import g, jsonify, request

from database import get_db as db_connect

ALANLAR = {
    'vardiyalar': (('tarih', 'Tarih'), ('vardiya_turu', 'Vardiya'), ('robot_no', 'Hat'),
                   ('operator_adi', 'Operatör'), ('baslangic_saati', 'Başlangıç'),
                   ('bitis_saati', 'Bitiş'), ('durum', 'Durum'), ('bolum', 'Bölüm'),
                   ('lokasyon', 'Tesis'), ('notlar', 'Not')),
    'uretim_kayitlari': (('referans_kodu', 'Referans'), ('ok_adet', 'OK adet'), ('nok_adet', 'Hurda'),
                         ('tamir_adet', 'Tamir'), ('hedef_adet', 'Hedef'),
                         ('cycle_time_sn', 'Çevrim süresi (sn)'), ('istasyon', 'Makine / istasyon'),
                         ('launch_adet', 'Launch adedi'), ('bukum_operasyon', 'Büküm sayısı'),
                         ('paket_adedi', 'Paket adedi'), ('tamamlandi', 'Tamamlandı'),
                         ('aciklama', 'Açıklama')),
    'duruslar': (('durus_sebebi', 'Sebep'), ('sure_dk', 'Süre (dk)'), ('baslangic_saati', 'Başlangıç'),
                 ('durus_tipi', 'Tip'), ('aciklama', 'Açıklama')),
}
TABLO_AD = {'vardiyalar': 'Vardiya', 'uretim_kayitlari': 'Üretim', 'duruslar': 'Duruş'}
ISLEMLER = ('ekle', 'degistir', 'sil', 'kapat', 'geri_al', 'toplu')

_YOL = re.compile(r'^/api/(vardiya|uretim|uretim_kayit|durus)/(\d+)(?:/|$)')
_EKLE = ('/api/uretim', '/api/durus', '/api/vardiya', '/api/pilot/durus_tanimla')
# Birçok kaydı birden değiştiren işlemler: satır satır fark yerine tek özet satırı
_TOPLU = {'/api/uretim/ct_guncelle': 'Çevrim süreleri kayıtlara toplu yazıldı',
          '/api/referans/sureler': 'Referans süreleri toplu değiştirildi',
          '/api/import_excel': 'Excel yüklendi', '/api/veri/import_tum': 'Excel verileri toplu yüklendi',
          '/api/ana_veri/yukle': 'Ana Veri yüklendi'}


def tablo_kur(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS kayit_gecmisi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT DEFAULT (datetime('now','localtime')),
            islem TEXT NOT NULL,
            tablo TEXT DEFAULT '',
            kayit_id INTEGER,
            vardiya_id INTEGER,
            kim TEXT DEFAULT '',
            kim_tur TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            lokasyon TEXT DEFAULT '', bolum TEXT DEFAULT '', hat TEXT DEFAULT '',
            operator TEXT DEFAULT '', vardiya_tarihi TEXT DEFAULT '',
            ozet TEXT DEFAULT '',
            fark TEXT DEFAULT '',
            eski TEXT DEFAULT '',
            geri_alindi TEXT DEFAULT ''
        )""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_kayit_gecmisi_ts ON kayit_gecmisi (ts)")
    c.execute("CREATE INDEX IF NOT EXISTS ix_kayit_gecmisi_vardiya ON kayit_gecmisi (vardiya_id)")


def _vardiya_id(conn, yol, govde):
    m = _YOL.match(yol)
    if m:
        if m.group(1) == 'vardiya':
            return int(m.group(2))
        tablo = 'duruslar' if m.group(1) == 'durus' else 'uretim_kayitlari'
        r = conn.execute(f"SELECT vardiya_id FROM {tablo} WHERE id=?", (int(m.group(2)),)).fetchone()
        return r[0] if r else None
    try:
        return int(govde.get('vardiya_id') or 0) or None
    except (TypeError, ValueError):
        return None


def _oku(conn, vid):
    """Vardiyanın o anki hâli: {tablo: {id: satır}}"""
    out = {'vardiyalar': {}, 'uretim_kayitlari': {}, 'duruslar': {}}
    if not vid:
        return out
    for tablo, kosul in (('vardiyalar', 'id'), ('uretim_kayitlari', 'vardiya_id'), ('duruslar', 'vardiya_id')):
        out[tablo] = {r['id']: dict(r) for r in
                      conn.execute(f"SELECT * FROM {tablo} WHERE {kosul}=?", (vid,)).fetchall()}
    return out


def _deger(v):
    if isinstance(v, float) and v == int(v):
        v = int(v)
    return '' if v is None else str(v).strip()


def _fark(tablo, eski, yeni, sayac_haric=True):
    out = []
    for alan, ad in ALANLAR[tablo]:
        if alan not in eski or alan not in yeni:
            continue
        a, b = _deger(eski[alan]), _deger(yeni[alan])
        if a == b:
            continue
        if (sayac_haric and alan == 'ok_adet' and eski.get('sayac_otomatik') and yeni.get('sayac_otomatik')):
            continue
        out.append({'alan': ad, 'eski': a, 'yeni': b})
    return out


def _ozet(tablo, satir):
    if tablo == 'uretim_kayitlari':
        t = f"{satir.get('referans_kodu')} · {_deger(satir.get('ok_adet'))} OK"
        return t + (f" · {_deger(satir.get('nok_adet'))} hurda" if satir.get('nok_adet') else '')
    if tablo == 'duruslar':
        return f"{satir.get('durus_sebebi')} · {_deger(satir.get('sure_dk'))} dk"
    return f"{satir.get('operator_adi')} · {satir.get('robot_no')} · {satir.get('baslangic_saati')}"


def karsilastir(once, sonra, kapatma=False, sayac_haric=True):
    """Önce/sonra görüntüsünden geçmiş satırları. Vardiya silindiyse TEK satır (içindekiler eski'de)."""
    out = []
    for vid, v in once['vardiyalar'].items():
        if vid not in sonra['vardiyalar']:
            return [{'islem': 'sil', 'tablo': 'vardiyalar', 'kayit_id': vid,
                     'ozet': _ozet('vardiyalar', v) + f" · içinde {len(once['uretim_kayitlari'])} üretim, "
                                                      f"{len(once['duruslar'])} duruş",
                     'fark': [], 'eski': {'vardiyalar': [v],
                                          'uretim_kayitlari': list(once['uretim_kayitlari'].values()),
                                          'duruslar': list(once['duruslar'].values())}}]
    for tablo in ('vardiyalar', 'uretim_kayitlari', 'duruslar'):
        a, b = once[tablo], sonra[tablo]
        for i, satir in a.items():
            if i not in b:
                out.append({'islem': 'sil', 'tablo': tablo, 'kayit_id': i, 'ozet': _ozet(tablo, satir),
                            'fark': [], 'eski': {tablo: [satir]}})
                continue
            f = _fark(tablo, satir, b[i], sayac_haric)
            if f:
                kapat = kapatma and tablo == 'vardiyalar'
                out.append({'islem': 'kapat' if kapat else 'degistir', 'tablo': tablo, 'kayit_id': i,
                            'ozet': _ozet(tablo, b[i]), 'fark': f, 'eski': None})
        for i, satir in b.items():
            if i not in a:
                out.append({'islem': 'ekle', 'tablo': tablo, 'kayit_id': i, 'ozet': _ozet(tablo, satir),
                            'fark': [], 'eski': None})
    return out


def _yaz(conn, satirlar, kim, kim_tur, ip, vardiya):
    v = vardiya or {}
    conn.executemany(
        "INSERT INTO kayit_gecmisi (islem, tablo, kayit_id, vardiya_id, kim, kim_tur, ip, lokasyon, bolum, "
        "hat, operator, vardiya_tarihi, ozet, fark, eski) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [(s['islem'], s.get('tablo') or '', s.get('kayit_id'), v.get('id'), kim, kim_tur, ip,
          v.get('lokasyon') or '', v.get('bolum') or '', v.get('robot_no') or '', v.get('operator_adi') or '',
          v.get('tarih') or '', s.get('ozet') or '',
          json.dumps(s['fark'], ensure_ascii=False) if s.get('fark') else '',
          json.dumps(s['eski'], ensure_ascii=False) if s.get('eski') else '') for s in satirlar])
    conn.commit()


def geri_al(conn, gid, kim):
    """Silinen kaydı AYNI numarasıyla geri koyar. (mesaj, hata) döner."""
    r = conn.execute("SELECT * FROM kayit_gecmisi WHERE id=?", (gid,)).fetchone()
    if not r or r['islem'] != 'sil' or not r['eski']:
        return None, 'Yalnız silinen kayıt geri alınabilir'
    if r['geri_alindi']:
        return None, 'Bu kayıt zaten geri alınmış'
    eski = json.loads(r['eski'])
    vid = r['vardiya_id']
    if 'vardiyalar' not in eski and not conn.execute("SELECT 1 FROM vardiyalar WHERE id=?", (vid,)).fetchone():
        return None, 'Bu kaydın vardiyası da silinmiş — önce vardiyayı geri alın'
    n = 0
    try:
        for tablo in ('vardiyalar', 'uretim_kayitlari', 'duruslar'):
            kolonlar = {k[1] for k in conn.execute(f"PRAGMA table_info({tablo})")}
            for satir in eski.get(tablo) or []:
                if conn.execute(f"SELECT 1 FROM {tablo} WHERE id=?", (satir['id'],)).fetchone():
                    conn.rollback()
                    return None, 'Aynı numarada kayıt var — geri alınamadı'
                s = {k: v for k, v in satir.items() if k in kolonlar}
                conn.execute(f"INSERT INTO {tablo} ({','.join(s)}) VALUES ({','.join('?' * len(s))})",
                             list(s.values()))
                n += 1
        conn.execute("UPDATE kayit_gecmisi SET geri_alindi=datetime('now','localtime') || ' · ' || ? WHERE id=?",
                     (kim, gid))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return f'{TABLO_AD[r["tablo"]]} geri alındı ({n} kayıt)', None


def kur(app, panel_kullanici, istemci_ip, izin_gerekli):
    """Uygulamaya bağlar. izin_gerekli = app.panel_gerekli"""

    def _izlenir():
        if request.method in ('GET', 'HEAD', 'OPTIONS'):
            return False
        y = request.path.rstrip('/')
        return bool(_YOL.match(y)) or y in _EKLE

    @app.before_request
    def _gecmis_once():
        if not _izlenir() or request.path.rstrip('/') in _TOPLU:
            return
        try:
            conn = db_connect()
            try:
                govde = request.get_json(silent=True) or {}
                vid = _vardiya_id(conn, request.path, govde if isinstance(govde, dict) else {})
                g._gecmis = (vid, _oku(conn, vid))
            finally:
                conn.close()
        except Exception as e:
            print(f'[GECMIS] önceki hâl okunamadı: {e}')

    @app.after_request
    def _gecmis_sonra(resp):
        yol = request.path.rstrip('/')
        toplu = _TOPLU.get(yol) if request.method not in ('GET', 'HEAD', 'OPTIONS') else None
        once = g.pop('_gecmis', None)
        if resp.status_code >= 400 or not (once or toplu):
            return resp
        try:
            ku = None if getattr(g, 'operator_adi', None) else panel_kullanici_guvenli()
            kim, tur = ((g.operator_adi, 'operator') if getattr(g, 'operator_adi', None)
                        else (ku['kullanici_adi'], 'panel') if ku else ('Fabrika ağı (oturumsuz)', 'ag'))
            conn = db_connect()
            try:
                if toplu:
                    _yaz(conn, [{'islem': 'toplu', 'ozet': toplu}], kim, tur, istemci_ip(), None)
                    return resp
                vid, eski = once
                if not vid:                     # yeni açılan vardiya: numarası yanıtta
                    d = resp.get_json(silent=True) or {}
                    vid = d.get('vardiya_id') or d.get('id')
                    if yol != '/api/vardiya' or not vid:
                        return resp
                yeni = _oku(conn, vid)
                satirlar = karsilastir(eski, yeni, kapatma=yol.endswith(('/kapat', '/ac')),
                                       sayac_haric=not yol.endswith('/sayac_sifirla'))
                if satirlar:
                    v = (list(yeni['vardiyalar'].values()) or list(eski['vardiyalar'].values()) or [None])[0]
                    _yaz(conn, satirlar, kim, tur, istemci_ip(), v)
            finally:
                conn.close()
        except Exception as e:
            print(f'[GECMIS] yazılamadı ({request.method} {yol}): {e}')
        return resp

    def panel_kullanici_guvenli():
        """Uç, paylaşımlı bağlantıyı kapatmış olabilir → oturum okunamazsa bir kez taze bağlantıyla."""
        ku = getattr(g, 'panel_ku', None) or panel_kullanici()
        if ku is None:
            g.pop('db', None)
            ku = panel_kullanici()
        return ku

    @app.route('/api/kayit_gecmisi', methods=['GET'])
    @izin_gerekli(izin='kayit-gecmisi')
    def kayit_gecmisi_liste():
        """?bas&bit (işlem günü) &lokasyon&bolum&islem=onemli|hepsi|<islem>&q&sayfa"""
        a = request.args
        kosul, prm = ["1=1"], []
        for ad, ifade in (('bas', "ts >= ?"), ('bit', "ts < date(?, '+1 day')"),
                          ('lokasyon', "(lokasyon = ? OR lokasyon='')"), ('bolum', "bolum = ?")):
            if (a.get(ad) or '').strip():
                kosul.append(ifade)
                prm.append(a.get(ad).strip())
        islem = (a.get('islem') or 'onemli').strip()
        if islem == 'onemli':               # günlük ekleme/kapatma gürültüsü olmadan
            kosul.append("islem NOT IN ('ekle','kapat')")
        elif islem in ISLEMLER:
            kosul.append("islem = ?")
            prm.append(islem)
        q = (a.get('q') or '').strip()
        if q:
            kosul.append("(kim LIKE ? OR operator LIKE ? OR ozet LIKE ? OR hat LIKE ? OR fark LIKE ?)")
            prm += [f'%{q}%'] * 5
        try:
            sayfa = max(1, int(a.get('sayfa') or 1))
        except ValueError:
            sayfa = 1
        conn = g.db if 'db' in g else db_connect()
        w = ' AND '.join(kosul)
        toplam = conn.execute(f"SELECT COUNT(*) FROM kayit_gecmisi WHERE {w}", prm).fetchone()[0]
        rows = conn.execute(f"SELECT *, eski<>'' AS alinabilir FROM kayit_gecmisi WHERE {w} "
                            f"ORDER BY id DESC LIMIT 100 OFFSET ?", prm + [(sayfa - 1) * 100]).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys() if k not in ('eski', 'fark')}
            d['fark'] = json.loads(r['fark']) if r['fark'] else []
            d['tablo_ad'] = TABLO_AD.get(r['tablo'], '')
            d['alinabilir'] = bool(r['alinabilir']) and r['islem'] == 'sil' and not r['geri_alindi']
            out.append(d)
        return jsonify({'kayitlar': out, 'toplam': toplam, 'sayfa': sayfa, 'sayfa_boyu': 100})

    @app.route('/api/kayit_gecmisi/<int:gid>/geri_al', methods=['POST'])
    @izin_gerekli(admin=True)
    def kayit_gecmisi_geri_al(gid):
        conn = db_connect()
        try:
            kim = g.panel_ku['kullanici_adi']
            mesaj, hata = geri_al(conn, gid, kim)
            if hata:
                return jsonify({'hata': hata}), 409
            r = conn.execute("SELECT * FROM kayit_gecmisi WHERE id=?", (gid,)).fetchone()
            v = conn.execute("SELECT * FROM vardiyalar WHERE id=?", (r['vardiya_id'],)).fetchone()
            _yaz(conn, [{'islem': 'geri_al', 'tablo': r['tablo'], 'kayit_id': r['kayit_id'], 'ozet': r['ozet']}],
                 kim, 'panel', istemci_ip(), dict(v) if v else None)
            return jsonify({'basarili': True, 'mesaj': mesaj})
        finally:
            conn.close()
