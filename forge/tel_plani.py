# -*- coding: utf-8 -*-
"""Tel Planı ve Anaveri uçları (hesap: tel_plani.py)."""
import json
import os
import re
from datetime import datetime

from database import get_db as db_connect
from flask import g, jsonify, request, send_file

from forge.cekirdek import app, get_db, panel_gerekli
from forge.kapilar import _gelistirme_kopyasi
from forge.kaynak_plan import KP_PROFILLER, _kp_depolar, _kp_eksi_depolar, _kp_modul
from forge.oto_ayar import _oto_config


# ══ TEL PLANI — TK2 MEKANİZMA TELLERİ (kullanıcı 2026-10-09) ═════════════════
# "TK2'de mekanizmalarda kullandığımız teller için bir plan hazırlayıp fasondan
#  sorumlu kişiden talep edeceğim … 2 haftalık, 4 haftalık." Ayrıntı: tel_plani.py
def _tp_mekanizmalar(conn):
    """Montaj planıyla AYNI küme: Forge'da bölüm=montaj, TK2; 93.* teller hariç."""
    pf = KP_PROFILLER['montaj']
    haric = tuple(pf.get('haric_onek') or ())
    rows = conn.execute("SELECT referans_kodu FROM referans_listesi WHERE COALESCE(bolum,'kaynak')=? "
                        "AND COALESCE(lokasyon,'TK2')=? AND COALESCE(referans_kodu,'')<>''",
                        (pf['bolum'], pf['lokasyon'])).fetchall()
    return sorted({r[0].strip() for r in rows if r[0].strip() and not r[0].strip().startswith(haric)})


def _tp_tazele_args(kullanici):
    """tel_plani.tazele argümanları — tel stoğunda montaj planının SAYILAN depoları ve
    eksi kuralı kullanılır (panelde montaj planı depoları değişirse bu da değişir)."""
    import tel_plani as TP  # noqa: F401
    pf = KP_PROFILLER['montaj']
    _ref, alt, _gos = _kp_depolar(pf)
    kp = _kp_modul()
    return (db_connect, kullanici, _tp_mekanizmalar, kp.erp_baglan, kp, alt, _kp_eksi_depolar(pf))


def _tp_parametreler(kaynak):
    try:
        ufuk = int(kaynak.get('ufuk') or 4)
    except (TypeError, ValueError):
        ufuk = 4
    launch = str(kaynak.get('launch', '1')).lower() not in ('0', 'false', 'hayir', '')
    hepsi = str(kaynak.get('hepsi', '0')).lower() in ('1', 'true', 'evet')
    isaretsiz = str(kaynak.get('isaretsiz', '0')).lower() in ('1', 'true', 'evet')
    return {'ufuk': 2 if ufuk <= 2 else 4, 'launch_dahil': launch, 'hepsi': hepsi, 'isaretsiz': isaretsiz,
            'fasoncu': str(kaynak.get('fasoncu') or '').strip()[:60],
            'ara': str(kaynak.get('ara') or '').strip()[:60]}


def _tp_gorunum(conn, prm):
    """Tedarikçi = Anaveri (TK-1/2 · Hat) → elle seçim ezer; Pull teli tedarikçidir;
    son 30 günün TK1 üretim kayıtları 'içeride mi yapılıyor' kontrolüne girer."""
    import tel_plani as TP
    veri = TP.son_olcum(conn)
    if not veri:
        return None, None
    return veri, TP.gorunum(veri, TP.anaveri_haritasi(conn), TP.elle_haritasi(conn), TP.tk1_tel_uretimi(conn),
                            ufuk=prm['ufuk'], launch_dahil=prm['launch_dahil'], fasoncu=prm['fasoncu'],
                            ara=prm['ara'], hepsi=prm['hepsi'], talepler=TP.son_talepler(conn),
                            isaretsiz=prm['isaretsiz'])


def _tp_olcum_ozeti(veri):
    oz = {k: veri.get(k) for k in ('ts', 'bugun', 'mekanizma_sayisi', 'emirli_mekanizma',
                                   'telli_mekanizma', 'sayilan_depolar', '_kullanici', '_sure_sn', 'mrp')}
    oz['tel_sayisi'] = len(veri.get('teller') or {})
    return oz


@app.route('/api/tel_plani', methods=['GET'])
@panel_gerekli(izin='tel-plani')
def tel_plani_liste():
    """?ufuk=2|4 &launch=1 &fasoncu= &ara= &hepsi=0 &isaretsiz=0 — son ölçümden görünüm (AS400'e
    gitmez). isaretsiz=1: Ana Veri'de 'TK2 mekanizma teli' boş olan teller de tabloda."""
    import tel_plani as TP
    conn = get_db()
    prm = _tp_parametreler(request.args)
    veri, gor = _tp_gorunum(conn, prm)
    # Seçilebilir tedarikçiler: sabitler + Anaveri'deki TK-1/2 değerleri + elle girilenler
    adlar = {h['tk'] for h in TP.anaveri_haritasi(conn).values()
             if h['tk'] and h['tk'].upper() not in TP.ICERIDE} | set(TP.elle_haritasi(conn).values())
    tedarikciler = list(TP.SECENEKLER) + sorted(adlar - set(TP.SECENEKLER))
    cevap = {'olcum': _tp_olcum_ozeti(veri) if veri else None, 'deneme': TP.deneme_durumu(),
             'fasoncular': tedarikciler, 'anaveri': TP.anaveri_durumu(conn),
             'gelistirme_kopyasi': bool(_gelistirme_kopyasi())}
    if gor:
        cevap.update(gor)
    return jsonify(cevap)


@app.route('/api/tel_plani/durum', methods=['GET'])
@panel_gerekli(izin='tel-plani')
def tel_plani_durum():
    import tel_plani as TP
    conn = get_db()
    TP.tablolari_kur(conn)
    r = conn.execute("SELECT ts FROM tel_plani_olcum ORDER BY id DESC LIMIT 1").fetchone()
    return jsonify({'deneme': TP.deneme_durumu(), 'son_olcum': r[0] if r else None})


@app.route('/api/tel_plani/tazele', methods=['POST'])
@panel_gerekli(izin='tel-plani')
def tel_plani_tazele():
    """AS400'den yeniden ölçer — ARKA PLANDA (Cloudflare 100 sn sınırı); panel /durum'u sorar.
    AS400'e yalnız SELECT gider."""
    import tel_plani as TP
    if _gelistirme_kopyasi():
        return jsonify({'hata': "Geliştirme kopyasında AS400'den tazelenmez — sunucudaki panelden yapın.",
                        'gelistirme_kopyasi': True}), 403
    basladi = TP.tazele_arka_planda(*_tp_tazele_args(g.panel_ku['kullanici_adi']))
    return jsonify({'basladi': basladi, 'deneme': TP.deneme_durumu()}), 202


@app.route('/api/tel_plani/fason', methods=['POST'])
@panel_gerekli(izin='tel-plani')
def tel_plani_fason():
    """{kod, fasoncu} — telin tedarikçisini ELLE belirler (Anaveri'yi ezer). Boş = elle
    seçimi kaldır, Anaveri'deki bilgiye dön."""
    import tel_plani as TP
    data = request.get_json(silent=True) or {}
    kod = re.sub(r'\s+', ' ', str(data.get('kod') or '')).strip().upper()
    fas = str(data.get('fasoncu') or '').strip()[:40]
    if not kod.startswith(TP.TEL_ONEK) or len(kod) > 40:
        return jsonify({'hata': 'Geçersiz tel kodu'}), 400
    conn = get_db()
    TP.tablolari_kur(conn)
    if not fas:
        conn.execute("DELETE FROM tel_fason WHERE kod=?", (kod,))
        conn.commit()
        return jsonify({'ok': True, 'anaveri': True})
    simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
    conn.execute("INSERT INTO tel_fason (kod, fasoncu, adaylar, kaynak, guncelleyen, guncellendi) "
                 "VALUES (?,?,'','elle',?,?) ON CONFLICT(kod) DO UPDATE SET fasoncu=excluded.fasoncu, "
                 "kaynak='elle', guncelleyen=excluded.guncelleyen, guncellendi=excluded.guncellendi",
                 (kod, fas, g.panel_ku['kullanici_adi'], simdi))
    conn.commit()
    return jsonify({'ok': True})


@app.route('/api/tel_plani/excel', methods=['GET'])
@panel_gerekli(izin='tel-plani')
def tel_plani_excel():
    """Ekrandaki görünüm (talep KAYDEDİLMEZ)."""
    import tel_plani as TP
    import io as _io
    conn = get_db()
    prm = _tp_parametreler(request.args)
    veri, gor = _tp_gorunum(conn, prm)
    if not gor:
        return jsonify({'hata': 'Henüz ölçüm yok'}), 404
    baslik = f"TK2 mekanizma telleri — {prm['ufuk']} haftalık plan" + (
        f" · {_tp_suzgec_adi(prm['fasoncu'])}" if prm['fasoncu'] else '')
    alt = f"Ölçüm {veri['ts']} · stok depoları {', '.join(veri.get('sayilan_depolar') or [])}"
    return send_file(_io.BytesIO(TP.excel(gor['satirlar'], gor['haftalar'], baslik, alt)), as_attachment=True,
                     download_name=f"Tel_Plani_{prm['ufuk']}hf_{datetime.now():%Y-%m-%d}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/tel_plani/talep', methods=['POST'])
@panel_gerekli(izin='tel-plani')
def tel_plani_talep_olustur():
    """Ekrandaki süzgeçle TALEBİ OLAN teller kaydedilir (kim, ne zaman, hangi fasoncuya,
    kaç adet) → id; panel ardından Excel'ini indirir. Kayıt, tablodaki 'son talep'
    sütununu besler — aynı teli iki kez istemeyi önlemek için."""
    import tel_plani as TP
    data = request.get_json(silent=True) or {}
    prm = _tp_parametreler(data)
    prm['hepsi'] = False
    conn = get_db()
    veri, gor = _tp_gorunum(conn, prm)
    if not gor:
        return jsonify({'hata': 'Henüz ölçüm yok'}), 404
    satir = [dict({k: s[k] for k in ('kod', 'aciklama', 'tedarikci', 'sinif', 'hat', 'kapasite', 'vardiya',
                                     'uyarilar', 'talep_toplam', 'ihtiyac_toplam', 'stok', 'yolda', 'depolar')},
                  talep=s['talep_toplam'], haftalik=s['talep'],
                  ustler=[u for u in s['ustler'] if u['ihtiyac']])
             for s in gor['satirlar'] if s['talep_toplam'] > 0]
    if not satir:
        return jsonify({'hata': 'Bu süzgeçte talep edilecek tel yok'}), 400
    cur = conn.execute(
        "INSERT INTO tel_plani_talep (ts, kullanici, fasoncu, ufuk, launch_dahil, olcum_ts, notu, kod_sayisi, "
        "toplam, haftalar, satir) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (datetime.now().strftime('%Y-%m-%d %H:%M'), g.panel_ku['kullanici_adi'], prm['fasoncu'], prm['ufuk'],
         1 if prm['launch_dahil'] else 0, veri['ts'], str(data.get('notu') or '').strip()[:300], len(satir),
         round(sum(s['talep'] for s in satir), 2), json.dumps(gor['haftalar'], ensure_ascii=False),
         json.dumps(satir, ensure_ascii=False)))
    conn.commit()
    return jsonify({'ok': True, 'id': cur.lastrowid, 'kod_sayisi': len(satir),
                    'toplam': round(sum(s['talep'] for s in satir), 2)}), 201


@app.route('/api/tel_plani/talepler', methods=['GET'])
@panel_gerekli(izin='tel-plani')
def tel_plani_talepler():
    import tel_plani as TP
    conn = get_db()
    TP.tablolari_kur(conn)
    return jsonify([dict(zip(('id', 'ts', 'kullanici', 'fasoncu', 'ufuk', 'kod_sayisi', 'toplam', 'notu', 'olcum_ts'), r))
                    for r in conn.execute("SELECT id, ts, kullanici, fasoncu, ufuk, kod_sayisi, toplam, notu, olcum_ts "
                                          "FROM tel_plani_talep ORDER BY id DESC LIMIT 100")])


@app.route('/api/tel_plani/talep/<int:tid>.xlsx', methods=['GET'])
@panel_gerekli(izin='tel-plani')
def tel_plani_talep_excel(tid):
    import tel_plani as TP
    import io as _io
    conn = get_db()
    TP.tablolari_kur(conn)
    r = conn.execute("SELECT ts, fasoncu, ufuk, olcum_ts, notu, haftalar, satir, kullanici FROM tel_plani_talep "
                     "WHERE id=?", (tid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Talep bulunamadı'}), 404
    satir = json.loads(r[6] or '[]')
    for s in satir:                                 # excel() 'talep' sözlüğü bekler
        s['talep'], s['talep_toplam'] = s.get('haftalik') or {}, s.get('talep_toplam') or s.get('talep') or 0
    baslik = f"Tel talebi — {_tp_suzgec_adi(r[1]) if r[1] else 'tüm teller'} · {r[2]} haftalık"
    alt = f"Talep {r[0]} ({r[7]}) · ölçüm {r[3]}" + (f" · Not: {r[4]}" if r[4] else '')
    gun = (r[0] or '')[:10]
    return send_file(_io.BytesIO(TP.excel(satir, json.loads(r[5] or '[]'), baslik, alt)), as_attachment=True,
                     download_name=f"Tel_Talebi_{re.sub(r'[^A-Za-z0-9ÇĞİÖŞÜçğıöşü]+', '_', _tp_suzgec_adi(r[1]) if r[1] else 'tum').strip('_')}_{gun}_{tid}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def _tp_suzgec_adi(f):
    return {'__tedarikci__': 'tedarikçiden gelenler', '__tk1__': 'TK1 (içeride)',
            '__yok__': 'tedarikçisi belirsiz', '__uyari__': 'kontrol uyarısı olanlar'}.get(f, f or '')


# ── ORTAK ANAVERİ (planlamanın PLAN 26xxxx.xlsb → Anaveri) — tel planı + satış planı ──
def _anaveri_yetkisiz():
    """Anaveri'yi tel planı ya da satış planı izni olan yükleyebilir."""
    ku = g.panel_ku
    if ku.get('admin') or set(ku.get('izinler') or []) & {'tel-plani', 'satis-plani'}:
        return None
    return jsonify({'hata': 'Bu işlem için Tel Planı ya da Satış Planı izni gerekli'}), 403


@app.route('/api/anaveri/durum', methods=['GET'])
@panel_gerekli()
def anaveri_durum():
    import anaveri as AV
    yok = _anaveri_yetkisiz()
    if yok:
        return yok
    return jsonify({'anaveri': AV.durumu(get_db())})


@app.route('/api/anaveri/yukle', methods=['POST'])
@panel_gerekli()
def anaveri_yukle():
    """Planlamanın PLAN 26xxxx.xlsb (ya da .xlsx) dosyası — 'Anaveri' sayfasının TÜM satırları
    (TK-1/2 · Hat · Makine · Kapasite). Tablo tamamen yenilenir."""
    import anaveri as AV
    import tempfile
    yok = _anaveri_yetkisiz()
    if yok:
        return yok
    f = request.files.get('dosya')
    if not f or not f.filename:
        return jsonify({'hata': 'Dosya seçilmedi'}), 400
    uzanti = os.path.splitext(f.filename)[1].lower()
    if uzanti not in ('.xlsb', '.xlsx', '.xlsm'):
        return jsonify({'hata': 'PLAN dosyası .xlsb ya da .xlsx olmalı'}), 400
    fd, gecici = tempfile.mkstemp(suffix=uzanti)
    os.close(fd)
    conn = get_db()
    try:
        f.save(gecici)
        satirlar = AV.dosyadan(gecici)
        AV.tablolari_kur(conn)
        n = AV.yaz(conn, satirlar, f.filename, g.panel_ku['kullanici_adi'])
    except ImportError:
        return jsonify({'hata': "Sunucuda pyxlsb kurulu değil — dosyayı Excel'de .xlsx olarak kaydedip yükleyin"}), 400
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    finally:
        try:
            os.remove(gecici)
        except OSError:
            pass
    return jsonify({'ok': True, 'satir': n, 'anaveri': AV.durumu(conn)})


@app.route('/api/anaveri/klasor', methods=['POST'])
@panel_gerekli()
def anaveri_klasor():
    """Planlamanın klasöründeki EN YENİ 'PLAN *.xlsb' (sunucuda Q: erişilebiliyorsa).
    Klasör: oto_config.anaveri.plan_klasoru (yoksa planlamanın Plan klasörü)."""
    import anaveri as AV
    yok = _anaveri_yetkisiz()
    if yok:
        return yok
    cfg = _oto_config()
    klasor = ((cfg.get('anaveri') or {}).get('plan_klasoru') or (cfg.get('tel_plani') or {}).get('plan_klasoru')
              or AV.VARSAYILAN_PLAN_KLASORU)
    try:
        yol = AV.en_yeni_plan(klasor)
        satirlar = AV.dosyadan(yol)
    except (OSError, ValueError, ImportError) as e:
        return jsonify({'hata': f'{e}'}), 400
    conn = get_db()
    AV.tablolari_kur(conn)
    n = AV.yaz(conn, satirlar, yol, g.panel_ku['kullanici_adi'])
    return jsonify({'ok': True, 'satir': n, 'dosya': os.path.basename(yol), 'anaveri': AV.durumu(conn)})


@app.route('/api/tel_plani/talep/<int:tid>', methods=['DELETE'])
@panel_gerekli(izin='tel-plani')
def tel_plani_talep_sil(tid):
    import tel_plani as TP
    conn = get_db()
    TP.tablolari_kur(conn)
    n = conn.execute("DELETE FROM tel_plani_talep WHERE id=?", (tid,)).rowcount
    conn.commit()
    if not n:
        return jsonify({'hata': 'Talep bulunamadı'}), 404
    return jsonify({'ok': True})


def tel_plani_oto_job():
    """07:15 ve 13:15 — TK2 mekanizma telleri planı (metal turundan 5 dk sonra).
    Saatler oto_config.tel_plani.saatler (restart ister); etkin=false kapatır."""
    import tel_plani as TP
    cfg = _oto_config().get('tel_plani') or {}
    if not cfg.get('etkin', True):
        print('[TEL-PLANI] otomatik yenileme kapalı (oto_config) — atlandı')
        return
    try:
        s = TP.tazele(*_tp_tazele_args('otomatik'))
        print(f"[TEL-PLANI] oto yenileme: {s['tel']} tel · {s['emirli']} emirli mekanizma")
    except Exception as e:
        print(f'[TEL-PLANI] oto yenileme HATASI: {e}')
