# -*- coding: utf-8 -*-
"""Veri çekme anahtarı, gece veritabanı yedeği, Sistem Durumu sayfası."""
import json
import os
import secrets
from datetime import datetime, timedelta

import db_yedek
from database import get_db as db_connect
from flask import g, jsonify, request, send_file
from werkzeug.security import check_password_hash, generate_password_hash

from forge.cekirdek import KOK, _yerel_ag_istegi, app, get_db, panel_gerekli, panel_kullanici
from forge.kapilar import _gelistirme_kopyasi
from forge.oto_ayar import _OTO_CONFIG_HATA, _oto_config, _oto_config_yaz, _teknik_uyari_mail
from forge.sayac import _pilot_db_yolu


_YEDEK_DOSYALAR = {'excel': 'uretim_verileri.xlsx', 'excel_tk1': 'Tk1 Veriler.xlsx',
                   'ana_veri': 'AnaVeri.xlsx'}


# YEDEK ANAHTARI (kullanıcı 2026-09-30: "laptoptaki Excel'i kullanman gerektiğinde
# sen otomatik olarak güncelle"). Otomatik çekim için yönetici ŞİFRESİ bir yerde
# saklanamaz; onun yerine YALNIZ yedek indirmeye yarayan ayrı bir anahtar var:
#   · Sunucuda yalnız ÖZETİ durur (genel_ayarlar.yedek_anahtar_ozet) — düz hâli yok.
#   · Düz hâli üretildiği an laptopun Windows Kimlik Kasası'na yazılır, ekrana basılmaz.
#   · Yalnız yerel ağdan geçerlidir; panelden yeniden üretmek eskisini iptal eder.
def _yedek_yetkili():
    """(izinli, kim): yönetici oturumu YA DA yerel ağdan geçerli yedek anahtarı."""
    ku = panel_kullanici()
    if ku and ku['admin']:
        return True, ku['kullanici_adi']
    anahtar = (request.headers.get('X-Yedek-Anahtari') or '').strip()
    if anahtar and _yerel_ag_istegi():
        try:
            r = get_db().execute(
                "SELECT deger FROM genel_ayarlar WHERE anahtar='yedek_anahtar_ozet'").fetchone()
            if r and r['deger'] and check_password_hash(r['deger'], anahtar):
                return True, 'yedek-anahtari'
        except Exception as e:
            print(f'[YEDEK] anahtar kontrolü yapılamadı: {e}')
    return False, ''


@app.route('/api/yedek/anahtar_uret', methods=['POST'])
@panel_gerekli(admin=True)
def yedek_anahtar_uret():
    """Yeni yedek anahtarı üretir; düz hâli YALNIZ bu yanıtta döner, sunucuda özeti
    saklanır. Eski anahtar geçersiz olur. Yalnız yerel ağdan (Sunucudan_Veri_Cek --kur)."""
    if not _yerel_ag_istegi():
        return jsonify({'hata': 'Yedek anahtarı yalnız yerel ağdan üretilebilir'}), 403
    anahtar = secrets.token_urlsafe(32)
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES ('yedek_anahtar_ozet', ?)",
                 (generate_password_hash(anahtar),))
    conn.commit()
    print(f"[YEDEK] yeni yedek anahtarı üretildi: {g.panel_ku['kullanici_adi']} @ {request.remote_addr}")
    return jsonify({'ok': True, 'anahtar': anahtar})


@app.route('/api/yedek/anahtar_iptal', methods=['POST'])
@panel_gerekli(admin=True)
def yedek_anahtar_iptal():
    """Yedek anahtarını iptal eder — otomatik çekim yeniden --kur yapılana dek durur."""
    conn = get_db()
    conn.execute("DELETE FROM genel_ayarlar WHERE anahtar='yedek_anahtar_ozet'")
    conn.commit()
    return jsonify({'ok': True})


@app.route('/api/yedek/bilgi', methods=['GET'])
def yedek_bilgi():
    """Bu kurulumun kimliği + veri özeti — Sunucudan_Veri_Cek doğru makineye
    bağlandığını ve ne indireceğini buradan görür."""
    _izinli, _kim = _yedek_yetkili()
    if not _izinli:
        return jsonify({'hata': 'Oturum ya da yedek anahtarı gerekli', 'giris_gerekli': True}), 401
    import socket
    from database import DB_PATH as _db_yol
    conn = get_db()
    veri_kok = os.path.join(KOK, 'data')
    return jsonify({
        'host': socket.gethostname(),
        'zaman': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'gelistirme_kopyasi': bool(_gelistirme_kopyasi()),
        'kimlik': _kim,
        'db_boyut': os.path.getsize(_db_yol) if os.path.exists(_db_yol) else 0,
        'referans': conn.execute("SELECT COUNT(*) c FROM referans_listesi").fetchone()['c'],
        'vardiya': conn.execute("SELECT COUNT(*) c FROM vardiyalar").fetchone()['c'],
        'son_vardiya': conn.execute("SELECT MAX(tarih) t FROM vardiyalar").fetchone()['t'],
        'dosyalar': {k: os.path.exists(os.path.join(veri_kok, v)) for k, v in _YEDEK_DOSYALAR.items()},
    })


@app.route('/api/yedek/indir', methods=['GET'])
def yedek_indir():
    """Canlı verinin TUTARLI kopyası. ?ne=db | excel | excel_tk1

    db: SQLite yedekleme arayüzüyle alınır — yazım sürerken dosyayı kopyalamak
    yarım sayfa taşıyabilir; backup() tutarlı bir anlık görüntü verir.
    YALNIZ yönetici ve YALNIZ yerel ağdan: dosyada operatör PIN'leri ve panel
    şifre özetleri var, internete açık adresten (coflemanage.online) inmez."""
    _izinli, _kim = _yedek_yetkili()
    if not _izinli:
        return jsonify({'hata': 'Oturum ya da yedek anahtarı gerekli', 'giris_gerekli': True}), 401
    if not _yerel_ag_istegi():
        return jsonify({'hata': 'Yedek yalnız yerel ağdan indirilebilir (internet üzerinden kapalı)'}), 403
    import io as _io
    ne = (request.args.get('ne') or 'db').strip().lower()
    kim = _kim
    if ne == 'db':
        import sqlite3 as _sq
        import tempfile
        yol = os.path.join(tempfile.gettempdir(),
                           f'forge_yedek_{os.getpid()}_{secrets.token_hex(4)}.db')
        kaynak = db_connect()
        try:
            hedef = _sq.connect(yol)
            try:
                kaynak.backup(hedef)
            finally:
                hedef.close()
        finally:
            kaynak.close()
        try:
            with open(yol, 'rb') as f:
                veri = f.read()
        finally:
            try:
                os.remove(yol)
            except OSError:
                pass
        print(f'[YEDEK] veritabanı indirildi: {kim} @ {request.remote_addr} · {len(veri) // 1024} KB')
        return send_file(_io.BytesIO(veri), as_attachment=True, download_name='uretim.db',
                         mimetype='application/octet-stream')
    if ne in _YEDEK_DOSYALAR:
        yol = os.path.join(KOK, 'data', _YEDEK_DOSYALAR[ne])
        if not os.path.exists(yol):
            return jsonify({'hata': f'{_YEDEK_DOSYALAR[ne]} sunucuda yok'}), 404
        with open(yol, 'rb') as f:
            veri = f.read()
        print(f'[YEDEK] {_YEDEK_DOSYALAR[ne]} indirildi: {kim} @ {request.remote_addr}')
        return send_file(_io.BytesIO(veri), as_attachment=True, download_name=_YEDEK_DOSYALAR[ne],
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    return jsonify({'hata': 'ne: db | excel | excel_tk1'}), 400


# ══════════════════════════════════════════════════════════════════════
# SİSTEM DURUMU (kullanıcı 2026-12-24): gece yedeği + sunucu izleme
# ══════════════════════════════════════════════════════════════════════
def _yedek_dbleri():
    import database as _db
    return {'uretim.db': _db.DB_PATH, 'pilot.db': _pilot_db_yolu()}


def db_yedek_job(elle=False):
    """Gece yedeği. Alınamazsa ya da ikinci kopya gidemezse teknik uyarı maili."""
    cfg = _oto_config().get('db_yedek') or {}
    if not elle and not cfg.get('etkin', True):
        return None
    try:
        sonuc = db_yedek.al(_yedek_dbleri(), cfg)
        print(f"[DB-YEDEK] {sonuc['dosya']} · {sonuc['boyut_mb']} MB")
    except Exception as e:
        sonuc = {'zaman': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'hata': f'{type(e).__name__}: {e}'}
        print(f"[DB-YEDEK] HATA: {sonuc['hata']}")
    conn = db_connect()
    try:
        db_yedek.durum_yaz(conn, sonuc)
    finally:
        conn.close()
    sorun = sonuc.get('hata') or sonuc.get('ikinci_hata')
    if sorun and not elle:
        _teknik_uyari_mail(
            'Cofle Forge — veritabanı yedeği ' + ('ALINAMADI' if sonuc.get('hata') else 'ikinci klasöre kopyalanamadı'),
            f"Neden : {sorun}\nZaman : {sonuc['zaman']}\n\nPanel › Sistem › Sistem Durumu sayfasından yeniden denenebilir.\n")
    return sonuc


def _db_yedek_kacirildi():
    cfg = _oto_config().get('db_yedek') or {}
    return bool(cfg.get('etkin', True)) and not db_yedek.bugun_alindi(cfg)


@app.route('/api/sistem/durum', methods=['GET'])
@panel_gerekli(admin=True)
def sistem_durum():
    cfg = _oto_config().get('db_yedek') or {}
    try:
        with open(os.path.join(KOK, 'data', 'izleme.json'), encoding='utf-8') as f:
            izleme = json.load(f)
        izleme['calisiyor'] = datetime.now() - datetime.strptime(izleme['son'], '%Y-%m-%d %H:%M:%S') < timedelta(minutes=30)
    except Exception:
        izleme = None                       # görev kurulmamış ya da henüz hiç koşmamış
    return jsonify({'yedek': {'son': db_yedek.durum_oku(get_db()), 'klasor': db_yedek.ana_klasor(cfg),
                              'ikinci_klasor': cfg.get('ikinci_klasor') or '', 'saat': cfg.get('saat'),
                              'etkin': bool(cfg.get('etkin', True)), 'liste': db_yedek.liste(cfg)[:30]},
                    'izleme': izleme, 'gelistirme_kopyasi': bool(_gelistirme_kopyasi())})


@app.route('/api/sistem/yedek_al', methods=['POST'])
@panel_gerekli(admin=True)
def sistem_yedek_al():
    sonuc = db_yedek_job(elle=True)
    if sonuc.get('hata'):
        return jsonify({'hata': 'Yedek alınamadı: ' + sonuc['hata']}), 500
    return jsonify({'basarili': True, 'mesaj': f"Yedek alındı ({sonuc['boyut_mb']} MB)", 'sonuc': sonuc})


@app.route('/api/sistem/yedek_ayar', methods=['POST'])
@panel_gerekli(admin=True)
def sistem_yedek_ayar():
    """{ikinci_klasor} — boş = ikinci kopya yok. Klasöre YAZILABİLDİĞİ kaydetmeden denenir."""
    yol = str((request.get_json(silent=True) or {}).get('ikinci_klasor') or '').strip()
    if len(yol) > 250:
        return jsonify({'hata': 'Klasör yolu çok uzun'}), 400
    if yol:
        if not os.path.isabs(yol):
            return jsonify({'hata': 'Tam klasör yolu yazın (örn. D:\\ForgeYedek ya da \\\\sunucu\\klasor)'}), 400
        dene = os.path.join(yol, f'_forge_deneme_{secrets.token_hex(4)}.tmp')
        try:
            os.makedirs(yol, exist_ok=True)
            with open(dene, 'w') as f:
                f.write('deneme')
            os.remove(dene)
        except OSError as e:
            return jsonify({'hata': f'Sunucu bu klasöre yazamıyor: {e.strerror or e}'}), 400
    cfg = _oto_config()
    if _OTO_CONFIG_HATA['mesaj']:           # bozuk dosyanın üstüne varsayılanları yazma
        return jsonify({'hata': 'oto_config.json okunamıyor, önce o düzeltilmeli: ' + _OTO_CONFIG_HATA['mesaj']}), 409
    cfg.setdefault('db_yedek', {})['ikinci_klasor'] = yol
    _oto_config_yaz(cfg)
    return jsonify({'basarili': True, 'mesaj': 'İkinci yedek klasörü kaydedildi' if yol else 'İkinci kopya kapatıldı'})
