# -*- coding: utf-8 -*-
"""DİJİTAL İŞ TALİMATI (kullanıcı 2026-12-24): operatör, kaydettiği referansın uyarısını,
fikstür rafını, talimat dosyalarını ve teknik resmini kendi ekranında görür.

Uyarı + metin + dosyalar panelden girilir; fikstür rafı ve teknik resim zaten sistemde
olandan okunur. Dosyalar data/is_talimati/ altında (git'e girmez, güncelleme dokunmaz).

ERİŞİM: teknik resim şirket bilgisidir → operatör PIN'i, panel oturumu ya da fabrika ağı
gerekir; operatör yalnız SORDUĞU referansın resmini açabilir (numara deneyerek arşivde gezemez)."""
import os
import re
import secrets

from flask import g, jsonify, request, send_file

KOK = os.path.dirname(os.path.abspath(__file__))
KLASOR = os.path.join(KOK, 'data', 'is_talimati')
EN_BUYUK = 15 * 1024 ** 2
# Uzantıya değil İÇERİĞE bakılır: .jpg adıyla gelen html tarayıcıda çalışmasın
_IMZA = ((b'%PDF-', '.pdf', 'application/pdf'), (b'\xff\xd8\xff', '.jpg', 'image/jpeg'),
         (b'\x89PNG\r\n\x1a\n', '.png', 'image/png'))


def norm(kod):
    return re.sub(r'\s+', '', str(kod or '')).upper()[:60]


def tablo_kur(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS is_talimati (
            referans TEXT PRIMARY KEY,
            uyari TEXT DEFAULT '',
            metin TEXT DEFAULT '',
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now','localtime'))
        )""")
    c.execute("""
        CREATE TABLE IF NOT EXISTS is_talimati_dosya (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans TEXT NOT NULL,
            ad TEXT NOT NULL,
            dosya TEXT NOT NULL,
            mime TEXT NOT NULL,
            boyut INTEGER DEFAULT 0,
            yukleyen TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now','localtime'))
        )""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_is_talimati_dosya ON is_talimati_dosya (referans)")


def _tur(veri):
    for imza, uz, mime in _IMZA:
        if veri.startswith(imza):
            return uz, mime
    if veri[:4] == b'RIFF' and veri[8:12] == b'WEBP':
        return '.webp', 'image/webp'
    return None, None


def oku(conn, ref):
    """Yalnız veritabanından (hızlı); teknik resim ayrı istekle aranır."""
    r = conn.execute("SELECT * FROM is_talimati WHERE referans=?", (ref,)).fetchone()
    dosyalar = [dict(x) for x in conn.execute(
        "SELECT id, ad, mime, boyut FROM is_talimati_dosya WHERE referans=? ORDER BY id", (ref,))]
    raf = [{'raf': x['raf_adresi'] or '', 'not': x['notlar'] or ''} for x in conn.execute(
        "SELECT raf_adresi, notlar FROM fikstur_adresleri WHERE UPPER(REPLACE(referans_kodu,' ',''))=?", (ref,))]
    return {'referans': ref, 'uyari': r['uyari'] if r else '', 'metin': r['metin'] if r else '',
            'guncelleyen': r['guncelleyen'] if r else '', 'updated_at': r['updated_at'] if r else '',
            'dosyalar': dosyalar, 'fikstur': [x for x in raf if x['raf'] or x['not']]}


def kur(app, get_db, izin_gerekli, operator_required, resim_ara, resim_dosya, fikstur_goster=True):
    """resim_ara(conn, kod) → [{id, ad, tarih, …}] · resim_dosya(conn, rid) → (yol, ad, mime) | None"""

    @app.route('/api/is_talimati', methods=['GET'])
    @operator_required
    def is_talimati_oku():
        ref = norm(request.args.get('ref'))
        if not ref:
            return jsonify({'hata': 'Referans gerekli'}), 400
        d = oku(get_db(), ref)
        if not fikstur_goster:
            d['fikstur'] = []
        return jsonify(d)

    @app.route('/api/is_talimati/resimler', methods=['GET'])
    @operator_required
    def is_talimati_resimler():
        ref = norm(request.args.get('ref'))
        try:
            return jsonify({'resimler': resim_ara(get_db(), ref) if ref else []})
        except Exception as e:
            print(f'[TALIMAT] resim aranamadı {ref}: {e}')
            return jsonify({'resimler': [], 'hata': 'Teknik resim klasörüne şu an ulaşılamıyor'})

    @app.route('/api/is_talimati/resim/<int:rid>', methods=['GET'])
    @operator_required
    def is_talimati_resim(rid):
        ref = norm(request.args.get('ref'))
        if not ref or not any(x['id'] == rid for x in resim_ara(get_db(), ref)):
            return jsonify({'hata': 'Bu resim bu referansa ait değil'}), 404
        d = resim_dosya(get_db(), rid)
        if not d or not os.path.isfile(d[0]):
            return jsonify({'hata': 'Resim dosyasına ulaşılamıyor'}), 404
        return send_file(d[0], mimetype=d[2], download_name=d[1], max_age=300)

    @app.route('/api/is_talimati/dosya/<int:did>', methods=['GET'])
    @operator_required
    def is_talimati_dosya(did):
        r = get_db().execute("SELECT * FROM is_talimati_dosya WHERE id=?", (did,)).fetchone()
        yol = os.path.join(KLASOR, os.path.basename(r['dosya'])) if r else ''
        if not r or not os.path.isfile(yol):
            return jsonify({'hata': 'Dosya bulunamadı'}), 404
        return send_file(yol, mimetype=r['mime'], download_name=r['ad'], max_age=300)

    @app.route('/api/is_talimati/liste', methods=['GET'])
    @izin_gerekli(izin='is-talimati')
    def is_talimati_liste():
        q = norm(request.args.get('q'))
        rows = get_db().execute(
            "SELECT k.referans, COALESCE(t.uyari,'') uyari, COALESCE(t.metin,'') metin, "
            "COALESCE(t.guncelleyen,'') guncelleyen, COALESCE(t.updated_at,'') updated_at, "
            "(SELECT COUNT(*) FROM is_talimati_dosya d WHERE d.referans=k.referans) dosya "
            "FROM (SELECT referans FROM is_talimati UNION SELECT referans FROM is_talimati_dosya) k "
            "LEFT JOIN is_talimati t ON t.referans=k.referans WHERE k.referans LIKE ? "
            "ORDER BY t.updated_at DESC LIMIT 300", (f'%{q}%',)).fetchall()
        return jsonify({'talimatlar': [dict(r) for r in rows]})

    @app.route('/api/is_talimati', methods=['POST'])
    @izin_gerekli(izin='is-talimati')
    def is_talimati_kaydet():
        d = request.get_json(silent=True) or {}
        ref = norm(d.get('referans'))
        if not ref:
            return jsonify({'hata': 'Referans gerekli'}), 400
        conn = get_db()
        conn.execute("INSERT INTO is_talimati (referans, uyari, metin, guncelleyen) VALUES (?,?,?,?) "
                     "ON CONFLICT(referans) DO UPDATE SET uyari=excluded.uyari, metin=excluded.metin, "
                     "guncelleyen=excluded.guncelleyen, updated_at=datetime('now','localtime')",
                     (ref, str(d.get('uyari') or '').strip()[:300], str(d.get('metin') or '').strip()[:4000],
                      g.panel_ku['kullanici_adi']))
        conn.commit()
        return jsonify({'basarili': True, 'mesaj': f'{ref} talimatı kaydedildi'})

    @app.route('/api/is_talimati/dosya', methods=['POST'])
    @izin_gerekli(izin='is-talimati')
    def is_talimati_dosya_yukle():
        ref = norm(request.form.get('referans'))
        f = request.files.get('dosya')
        if not ref or not f:
            return jsonify({'hata': 'Referans ve dosya gerekli'}), 400
        veri = f.read(EN_BUYUK + 1)
        if len(veri) > EN_BUYUK:
            return jsonify({'hata': 'Dosya 15 MB sınırını aşıyor'}), 400
        uz, mime = _tur(veri)
        if not uz:
            return jsonify({'hata': 'Yalnız PDF, JPG, PNG ya da WEBP yüklenebilir'}), 400
        os.makedirs(KLASOR, exist_ok=True)
        dosya = secrets.token_hex(12) + uz
        with open(os.path.join(KLASOR, dosya), 'wb') as h:
            h.write(veri)
        conn = get_db()
        ad = re.sub(r'[\\/\x00-\x1f]+', ' ', f.filename or '').strip()[-120:] or f'talimat{uz}'
        conn.execute("INSERT INTO is_talimati_dosya (referans, ad, dosya, mime, boyut, yukleyen) VALUES (?,?,?,?,?,?)",
                     (ref, ad, dosya, mime, len(veri), g.panel_ku['kullanici_adi']))
        conn.commit()
        return jsonify({'basarili': True, 'mesaj': f'{ad} yüklendi'}), 201

    @app.route('/api/is_talimati/dosya/<int:did>', methods=['DELETE'])
    @izin_gerekli(izin='is-talimati')
    def is_talimati_dosya_sil(did):
        conn = get_db()
        r = conn.execute("SELECT * FROM is_talimati_dosya WHERE id=?", (did,)).fetchone()
        if not r:
            return jsonify({'hata': 'Dosya bulunamadı'}), 404
        conn.execute("DELETE FROM is_talimati_dosya WHERE id=?", (did,))
        conn.commit()
        try:
            os.remove(os.path.join(KLASOR, os.path.basename(r['dosya'])))
        except OSError as e:
            print(f'[TALIMAT] dosya silinemedi: {e}')
        return jsonify({'basarili': True, 'mesaj': f'{r["ad"]} silindi'})
