# -*- coding: utf-8 -*-
"""Haftalık/Aylık Üretim ve IK saat Excel'i uçları."""
import os
import re
from datetime import date, datetime, timedelta

import kurulum as KUR
from database import get_db as db_connect
from flask import g, jsonify, request, send_file

from forge.cekirdek import app, get_db, panel_gerekli
from forge.hatlar import BOLUM_AD
from forge.kapilar import _gelistirme_kopyasi
from forge.kaynak_plan import _kp_modul
from forge.oto_ayar import _oto_config
from forge.sayac import _acik_auto_vardiyalari_senkronla


# ══ HAFTALIK ÜRETİM (kullanıcı 2026-10-27) — ayrıntı: haftalik_uretim.py ══════════
# "TK2'de haftalık bazlı geçmişe dönük üretilen ürün miktarlarını görmek istiyorum (metal,
#  robot kaynak, montaj) — W30'da 5000 mekanizma üretilmiş gibi; hafta bazlı karşılaştırma."
# Forge kayıtları (ERP değil), 'raporlar' izniyle; faaliyet bölümleri (depo/kalite) girmez.
def _hu_lokasyon():
    lok = request.args.get('lokasyon') or 'TK2'
    return lok if lok in ('TK1', 'TK2') else 'TK2'


def _hu_hafta(ad):
    """?a= / ?b= → '2026-W30' | ValueError."""
    import haftalik_uretim as HU
    v = (request.args.get(ad) or '').strip().upper()
    HU.hafta_araligi(v)                       # biçim / tarih denetimi
    return v


@app.route('/api/haftalik_uretim', methods=['GET'])
@panel_gerekli(izin='raporlar')
def haftalik_uretim_ozet():
    """?lokasyon=TK2&n=26 (0 = verinin başından) → hafta × bölüm OK adet."""
    import haftalik_uretim as HU
    try:
        n = max(0, min(260, int(request.args.get('n') or 26)))
    except ValueError:
        n = 26
    conn = get_db()
    lok = _hu_lokasyon()
    _acik_auto_vardiyalari_senkronla(conn, None, lok)     # bu haftanın açık vardiyaları canlı adetle
    return jsonify(HU.ozet(conn, lok, n, KUR.FAALIYET_BOLUMLERI))


@app.route('/api/haftalik_uretim/karsilastir', methods=['GET'])
@panel_gerekli(izin='raporlar')
def haftalik_uretim_karsilastir():
    """?lokasyon=&a=2026-W30&b=2026-W29 → bölüm × referans iki hafta."""
    import haftalik_uretim as HU
    try:
        a, b = _hu_hafta('a'), _hu_hafta('b')
    except ValueError:
        return jsonify({'hata': 'Hafta biçimi 2026-W30 olmalı'}), 400
    return jsonify(HU.karsilastir(get_db(), _hu_lokasyon(), a, b, KUR.FAALIYET_BOLUMLERI))


@app.route('/api/haftalik_uretim.xlsx', methods=['GET'])
@panel_gerekli(izin='raporlar')
def haftalik_uretim_excel():
    """Haftalık tablo; ?a=&b= verilirse 'Karşılaştırma' sayfası da eklenir."""
    import haftalik_uretim as HU
    import io as _io
    try:
        n = max(0, min(260, int(request.args.get('n') or 26)))
    except ValueError:
        n = 26
    conn = get_db()
    lok = _hu_lokasyon()
    sonuc = HU.ozet(conn, lok, n, KUR.FAALIYET_BOLUMLERI)
    karsi = None
    try:
        karsi = HU.karsilastir(conn, lok, _hu_hafta('a'), _hu_hafta('b'), KUR.FAALIYET_BOLUMLERI)
    except ValueError:
        pass
    ad = dict(BOLUM_AD)
    ad.update(KUR.yukle().get('bolum_adlari') or {})
    veri = HU.excel(sonuc, ad, karsi)
    return send_file(_io.BytesIO(veri), as_attachment=True,
                     download_name=f"Haftalik_Uretim_{lok}_{date.today().strftime('%d.%m.%Y')}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ══ AYLIK ÜRETİM RAPORU (kullanıcı 2026-10-09) — ayrıntı: aylik_uretim.py ═════════
# "Aylık üretilen, üretim teyidi verilen referansları bölümlere göre ayırıp Excel hâlinde
#  raporlayacağız; Forge bölümleri olsun, performans da eklensin, çalışma saatini görelim."
def _au_ay(kaynak):
    """?yil=&ay= — yoksa SON TAMAMLANAN ay (raporun olağan konusu)."""
    try:
        yil, ay = int(kaynak.get('yil') or 0), int(kaynak.get('ay') or 0)
    except (TypeError, ValueError):
        yil, ay = 0, 0
    if not (2020 <= yil <= 2100 and 1 <= ay <= 12):
        b = date.today().replace(day=1) - timedelta(days=1)
        yil, ay = b.year, b.month
    return yil, ay


@app.route('/api/aylik_uretim', methods=['GET'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_rapor():
    import aylik_uretim as AU
    conn = get_db()
    yil, ay = _au_ay(request.args)
    r = AU.rapor(conn, yil, ay)
    cevap = {'yil': yil, 'ay': ay, 'aylar': AU.cekilen_aylar(conn), 'calisma_aylari': AU.calisma_aylari(conn),
             'haric_kurallari': AU.haric_kurallari(conn), 'deneme': AU.deneme_durumu(),
             'gelistirme_kopyasi': bool(_gelistirme_kopyasi()), 'rapor': r}
    if r:
        for o in r['ozet']:                       # panel kırılımı: bölüm başına ilk 300 kod
            o['satir_sayisi'] = len(o['satirlar'])
            o['satirlar'] = o['satirlar'][:300]
        r['tanimsiz_sayi'] = len(r['tanimsiz'])
        r['tanimsiz'] = r['tanimsiz'][:300]
        r['haric_sayi'] = len(r['haric'])
        r['haric'] = r['haric'][:300]
        r['hammadde'] = r['hammadde'][:100]
    return jsonify(cevap)


@app.route('/api/aylik_uretim/durum', methods=['GET'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_durum():
    import aylik_uretim as AU
    return jsonify({'deneme': AU.deneme_durumu()})


@app.route('/api/aylik_uretim/haric', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_haric_ekle():
    """Rapordan hariç tutma kuralı {desen, tur: 'onek' | 'kod', aciklama} — tüm aylara uygulanır."""
    import aylik_uretim as AU
    data = request.get_json(silent=True) or {}
    try:
        kid = AU.haric_ekle(get_db(), data.get('desen'), data.get('tur') or 'kod', data.get('aciklama'),
                            g.panel_ku['kullanici_adi'])
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    return jsonify({'ok': True, 'id': kid})


@app.route('/api/aylik_uretim/kisi_secim', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_kisi_secim():
    """Operatör farkları: kişi başına {yil, ay, anahtar, secim: oto | ik | haric, isim} — sonraki aylara
    taşınır (aylik_uretim.kisi_secimleri). 'ik' = Forge tarafında IK süresi, 'haric' = üretim dışı."""
    import aylik_uretim as AU
    d = request.get_json(silent=True) or {}
    yil, ay = _au_ay(d)
    try:
        AU.kisi_secim_yaz(get_db(), yil, ay, d.get('anahtar'), d.get('secim'), d.get('isim'),
                          g.panel_ku['kullanici_adi'])
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    return jsonify({'ok': True})


@app.route('/api/aylik_uretim/kod_secim', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_kod_secim():
    """Kod farkları tiki: {yil, ay, tesis, bolum, anahtar, kod, dahil: bool} — tiki kaldırılan kod ERP ↔ Forge
    karşılaştırmasının iki tarafından çıkar; sonraki aylara taşınır (aylik_uretim.kod_secimleri)."""
    import aylik_uretim as AU
    d = request.get_json(silent=True) or {}
    if not isinstance(d.get('dahil'), bool):
        return jsonify({'hata': 'dahil true / false olmalı'}), 400
    yil, ay = _au_ay(d)
    try:
        AU.kod_secim_yaz(get_db(), yil, ay, d.get('tesis'), d.get('bolum'), d.get('anahtar'), d.get('kod'),
                         d['dahil'], g.panel_ku['kullanici_adi'])
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    return jsonify({'ok': True})


@app.route('/api/aylik_uretim/haric/<int:kid>', methods=['DELETE'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_haric_sil(kid):
    import aylik_uretim as AU
    if not AU.haric_sil(get_db(), kid):
        return jsonify({'hata': 'Kural bulunamadı'}), 404
    return jsonify({'ok': True})


@app.route('/api/aylik_uretim/hazirla', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_hazirla():
    """Ayın RPR + CFI hareketlerini AS400'den okur — ARKA PLANDA (Cloudflare 100 sn); panel
    /durum'u sorar. AS400'e yalnız SELECT gider."""
    import aylik_uretim as AU
    if _gelistirme_kopyasi():
        return jsonify({'hata': "Geliştirme kopyasında AS400 okunmaz — sunucudaki panelden hazırlayın.",
                        'gelistirme_kopyasi': True}), 403
    yil, ay = _au_ay(request.get_json(silent=True) or {})
    kp = _kp_modul()
    basladi = AU.hazirla_arka_planda(db_connect, kp.erp_baglan, yil, ay, g.panel_ku['kullanici_adi'])
    return jsonify({'basladi': basladi, 'yil': yil, 'ay': ay, 'deneme': AU.deneme_durumu()}), 202


def _au_kapasite_isle(conn, yol, ad, yil, secili_ay=None, zorla=False):
    """Kapasite Excel'i → 'Çalışma Saati' + 'Database' (süre/hat). Dosyanın ayı seçili aydan
    farklıysa YAZILMAZ, 409 ile sorulur; kullanıcı onaylarsa (zorla) seçili aya yazılır.
    Olay (2026-10-09): sunucuya eski kopya (Ağustos saatleri) verildi, Eylül raporu boş kaldı."""
    import aylik_uretim as AU
    ay, saatler = AU.calisma_oku(yol)
    if secili_ay and ay != secili_ay and not zorla:
        return {'soru': True, 'dosya_ay': ay, 'secili_ay': secili_ay, 'yil': yil,
                'dosya': os.path.basename(ad)}, 409
    hedef_ay = secili_ay if (secili_ay and zorla) else ay
    AU.calisma_yaz(conn, yil, hedef_ay, saatler, ad, g.panel_ku['kullanici_adi'])
    db = AU.database_yaz(conn, AU.database_oku(yol), ad)
    return {'ok': True, 'yil': yil, 'ay': hedef_ay, 'dosya_ay': ay, 'bolum': len(saatler), 'database': db,
            'dosya': os.path.basename(ad)}, 200


@app.route('/api/aylik_uretim/calisma', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_calisma():
    """Üretim müdürünün 'Kapasite Kullanım Oranı' Excel'i: çalışma saatleri (dosyadaki ay) +
    Database (kod → saatlik adet). form: dosya, yil."""
    import tempfile
    f = request.files.get('dosya')
    if not f or not f.filename:
        return jsonify({'hata': 'Dosya seçilmedi'}), 400
    uzanti = os.path.splitext(f.filename)[1].lower()
    if uzanti not in ('.xlsx', '.xlsm'):
        return jsonify({'hata': 'Kapasite Excel\'i .xlsx olmalı'}), 400
    yil, ay = _au_ay(request.form)
    fd, gecici = tempfile.mkstemp(suffix=uzanti)
    os.close(fd)
    try:
        f.save(gecici)
        sonuc, kod = _au_kapasite_isle(get_db(), gecici, f.filename, yil, ay, request.form.get('zorla') == '1')
        return jsonify(sonuc), kod
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    finally:
        try:
            os.remove(gecici)
        except OSError:
            pass


@app.route('/api/aylik_uretim/calisma_klasor', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_calisma_klasor():
    """Sunucu planlama klasörüne erişebiliyorsa en yeni kapasite Excel'ini okur
    (oto_config.aylik_uretim.kapasite_klasoru; yoksa Q:\\UretimPlanlama\\Aylık Kapasite Sunum)."""
    import aylik_uretim as AU
    data = request.get_json(silent=True) or {}
    yil, ay = _au_ay(data)
    klasor = (_oto_config().get('aylik_uretim') or {}).get('kapasite_klasoru') or AU.VARSAYILAN_KAPASITE_KLASORU
    try:
        yol = AU.en_yeni_kapasite(klasor)
        sonuc, kod = _au_kapasite_isle(get_db(), yol, yol, yil, ay, bool(data.get('zorla')))
        return jsonify(sonuc), kod
    except (OSError, ValueError) as e:
        return jsonify({'hata': str(e)}), 400


# ── IK ÇALIŞMA SAATİ EXCEL'İ (kullanıcı 2026-11-03) — ayrıntı: aylik_uretim.ik_* ──────────
# Yüklenen dosya data/ik_saat/'a kaydedilir; önizleme / kaydet aynı dosyayı 'belirteç' (dosya adı)
# ile kullanır — kişi atamaları değişince dosya yeniden gönderilmez.
_IK_BELIRTEC = re.compile(r'^\d{8}_\d{6}_[\w.\- ]{1,120}\.xls[xm]$', re.UNICODE)


def _ik_dosya(belirtec):
    import aylik_uretim as AU
    b = os.path.basename(str(belirtec or ''))
    if not _IK_BELIRTEC.match(b):
        raise ValueError('Geçersiz dosya belirteci — Excel\'i yeniden yükleyin')
    yol = os.path.join(AU.IK_KLASOR, b)
    if not os.path.exists(yol):
        raise ValueError('Yüklenen dosya bulunamadı — Excel\'i yeniden yükleyin')
    return yol, b.split('_', 2)[2]


@app.route('/api/aylik_uretim/ik_ayar', methods=['GET', 'POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_ik_ayar():
    """Toplanacak IK sütunları: {'nos': 'I', 'mesai': 'R,S,T'}."""
    import aylik_uretim as AU
    conn = get_db()
    if request.method == 'GET':
        return jsonify(AU.ik_ayar(conn))
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(AU.ik_ayar_yaz(conn, d.get('nos'), d.get('mesai')))
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400


@app.route('/api/aylik_uretim/ik_yukle', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_ik_yukle():
    """form: dosya (+ nos, mesai). Dosyayı saklar, son ayın sayfasıyla önizleme döner."""
    import aylik_uretim as AU
    from werkzeug.utils import secure_filename
    f = request.files.get('dosya')
    if not f or not f.filename:
        return jsonify({'hata': 'Dosya seçilmedi'}), 400
    uzanti = os.path.splitext(f.filename)[1].lower()
    if uzanti not in ('.xlsx', '.xlsm'):
        return jsonify({'hata': 'IK Excel\'i .xlsx olmalı'}), 400
    os.makedirs(AU.IK_KLASOR, exist_ok=True)
    ad = secure_filename(os.path.splitext(f.filename)[0]) or 'ik'
    belirtec = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{ad[:100]}{uzanti}"
    yol = os.path.join(AU.IK_KLASOR, belirtec)
    f.save(yol)
    conn = get_db()
    ayar = AU.ik_ayar(conn)
    try:
        o = AU.ik_onizle(conn, yol, request.form.get('sayfa') or None,
                         request.form.get('nos') or ayar['nos'], request.form.get('mesai', ayar['mesai']))
    except Exception as e:
        try:
            os.remove(yol)
        except OSError:
            pass
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    return jsonify(dict(o, belirtec=belirtec, dosya=f.filename))


@app.route('/api/aylik_uretim/ik_onizle', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_ik_onizle():
    """json: belirtec, sayfa, nos, mesai, atamalar {sicil: hedef}."""
    import aylik_uretim as AU
    d = request.get_json(silent=True) or {}
    try:
        yol, dosya = _ik_dosya(d.get('belirtec'))
        o = AU.ik_onizle(get_db(), yol, d.get('sayfa') or None, d.get('nos'), d.get('mesai'), d.get('atamalar') or {})
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    return jsonify(dict(o, belirtec=d.get('belirtec'), dosya=dosya))


@app.route('/api/aylik_uretim/ik_kaydet', methods=['POST'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_ik_kaydet():
    """json: belirtec, sayfa, nos, mesai, atamalar, yil, ay — eşlemeyi + ayın saatlerini yazar,
    sütun ayarını da saklar."""
    import aylik_uretim as AU
    d = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        yol, dosya = _ik_dosya(d.get('belirtec'))
        AU.ik_ayar_yaz(conn, d.get('nos'), d.get('mesai'))
        yil, ay = _au_ay(d)
        sonuc = AU.ik_kaydet(conn, yol, dosya, d.get('sayfa'), d.get('nos'), d.get('mesai'), d.get('atamalar') or {},
                             g.panel_ku['kullanici_adi'], yil, ay)
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    return jsonify(dict(sonuc, ok=True))


@app.route('/api/aylik_uretim.xlsx', methods=['GET'])
@panel_gerekli(izin='aylik-uretim')
def aylik_uretim_excel():
    import aylik_uretim as AU
    import io as _io
    yil, ay = _au_ay(request.args)
    r = AU.rapor(get_db(), yil, ay)
    if not r:
        return jsonify({'hata': f'{ay:02d}/{yil} için AS400 okuması yok — önce "AS400\'den hazırla"'}), 404
    return send_file(_io.BytesIO(AU.excel(r)), as_attachment=True,
                     download_name=f"Aylik_Uretim_Raporu_{yil}-{ay:02d}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
