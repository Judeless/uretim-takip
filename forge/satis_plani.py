# -*- coding: utf-8 -*-
"""Satış Planı uçları (hesap: satis_plani.py)."""
import os
import re
from datetime import datetime

from database import get_db as db_connect
from flask import g, jsonify, request, send_file

from forge.cekirdek import _yerel_ag_istegi, app, get_db, panel_gerekli, panel_kullanici


# ══ SATIŞ PLANI ARŞİVİ (kullanıcı 2026-10-05) ════════════════════════════════
# "Satış planını her gün çekip o günün adıyla saklayalım; araya girilen / silinen
#  siparişleri yakalayalım; Ana Veri'de olmayan kodları çıkaralım." Ayrıntı: satis_plani.py
def _sp_gun_cekimi(conn, tarih=None):
    """tarih günü (yoksa en son gün) ve ondan bir önceki günün son çekimi."""
    import satis_plani as SP
    gunler = SP.gunluk_cekimler(conn, limit=400)
    if not gunler:
        return None, None, gunler
    if tarih:
        i = next((j for j, g in enumerate(gunler) if g['tarih'] == tarih), None)
        if i is None:
            return None, None, gunler
    else:
        i = 0
    return gunler[i], (gunler[i + 1] if i + 1 < len(gunler) else None), gunler


@app.route('/api/satis_plani/durum', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_durum():
    import satis_plani as SP
    conn = get_db()
    SP.tablolari_kur(conn)
    son = conn.execute("SELECT id, ts, tarih, satir, kod, depo, haftalar, kullanici FROM satis_plani_cekim "
                       "ORDER BY id DESC LIMIT 1").fetchone()
    gunler = SP.gunluk_cekimler(conn, limit=120)
    for g in gunler:
        g['dosya_var'] = bool(g['dosya']) and os.path.exists(os.path.join(SP.KLASOR, g['dosya']))
        g.pop('haftalar', None)
    return jsonify({'son': dict(son) if son else None, 'gunler': gunler,
                    'bugun': datetime.now().strftime('%Y-%m-%d'), 'deneme': SP.deneme_durumu()})


@app.route('/api/satis_plani/cek', methods=['POST'])
@panel_gerekli(izin='satis-plani')
def satis_plani_cek():
    """Elle çekim — ARKA PLANDA başlar, hemen döner (Cloudflare 100 sn sınırı: okuma
    uzun sürerse vekil isteği kesip HTML hata sayfası dönüyordu). Panel sonucu
    /durum'daki 'deneme' alanından izler. AS400'e yalnız SELECT gider."""
    import satis_plani as SP
    basladi = SP.cek_arka_planda(db_connect, g.panel_ku['kullanici_adi'])
    return jsonify({'basladi': basladi, 'calisiyor': True, 'deneme': SP.deneme_durumu()}), 202


@app.route('/api/satis_plani/fark', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_fark():
    """?tarih=YYYY-MM-DD (yoksa son gün) — o günün son çekimi ↔ bir önceki gün."""
    import satis_plani as SP
    conn = get_db()
    yeni, eski, _g = _sp_gun_cekimi(conn, request.args.get('tarih'))
    if not yeni:
        return jsonify({'hata': 'Bu güne ait çekim yok'}), 404
    if not eski:
        return jsonify({'yeni': yeni, 'eski': None, 'satirlar': [], 'ozet': {},
                        'mesaj': 'Karşılaştırılacak önceki gün yok (ilk çekim)'})
    satirlar = SP.fark(conn, yeni['id'], eski['id'])
    ozet = {}
    for s in satirlar:
        ozet[s['tur']] = ozet.get(s['tur'], 0) + 1
    return jsonify({'yeni': yeni, 'eski': eski, 'satirlar': satirlar[:3000], 'ozet': ozet,
                    'toplam_satir': len(satirlar)})


@app.route('/api/satis_plani/eksik', methods=['GET'])
def satis_plani_eksik():
    """Ana Veri'de olmayan P kodları. Panel oturumu YA DA yerel ağ (masaüstündeki Ana
    Veri'yi laptopta güncelleyen araç için) — yerel ağda müşteri adları verilmez."""
    import satis_plani as SP
    ku = panel_kullanici()
    if ku and not (ku['admin'] or 'satis-plani' in ku['izinler']):
        return jsonify({'hata': 'Bu sayfa için yetkiniz yok (satis-plani)'}), 403
    if not ku and not _yerel_ag_istegi():
        return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
    conn = get_db()
    yeni, _e, _g = _sp_gun_cekimi(conn, request.args.get('tarih'))
    if not yeni:
        return jsonify({'hata': 'Henüz satış planı çekimi yok'}), 404
    sonuc = SP.eksik_kodlar(conn, yeni['id'])
    if not ku:
        for liste in (sonuc['eksik'], sonuc['islem_hali']):
            for x in liste:
                x.pop('musteriler', None)
    sonuc['cekim'] = {k: yeni[k] for k in ('id', 'ts', 'tarih', 'satir', 'kod', 'depo')}
    return jsonify(sonuc)


@app.route('/api/satis_plani/eksik.xlsx', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_eksik_excel():
    import satis_plani as SP
    import io as _io
    conn = get_db()
    yeni, _e, _g = _sp_gun_cekimi(conn, request.args.get('tarih'))
    if not yeni:
        return jsonify({'hata': 'Henüz satış planı çekimi yok'}), 404
    eksik = SP.eksik_kodlar(conn, yeni['id'])['eksik']
    tarih_tr = datetime.strptime(yeni['tarih'], '%Y-%m-%d').strftime('%d.%m.%Y')
    return send_file(_io.BytesIO(SP.eksik_excel(eksik, tarih_tr)), as_attachment=True,
                     download_name=f"AnaVeri_eksik_kodlar_{yeni['tarih']}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/satis_plani/yukle', methods=['POST'])
@panel_gerekli(izin='satis-plani')
def satis_plani_yukle():
    """Kullanıcının kendi çektiği 'satış planı.xls' (şablonun Finale sayfası) ya da .xlsx'i
    o günün çekimi olarak saklar. form: dosya, tarih (YYYY-AA-GG)."""
    import satis_plani as SP
    import tempfile
    f = request.files.get('dosya')
    tarih = (request.form.get('tarih') or '').strip()
    if not f or not f.filename:
        return jsonify({'hata': 'Dosya seçilmedi'}), 400
    uzanti = os.path.splitext(f.filename)[1].lower()
    if uzanti not in ('.xls', '.xlsx', '.xlsm', '.xlsb'):
        return jsonify({'hata': 'Satış planı .xls, .xlsx ya da .xlsb olmalı'}), 400
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', tarih):
        return jsonify({'hata': 'Tarih YYYY-AA-GG olmalı'}), 400
    fd, gecici = tempfile.mkstemp(suffix=uzanti)
    os.close(fd)
    try:
        f.save(gecici)
        sonuc = SP.yukle(get_db(), gecici, tarih, g.panel_ku['kullanici_adi'])
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    finally:
        try:
            os.remove(gecici)
        except OSError:
            pass
    return jsonify(sonuc), 201


def _sp_urun_fark_params():
    import satis_plani as SP
    ids = []
    for k in ('yeni', 'eski', 'ucuncu'):
        v = request.args.get(k)
        if v and v.isdigit():
            ids.append(int(v))
    if len(ids) < 2 or len(set(ids)) != len(ids):
        raise ValueError('İki farklı çekim seçin (yeni, eski)')
    araya = (request.args.get('gorunum') or 'araya') == 'araya'
    try:
        n = int(request.args.get('n') or (4 if araya else 3))
    except ValueError:
        n = 4 if araya else 3
    kapsam = request.args.get('kapsam') or 'oto'
    if kapsam not in ('oto', 'TK1', 'TK2', 'hepsi', 'ortak'):
        kapsam = 'oto'
    if araya:                  # varsayılan (kullanıcı 2026-10-13): termin içine araya giren siparişler
        return SP.araya_giren(get_db(), ids, n, kapsam, request.args.get('p', '1') != '0',
                              (request.args.get('ara') or '')[:40], (request.args.get('musteri') or '')[:120])
    return SP.urun_farki(get_db(), ids, n, kapsam, request.args.get('p', '1') != '0',
                         (request.args.get('ara') or '')[:40])


@app.route('/api/satis_plani/urun_fark', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_urun_fark():
    """?yeni=&eski=(&ucuncu=)&n=4&kapsam=oto&p=1&ara=&musteri=&gorunum=araya|hepsi — 'araya' (varsayılan):
    termin penceresine araya giren siparişler; 'hepsi': planlamanın 'Sipariş farkları' mantığı."""
    try:
        sonuc = _sp_urun_fark_params()
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    sonuc['toplam_satir'] = len(sonuc['satirlar'])
    sonuc['satirlar'] = sonuc['satirlar'][:1500]
    return jsonify(sonuc)


@app.route('/api/satis_plani/urun_fark.xlsx', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_urun_fark_excel():
    import satis_plani as SP
    import io as _io
    try:
        sonuc = _sp_urun_fark_params()
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    gun = lambda c: datetime.strptime(c['tarih'], '%Y-%m-%d').strftime('%d.%m')   # noqa: E731
    araya = sonuc.get('gorunum') == 'araya'
    ad = ('Araya_giren_siparisler_' if araya else 'Siparis_farklari_') + '-'.join(gun(c) for c in sonuc['cekimler']) + '.xlsx'
    veri = SP.araya_giren_excel(sonuc) if araya else SP.urun_farki_excel(sonuc)
    return send_file(_io.BytesIO(veri), as_attachment=True, download_name=ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/satis_plani/cekim/<int:cid>', methods=['DELETE'])
@panel_gerekli(izin='satis-plani')
def satis_plani_cekim_sil(cid):
    """Yanlış yüklenen çekimi siler (o günün arşiv Excel'i diskte kalır)."""
    import satis_plani as SP
    if not SP.cekim_sil(get_db(), cid):
        return jsonify({'hata': 'Çekim bulunamadı'}), 404
    return jsonify({'ok': True})


@app.route('/api/satis_plani/indir', methods=['GET'])
@panel_gerekli(izin='satis-plani')
def satis_plani_indir():
    """?tarih=YYYY-MM-DD → o günün satış planı dosyası."""
    import satis_plani as SP
    tarih = (request.args.get('tarih') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', tarih):
        return jsonify({'hata': 'tarih YYYY-MM-DD olmalı'}), 400
    conn = get_db()
    SP.tablolari_kur(conn)
    r = conn.execute("SELECT dosya, id FROM satis_plani_cekim WHERE tarih=? ORDER BY id DESC LIMIT 1", (tarih,)).fetchone()
    # Saklanan satırlardan güncel düzende (planlamanın 'satış planı GG.AA.xls' düzeni) üret;
    # satırı silinmiş eski gün için diskteki dosyaya düş
    veri = SP.cekim_excel(conn, r[1]) if r else None
    if veri:
        import io as _io
        gun = datetime.strptime(tarih, '%Y-%m-%d').strftime('%d.%m')
        return send_file(_io.BytesIO(veri), as_attachment=True, download_name=f'satış planı {gun}.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    yol = os.path.join(SP.KLASOR, os.path.basename(r[0]) if r and r[0] else f'Satis_Plani_{tarih}.xlsx')
    if not os.path.exists(yol):
        return jsonify({'hata': f'{tarih} için dosya yok'}), 404
    return send_file(yol, as_attachment=True, download_name=os.path.basename(yol))
