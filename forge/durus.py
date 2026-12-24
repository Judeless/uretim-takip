# -*- coding: utf-8 -*-
"""Duruş sebepleri ve duruş analizi."""
import os
from datetime import date

from flask import g, jsonify, request
from import_excel import durus_sebepleri_yukle

from forge.cekirdek import app, get_db, panel_gerekli
from forge.hatlar import GECERLI_BOLUMLER


# ─────────────────────────────────────────────────────────────
# EK DURUŞ SEBEPLERİ (Excel dışı)
# ─────────────────────────────────────────────────────────────
# Duruş listesi sunucudaki Excel'den okunur (data/Tk1 Veriler.xlsx → 'Duruş
# Listesi'). Sunucuda Excel KURULU DEĞİL ve dosya git ile taşınmıyor (data/
# gitignore'da) — yeni bir sebep eklemek için dosyayı RDP ile laptopa çekip
# düzenleyip geri kopyalamak gerekiyor. Tek satırlık ekleme için ağır bir zincir.
#
# Buradaki liste Excel'den gelen sebeplerin ÜSTÜNE eklenir. Excel yine ana
# kaynaktır: aynı sebep Excel'e de yazılırsa mükerrer GÖSTERİLMEZ (ad bazlı
# tekilleştirme yapılır), yani ileride Excel'e taşınması sorun çıkarmaz.
#
# TİP SEÇİMİ OEE'Yİ DOĞRUDAN ETKİLER:
#   'planli'  → net plan süresinden DÜŞÜLÜR, kullanılabilirliği düşürmez
#   'plansiz' → kayıp olarak görünür, kullanılabilirliği DÜŞÜRÜR
# Şüphede 'plansiz' seçilir: yanlış 'planli' gerçek bir kaybı GİZLER.
EK_DURUS_SEBEPLERI = {
    # (lokasyon, bolum) — bolum None ise o tesisin TÜM bölümlerinde görünür
    ('TK1', None): [
        # 2026-08-21 kullanıcı isteği. Plansız seçildi: kalıp bakımı planlı
        # yapılıyorsa 'planli' yapılmalı (o zaman kullanılabilirliği düşürmez).
        {'sebep': 'Kalıp Bakımı', 'tip': 'plansiz'},
    ],
    ('TK1', 'tel'): [
        # 2026-08-24 kullanıcı isteği: tel hattında halat taşlama duruşu.
        # 'plansiz' seçildi (modülün kuralı: şüphede plansız — yanlış 'planli'
        # gerçek bir kaybı GİZLER). Planlı bir operasyonsa tipi değiştirilmeli.
        {'sebep': 'Halat Taşlama', 'tip': 'plansiz'},
    ],
}


def _ek_durus_sebepleri(bolum, lokasyon):
    """Excel dışı sebepler — (lokasyon, bolum) ve (lokasyon, None) birleşir."""
    lok = (lokasyon or 'TK2').upper()
    out = []
    for anahtar in ((lok, bolum), (lok, None)):
        out += EK_DURUS_SEBEPLERI.get(anahtar, [])
    return out


def _panel_durus_sebepleri(bolum, lokasyon):
    """Panelden tanımlanan sebepler (durus_sebebi tablosu). Hata listeyi BOZMASIN:
    tablo yoksa/okunamazsa Excel listesi yine dönsün."""
    try:
        return get_db().execute(
            "SELECT sebep, tip, aktif FROM durus_sebebi "
            "WHERE COALESCE(lokasyon,'TK2')=? AND bolum=? ORDER BY sira, id",
            ((lokasyon or 'TK2').upper(), bolum)).fetchall()
    except Exception as e:
        print(f'[durus_sebebi] panel tanımları okunamadı: {e}')
        return []


def _durus_sebep_listesi(bolum, lokasyon):
    """Bir bölümün duruş sebepleri — TEK KAYNAK: Excel + kod (EK_DURUS_SEBEPLERI) +
    panel tanımları. Sebep listesi gösteren/kabul eden her yer BURAYI çağırmalı;
    yoksa panelden eklenen sebep bazı ekranlarda (operatör mobili, zaman çizelgesi)
    görünmez ve duruş yanlış sebeple kaydedilir.
    Panel kaydı aynı adlı Excel sebebinin TİPİNİ ezer; aktif=0 ise sebebi listeden
    ÇIKARIR (Excel'e dokunmadan gizleme)."""
    try:
        sebepler = durus_sebepleri_yukle(bolum, lokasyon)
    except Exception as e:
        print(f'[durus_sebepleri] Excel okunamadı ({bolum}/{lokasyon}): {e}')
        sebepler = []
    mevcut = {str(x.get('sebep', '')).strip().upper() for x in sebepler}
    for ek in _ek_durus_sebepleri(bolum, lokasyon):
        if str(ek['sebep']).strip().upper() not in mevcut:
            sebepler.append(dict(ek))
            mevcut.add(str(ek['sebep']).strip().upper())
    for p in _panel_durus_sebepleri(bolum, lokasyon):
        ad = str(p['sebep']).strip()
        var = [x for x in sebepler if str(x.get('sebep', '')).strip().upper() == ad.upper()]
        if not p['aktif']:
            for x in var:
                sebepler.remove(x)
        elif var:
            for x in var:
                x['tip'] = p['tip']
        else:
            sebepler.append({'sebep': ad, 'tip': p['tip']})
    return sebepler


# ── DURUŞ SEBEBİ YÖNETİMİ (kullanıcı 2026-09-16) ────────────────────────────
# "Robot kaynak için ekstra bir duruş tanımlamak istiyorum, her seferinde Excel'e
#  yazıp oradan güncellemek zor oluyor. Dashboard'da yer oluşturalım."
# Excel ANA KAYNAK olarak kalır (planlama oradan bakıyor); panel tanımları listeye
# karışır (_durus_sebep_listesi). Excel'den gelen sebep panelden SİLİNMEZ, gizlenir.
_DURUS_TIP = ('planli', 'plansiz')


@app.route('/api/durus_sebebi', methods=['GET'])
@panel_gerekli(izin='durus-sebepleri')
def durus_sebebi_listesi():
    """Yönetim listesi: sebepler kaynağıyla (excel / kod / panel) ve kullanım sayısıyla.
    ?bolum=kaynak&lokasyon=TK2"""
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    try:
        excel = durus_sebepleri_yukle(bolum, lokasyon)
    except Exception as e:
        excel = []
        print(f'[durus_sebebi] Excel okunamadı: {e}')
    panel = {str(p['sebep']).strip().upper(): p for p in _panel_durus_sebepleri(bolum, lokasyon)}
    out, gorulen = [], set()
    for kaynak, liste in (('excel', excel), ('kod', _ek_durus_sebepleri(bolum, lokasyon))):
        for x in liste:
            ad = str(x.get('sebep', '')).strip()
            if not ad or ad.upper() in gorulen:
                continue
            gorulen.add(ad.upper())
            p = panel.get(ad.upper())
            out.append({'sebep': ad, 'tip': (p['tip'] if p else x.get('tip', 'plansiz')),
                        'kaynak': kaynak, 'aktif': bool(p['aktif']) if p else True,
                        'panelde': bool(p)})
    for ad, p in panel.items():
        if ad not in gorulen:
            out.append({'sebep': p['sebep'], 'tip': p['tip'], 'kaynak': 'panel',
                        'aktif': bool(p['aktif']), 'panelde': True})
    # Kullanım: sebep gerçekten kaydedilmiş mi (silmeden önce görülsün)
    kullanim = {str(r['s']).strip().upper(): r['n'] for r in get_db().execute(
        "SELECT d.durus_sebebi s, COUNT(*) n FROM duruslar d JOIN vardiyalar v ON v.id=d.vardiya_id "
        "WHERE COALESCE(v.bolum,'kaynak')=? AND COALESCE(v.lokasyon,'TK2')=? GROUP BY 1",
        (bolum, lokasyon)).fetchall()}
    for x in out:
        x['kullanim'] = kullanim.get(x['sebep'].upper(), 0)
    return jsonify({'bolum': bolum, 'lokasyon': lokasyon, 'sebepler': out,
                    'excel_sayisi': len(excel), 'panel_sayisi': len(panel)})


@app.route('/api/durus_sebebi', methods=['POST'])
@panel_gerekli(izin='durus-sebepleri')
def durus_sebebi_kaydet():
    """Ekle / güncelle. Body: {bolum, lokasyon, sebep, tip: planli|plansiz, aktif}
    Aynı ad varsa GÜNCELLER. aktif=0 → sebep listelerde görünmez (Excel'dekiler dahil)."""
    d = request.get_json(silent=True) or {}
    bolum = (d.get('bolum') or '').strip()
    lokasyon = (d.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    sebep = ' '.join(str(d.get('sebep') or '').split())[:80]
    tip = (d.get('tip') or 'plansiz').strip()
    aktif = 0 if str(d.get('aktif', 1)).lower() in ('0', 'false', 'hayir') else 1
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    if not sebep:
        return jsonify({'hata': 'Duruş sebebi boş olamaz'}), 400
    if tip not in _DURUS_TIP:
        return jsonify({'hata': f'Geçersiz tip: {tip} (planli|plansiz)'}), 400
    conn = get_db()
    conn.execute(
        "INSERT INTO durus_sebebi (lokasyon, bolum, sebep, tip, aktif, olusturan) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(lokasyon, bolum, sebep) DO UPDATE SET tip=excluded.tip, aktif=excluded.aktif",
        (lokasyon, bolum, sebep, tip, aktif, g.panel_ku['kullanici_adi']))
    conn.commit()
    return jsonify({'basarili': True, 'sebep': sebep, 'tip': tip, 'aktif': bool(aktif),
                    'mesaj': f'"{sebep}" ' + ('kaydedildi' if aktif else 'gizlendi')})


@app.route('/api/durus_sebebi', methods=['DELETE'])
@panel_gerekli(izin='durus-sebepleri')
def durus_sebebi_sil():
    """Panel tanımını siler. ?bolum&lokasyon&sebep
    GEÇMİŞ DURUŞ KAYITLARINA DOKUNMAZ — sebep adı kayıtta metin olarak durur,
    raporlar değişmez. Excel'den gelen bir sebep silinmez; onu gizlemek için aktif=0."""
    bolum = (request.args.get('bolum') or '').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    sebep = (request.args.get('sebep') or '').strip()
    if not (bolum and sebep):
        return jsonify({'hata': 'bolum ve sebep gerekli'}), 400
    conn = get_db()
    n = conn.execute("DELETE FROM durus_sebebi WHERE COALESCE(lokasyon,'TK2')=? AND bolum=? "
                     "AND UPPER(sebep)=UPPER(?)", (lokasyon, bolum, sebep)).rowcount
    conn.commit()
    if not n:
        return jsonify({'hata': 'Panel tanımı bulunamadı (Excel sebebi silinemez, gizlenebilir)'}), 404
    return jsonify({'basarili': True, 'mesaj': f'"{sebep}" panel tanımı silindi'})


# ── DURUŞ ANALİZİ (kullanıcı 2026-09-16: "duruşları analiz edebileceğimiz bir kısım") ──
def _durus_grupla(rows, anahtar):
    """rows → [{'ad','dk','adet'}] (süreye göre azalan)."""
    out = {}
    for r in rows:
        k = str(r.get(anahtar) or '—').strip() or '—'
        t = out.get(k, [0.0, 0])
        t[0] += r['dk'] or 0
        t[1] += 1
        out[k] = t
    return sorted([{'ad': k, 'dk': round(v[0], 1), 'adet': v[1]} for k, v in out.items()],
                  key=lambda x: -x['dk'])


@app.route('/api/durus_analiz', methods=['GET'])
@panel_gerekli(izin='durus-analizi')
def durus_analiz_api():
    """Dönem duruş analizi: Pareto (sebep), hat / operatör / gün kırılımı, en uzunlar.
    ?tarih_bas&tarih_bit&bolum&lokasyon&hat&tip=planli|plansiz
    Duruş VARDİYAYA bağlıdır: hat = vardiyanın hattı (robot_no), bölüm/lokasyon da
    vardiyadan gelir — duruş kaydında bu alanlar yok."""
    bas = (request.args.get('tarih_bas') or date.today().isoformat()).strip()
    bit = (request.args.get('tarih_bit') or bas).strip()
    bolum = (request.args.get('bolum') or '').strip()
    lokasyon = (request.args.get('lokasyon') or '').strip().upper()
    hat = (request.args.get('hat') or '').strip()
    tip = (request.args.get('tip') or '').strip()
    kosul, par = '', [bas, bit]
    if bolum:
        kosul += " AND COALESCE(v.bolum,'kaynak')=?"
        par.append(bolum)
    if lokasyon:
        kosul += " AND COALESCE(v.lokasyon,'TK2')=?"
        par.append(lokasyon)
    if hat:
        kosul += " AND v.robot_no=?"
        par.append(hat)
    sql = ("SELECT d.durus_sebebi sebep, COALESCE(d.aciklama,'') aciklama, "
           "       COALESCE(d.sure_dk,0) dk, COALESCE(d.durus_tipi,'plansiz') tip, "
           "       COALESCE(d.baslangic_saati,'') saat, v.id vid, v.tarih, "
           "       COALESCE(v.robot_no,'') hat, COALESCE(v.operator_adi,'') operator, "
           "       COALESCE(v.bolum,'kaynak') bolum, COALESCE(v.lokasyon,'TK2') lokasyon "
           "FROM duruslar d JOIN vardiyalar v ON v.id = d.vardiya_id "
           "WHERE v.tarih BETWEEN ? AND ?" + kosul)
    if tip in _DURUS_TIP:
        sql += " AND COALESCE(d.durus_tipi,'plansiz')=?"
    conn = get_db()
    rows = [dict(r) for r in conn.execute(sql, par + ([tip] if tip in _DURUS_TIP else [])).fetchall()]
    for r in rows:
        r['sebep'] = (str(r['sebep'] or '').strip() or 'Sebep girilmemiş')
    toplam = sum(r['dk'] for r in rows)
    planli = sum(r['dk'] for r in rows if r['tip'] == 'planli')
    # Sebep bazlı PARETO: süre sırası + kümülatif pay ("kaybın %80'i hangi sebepler?")
    sebep_tip = {}
    for r in rows:                      # bir sebebin tipi karışıksa plansız ağır basar
        if r['sebep'] not in sebep_tip or r['tip'] == 'plansiz':
            sebep_tip[r['sebep']] = r['tip']
    sebepler, kum = [], 0.0
    for x in _durus_grupla(rows, 'sebep'):
        kum += x['dk']
        sebepler.append({'sebep': x['ad'], 'dk': x['dk'], 'adet': x['adet'],
                         'tip': sebep_tip.get(x['ad'], 'plansiz'),
                         'ort_dk': round(x['dk'] / x['adet'], 1) if x['adet'] else 0,
                         'pay': round(100 * x['dk'] / toplam, 1) if toplam else 0,
                         'kumulatif': round(100 * kum / toplam, 1) if toplam else 0})
    vardiya_sayisi = conn.execute(
        "SELECT COUNT(*) n FROM vardiyalar v WHERE v.tarih BETWEEN ? AND ?" + kosul, par).fetchone()['n']
    en_uzun = sorted(rows, key=lambda r: -r['dk'])[:20]
    return jsonify({
        'donem': {'bas': bas, 'bit': bit, 'bolum': bolum, 'lokasyon': lokasyon, 'hat': hat, 'tip': tip},
        'ozet': {'toplam_dk': round(toplam, 1), 'planli_dk': round(planli, 1),
                 'plansiz_dk': round(toplam - planli, 1), 'kayit': len(rows),
                 'vardiya': vardiya_sayisi, 'duruslu_vardiya': len({r['vid'] for r in rows}),
                 'vardiya_basi_dk': round(toplam / vardiya_sayisi, 1) if vardiya_sayisi else 0,
                 'ort_dk': round(toplam / len(rows), 1) if rows else 0,
                 'sebepsiz_adet': sum(1 for r in rows if r['sebep'] == 'Sebep girilmemiş')},
        'sebepler': sebepler,
        'hatlar': _durus_grupla(rows, 'hat'),
        'operatorler': _durus_grupla(rows, 'operator'),
        'bolumler': _durus_grupla(rows, 'bolum'),
        'gunler': sorted(_durus_grupla(rows, 'tarih'), key=lambda x: x['ad']),
        'en_uzun': [{'tarih': r['tarih'], 'hat': r['hat'], 'operator': r['operator'],
                     'sebep': r['sebep'], 'dk': r['dk'], 'tip': r['tip'],
                     'aciklama': r['aciklama'], 'saat': r['saat'],
                     'bolum': r['bolum'], 'lokasyon': r['lokasyon']} for r in en_uzun],
    })


@app.route('/api/durus_sebepleri', methods=['GET'])
def durus_sebepleri_api():
    """Bölüme göre duruş sebeplerini Excel'den okuyup döner.

    ?bolum=kaynak → [{'sebep': 'Robot Prog. Çalışması', 'tip': 'planli'}, ...]

    Excel sayfaları: data/uretim_verileri.xlsx
      - Robotik Kaynak Duruş Listesi
      - Montaj Duruş Listesi
      - Metal Enjeksiyon Duruş Listesi

    Cache-Control: no-store → Excel'de yapılan değişiklikler anında yansır.
    """
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f"Geçersiz bölüm: {bolum}"}), 400
    sebepler = _durus_sebep_listesi(bolum, lokasyon)   # Excel + kod + panel tanımları
    # BOŞ LİSTENİN SEBEBİNİ SÖYLE (2026-08-18). Eskiden boş dönerdi ve operatör
    # mobili sessizce 6 maddelik yedek listeye düşerdi: operatörler "duruşlarımız
    # azaldı" diyene kadar kimse fark etmiyor, o arada duruşlar YANLIŞ/GENEL
    # sebeplerle kaydediliyordu. Artık neden boş olduğu API'de görünür.
    # YEDEKTEN OKUNDU MU? Liste DOLU gelse bile ana dosya bozuksa bunu söyle —
    # sessiz kurtarma, kimsenin fark etmediği eski bir listeyle çalışmak demek.
    uyari = ''
    try:
        import import_excel as _ie2
        _yol2 = _ie2.TK1_EXCEL_YOL if (lokasyon or 'TK2').upper() == 'TK1' else _ie2.tk2_excel_yolu()
        _ytar = (_ie2.SON_OKUMA_YEDEKTEN or {}).get(_yol2)
        if _ytar:
            uyari = (f'ANA EXCEL BOZUK — liste {_ytar} tarihli son bilinen iyi '
                     f'kopyadan okundu. Dosyayı yenileyin: {_yol2}')
    except Exception:
        pass
    if not sebepler:
        try:
            import import_excel as _ie
            _yol = _ie.TK1_EXCEL_YOL if (lokasyon or 'TK2').upper() == 'TK1' else _ie.tk2_excel_yolu()
            if not os.path.exists(_yol):
                uyari = f'Excel dosyası BULUNAMADI: {_yol}'
            else:
                try:
                    import openpyxl as _op, io as _bio
                    # Tanı da BELLEKTEN okur — bozuk dosyayı KİLİTLEMESİN
                    # (bu kod her istekte çalışıyor).
                    with open(_yol, "rb") as _f2:
                        _ham = _f2.read()
                    _wb = _op.load_workbook(_bio.BytesIO(_ham), data_only=True, read_only=True)
                    _sayfa = (_ie.TK1_SAYFA['durus'] if (lokasyon or 'TK2').upper() == 'TK1'
                              else _ie.BOLUM_DURUS_SAYFA.get(bolum, ''))
                    if _sayfa and _sayfa not in _wb.sheetnames:
                        uyari = (f'"{_sayfa}" sayfası dosyada yok. Mevcut sayfalar: '
                                 + ', '.join(_wb.sheetnames[:12]))
                    else:
                        uyari = f'"{_sayfa}" sayfası var ama okunabilir satır yok (liste boş?)'
                    _wb.close()
                except Exception as _e2:
                    uyari = (f'Excel AÇILAMADI ({type(_e2).__name__}: {_e2}) — '
                             f'dosya sunucuda AÇIK/kilitli veya bozuk olabilir')
        except Exception as _e:
            uyari = f'tanı yapılamadı: {_e}'
        print(f'[durus_sebepleri] {bolum}/{lokasyon} BOŞ — {uyari}')
    resp = jsonify({'bolum': bolum, 'lokasyon': lokasyon, 'sebepler': sebepler,
                    'uyari': uyari})
    resp.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    return resp, 200
