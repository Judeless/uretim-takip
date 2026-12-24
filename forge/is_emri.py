# -*- coding: utf-8 -*-
"""Teyit sonrası iş emri düşme."""
import json
import os
import re

from flask import jsonify, request

from forge.cekirdek import KOK, app, get_db, panel_gerekli
from forge.takip import _rt_cope_tasi


def _is_emri_anahtar(s):
    """İş emri eşleşme anahtarı: büyük harf, boşluk/nokta atılır; '/' ve '-' kalır."""
    return re.sub(r'[^A-Z0-9/\-]', '', str(s or '').upper())


def _is_emri_kok(s):
    """Op eki duyarsız anahtar: '94.LTK.517/10' ≈ '94.LTK.517' (iş emri kodu
    operasyonla yazılır, üretim kaydı base kodla). Harf varyantı (517A) ATILMAZ —
    montajda ayrı üründür."""
    return re.sub(r'/\d+$', '', _is_emri_anahtar(s))


def _is_emri_adaylari(conn):
    return conn.execute(
        "SELECT id, referans_kodu, hedef_adet, bolum, COALESCE(lokasyon,'TK2') lokasyon, durum "
        "FROM referans_takip WHERE COALESCE(bolum,'') IN ('kaynak','montaj') "
        "  AND COALESCE(lokasyon,'TK2')='TK2' AND COALESCE(hedef_adet,0) > 0 ORDER BY id").fetchall()


def _is_emri_eslesme(satir_kodu, referans, article=''):
    """Aday iş emri kodu bu teyide ait mi? Döner: 'tam' | 'article' | 'op' | None
    (öncelik sırası). Kullanıcı 2026-09-09 (LTK.517 silinmedi): eşleşme yalnız
    üretim referansının nokta/boşluksuz biçimiyle yapılıyordu; iş emri
    '/10' op ekiyle ya da launch article'ıyla yazılmışsa bulunamıyordu."""
    k = _is_emri_anahtar(satir_kodu)
    if not k:
        return None
    if k == _is_emri_anahtar(referans):
        return 'tam'
    if article and k == _is_emri_anahtar(article):
        return 'article'
    kk = _is_emri_kok(satir_kodu)
    if kk == _is_emri_kok(referans) or (article and kk == _is_emri_kok(article)):
        return 'op'
    return None


def _is_emri_dus(conn, referans, adet, article=''):
    """Başarılı teyit sonrası İŞ YÖNETİMİ kit düşümü (kullanıcı 2026-07-22):
    kaynak/montaj iş emrinden (referans_takip) teyit edilen adet düşülür;
    kalan <= 3 ise (tam / fazla / 3 eksik üretim) iş emri LİSTEDEN SİLİNİR —
    'üretildi ama listeden silinmesi unutuldu' problemi biter.
    Eşleşme (2026-09-09): önce üretim referansı, sonra launch article'ı, sonra
    '/10' op eki atılmış biçim (bkz. _is_emri_eslesme). Döner: ek mesaj | ''."""
    try:
        adet = int(adet or 0)
    except (TypeError, ValueError):
        return ''
    if not referans or adet <= 0:
        return ''
    try:
        satir, nasil = None, None
        adaylar = _is_emri_adaylari(conn)
        for oncelik in ('tam', 'article', 'op'):
            for r in adaylar:
                if _is_emri_eslesme(r['referans_kodu'], referans, article) == oncelik:
                    satir, nasil = r, oncelik
                    break
            if satir:
                break
        if not satir:
            print(f'[IS-EMRI] eşleşme yok: referans={referans!r} article={article!r} '
                  f'(aday {len(adaylar)} iş emri) — /api/is_emri/teshis ile bakın')
            return ''
        ek = '' if nasil == 'tam' else f", iş emri kodu '{satir['referans_kodu']}' ({nasil} eşleşme)"
        kalan = int(satir['hedef_adet']) - adet
        if kalan <= 3:
            # Çöpe taşınır: yanlış eşleşmeyle silinen iş emri panelde 'Silinenler'den geri alınır
            _rt_cope_tasi(conn, satir['id'], 'teyit', f'AS400 teyidi ({referans} · {adet} ad)')
            conn.commit()
            return (f" · iş emri listeden SİLİNDİ ({satir['bolum']}, hedef {satir['hedef_adet']}, kalan {kalan}{ek}"
                    f" — İş Yönetimi > Silinenler'den geri alınabilir)")
        conn.execute(
            "UPDATE referans_takip SET hedef_adet=?, guncelleme_tarihi=datetime('now','localtime') WHERE id=?",
            (kalan, satir['id']))
        conn.commit()
        return f" · iş emrinden düşüldü ({satir['bolum']}: kalan {kalan}{ek})"
    except Exception as e:
        return f" · iş emri düşümü yapılamadı: {e}"


@app.route('/api/is_emri/teshis', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def api_is_emri_teshis():
    """?referans=...&article=... — bu teyit hangi iş emrine düşerdi? (2026-09-09,
    'teyit verildi ama listeden silinmedi' teşhisi). Adaylar + eşleşme türü +
    bu referansın son teyit log mesajları (düşüm notu mesajın sonundadır)."""
    referans = (request.args.get('referans') or '').strip()
    article = (request.args.get('article') or '').strip()
    if not referans:
        return jsonify({'hata': 'referans zorunlu'}), 400
    conn = get_db()
    adaylar = [{**dict(r), 'eslesme': _is_emri_eslesme(r['referans_kodu'], referans, article)}
               for r in _is_emri_adaylari(conn)]
    adaylar.sort(key=lambda a: ({'tam': 0, 'article': 1, 'op': 2}.get(a['eslesme'], 9), a['id']))
    loglar = [dict(r) for r in conn.execute(
        "SELECT created_at, uretim_tarihi, yil, launch_no, article, adet, bayrak, sonuc, olusturan, mesaj "
        "FROM as400_teyit_log WHERE UPPER(REPLACE(referans,' ',''))=UPPER(REPLACE(?,' ','')) "
        "   OR UPPER(REPLACE(article,' ',''))=UPPER(REPLACE(?,' ','')) ORDER BY id DESC LIMIT 10",
        (referans, referans)).fetchall()]
    return jsonify({'referans': referans, 'article': article,
                    'eslesen': [a for a in adaylar if a['eslesme']],
                    'tum_adaylar': adaylar[:50], 'son_teyitler': loglar})


# ── LAPTOP→SERVER İŞ EMRİ DÜŞÜM KÖPRÜSÜ (2026-07-24) ──
# Teyit LAPTOPTA koşuyor (PCOMM) ama iş takip verisi SERVER'da (canlı DB). Bu yüzden
# laptop'un yerel düşümü kullanıcının gördüğü listeye ulaşmıyordu. Köprü: LAPTOP'ta
# server_sync.json ({"url":"http://<server>:5000"}) VARSA teyit sonrası düşüm SERVER'a
# HTTP ile yollanır; server yoksa/ulaşılamazsa yerel düşüme düşülür. SERVER tarafında EK
# CONFIG/TOKEN GEREKMEZ — endpoint yalnız İÇ AĞ'dan (LAN) kabul eder, dış (cloudflared) red.
def _server_sync_url():
    """Laptop client modu: server_sync.json içindeki url (yoksa None = yerel mod).
    Bu dosya makineye özel (gitignore) — SADECE laptopta bulunur, server'da YOK."""
    try:
        p = os.path.join(KOK, 'server_sync.json')
        if not os.path.exists(p):
            return None
        with open(p, encoding='utf-8') as f:
            return (json.load(f).get('url') or None)
    except Exception as e:
        print(f'[server_sync] config okunamadı: {e}')
        return None


def _is_ic_ag_istegi():
    """dus_sync makine-arası İÇ uç noktası: yalnız doğrudan LAN'dan (192.168.x) kabul;
    Cloudflare tüneli (CF-Ray/CF-Connecting-IP header'lı DIŞ istek) reddedilir.
    (App ProxyFix kullanmıyor → remote_addr gerçek TCP peer, spoof edilemez.)"""
    if request.headers.get('CF-Ray') or request.headers.get('CF-Connecting-IP'):
        return False
    return (request.remote_addr or '').startswith('192.168.')


def _is_emri_sunucuya_bildir(url, referans, adet, article=''):
    """Laptop: başarılı teyit sonrası server'ın iş takip düşümünü HTTP ile tetikler.
    Best-effort. Döner: (ok:bool, mesaj:str)."""
    try:
        import requests
        r = requests.post(url.rstrip('/') + '/api/is_emri/dus_sync',
                          json={'referans': referans, 'adet': adet, 'article': article}, timeout=8)
        if r.status_code == 200:
            return True, ((r.json() or {}).get('mesaj', '') or '')
        return False, f" · ⚠ iş emri server düşümü başarısız (HTTP {r.status_code})"
    except Exception as e:
        return False, f" · ⚠ iş emri server'a ULAŞILAMADI ({e})"


def _is_emri_dus_router(conn, referans, adet, article=''):
    """server_sync url varsa (laptop) düşümü SERVER'da yap (authoritative); server
    ulaşılamazsa YEREL düşüme düş + uyarı (interim kayıp olmasın). url yoksa yerel."""
    url = _server_sync_url()
    if not url:
        return _is_emri_dus(conn, referans, adet, article)   # server/standalone
    ok, mesaj = _is_emri_sunucuya_bildir(url, referans, adet, article)
    if ok:
        return mesaj                                       # server authoritative (boş = eşleşme yok)
    return _is_emri_dus(conn, referans, adet, article) + mesaj + ' — elle kontrol'


@app.route('/api/is_emri/dus_sync', methods=['POST'])
def api_is_emri_dus_sync():
    """Makine-arası iş emri düşümü (laptop→server). Yalnız İÇ AĞ'dan (LAN) kabul edilir
    (dış/cloudflared reddedilir); panel oturumu/token GEREKMEZ. Server KENDİ
    referans_takip'inde _is_emri_dus çalıştırır."""
    if not _is_ic_ag_istegi():
        return jsonify({'hata': 'yalnız iç ağ (LAN) erişimi'}), 403
    data = request.get_json(silent=True) or {}
    referans = (data.get('referans') or '').strip()
    try:
        adet = int(data.get('adet') or 0)
    except (TypeError, ValueError):
        adet = 0
    conn = get_db()
    mesaj = _is_emri_dus(conn, referans, adet, (data.get('article') or '').strip())
    return jsonify({'mesaj': mesaj, 'dustu': bool(mesaj)})
