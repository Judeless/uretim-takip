# -*- coding: utf-8 -*-
"""Telefon bildirimi (push)."""
import json
import os
import threading

from database import get_db as db_connect
from flask import g, jsonify, request, send_file

from forge.cekirdek import KOK, app, get_db, operator_required
from forge.zaman import _mola_norm


# ─────────────────────────────────────────────────────────────
# WEB PUSH BİLDİRİM — operatör telefonuna (VAPID)
# ─────────────────────────────────────────────────────────────
# Operatör mobil sayfada PIN ile girince tarayıcı push aboneliği kaydedilir
# (/api/push/abone). Launch eklenince BILDIRIM_ALICILARI'ndaki operatörlerin
# tüm cihazlarına bildirim gider. Anahtarlar ilk kullanımda üretilip
# genel_ayarlar'da saklanır. pywebpush yoksa özellik sessizce devre dışı.
_vapid_cache = {}
_VAPID_KILIT = threading.Lock()
# ANAHTAR SÜRÜMÜ: artırılırsa anahtar bir kez yeniden üretilir ve eski abonelikler silinir.
# '2' (2026-12-24): özel anahtar 23.12'ye kadar /api/ayarlar'dan oturumsuz okunabiliyordu.
# Telefonlar operatör sayfasını ilk açışta yeni anahtarla kendiliğinden abone olur.
_VAPID_SURUM = '2'

def _vapid_keys():
    """VAPID anahtar çifti (yoksa üret, genel_ayarlar'a yaz). {'priv','pub'} | None."""
    with _VAPID_KILIT:              # iki istek aynı anda iki ayrı anahtar üretmesin
        return _vapid_keys_ic()


def _vapid_keys_ic():
    if _vapid_cache:
        return _vapid_cache
    try:
        import base64
        from py_vapid import Vapid
        from cryptography.hazmat.primitives import serialization
        conn = db_connect()
        try:
            r_priv = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar='push_vapid_priv'").fetchone()
            r_pub  = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar='push_vapid_pub'").fetchone()
            r_sur  = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar='push_vapid_surum'").fetchone()
            guncel = bool(r_sur and r_sur['deger'] == _VAPID_SURUM)
            if r_priv and r_pub and guncel:
                try:
                    Vapid.from_string(r_priv['deger'])   # format dogrulamasi (self-heal)
                    _vapid_cache.update(priv=r_priv['deger'], pub=r_pub['deger'])
                    return _vapid_cache
                except Exception:
                    print('[PUSH] Kayitli VAPID anahtari gecersiz formatta — yeniden uretiliyor')
            v = Vapid()
            v.generate_keys()
            # pywebpush, vapid_private_key olarak 32-byte HAM degerin base64url'unu bekler
            # (Vapid.from_string -> from_raw). PEM DEGIL.
            priv_raw = v.private_key.private_numbers().private_value.to_bytes(32, 'big')
            priv_b64 = base64.urlsafe_b64encode(priv_raw).rstrip(b'=').decode()
            pub_raw = v.public_key.public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
            pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b'=').decode()
            conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('push_vapid_priv', ?)", (priv_b64,))
            conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('push_vapid_pub', ?)", (pub_b64,))
            conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('push_vapid_surum', ?)", (_VAPID_SURUM,))
            silinen = conn.execute('DELETE FROM push_abonelikler').rowcount   # eski anahtara bağlılar, artık çalışmaz
            print(f'[PUSH] VAPID anahtarı yenilendi; {silinen} eski abonelik silindi (telefonlar açılışta yeniden abone olur)')
            conn.commit()
            _vapid_cache.update(priv=priv_b64, pub=pub_b64)
            return _vapid_cache
        finally:
            conn.close()
    except Exception as e:
        print(f'[PUSH] VAPID anahtar hatası: {e}')
        return None

def _push_gonder(alici_adlari, baslik, govde, url='/'):
    """Adı geçen operatörlerin TÜM cihazlarına push gönder (senkron).
    Ölü abonelikler (404/410) otomatik silinir. Hata bildirimi düşürmez."""
    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        print('[PUSH] pywebpush kurulu değil — bildirim atlandı')
        return
    keys = _vapid_keys()
    if not keys:
        return
    hedef = {_mola_norm(a) for a in alici_adlari}
    payload = json.dumps({'title': baslik, 'body': govde, 'url': url})
    try:
        conn = db_connect()
    except Exception as e:
        print(f'[PUSH] DB: {e}')
        return
    try:
        subs = [s for s in conn.execute('SELECT * FROM push_abonelikler').fetchall()
                if _mola_norm(s['operator_adi']) in hedef]
        for s in subs:
            try:
                webpush(
                    subscription_info={'endpoint': s['endpoint'],
                                       'keys': {'p256dh': s['p256dh'], 'auth': s['auth']}},
                    data=payload,
                    vapid_private_key=keys['priv'],
                    vapid_claims={'sub': 'mailto:bildirim@coflemanage.online'},
                    timeout=10,
                )
            except WebPushException as e:
                kod = getattr(getattr(e, 'response', None), 'status_code', None)
                if kod in (404, 410):   # abonelik ölmüş (uygulama silinmiş vb.)
                    conn.execute('DELETE FROM push_abonelikler WHERE id=?', (s['id'],))
                    conn.commit()
                else:
                    print(f'[PUSH] gönderim hatası ({s["operator_adi"]}): {e}')
            except Exception as e:
                print(f'[PUSH] {e}')
    finally:
        conn.close()

def _push_gonder_async(alici_adlari, baslik, govde, url='/'):
    """Push'u arka plan thread'inde gönder — HTTP yanıtını bekletmez."""
    import threading
    threading.Thread(target=_push_gonder, args=(list(alici_adlari), baslik, govde, url),
                     daemon=True).start()


@app.route('/sw.js')
def service_worker_js():
    """Service worker — kök kapsam (push almak için / scope şart)."""
    resp = send_file(os.path.join(KOK, 'static', 'sw.js'),
                     mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/api/push/vapid', methods=['GET'])
def push_vapid_public():
    keys = _vapid_keys()
    if not keys:
        return jsonify({'hata': 'push devre dışı'}), 503
    return jsonify({'public_key': keys['pub']})


@app.route('/api/push/abone', methods=['POST'])
@operator_required
def push_abone():
    """Operatör mobil cihazının push aboneliğini kaydet (PIN doğrulamalı)."""
    if not getattr(g, 'operator_adi', None):
        return jsonify({'hata': 'Operatör girişi gerekli'}), 400
    sub = (request.get_json() or {}).get('subscription') or {}
    endpoint = (sub.get('endpoint') or '').strip()
    anahtarlar = sub.get('keys') or {}
    p256dh, auth = anahtarlar.get('p256dh'), anahtarlar.get('auth')
    if not (endpoint and p256dh and auth):
        return jsonify({'hata': 'Geçersiz abonelik'}), 400
    conn = get_db()
    # endpoint UNIQUE: aynı cihaz tekrar abone olursa operatör adı güncellenir
    conn.execute('''
        INSERT INTO push_abonelikler (operator_adi, endpoint, p256dh, auth)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(endpoint) DO UPDATE SET
            operator_adi = excluded.operator_adi,
            p256dh = excluded.p256dh,
            auth = excluded.auth
    ''', (g.operator_adi, endpoint, p256dh, auth))
    conn.commit()
    return jsonify({'basarili': True})
