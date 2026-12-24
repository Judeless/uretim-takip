# -*- coding: utf-8 -*-
"""HURDA SEBEBİ + HURDA ANALİZİ (kullanıcı 2026-12-24).

Operatör hurda adedi girince sebebini de seçer; bir kayıtta birden çok sebep olabilir
(3 çapak + 2 gözenek). Toplam sebep adedi hurda adedini aşamaz; eksik kalan kısım analizde
'Sebep girilmemiş' görünür — giriş ZORLANMAZ, eski telefon sayfası da kayıt atabilir.

Sebep listesi duruş sebepleriyle aynı kalıpta: koddaki başlangıç listesi + panel tanımları
(panelde aktif=0 → gizli). hurda_kaydi üretim silinince SİLİNMEZ: Kayıt Geçmişi'nden geri
alınan üretim sebepleriyle birlikte döner (analiz üretime JOIN eder, yetim satır sayılmaz)."""
from datetime import date

from flask import g, jsonify, request

SEBEPSIZ = 'Sebep girilmemiş'
_GENEL = ['Ölçü dışı', 'Çizik / darbe', 'Hammadde / parça hatası', 'Ayar parçası', 'Operatör hatası', 'Diğer']
VARSAYILAN = {
    'kaynak': ['Eksik kaynak', 'Kaynak kayması', 'Gözenek', 'Delinme / yanma', 'Çapak / sıçrantı', 'Çarpılma'],
    'montaj': ['Yanlış montaj', 'Eksik parça', 'Fonksiyon testi olumsuz', 'Kırık / çatlak'],
    'metal': ['Eksik dolum', 'Çapak', 'Gözenek', 'Soğuk birleşme', 'Çatlak', 'Isınma parçası'],
    'plastik': ['Eksik dolum', 'Çapak', 'Çöküntü', 'Yanık', 'Renk hatası', 'Sızdırma'],
    'tel': ['Boy hatası', 'Kapama hatası', 'Tel açılması', 'Çekme testi olumsuz', 'Kılıf hatası'],
    'pres': ['Büküm açısı hatası', 'Yanlış yön', 'Çatlak', 'Çapak'],
    'lazer': ['Kesim hatası', 'Çapak', 'Sac yüzey hatası'],
    'isleme': ['Diş hatası', 'Yüzey hatası', 'Takım kırılması', 'Çapak'],
}


def tablo_kur(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS hurda_sebebi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            sebep TEXT NOT NULL,
            aktif INTEGER NOT NULL DEFAULT 1,
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime')),
            UNIQUE (lokasyon, bolum, sebep)
        )""")
    c.execute("""
        CREATE TABLE IF NOT EXISTS hurda_kaydi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uretim_id INTEGER NOT NULL,
            sebep TEXT NOT NULL,
            adet INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_hurda_uretim ON hurda_kaydi (uretim_id)")


def _temiz(s):
    return ' '.join(str(s or '').split())[:80]


def sebep_listesi(conn, bolum, lokasyon, hepsi=False):
    panel = {r['sebep'].upper(): r for r in conn.execute(
        "SELECT sebep, aktif FROM hurda_sebebi WHERE bolum=? AND lokasyon=? ORDER BY id", (bolum, lokasyon))}
    out, gorulen = [], set()
    temel = VARSAYILAN.get(bolum, []) + _GENEL
    son = temel[-1:]                                   # 'Diğer' hep en altta
    for ad in temel[:-1] + [p['sebep'] for p in panel.values()] + son:
        if ad.upper() in gorulen:
            continue
        gorulen.add(ad.upper())
        p = panel.get(ad.upper())
        aktif = bool(p['aktif']) if p else True
        if hepsi or aktif:
            out.append({'sebep': ad, 'aktif': aktif, 'kaynak': 'hazir' if ad in temel else 'panel'})
    return out


def dogrula(satir):
    """satir['hurda_sebepleri'] → (temiz liste | None, hata). None = istemci alanı göndermedi."""
    ham = satir.get('hurda_sebepleri')
    if ham is None:
        return None, None
    if not isinstance(ham, list) or len(ham) > 20:
        return None, 'Hurda sebepleri okunamadı'
    out = {}
    for x in ham:
        x = x if isinstance(x, dict) else {}
        ad = _temiz(x.get('sebep'))
        try:
            n = int(x.get('adet') or 0)
        except (TypeError, ValueError):
            return None, 'Hurda sebebi adedi sayı olmalı'
        if n < 0:
            return None, 'Hurda sebebi adedi eksi olamaz'
        if ad and n:
            out[ad] = out.get(ad, 0) + n
    try:
        nok = int(satir.get('nok_adet') or 0)
    except (TypeError, ValueError):
        nok = 0
    if sum(out.values()) > nok:
        return None, f'Hurda sebeplerinin toplamı ({sum(out.values())}) hurda adedinden ({nok}) fazla'
    return list(out.items()), None


def kaydet(c, uretim_id, nok, liste):
    """liste None ise eldeki sebepler korunur; yalnız hurda azaltıldıysa fazlası sondan kırpılır."""
    if liste is None:
        kalan = int(nok or 0)
        for r in c.execute("SELECT id, adet FROM hurda_kaydi WHERE uretim_id=? ORDER BY id", (uretim_id,)).fetchall():
            n = min(r['adet'], kalan)
            kalan -= n
            if n <= 0:
                c.execute("DELETE FROM hurda_kaydi WHERE id=?", (r['id'],))
            elif n != r['adet']:
                c.execute("UPDATE hurda_kaydi SET adet=? WHERE id=?", (n, r['id']))
        return
    c.execute("DELETE FROM hurda_kaydi WHERE uretim_id=?", (uretim_id,))
    c.executemany("INSERT INTO hurda_kaydi (uretim_id, sebep, adet) VALUES (?,?,?)",
                  [(uretim_id, ad, n) for ad, n in liste])


def _grupla(satirlar, anahtar):
    t = {}
    for s in satirlar:
        x = t.setdefault(s[anahtar] or '—', {'hurda': 0, 'ok': 0})
        x['hurda'] += s['hurda']
        x['ok'] += s['ok']
    return sorted(({'ad': k, 'hurda': v['hurda'], 'ok': v['ok'],
                    'oran': round(100 * v['hurda'] / (v['hurda'] + v['ok']), 2) if v['hurda'] + v['ok'] else 0}
                   for k, v in t.items()), key=lambda x: (-x['hurda'], -x['ok']))


def analiz(conn, bas, bit, lokasyon, bolum, bolumler, hat_ad):
    sql = ("SELECT u.id, u.referans_kodu, COALESCE(u.ok_adet,0) ok, COALESCE(u.nok_adet,0) hurda, "
           "COALESCE(u.istasyon,0) istasyon, v.tarih, COALESCE(v.robot_no,'') robot_no, "
           "COALESCE(v.operator_adi,'') operator, COALESCE(v.bolum,'kaynak') bolum "
           "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id=u.vardiya_id "
           "WHERE v.tarih BETWEEN ? AND ? AND COALESCE(v.lokasyon,'TK2')=?")
    prm = [bas, bit, lokasyon]
    if bolum:
        sql += " AND COALESCE(v.bolum,'kaynak')=?"
        prm.append(bolum)
    rows = [dict(r) for r in conn.execute(sql, prm).fetchall()]
    for r in rows:
        r['hat'] = hat_ad(r['robot_no'], r['istasyon'])
    hurdali = {r['id']: r for r in rows if r['hurda'] > 0}
    dagilim, sebepli = {}, 0
    for r in conn.execute(
            "SELECT h.uretim_id, h.sebep, h.adet FROM hurda_kaydi h JOIN uretim_kayitlari u ON u.id=h.uretim_id "
            "JOIN vardiyalar v ON v.id=u.vardiya_id WHERE v.tarih BETWEEN ? AND ?", (bas, bit)).fetchall():
        if r['uretim_id'] in hurdali:
            x = dagilim.setdefault(r['sebep'], {'adet': 0, 'kayit': 0, 'ref': {}})
            x['adet'] += r['adet']
            x['kayit'] += 1
            kod = hurdali[r['uretim_id']]['referans_kodu']
            x['ref'][kod] = x['ref'].get(kod, 0) + r['adet']
            sebepli += r['adet']
    toplam = sum(r['hurda'] for r in rows)
    ok = sum(r['ok'] for r in rows)
    if toplam - sebepli > 0:
        dagilim[SEBEPSIZ] = {'adet': toplam - sebepli, 'kayit': None, 'ref': {}}
    sebepler, kum = [], 0
    # Sebepsiz kısım bir "sebep" değil: hep en altta, kümülatif yüzdeyi bozmaz
    for ad, x in sorted(dagilim.items(), key=lambda k: (k[0] == SEBEPSIZ, -k[1]['adet'])):
        kum += x['adet']
        sebepler.append({'sebep': ad, 'adet': x['adet'], 'kayit': x['kayit'],
                         'pay': round(100 * x['adet'] / toplam, 1) if toplam else 0,
                         'kumulatif': round(100 * kum / toplam, 1) if toplam else 0,
                         'referans': [{'kod': k, 'adet': n} for k, n in
                                      sorted(x['ref'].items(), key=lambda z: -z[1])[:3]]})
    grup = _grupla(rows, 'bolum')
    girmeyen = [x for x in grup if x['hurda'] == 0 and x['ok'] > 0]
    return {'ozet': {'hurda': toplam, 'ok': ok, 'oran': round(100 * toplam / (toplam + ok), 2) if toplam + ok else 0,
                     'sebepli': sebepli, 'sebepsiz': toplam - sebepli,
                     'kayit': len(hurdali), 'uretim_kaydi': len(rows)},
            'sebepler': sebepler,
            'referanslar': [x for x in _grupla(rows, 'referans_kodu') if x['hurda']][:20],
            'hatlar': [x for x in _grupla(rows, 'hat') if x['hurda']][:20],
            'operatorler': [x for x in _grupla(rows, 'operator') if x['hurda']][:20],
            'bolumler': grup, 'hurda_girmeyen': girmeyen,
            'gunler': sorted(_grupla(rows, 'tarih'), key=lambda x: x['ad'])}


def kur(app, get_db, izin_gerekli, bolumler, faaliyet, hat_ad):
    def _bl(kaynak):
        bolum = (kaynak.get('bolum') or '').strip()
        lok = (kaynak.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
        return bolum, lok, (None if bolum in bolumler else (jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400))

    @app.route('/api/hurda_sebepleri', methods=['GET'])
    def hurda_sebepleri_api():
        """Operatör ekranının listesi (duruş sebepleri gibi oturumsuz okunur)."""
        bolum, lok, hata = _bl(request.args)
        if hata:
            return hata
        if bolum in faaliyet:                     # depo/kalite: hurda yok, iş sayılır
            return jsonify({'sebepler': []})
        return jsonify({'sebepler': [x['sebep'] for x in sebep_listesi(get_db(), bolum, lok)]})

    @app.route('/api/uretim/<int:uid>/hurda', methods=['GET'])
    def hurda_uretim(uid):
        return jsonify({'hurda_sebepleri': [dict(r) for r in get_db().execute(
            "SELECT sebep, adet FROM hurda_kaydi WHERE uretim_id=? ORDER BY id", (uid,))]})

    @app.route('/api/hurda_analiz', methods=['GET'])
    @izin_gerekli(izin='hurda-analizi')
    def hurda_analiz_api():
        bugun = date.today().isoformat()
        bas = (request.args.get('tarih_bas') or bugun).strip()
        bit = (request.args.get('tarih_bit') or bas).strip()
        lok = (request.args.get('lokasyon') or 'TK2').strip().upper()
        bolum = (request.args.get('bolum') or '').strip()
        return jsonify(analiz(get_db(), bas, bit, lok, bolum, bolumler, hat_ad))

    @app.route('/api/hurda_sebebi', methods=['GET'])
    @izin_gerekli(izin='hurda-analizi')
    def hurda_sebebi_liste():
        bolum, lok, hata = _bl(request.args)
        if hata:
            return hata
        conn = get_db()
        kullanim = {r[0].upper(): r[1] for r in conn.execute(
            "SELECT h.sebep, SUM(h.adet) FROM hurda_kaydi h JOIN uretim_kayitlari u ON u.id=h.uretim_id "
            "JOIN vardiyalar v ON v.id=u.vardiya_id WHERE COALESCE(v.bolum,'kaynak')=? "
            "AND COALESCE(v.lokasyon,'TK2')=? GROUP BY h.sebep", (bolum, lok))}
        liste = sebep_listesi(conn, bolum, lok, hepsi=True)
        for x in liste:
            x['kullanim'] = kullanim.get(x['sebep'].upper(), 0)
        return jsonify({'sebepler': liste})

    @app.route('/api/hurda_sebebi', methods=['POST'])
    @izin_gerekli(izin='hurda-analizi')
    def hurda_sebebi_kaydet():
        """{bolum, lokasyon, sebep, aktif} — aynı ad varsa günceller. aktif=0 → listede görünmez."""
        d = request.get_json(silent=True) or {}
        bolum, lok, hata = _bl(d)
        if hata:
            return hata
        sebep = _temiz(d.get('sebep'))
        if not sebep:
            return jsonify({'hata': 'Hurda sebebi boş olamaz'}), 400
        aktif = 0 if str(d.get('aktif', 1)).lower() in ('0', 'false') else 1
        conn = get_db()
        # Yazım farkı ikinci satır açmasın: listede aynı ad (büyük/küçük harf) varsa onun yazımı
        ayni = next((x['sebep'] for x in sebep_listesi(conn, bolum, lok, True)
                     if x['sebep'].upper() == sebep.upper()), sebep)
        conn.execute("INSERT INTO hurda_sebebi (lokasyon, bolum, sebep, aktif, olusturan) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(lokasyon, bolum, sebep) DO UPDATE SET aktif=excluded.aktif",
                     (lok, bolum, ayni, aktif, g.panel_ku['kullanici_adi']))
        conn.commit()
        return jsonify({'basarili': True, 'mesaj': f'"{ayni}" ' + ('kaydedildi' if aktif else 'gizlendi')})
