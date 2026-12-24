# -*- coding: utf-8 -*-
"""Okuma kapısı: internetten gelen her okuma isteği tanınmak zorunda; andon ekran izinleri.

2026-12-24'e kadar vardiya, rapor ve operatör adları tünel adresini bilen herkese açıktı.
Artık /api altındaki HER okuma kapalıdır; açılması için şunlardan biri gerekir:
  · fabrika içi ağ (tünelden geçmeyen istek)
  · panel oturumu
  · operatör adı + PIN başlığı (telefon her isteğe ekler)
  · onaylı andon ekranı — yalnız andon verisi için
Yeni eklenen bir okuma ucu da kendiliğinden kapalı doğar.

ANDON: TV'ler internet adresinden bağlanıyor ve yalnız fareyle kullanılıyor, şifre
yazılamaz. Ekran sayfayı açınca bir tanıtım çerezi alır ve listeye düşer; yönetici panelden
bir kez onaylar. TV'ler kararmasın diye bu kısım ANAHTARLI: yönetici ekranları onaylayıp
"yalnız onaylı ekranlar" düğmesine basana kadar andon verisi eskisi gibi açık kalır."""
import hashlib
import secrets

from flask import g, jsonify, request
from itsdangerous import BadSignature, URLSafeSerializer

from forge.cekirdek import (
    _cihaz_ozeti, _istemci_ip, _oturum_gerekli_yaniti, _operator_pin_dogrula, _yerel_ag_istegi,
    app, get_db, panel_gerekli, panel_kullanici)

# Tanınmadan okunabilen uçlar: gizli bilgi taşımazlar (andon renkleri, bildirim açık anahtarı,
# "oturum var mı"). /api/ayarlar'ı sunucu izleme de sağlık kontrolü için kullanır.
_ACIK_OKUMA = frozenset({'/api/ayarlar', '/api/panel/oturum', '/api/push/vapid'})
_ANDON_OKUMA = frozenset({'/api/andon', '/api/saha_cihazlari', '/api/andon_robot_ayarlari'})

# Giriş penceresindeki ad listesi: telefon bir kez PIN'le girince tanınır ve listeyi hep görür.
# Bu güne kadar liste herkese açık kalır ki kullanılan telefonlar tanınsın; sonrasında
# tanınmayan telefonda operatör adını yazar (bir kez).
AD_LISTESI_ACIK_SON = '2027-01-15'

_EKRAN_CEREZ, _TELEFON_CEREZ = 'forge_ekran', 'forge_telefon'
_CEREZ_SN = 400 * 86400          # tarayıcıların izin verdiği en uzun süre; her açılışta yenilenir
_BEKLEYEN_SINIR = 100
_ekran_son = {}                  # özet → son yazma zamanı (her istekte veritabanına yazılmasın)


def _bugun():
    from datetime import date
    return date.today().isoformat()


def _cerez_yaz(resp, ad, deger):
    resp.set_cookie(ad, deger, max_age=_CEREZ_SN, httponly=True, samesite='Lax',
                    secure=bool(request.headers.get('CF-Connecting-IP')))


# ── TELEFON TANIMA ──
def _telefon_imza():
    return URLSafeSerializer(app.secret_key, salt='forge-telefon')


def _telefon_tanidik():
    try:
        return _telefon_imza().loads(request.cookies.get(_TELEFON_CEREZ) or '') == 1
    except BadSignature:
        return False


# ── ANDON EKRANLARI ──
def _ozet(jeton):
    return hashlib.sha256(jeton.encode()).hexdigest()


def ekran_kapisi_acik():
    """True = andon verisini yalnız onaylı ekranlar görür."""
    r = get_db().execute("SELECT deger FROM genel_ayarlar WHERE anahtar='ekran_kapisi'").fetchone()
    return bool(r and r['deger'] == '1')


def _ekran_bul():
    jeton = request.cookies.get(_EKRAN_CEREZ)
    if not jeton:
        return None
    return get_db().execute("SELECT * FROM ekran_izinleri WHERE ozet=?", (_ozet(jeton),)).fetchone()


def _ekran_kaydet():
    """Andon sayfasını açan ekranı listeye yazar; ilk kez geliyorsa tanıtım çerezi hazırlar."""
    import time as _t
    conn = get_db()
    e = _ekran_bul()
    sayfa = request.path if not request.path.startswith('/api/') else ''
    ip, cihaz = _istemci_ip()[:60], _cihaz_ozeti(request.headers.get('User-Agent'))[:60]
    ku = panel_kullanici()
    acan = ku['kullanici_adi'] if ku else ''
    if e:
        if sayfa:
            g.ekran_cerez = request.cookies.get(_EKRAN_CEREZ)      # süresi uzasın
        if sayfa or _t.monotonic() - _ekran_son.get(e['ozet'], -1e9) > 300:
            _ekran_son[e['ozet']] = _t.monotonic()
            conn.execute("UPDATE ekran_izinleri SET son=datetime('now','localtime'), ip=?, cihaz=?, "
                         "sayfa=CASE WHEN ?<>'' THEN ? ELSE sayfa END, acan=CASE WHEN ?<>'' THEN ? ELSE acan END "
                         "WHERE id=?", (ip, cihaz, sayfa, sayfa, acan, acan, e['id']))
            conn.commit()
        return
    # Onaylanmamış ve bir haftadır görülmeyen kayıtlar düşer; bekleyen sayısı sınırlıdır
    # (adres internete açık, çerezsiz istek yağdıran biri tabloyu şişiremesin).
    conn.execute("DELETE FROM ekran_izinleri WHERE durum<>'onayli' AND (son < datetime('now','localtime','-7 days') "
                 "OR id NOT IN (SELECT id FROM ekran_izinleri WHERE durum<>'onayli' ORDER BY son DESC LIMIT ?))",
                 (_BEKLEYEN_SINIR - 1,))
    kodlar = {r['kod'] for r in conn.execute("SELECT kod FROM ekran_izinleri")}
    kod = next(k for k in iter(lambda: str(secrets.randbelow(9000) + 1000), None) if k not in kodlar)
    jeton = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO ekran_izinleri (ozet, kod, sayfa, acan, ip, cihaz) VALUES (?,?,?,?,?,?)",
                 (_ozet(jeton), kod, sayfa, acan, ip, cihaz))
    conn.commit()
    g.ekran_cerez = jeton


# ── KAPI ──
@app.before_request
def _okuma_kapisi():
    """Sıra: ucuz kontroller önce. Yazma uçları burada değil, kendi yetki kontrolünde."""
    p = request.path
    if request.method not in ('GET', 'HEAD') or _yerel_ag_istegi():
        return None
    if p.startswith('/andon') or p == '/api/andon':
        try:
            _ekran_kaydet()
        except Exception as e:           # liste tutulamadı diye andon kararmasın
            print(f'[EKRAN] kaydedilemedi: {e}')
    if not p.startswith('/api/') or p in _ACIK_OKUMA:
        return None

    from urllib.parse import unquote
    op = unquote((request.headers.get('X-Operator') or '').strip())
    pin = (request.headers.get('X-Operator-Pin') or '').strip()
    pin_hatasi = None
    if op and pin:
        satir, pin_hatasi = _operator_pin_dogrula(op, pin)
        if satir is not None:
            g.telefon_tanindi = True
            return None
    if panel_kullanici():
        return None
    if p in _ANDON_OKUMA:
        if not ekran_kapisi_acik():
            return None
        e = _ekran_bul()
        if e and e['durum'] == 'onayli':
            return None
        return jsonify({'hata': 'Bu ekran henüz onaylanmadı', 'ekran_onay': True,
                        'ekran_kod': e['kod'] if e else '', 'giris_gerekli': True}), 401
    if p == '/api/operatorler' and (_telefon_tanidik() or _bugun() <= AD_LISTESI_ACIK_SON):
        return None
    if pin_hatasi:
        return jsonify({'hata': pin_hatasi[0], 'pin_gerekli': True}), pin_hatasi[1]
    return _oturum_gerekli_yaniti()


@app.after_request
def _okuma_cerezleri(resp):
    try:
        if g.get('ekran_cerez'):
            _cerez_yaz(resp, _EKRAN_CEREZ, g.ekran_cerez)
        if g.get('telefon_tanindi') and not _telefon_tanidik():
            _cerez_yaz(resp, _TELEFON_CEREZ, _telefon_imza().dumps(1))
    except Exception as e:
        print(f'[OKUMA] çerez yazılamadı: {e}')
    return resp


# ── PANEL: Andon Ayarları › Ekran izinleri (yalnız yönetici) ──
@app.route('/api/ekran_izinleri', methods=['GET'])
@panel_gerekli(admin=True)
def ekran_izinleri_listesi():
    ip = _istemci_ip()
    return jsonify({'kapi': ekran_kapisi_acik(), 'ekranlar': [
        {'id': r['id'], 'kod': r['kod'], 'sayfa': r['sayfa'], 'onayli': r['durum'] == 'onayli', 'son': r['son'],
         'cihaz': r['cihaz'], 'acan': r['acan'], 'ip': r['ip'], 'ayni_ag': r['ip'] == ip, 'canli': bool(r['canli'])}
        for r in get_db().execute(
            "SELECT *, son >= datetime('now','localtime','-15 minutes') AS canli FROM ekran_izinleri "
            "ORDER BY durum='onayli', son DESC")]})


@app.route('/api/ekran_izinleri/kapi', methods=['POST'])
@panel_gerekli(admin=True)
def ekran_kapisi_ayarla():
    ac = bool((request.get_json(silent=True) or {}).get('acik'))
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('ekran_kapisi', ?)", ('1' if ac else '0',))
    conn.commit()
    print(f"[EKRAN] kapı {'açıldı' if ac else 'kaldırıldı'}: {g.panel_ku['kullanici_adi']}")
    return jsonify({'ok': True, 'mesaj': 'Andonu artık yalnız onaylı ekranlar görüyor' if ac
                    else 'Andon yeniden herkese açık'})


@app.route('/api/ekran_izinleri/<int:eid>/onayla', methods=['POST'])
@panel_gerekli(admin=True)
def ekran_onayla(eid):
    conn = get_db()
    n = conn.execute("UPDATE ekran_izinleri SET durum='onayli', onaylayan=?, onay_ts=datetime('now','localtime') "
                     "WHERE id=?", (g.panel_ku['kullanici_adi'], eid)).rowcount
    conn.commit()
    if not n:
        return jsonify({'hata': 'Ekran listede yok, sayfayı yenileyin'}), 404
    return jsonify({'ok': True, 'mesaj': 'Ekran onaylandı'})


@app.route('/api/ekran_izinleri/<int:eid>', methods=['DELETE'])
@panel_gerekli(admin=True)
def ekran_kaldir(eid):
    """İzni geri alır. Ekran açıksa yeni bir kodla yeniden "onay bekliyor" olarak düşer."""
    conn = get_db()
    conn.execute("DELETE FROM ekran_izinleri WHERE id=?", (eid,))
    conn.commit()
    return jsonify({'ok': True, 'mesaj': 'Ekranın izni kaldırıldı'})
