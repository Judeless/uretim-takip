# -*- coding: utf-8 -*-
"""İstek öncesi/sonrası kapılar: geliştirme kopyası, modül kapısı, yavaş istek ve istemci hata kaydı."""
import json
import os

import kurulum as KUR
from database import get_db as db_connect
from flask import g, jsonify, redirect, request

from forge.cekirdek import KOK, app, get_db, panel_gerekli, panel_kullanici


# ══════════════════════════════════════════════════════════════════════
# GELİŞTİRME KOPYASI + SUNUCUDAN VERİ ÇEKME (kullanıcı 2026-09-30)
# "Sunucudaki Excel ile laptoptaki Excel karışıklığını engellemek için bir
#  çözüm bulamaz mıyız?"
# SORUN: canlı sistem sunucuda (192.168.20.210) çalışıyor ama laptopta da aynı
# kodun AYRI veritabanı ve AYRI Excel'i duruyor. İkisi zamanla ayrışıyor ve
# hangisinin gerçek olduğu karışıyor — 2026-09-30'da montaj planı laptoptaki eski
# referans listesiyle ölçüldü (244 kod), sunucuda 175 kod çıktı.
# ÇÖZÜM — tek kaynak SUNUCU, veri akışı TEK YÖN (sunucu → laptop):
#   · data/GELISTIRME_KOPYASI.json varsa bu kurulum GELİŞTİRME KOPYASIDIR:
#     panelde şerit çıkar, zamanlanmış işler başlamaz, AS400'e yazan uçlar ve
#     Excel'e yazım kapalıdır. Dosya yalnız laptopta bulunur (data/ git'te değil);
#     sunucuda YOKTUR, orada hiçbir davranış değişmez.
#   · Sunucudan_Veri_Cek.bat canlı DB + Excel'in tutarlı kopyasını indirir.
# ══════════════════════════════════════════════════════════════════════
_GELISTIRME_YOL = os.path.join(KOK,
                               'data', 'GELISTIRME_KOPYASI.json')


def _gelistirme_kopyasi():
    """Bu kurulum geliştirme kopyası mı? İşaret dosyasının içeriği (dict) ya da None.
    Her çağrıda dosyaya bakılır — ucuz, ve işaret silinince restart gerekmez."""
    try:
        with open(_GELISTIRME_YOL, encoding='utf-8-sig') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {'cekildi': ''}
    except FileNotFoundError:
        return None
    except Exception:
        # Dosya var ama okunamıyor: EMNİYETLİ taraf geliştirme kopyası saymaktır —
        # bozuk bir işaret yüzünden laptop AS400'e yazmaya başlamasın.
        return {'cekildi': '', 'not': 'işaret dosyası okunamadı'}


@app.context_processor
def _gelistirme_ctx():
    return {'gelistirme_kopyasi': _gelistirme_kopyasi()}


# ── İSTEK SÜRESİ TANISI (kullanıcı 2026-10-02: panelde "veri yüklenmiyor") ──
# Werkzeug erişim logu süreyi yazmıyor; 5 sn'yi aşan /api isteği yavas_istek_log'a
# (ve NSSM loguna) düşer. Kayıt AYRI kısa bağlantıyla: isteğin kendi bağlantısında
# yarım kalmış işlem olabilir.
_YAVAS_ISTEK_SN = 5.0


def _erisim_turu():
    return 'cloudflare' if (request.headers.get('Cf-Ray') or request.headers.get('CF-Connecting-IP')) else 'lan'


@app.before_request
def _istek_sure_bas():
    import time as _t
    g._istek_t0 = _t.monotonic()


@app.after_request
def _istek_sure_kaydet(resp):
    try:
        import time as _t
        t0 = getattr(g, '_istek_t0', None)
        if t0 is None or not request.path.startswith('/api/'):
            return resp
        sure = _t.monotonic() - t0
        if sure >= _YAVAS_ISTEK_SN:
            print(f'[YAVAS] {request.method} {request.full_path.rstrip("?")} {sure:.1f}s {resp.status_code}')
            cn = db_connect()
            try:
                cn.execute("INSERT INTO yavas_istek_log (yontem, yol, sure_sn, durum, erisim) VALUES (?,?,?,?,?)",
                           (request.method, request.full_path.rstrip('?')[:300], round(sure, 2),
                            resp.status_code, _erisim_turu()))
                cn.execute("DELETE FROM yavas_istek_log WHERE ts < datetime('now','localtime','-30 days')")
                cn.commit()
            finally:
                cn.close()
    except Exception as e:
        print(f'[YAVAS] kayıt atlandı: {e}')
    return resp


_ISTEMCI_HATA_SON = {}       # ip → [zaman damgaları] — basit hız sınırı


@app.route('/api/istemci_hata', methods=['POST'])
def istemci_hata_kaydet():
    """Panelin yükleyemediği (ya da ancak yeniden denemeyle yükleyebildiği) isteği
    kaydeder. Oturumsuz da kabul edilir (oturum düşmüş olabilir) — IP başına 10 dk'da
    en çok 40 kayıt, alanlar kırpılır."""
    import time as _t
    ip = request.headers.get('CF-Connecting-IP') or request.remote_addr or '?'
    simdi = _t.time()
    son = [x for x in _ISTEMCI_HATA_SON.get(ip, []) if simdi - x < 600]
    if len(son) >= 40:
        return jsonify({'ok': False, 'sinir': True}), 429
    son.append(simdi)
    _ISTEMCI_HATA_SON[ip] = son
    d = request.get_json(silent=True) or {}
    ku = None
    try:
        ku = panel_kullanici()
    except Exception:
        pass

    def _int(v):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return 0
    conn = get_db()
    conn.execute(
        "INSERT INTO istemci_hata_log (kullanici, erisim, yol, durum, hata, sure_ms, deneme, sayfa, "
        "istemci_zaman) VALUES (?,?,?,?,?,?,?,?,?)",
        ((ku or {}).get('kullanici_adi', '') if ku else '', _erisim_turu(),
         str(d.get('yol') or '')[:300], _int(d.get('durum')), str(d.get('hata') or '')[:300],
         _int(d.get('sure_ms')), _int(d.get('deneme')), str(d.get('sayfa') or '')[:60],
         str(d.get('zaman') or '')[:30]))
    conn.execute("DELETE FROM istemci_hata_log WHERE ts < datetime('now','localtime','-30 days')")
    conn.commit()
    return jsonify({'ok': True})


@app.route('/api/istemci_hata', methods=['GET'])
@panel_gerekli(admin=True)
def istemci_hata_listesi():
    """Tanı: son istemci hataları + yavaş istekler (?gun=7)."""
    try:
        gun = max(1, min(30, int(request.args.get('gun') or 7)))
    except ValueError:
        gun = 7
    conn = get_db()
    sinir = f'-{gun} days'
    return jsonify({
        'istemci': [dict(r) for r in conn.execute(
            "SELECT * FROM istemci_hata_log WHERE ts >= datetime('now','localtime',?) "
            "ORDER BY id DESC LIMIT 300", (sinir,))],
        'yavas': [dict(r) for r in conn.execute(
            "SELECT * FROM yavas_istek_log WHERE ts >= datetime('now','localtime',?) "
            "ORDER BY id DESC LIMIT 300", (sinir,))]})


# KURULUM PROFİLİ: kapalı modülün uçları bu kurulumda YOK hükmünde (404). Menüden
# gizlemek yetmez — adresi bilen biri AS400/plan uçlarını çağırabilirdi. Sıra önemli:
# daha özel önek önce ('/andon_tk1' → tk1, sonra '/andon' → andon).
_MODUL_YOLLARI = (
    ('/api/as400/', 'as400'), ('/api/kaynak_eoq', 'as400'), ('/kaynak_eoq', 'as400'),
    ('/api/kaynak_plan', 'planlar'), ('/api/montaj_plan', 'planlar'), ('/api/metal_plan', 'planlar'),
    ('/api/tk1tel_plan', 'planlar'),
    ('/api/tel_plani', 'planlar'), ('/api/aylik_uretim', 'as400'),
    ('/api/kapasite', 'kapasite'), ('/api/bolum_kapasite', 'kapasite'), ('/api/proje', 'proje'),
    ('/api/bakim', 'bakim'), ('/api/ariza', 'bakim'), ('/api/otonom', 'bakim'),
    # 2026-10-19: profil altyapısından (713d2d3) sonra eklenen Cofle'ye özgü uçlar
    ('/api/satis_plani', 'as400'),
    ('/api/ana_veri', 'excel_senkron'), ('/api/anaveri', 'excel_senkron'),
    ('/api/analiz', 'analiz'),
    ('/api/pilot', 'sayac'), ('/api/saha_cihazlari', 'sayac'),
    ('/tk1', 'tk1'), ('/andon_tk1', 'tk1'),
    ('/api/test_cihazlari', 'test_cihaz'),
    ('/api/import_excel', 'excel_senkron'), ('/api/veri/', 'excel_senkron'),
    ('/api/referanslar/export_excel', 'excel_senkron'),
    ('/dashboard_eski', 'eski_sayfalar'), ('/dashboard_legacy', 'eski_sayfalar'),
    ('/dashboard_v3', 'eski_sayfalar'), ('/dashboard/onizleme', 'eski_sayfalar'),
    ('/onizleme', 'eski_sayfalar'), ('/mobile_legacy', 'eski_sayfalar'),
    ('/andon_legacy', 'eski_sayfalar'), ('/andon_v2', 'eski_sayfalar'), ('/andon_v4', 'eski_sayfalar'),
    ('/andon_montaj_legacy', 'eski_sayfalar'), ('/andon_metal_legacy', 'eski_sayfalar'),
    ('/andon', 'andon'), ('/api/andon', 'andon'),
)
_ANDON_BOLUM_YOLU = {'kaynak': '/andon', 'montaj': '/andon_montaj', 'metal': '/andon_metal'}


@app.before_request
def _kurulum_modul_kapisi():
    if KUR.cofle_mi():
        return None
    p = request.path
    for onek, modul in _MODUL_YOLLARI:
        if p.startswith(onek) and not KUR.modul(modul):
            if p.startswith('/api/'):
                return jsonify({'hata': 'Bu özellik bu kurulumda kapalı', 'modul': modul}), 404
            return 'Bu sayfa bu kurulumda yok.', 404
    # Bölümü olmayan andon (örn. kaynak) → kurulumun ilk andonlu bölümüne
    for b, yol in _ANDON_BOLUM_YOLU.items():
        if p == yol and not KUR.bolum_var(b):
            hedef = next((y for bb, y in _ANDON_BOLUM_YOLU.items() if KUR.bolum_var(bb)), None)
            return redirect(hedef) if hedef else ('Bu sayfa bu kurulumda yok.', 404)
    return None


@app.before_request
def _gelistirme_as400_kapisi():
    """Geliştirme kopyasından AS400'e YAZILMAZ. Sunucudan çekilen veritabanında
    bekleyen teyit kuyruğu da gelir; buradan gönderilirse canlı sistemle aynı
    teyit ikinci kez verilir (ERP fazla teyidi kabul ediyor). Okuma serbest."""
    if (request.method in ('POST', 'PUT', 'PATCH', 'DELETE')
            and request.path.startswith('/api/as400/') and _gelistirme_kopyasi()):
        return jsonify({'hata': 'Bu kurulum GELİŞTİRME KOPYASI — AS400\'e gönderim ve AS400 '
                                'ayarları yalnız canlı sunucudan yapılır.',
                        'gelistirme_kopyasi': True}), 403
