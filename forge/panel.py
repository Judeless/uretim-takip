# -*- coding: utf-8 -*-
"""Panel girişi, oturum, kullanıcılar, erişim kaydı."""
import json
import re
from datetime import date

from flask import g, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from forge.cekirdek import (
    PANEL_SAYFALAR, _ERISIM_SAKLA_GUN, _erisim_son, _istemci_ip, _varlik_aktif, app,
    erisim_log_gorur, erisim_yaz, get_db, panel_gerekli, panel_kullanici, varlik_sahibi_mi)


# ═══════════════════════ PANEL GİRİŞ / OTURUM ═══════════════════════
# ── Giriş kaba-kuvvet freni (2026-09-01) ──
# Sistem Cloudflare tüneliyle internete açık; şifre deneme saldırısını
# yavaşlatacak hiçbir şey yoktu. (ip, kullanıcı) başına ardışık hata sayılır:
# eşikte hesap O IP İÇİN kilitlenir. Anahtar (ip, kullanıcı) — yalnız IP olsa
# fabrikadaki ortak NAT arkasından bir meraklı HERKESİ kilitleyebilirdi;
# yalnız kullanıcı olsa dışarıdan bilinen bir adla içerideki gerçek kullanıcı
# kilitlenebilirdi. Bellek-içi: restart'ta sıfırlanır, bu kabul edilebilir
# (saldırıyı yavaşlatmak yeterli — sabit pencere + yanıt gecikmesi).
_GIRIS_DENEME = {}                    # (ip, kullanici) -> {'n': ardisik_hata, 'kilit': ts}
_GIRIS_ESIK, _GIRIS_KILIT_SN = 5, 300


@app.route('/api/panel/giris', methods=['POST'])
def panel_giris():
    """Panel (dashboard) giriş. Body: {kullanici_adi, sifre}.
    Başarılı → imzalı oturum cookie'si kurulur. 401 = hatalı/pasif.
    5 ardışık hata → o IP+kullanıcı 5 dk kilit (429)."""
    data = request.get_json(silent=True) or {}
    ka = (data.get('kullanici_adi') or '').strip().lower()
    sifre = (data.get('sifre') or '')
    if not ka or not sifre:
        return jsonify({'hata': 'Kullanıcı adı ve şifre zorunlu'}), 400

    import time as _t
    anahtar = (_istemci_ip(), ka)
    kayit = _GIRIS_DENEME.get(anahtar)
    if kayit and kayit.get('kilit', 0) > _t.time():
        kalan = int(kayit['kilit'] - _t.time())
        return jsonify({'hata': f'Çok fazla hatalı deneme — {max(1, kalan // 60 + 1)} '
                                f'dakika sonra tekrar deneyin'}), 429

    conn = get_db()
    row = conn.execute(
        "SELECT id, sifre_hash, aktif FROM panel_kullanicilari WHERE lower(kullanici_adi)=?",
        (ka,)
    ).fetchone()
    if not row or not check_password_hash(row['sifre_hash'], sifre):
        d = _GIRIS_DENEME.setdefault(anahtar, {'n': 0, 'kilit': 0})
        d['n'] += 1
        if d['n'] >= _GIRIS_ESIK:
            d['kilit'] = _t.time() + _GIRIS_KILIT_SN
            d['n'] = 0
            print(f'[GIRIS] kilit: {anahtar[1]} @ {anahtar[0]} ({_GIRIS_KILIT_SN} sn)')
        # Sözlük şişmesin (dağıtık deneme): en eskileri at
        if len(_GIRIS_DENEME) > 2000:
            for k in list(_GIRIS_DENEME)[:1000]:
                _GIRIS_DENEME.pop(k, None)
        _t.sleep(0.4)      # her hatalı denemeye sabit bedel — otomasyonu yavaşlatır
        erisim_yaz('giris_hata', kullanici_adi=ka, baslik='hatalı şifre' if row else 'böyle bir kullanıcı yok')
        return jsonify({'hata': 'Kullanıcı adı veya şifre hatalı'}), 401
    _GIRIS_DENEME.pop(anahtar, None)
    if not row['aktif']:
        erisim_yaz('giris_hata', kullanici_adi=ka, baslik='pasif hesap')
        return jsonify({'hata': 'Bu hesap pasif durumda. Yöneticinize başvurun.'}), 403
    conn.execute("UPDATE panel_kullanicilari SET son_giris=datetime('now','localtime') WHERE id=?", (row['id'],))
    conn.commit()
    session.permanent = True
    session['panel_uid'] = row['id']
    ku = panel_kullanici()
    erisim_yaz('giris', ku)
    return jsonify({'basarili': True, 'kullanici': {
        'kullanici_adi': ku['kullanici_adi'],
        'ad_soyad': ku['ad_soyad'],
        'rol': ku['rol'],
        'admin': ku['admin'],
        'izinler': ku['izinler'],
        'sifre_gecici': ku['sifre_gecici'],
    }}), 200


@app.route('/api/panel/cikis', methods=['POST'])
def panel_cikis():
    """Oturumu kapatır."""
    ku = panel_kullanici()
    if ku:
        erisim_yaz('cikis', ku)
    session.pop('panel_uid', None)
    session.clear()
    return jsonify({'basarili': True}), 200


@app.route('/api/panel/erisim', methods=['POST'])
def panel_erisim_bildir():
    """Panelin kendi sayfa görüntüleme bildirimi (her kullanıcı, izin gerekmez).
    Body: {olay: acilis|sayfa|gizli, sayfa, baslik, sekme}. Oturum yoksa sessizce 204."""
    ku = panel_kullanici()
    if not ku:
        return ('', 204)
    d = request.get_json(silent=True) or {}
    olay = str(d.get('olay') or 'sayfa')
    if olay not in ('acilis', 'sayfa', 'gizli'):
        return jsonify({'hata': 'Geçersiz olay'}), 400
    sekme = str(d.get('sekme') or '')[:40]
    baslik = re.sub(r'\s+', ' ', str(d.get('baslik') or '')).strip()[:200]
    import time as _t
    anahtar, simdi = (ku['id'], sekme), _t.time()
    son = _erisim_son.get(anahtar)
    if son and son[0] == olay and son[1] == baslik and simdi - son[2] < 5:
        return ('', 204)                     # aynı bildirim art arda (çift tık / yeniden çizim)
    _erisim_son[anahtar] = (olay, baslik, simdi)
    if len(_erisim_son) > 5000:
        _erisim_son.clear()
    erisim_yaz(olay, ku, sayfa=str(d.get('sayfa') or ''), baslik=baslik, sekme=sekme)
    return ('', 204)


@app.route('/api/panel/erisim_log', methods=['GET'])
def panel_erisim_log():
    """Erişim kaydı listesi — YALNIZ erisim_log_gorur() (admin rolü yetmez).
    ?gun=7 (1..180) &kullanici=ad (boş=hepsi) &ben_haric=1"""
    ku = panel_kullanici()
    if not ku:
        return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
    if not erisim_log_gorur(ku):
        return jsonify({'hata': 'Bu kayıtları görme yetkiniz yok'}), 403
    try:
        gun = max(1, min(_ERISIM_SAKLA_GUN, int(request.args.get('gun') or 7)))
    except ValueError:
        gun = 7
    kim = (request.args.get('kullanici') or '').strip().lower()
    ben_haric = request.args.get('ben_haric') == '1'
    kosul, arg = ["ts >= datetime('now','localtime',?)"], ['-%d days' % gun]
    if kim:
        kosul.append('lower(kullanici_adi)=?'); arg.append(kim)
    if ben_haric:
        kosul.append('lower(kullanici_adi)<>?'); arg.append(ku['kullanici_adi'].lower())
    conn = get_db()
    satirlar = [dict(r) for r in conn.execute(
        "SELECT id, ts, kullanici_id, kullanici_adi, olay, sayfa, baslik, sekme, ip, cihaz "
        "FROM panel_erisim_log WHERE " + ' AND '.join(kosul) + " ORDER BY ts DESC, id DESC LIMIT 5000", arg)]
    adlar = {r['kullanici_adi'].lower(): (r['ad_soyad'] or '') for r in conn.execute(
        "SELECT kullanici_adi, ad_soyad FROM panel_kullanicilari")}
    for s in satirlar:
        s['ad_soyad'] = adlar.get((s['kullanici_adi'] or '').lower(), '')
    kullanicilar = [r[0] for r in conn.execute(
        "SELECT DISTINCT kullanici_adi FROM panel_erisim_log WHERE kullanici_adi<>'' ORDER BY 1")]
    return jsonify({'satirlar': satirlar, 'kullanicilar': kullanicilar, 'adlar': adlar,
                    'gun': gun, 'sakla_gun': _ERISIM_SAKLA_GUN, 'kesik': len(satirlar) >= 5000})


@app.route('/api/panel/oturum', methods=['GET'])
def panel_oturum():
    """Aktif oturum bilgisi (frontend yetki senkronu için)."""
    ku = panel_kullanici()
    if not ku:
        return jsonify({'oturum': False}), 200
    return jsonify({'oturum': True, 'kullanici': {
        'kullanici_adi': ku['kullanici_adi'],
        'ad_soyad': ku['ad_soyad'],
        'rol': ku['rol'],
        'admin': ku['admin'],
        'izinler': ku['izinler'],
        'sifre_gecici': ku['sifre_gecici'],
    }}), 200


@app.route('/api/panel/varlik', methods=['GET'])
@panel_gerekli()
def panel_varlik():
    """Varlık noktası durumu — her panel kullanıcısı okur. Yalnız {aktif}; ad/açıklama yok."""
    return jsonify({'aktif': _varlik_aktif(get_db())})


@app.route('/api/panel/varlik', methods=['POST'])
@panel_gerekli()
def panel_varlik_degistir():
    """Varlık noktasını aç/kapat — YALNIZ sahibi (admin rolü yetmez). Body {aktif}."""
    if not varlik_sahibi_mi(g.panel_ku):
        return jsonify({'hata': 'Yetki yok'}), 403
    aktif = bool((request.get_json(silent=True) or {}).get('aktif'))
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('varlik_isareti', ?)",
                 (date.today().isoformat() if aktif else '',))
    conn.commit()
    return jsonify({'aktif': _varlik_aktif(conn)})


@app.route('/api/panel/sifre_degistir', methods=['POST'])
def panel_sifre_degistir():
    """Giriş yapmış kullanıcı kendi şifresini değiştirir.
    Body: {eski_sifre, yeni_sifre}. Geçici şifre bayrağı temizlenir."""
    ku = panel_kullanici()
    if not ku:
        return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
    data = request.get_json(silent=True) or {}
    eski = (data.get('eski_sifre') or '')
    yeni = (data.get('yeni_sifre') or '')
    if len(yeni) < 6:
        return jsonify({'hata': 'Yeni şifre en az 6 karakter olmalı'}), 400
    conn = get_db()
    row = conn.execute("SELECT sifre_hash FROM panel_kullanicilari WHERE id=?", (ku['id'],)).fetchone()
    if not row or not check_password_hash(row['sifre_hash'], eski):
        return jsonify({'hata': 'Mevcut şifre hatalı'}), 403
    conn.execute(
        "UPDATE panel_kullanicilari SET sifre_hash=?, sifre_gecici=0 WHERE id=?",
        (generate_password_hash(yeni), ku['id'])
    )
    conn.commit()
    return jsonify({'basarili': True}), 200


# ═══════════════════════ PANEL KULLANICI YÖNETİMİ (admin) ═══════════════════════
def _panel_ku_json(row):
    try:
        izinler = json.loads(row['izinler'] or '[]')
        if not isinstance(izinler, list):
            izinler = []
    except Exception:
        izinler = []
    admin = (row['rol'] == 'admin')
    return {
        'id': row['id'],
        'kullanici_adi': row['kullanici_adi'],
        'ad_soyad': row['ad_soyad'] or '',
        'rol': row['rol'],
        'izinler': PANEL_SAYFALAR[:] if admin else [s for s in izinler if s in PANEL_SAYFALAR],
        'aktif': bool(row['aktif']),
        'sifre_gecici': bool(row['sifre_gecici']),
        'son_giris': row['son_giris'] if 'son_giris' in row.keys() else None,
    }


def _temiz_izinler(deger):
    """Gelen izin listesini geçerli sayfa anahtarlarına süzer."""
    if not isinstance(deger, list):
        return []
    return [s for s in deger if s in PANEL_SAYFALAR]


@app.route('/api/panel/kullanicilar', methods=['GET'])
@panel_gerekli(admin=True)
def panel_kullanicilar_liste():
    """Tüm panel kullanıcılarını listeler (admin)."""
    conn = get_db()
    rows = conn.execute(
        "SELECT id, kullanici_adi, ad_soyad, rol, izinler, aktif, sifre_gecici, son_giris "
        "FROM panel_kullanicilari ORDER BY (rol='admin') DESC, kullanici_adi"
    ).fetchall()
    return jsonify({'sayfalar': PANEL_SAYFALAR, 'kullanicilar': [_panel_ku_json(r) for r in rows]}), 200


@app.route('/api/panel/kullanicilar', methods=['POST'])
@panel_gerekli(admin=True)
def panel_kullanici_ekle():
    """Yeni panel kullanıcısı (admin). Body:
    {kullanici_adi, ad_soyad, sifre, rol, izinler[]}. sifre_gecici=1 verilir."""
    data = request.get_json(silent=True) or {}
    ka = (data.get('kullanici_adi') or '').strip().lower()
    ad_soyad = (data.get('ad_soyad') or '').strip()
    sifre = (data.get('sifre') or '')
    rol = 'admin' if (data.get('rol') == 'admin') else 'kullanici'
    izinler = _temiz_izinler(data.get('izinler'))
    if not ka:
        return jsonify({'hata': 'Kullanıcı adı zorunlu'}), 400
    if len(sifre) < 6:
        return jsonify({'hata': 'Şifre en az 6 karakter olmalı'}), 400
    conn = get_db()
    var = conn.execute("SELECT 1 FROM panel_kullanicilari WHERE lower(kullanici_adi)=?", (ka,)).fetchone()
    if var:
        return jsonify({'hata': f'Bu kullanıcı adı zaten var: {ka}'}), 409
    conn.execute(
        "INSERT INTO panel_kullanicilari (kullanici_adi, ad_soyad, sifre_hash, rol, izinler, aktif, sifre_gecici) "
        "VALUES (?, ?, ?, ?, ?, 1, 1)",
        (ka, ad_soyad, generate_password_hash(sifre), rol, json.dumps(izinler))
    )
    conn.commit()
    return jsonify({'basarili': True, 'kullanici_adi': ka}), 201


@app.route('/api/panel/kullanicilar/<int:uid>', methods=['PATCH'])
@panel_gerekli(admin=True)
def panel_kullanici_guncelle(uid):
    """Kullanıcı ad_soyad / rol / izinler / aktif günceller (admin).
    Kilitlenme koruması: admin kendi rolünü düşüremez/kendini pasifleştiremez;
    son aktif admin'in rolü düşürülemez."""
    data = request.get_json(silent=True) or {}
    conn = get_db()
    row = conn.execute("SELECT id, rol, aktif FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Kullanıcı bulunamadı'}), 404
    ben = g.panel_ku
    yeni_rol = row['rol']
    if 'rol' in data:
        yeni_rol = 'admin' if (data.get('rol') == 'admin') else 'kullanici'
    yeni_aktif = row['aktif']
    if 'aktif' in data:
        yeni_aktif = 1 if data.get('aktif') else 0

    # Kendini kilitleme koruması
    if uid == ben['id']:
        if yeni_rol != 'admin':
            return jsonify({'hata': 'Kendi yönetici rolünüzü kaldıramazsınız'}), 400
        if not yeni_aktif:
            return jsonify({'hata': 'Kendi hesabınızı pasifleştiremezsiniz'}), 400
    # Son admin koruması
    if row['rol'] == 'admin' and (yeni_rol != 'admin' or not yeni_aktif):
        aktif_admin = conn.execute(
            "SELECT COUNT(*) c FROM panel_kullanicilari WHERE rol='admin' AND aktif=1"
        ).fetchone()['c']
        if aktif_admin <= 1:
            return jsonify({'hata': 'Sistemde en az bir aktif yönetici kalmalı'}), 400

    ad_soyad = data.get('ad_soyad')
    if ad_soyad is None:
        ad_soyad = conn.execute("SELECT ad_soyad FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()['ad_soyad']
    else:
        ad_soyad = ad_soyad.strip()
    izinler = _temiz_izinler(data['izinler']) if 'izinler' in data else None
    if izinler is None:
        izinler_json = conn.execute("SELECT izinler FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()['izinler']
    else:
        izinler_json = json.dumps(izinler)
    conn.execute(
        "UPDATE panel_kullanicilari SET ad_soyad=?, rol=?, izinler=?, aktif=? WHERE id=?",
        (ad_soyad, yeni_rol, izinler_json, yeni_aktif, uid)
    )
    conn.commit()
    return jsonify({'basarili': True}), 200


@app.route('/api/panel/kullanicilar/<int:uid>/sifre', methods=['POST'])
@panel_gerekli(admin=True)
def panel_kullanici_sifre_sifirla(uid):
    """Admin bir kullanıcının şifresini sıfırlar. Body: {sifre}.
    sifre_gecici=1 → kullanıcı ilk girişte değiştirmeye zorlanır."""
    data = request.get_json(silent=True) or {}
    sifre = (data.get('sifre') or '')
    if len(sifre) < 6:
        return jsonify({'hata': 'Şifre en az 6 karakter olmalı'}), 400
    conn = get_db()
    row = conn.execute("SELECT id FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Kullanıcı bulunamadı'}), 404
    conn.execute(
        "UPDATE panel_kullanicilari SET sifre_hash=?, sifre_gecici=1 WHERE id=?",
        (generate_password_hash(sifre), uid)
    )
    conn.commit()
    return jsonify({'basarili': True}), 200


@app.route('/api/panel/kullanicilar/<int:uid>', methods=['DELETE'])
@panel_gerekli(admin=True)
def panel_kullanici_sil(uid):
    """Kullanıcı siler (admin). Kendini veya son aktif admin'i silemez."""
    ben = g.panel_ku
    if uid == ben['id']:
        return jsonify({'hata': 'Kendi hesabınızı silemezsiniz'}), 400
    conn = get_db()
    row = conn.execute("SELECT rol, aktif FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Kullanıcı bulunamadı'}), 404
    if row['rol'] == 'admin' and row['aktif']:
        aktif_admin = conn.execute(
            "SELECT COUNT(*) c FROM panel_kullanicilari WHERE rol='admin' AND aktif=1"
        ).fetchone()['c']
        if aktif_admin <= 1:
            return jsonify({'hata': 'Sistemde en az bir aktif yönetici kalmalı'}), 400
    conn.execute("DELETE FROM panel_kullanicilari WHERE id=?", (uid,))
    conn.commit()
    return jsonify({'basarili': True}), 200
