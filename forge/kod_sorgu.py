# -*- coding: utf-8 -*-
"""Kod Sorgu, teknik resim ve Eksik Analizi uçları."""
import os
import traceback
from datetime import datetime
from functools import wraps

from flask import g, jsonify, request, send_file

from forge.cekirdek import app, get_db, panel_kullanici
from forge.kaynak_plan import KP_PROFILLER, _kp_depolar, _kp_eksi_depolar, _kp_kisit_disi, _kp_modul
from forge.oto_ayar import _oto_config, _oto_config_yaz


# ══ KOD SORGU (kullanıcı 2026-10-26) — AS400 07-10-01 ekranı telefondan ══════
# Kod yaz → ürün kartı, depo stokları, açık emirler, ürün ağacı + alt parça kısıtı.
# Canlı ERP okuması (kod_sorgu.py); öneri listesi yerel kapasite_urun'dan. Kendi izni
# 'kod-sorgu'; AS400 verisiyle zaten çalışan plan/teyit izinlerine de açık.
_KOD_SORGU_IZIN = ('kod-sorgu', 'kaynak-plan', 'montaj-plan', 'metal-plan', 'tk1tel-plan', 'as400-teyit')


def _kod_sorgu_yetki(fn):
    @wraps(fn)
    def sarmal(*args, **kwargs):
        ku = panel_kullanici()
        if not ku:
            return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
        if not ku['admin'] and not any(i in ku['izinler'] for i in _KOD_SORGU_IZIN):
            return jsonify({'hata': 'Bu sayfa için yetkiniz yok (kod-sorgu)'}), 403
        g.panel_ku = ku
        return fn(*args, **kwargs)
    return sarmal


@app.route('/api/as400/kod_sorgu/oneri', methods=['GET'])
@_kod_sorgu_yetki
def kod_sorgu_oneri():
    import kod_sorgu as KS
    return jsonify({'oneriler': KS.oneriler(get_db(), request.args.get('q') or '')})


@app.route('/api/as400/kod_sorgu', methods=['GET'])
@_kod_sorgu_yetki
def kod_sorgu_api():
    """?kod=10.300.1845W [&kural=kaynak|montaj|metal]. Kural verilmezse ürünün Forge
    bölümünden (kaynak / metal) seçilir, bilinmiyorsa montaj (en geniş depo kümesi)."""
    import kod_sorgu as KS
    kod = KS.kod_normal(request.args.get('kod'))
    kp = _kp_modul()
    if not kp.GUVENLI_KOD.match(kod):
        return jsonify({'hata': 'Geçersiz kod'}), 400
    conn = get_db()
    r = conn.execute("SELECT bolum FROM referans_listesi WHERE UPPER(REPLACE(referans_kodu,' ',''))=? "
                     "ORDER BY (COALESCE(lokasyon,'TK2')='TK2') DESC LIMIT 1", (kod,)).fetchone()
    forge_bolum = (r['bolum'] if r else '') or ''
    kural = request.args.get('kural') or ''
    if kural not in KP_PROFILLER:
        kural = forge_bolum if forge_bolum in ('kaynak', 'metal') else 'montaj'
    pf = KP_PROFILLER[kural]
    _ref, sayilan, gosterilen = _kp_depolar(pf)
    try:                                   # 📐 AS400 beklenirken kodun resim klasörüne sorulur (önbelleğe)
        import teknik_resim as TR
        TR.on_isit(kod, _tr_kokler())
    except Exception:
        pass
    try:
        cn = kp.erp_baglan()
    except Exception as e:
        # 500 (502/503 DEĞİL): panelin GET sarmalayıcısı 502/503'ü 3 kez yeniden dener — AS400'e
        # art arda bağlanmasın (kimlik hatasında bağlantı kilidi de var)
        return jsonify({'hata': f'AS400 bağlantısı kurulamadı: {e}'}), 500
    try:
        sonuc = KS.sorgula(cn, kod, sayilan, gosterilen, _kp_eksi_depolar(pf),
                           kisit_disi=_kp_kisit_disi(pf),
                           acilmayan_onekler=pf.get('kontrol_disi_onek') or ())
    except Exception as e:
        return jsonify({'hata': f'AS400 sorgusu başarısız: {e}'}), 500
    finally:
        try:
            cn.close()
        except Exception:
            pass
    sonuc['forge_bolum'] = forge_bolum
    sonuc['kural'] = {'anahtar': kural, 'ad': pf['ad'], 'sayilan': sonuc.get('sayilan') or list(sayilan),
                      'kisit_disi': list(_kp_kisit_disi(pf)), 'kayip': list(KS.KAYIP_DEPOLAR)}
    if not sonuc.get('bulundu'):
        sonuc['oneriler'] = KS.oneriler(conn, kod, 8)
    else:
        # 📐 Teknik resim: kodun KENDİ klasöründe (ön ısıtma çoğu zaman bitmiş olur; en çok 3 sn beklenir).
        # Alt parçaların R işareti önce tablodan; canlı kontrol panelden ayrı istekle (/resimli).
        try:
            import teknik_resim as TR
            r_ = TR.ara(conn, kod, _tr_kokler(), butce=3)
            sonuc['resim'] = {'tam': len(r_['tam']), 'benzer': len(r_['benzer'])}
            sonuc['resimli'] = sorted(TR.resimli(conn, [p['kod'] for p in (sonuc.get('agac') or {}).get('parcalar') or []]))
        except Exception as e:
            sonuc['resim'] = {'tam': 0, 'benzer': 0, 'hata': str(e)}
    return jsonify(sonuc)


@app.route('/api/as400/kod_sorgu/hareket', methods=['GET'])
@_kod_sorgu_yetki
def kod_sorgu_hareket():
    """3=Hareketler (kullanıcı 2026-12-15): ?kod=&limit=200 — BMMAF0, en yeni önce. Ana sorgudan
    AYRI: sekme açılınca okunur, ana ekranı yavaşlatmaz."""
    import kod_sorgu as KS
    kod = KS.kod_normal(request.args.get('kod'))
    kp = _kp_modul()
    if not kp.GUVENLI_KOD.match(kod):
        return jsonify({'hata': 'Geçersiz kod'}), 400
    import time as _t
    try:
        limit = int(request.args.get('limit') or 200)
    except ValueError:
        limit = 200
    t0 = _t.time()
    try:
        cn = kp.erp_baglan()
    except Exception as e:
        return jsonify({'hata': f'AS400 bağlantısı kurulamadı: {e}'}), 500
    try:
        sonuc = KS.hareketler(cn, kod, limit)
    except Exception as e:
        return jsonify({'hata': f'Hareketler okunamadı: {e}'}), 500
    finally:
        try:
            cn.close()
        except Exception:
            pass
    sonuc.update(kod=kod, limit=limit, sure_ms=int((_t.time() - t0) * 1000))
    return jsonify(sonuc)


# ── 📐 TEKNİK RESİM (kullanıcı 2026-12-15; teknik_resim.py) ──
def _tr_kokler():
    import teknik_resim as TR
    v = [str(k).strip() for k in ((_oto_config().get('teknik_resim') or {}).get('kokler') or []) if str(k).strip()]
    return v or list(TR.VARSAYILAN_KOKLER)


def _tr_db_yolu():
    import database as _db
    return _db.DB_PATH


@app.route('/api/as400/kod_sorgu/resim', methods=['GET'])
@_kod_sorgu_yetki
def kod_sorgu_resim():
    """?kod=[&yenile=1] → {tam, benzer, klasorler, hata, dizin}. Kodun KENDİ klasörlerinde arar
    (94.LTK.* → Cavi/94/94.LTK …); tüm arşiv taranmaz (kullanıcı 2026-12-15). yenile=1 önbelleği atlar."""
    import teknik_resim as TR
    import kod_sorgu as KS
    import time as _t
    conn = get_db()
    kod = KS.kod_normal(request.args.get('kod'))
    t0 = _t.time()
    sonuc = TR.ara(conn, kod, _tr_kokler(), zorla=request.args.get('yenile') == '1') if kod \
        else {'tam': [], 'benzer': [], 'klasorler': [], 'hata': ''}
    sonuc.update(kod=kod, dizin=TR.durum(conn), kokler=_tr_kokler(), taban=TR.taban(kod),
                 sure_ms=int((_t.time() - t0) * 1000))
    return jsonify(sonuc)


@app.route('/api/as400/kod_sorgu/resimli', methods=['GET'])
@_kod_sorgu_yetki
def kod_sorgu_resimli():
    """?kodlar=a,b,c (en çok 80) → {resimli: [..]} — ağaçtaki parçaların R işareti; her parça kendi
    klasöründe canlı aranır (ana sorgudan ayrı, ekranı bekletmez)."""
    import teknik_resim as TR
    import kod_sorgu as KS
    kp = _kp_modul()
    kodlar = [KS.kod_normal(k) for k in (request.args.get('kodlar') or '').split(',')]
    kodlar = [k for k in kodlar if k and kp.GUVENLI_KOD.match(k)][:80]
    return jsonify({'resimli': sorted(TR.canli_resimli(get_db(), kodlar, _tr_kokler()))})


@app.route('/api/as400/kod_sorgu/resim/<int:rid>', methods=['GET'])
@app.route('/api/as400/kod_sorgu/resim/<int:rid>/<path:_ad>', methods=['GET'])   # ad yalnız görüntüleyici başlığı için
@_kod_sorgu_yetki
def kod_sorgu_resim_dosya(rid, _ad=None):
    import teknik_resim as TR
    d = TR.dosya(get_db(), rid, _tr_kokler())
    if not d:
        return jsonify({'hata': 'Resim bulunamadı'}), 404
    yol, ad, uz = d
    if not os.path.isfile(yol):
        acik, neden = TR.erisim_sagla(os.path.dirname(yol))     # paylaşım oturumu düştüyse kayıtlı kimlikle yeniden bağlan
        if not os.path.isfile(yol):
            return jsonify({'hata': ('Dosya artık yerinde değil — dizini yenileyin' if acik else 'Paylaşıma erişilemiyor: ' + neden)}), 404
    return send_file(yol, mimetype=TR.MIME.get(uz, 'application/octet-stream'),
                     as_attachment=uz not in TR.TARAYICIDA, download_name=ad, max_age=300)


@app.route('/api/as400/kod_sorgu/resim/dizin', methods=['POST'])
@_kod_sorgu_yetki
def kod_sorgu_resim_dizin():
    """Tüm arşivi dizinle (yedek; sorgular dizini TARAMAZ) · kökleri değiştir (yalnız admin): {kokler?: [..]}"""
    import teknik_resim as TR
    d = request.get_json(silent=True) or {}
    if d.get('kokler') is not None:
        if not g.panel_ku.get('admin'):
            return jsonify({'hata': 'Klasörü yalnız yönetici değiştirir'}), 403
        kokler = [str(k).strip() for k in (d.get('kokler') or []) if str(k).strip()][:5]
        if not kokler or any(len(k) > 260 for k in kokler):
            return jsonify({'hata': 'En az bir klasör yolu yazın'}), 400
        cfg = _oto_config()
        cfg.setdefault('teknik_resim', {})['kokler'] = kokler
        _oto_config_yaz(cfg)
    basladi = TR.arka_planda_yenile(_tr_db_yolu(), _tr_kokler())
    return jsonify({'ok': True, 'basladi': basladi, 'dizin': TR.durum(get_db()), 'kokler': _tr_kokler()})


# ══ EKSİK ANALİZİ (kullanıcı 2026-11-16) ═══════════════════════════════════════
# Satıştan gelen acil liste (mail tablosu / Excel) → her ürünün eksikleri SATIN ALMA ve
# ÜRETİM olarak; üretim eksiği olan P parçanın da alt eksiklerine inilir. Motor:
# eksik_analizi.py (ERP'yi yalnız OKUR). Kendi izni + AS400 verisiyle çalışan plan izinleri.
_EKSIK_IZIN = ('eksik-analizi', 'kod-sorgu', 'kaynak-plan', 'montaj-plan', 'metal-plan', 'tk1tel-plan', 'as400-teyit')
# TK1 alt parça depoları (TK2 = montaj planının alt depoları). Kullanıcı teyidi bekliyor —
# oto_config 'eksik_analizi' → {'tk1_depolar': [...], 'tk1_eksi_dusulen': [...]} ile değişir.
_EKSIK_TK1_DEPOLAR = ('01', '02', 'CF')


def _eksik_yetki(fn):
    @wraps(fn)
    def sarmal(*args, **kwargs):
        ku = panel_kullanici()
        if not ku:
            return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
        if not ku['admin'] and not any(i in ku['izinler'] for i in _EKSIK_IZIN):
            return jsonify({'hata': 'Bu sayfa için yetkiniz yok (eksik-analizi)'}), 403
        g.panel_ku = ku
        return fn(*args, **kwargs)
    return sarmal


def _eksik_kod_coz(conn, satirlar):
    """Kısa / küçük harfli yazımı tam koda çevirir (LTK.733 → 94.LTK.733, 300.5200 → 10.300.5200)
    ve boş tesisi Forge'dan doldurur. Yerel kapasite_urun (BARTF0 kopyası) — ERP'ye gitmez.
    Tam eşleşme yoksa SONU uyan TEK kod alınır; birden çoksa kod olduğu gibi kalır (analiz
    'AS400'de bulunamadı' der, satırda yazım görünür)."""
    for s in satirlar:
        k = s.get('kod')
        if not k:
            continue
        try:
            var = conn.execute("SELECT 1 FROM kapasite_urun WHERE UPPER(REPLACE(kod,' ',''))=? LIMIT 1", (k,)).fetchone()
            if not var:
                aday = [r[0] for r in conn.execute(
                    "SELECT kod FROM kapasite_urun WHERE COALESCE(iptal,0)=0 AND UPPER(REPLACE(kod,' ','')) LIKE ? LIMIT 3",
                    ('%.' + k,)).fetchall()]
                if len(aday) == 1:
                    s['yazim'], s['kod'] = k, str(aday[0]).strip().upper().replace(' ', '')
        except Exception:
            pass
        if not s.get('tesis'):
            if s['kod'].startswith('93.'):
                # TEL ürünü TK1'de (ya da fasonda) üretilir; TK2'de yalnız alt parça olarak
                # kullanılır (montaj profili notu) → alt parça stoğu TK1 depolarından
                s['tesis'] = 'TK1'
                continue
            r = conn.execute("SELECT GROUP_CONCAT(DISTINCT COALESCE(lokasyon,'TK2')) l FROM referans_listesi "
                             "WHERE UPPER(REPLACE(referans_kodu,' ',''))=?", (s['kod'],)).fetchone()
            loklar = ((r['l'] if r else '') or '').split(',')
            s['tesis'] = 'TK1' if loklar == ['TK1'] else 'TK2'
    return satirlar


@app.route('/api/eksik_analizi', methods=['POST'])
@_eksik_yetki
def eksik_analizi_api():
    """Gövde: multipart 'dosya' (.xlsx — ilk sayfa) ya da JSON {'metin': yapıştırılan tablo}.
    Seçenek: 'derinlik' (1–6, vars. 4). Döner: satırlar (liste SIRASIYLA, kopya hücreleri
    dahil), özet (satın alınacak / üretilecek toplamları), kullanılan depolar."""
    import eksik_analizi as EA
    t0 = datetime.now()
    try:
        if request.files.get('dosya'):
            tablo, sayfa = EA.excelden_tablo(request.files['dosya'].read())
            kaynak_ad = f"{request.files['dosya'].filename} · {sayfa}"
            secenek = request.form
        else:
            d = request.get_json(silent=True) or {}
            tablo, kaynak_ad, secenek = EA.metinden_tablo(d.get('metin') or ''), 'yapıştırılan tablo', d
    except Exception as e:
        return jsonify({'hata': f'Liste okunamadı: {e}'}), 400
    satirlar, bilgi = EA.satirlari_ayikla(tablo)
    if not any(s['kod'] for s in satirlar):
        return jsonify({'hata': 'Listede kod bulunamadı — ilk sütunda Cofle kodu, yanında ihtiyaç adedi olmalı.',
                        'bilgi': bilgi}), 400
    if len(satirlar) > 600:
        return jsonify({'hata': f'{len(satirlar)} satır çok fazla — en fazla 600'}), 400
    try:
        derinlik = max(1, min(6, int(secenek.get('derinlik') or 4)))
    except (TypeError, ValueError):
        derinlik = 4
    try:            # adet sütunu olmayan satırlar için (yalnız kod kopyalanmış liste)
        vars_adet = max(0.0, min(99999.0, float(str(secenek.get('varsayilan_adet', 1)).replace(',', '.') or 0)))
    except (TypeError, ValueError):
        vars_adet = 1.0
    conn = get_db()
    _eksik_kod_coz(conn, satirlar)
    pf = KP_PROFILLER['montaj']
    _ref, tk2_depo, _g = _kp_depolar(pf)
    ecfg = _oto_config().get('eksik_analizi') or {}
    tk1_depo = tuple(str(x).strip().upper() for x in (ecfg.get('tk1_depolar') or _EKSIK_TK1_DEPOLAR))
    tk1_eksi = tuple(str(x).strip().upper() for x in (ecfg.get('tk1_eksi_dusulen') or ('REP',)))
    ayar = {'depolar': {'TK2': (tuple(tk2_depo), tuple(_kp_eksi_depolar(pf))), 'TK1': (tk1_depo, tk1_eksi)},
            'acilmayan': {'TK2': tuple(pf.get('kontrol_disi_onek') or ()), 'TK1': ()},
            'kisit_disi': tuple(_kp_kisit_disi(pf)), 'azami_derinlik': derinlik, 'varsayilan_tesis': 'TK2',
            'varsayilan_adet': vars_adet}
    kp = _kp_modul()
    try:
        cn = kp.erp_baglan()
    except Exception as e:
        return jsonify({'hata': f'AS400 bağlantısı kurulamadı: {e}'}), 500
    try:
        sonuc = EA.analiz(EA.ErpKaynak(cn), satirlar, ayar)
    except Exception as e:
        traceback.print_exc()
        return jsonify({'hata': f'AS400 sorgusu başarısız: {e}'}), 500
    finally:
        try:
            cn.close()
        except Exception:
            pass
    for r in sonuc['satirlar']:
        # İki yazım da gider: 'Kısa kod' kutusu ERP'ye yeniden gitmeden çevrilsin
        r['kopya'] = {'kisa': EA.kopya_hucreleri(r, True), 'uzun': EA.kopya_hucreleri(r, False)}
        r['yazim'] = next((s.get('yazim') for s in satirlar if s['sira'] == r['sira']), None)
    print(f"[EKSIK] {g.panel_ku['kullanici_adi']}: {kaynak_ad} · {len(satirlar)} satır · "
          f"{(datetime.now() - t0).total_seconds():.1f} sn")
    return jsonify({**sonuc, 'bilgi': bilgi, 'kaynak': kaynak_ad, 'derinlik': derinlik, 'varsayilan_adet': vars_adet,
                    'depolar': {'TK2': list(ayar['depolar']['TK2'][0]), 'TK1': list(tk1_depo)},
                    'sure_sn': round((datetime.now() - t0).total_seconds(), 1)})
