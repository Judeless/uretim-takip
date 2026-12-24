# -*- coding: utf-8 -*-
"""Referans listesi, süreler, Ana Veri, Excel yükleme."""
import os
import traceback
from datetime import date, datetime

import kurulum as KUR
from flask import g, jsonify, request, send_file
from import_excel import export_referans_cycle_times, import_data, import_tk1, import_tum
from tel_proses import tel_adim_etiketi, tel_hat_adimi

from forge.cekirdek import app, get_db, panel_gerekli, yazma_yetkisi
from forge.hatlar import (
    BOLUM_AD, GECERLI_BOLUMLER, GIZLI_HATLAR, HAT_MAKINELERI, kayit_hatti, kayit_makine_ad,
    kayit_makine_etiketi, sabit_hat_adi)
from forge.kapilar import _gelistirme_kopyasi
from forge.sayac import KALIP_GOZ_UST


# ─────────────────────────────────────────────────────────────
# REFERANS & ROBOT API
# ─────────────────────────────────────────────────────────────

@app.route('/api/referanslar', methods=['GET'])
def referans_listesi():
    """Referans autocomplete listesi. ?bolum= ile filtrelenebilir.
    Kaynak için kaynak_suresi_sn ve soktak_suresi_sn alanlarını da döner."""
    q = request.args.get('q', '')
    bolum = request.args.get('bolum', '')
    lokasyon = request.args.get('lokasyon', '')
    conn = get_db()
    base = ("SELECT referans_kodu, aciklama, hedef_cycle_time_sn, kaynak_suresi_sn, soktak_suresi_sn, "
            "sure_teyit, sure_teyit_tarihi, COALESCE(bukum_operasyon,1) AS bukum_operasyon, "
            "COALESCE(paket_adedi,1) AS paket_adedi, "
            "COALESCE(kalip_goz,1) AS kalip_goz, "
            "COALESCE(depo_kodu,'') AS depo_kodu, "
            "COALESCE(karsi_depo_kodu,'') AS karsi_depo_kodu "
            "FROM referans_listesi")
    sql = base + " WHERE REPLACE(referans_kodu, ' ', '') LIKE REPLACE(?, ' ', '')"
    params = [f'%{q}%']
    if bolum:
        sql += " AND bolum = ?"
        params.append(bolum)
    if lokasyon:
        sql += " AND COALESCE(lokasyon, 'TK2') = ?"
        params.append(lokasyon)
    sql += " ORDER BY referans_kodu"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/referanslar', methods=['POST'])
@panel_gerekli(izin='referanslar')
def referans_ekle():
    """Yeni referans tanımla veya güncelle (bolum opsiyonel — varsayılan 'kaynak').
    Cycle time tanımlandığında Excel'in ilgili bölüm sayfası otomatik
    güncellenir (data/uretim_verileri.xlsx).
    """
    data = request.get_json()
    ref = data.get('referans_kodu', '').strip()
    if not ref:
        return jsonify({'hata': 'referans_kodu zorunludur'}), 400

    ct = float(data.get('hedef_cycle_time_sn', 0))
    desc = data.get('aciklama', '')
    bolum = (data.get('bolum') or 'kaynak').strip()
    if bolum not in GECERLI_BOLUMLER:
        bolum = 'kaynak'
    lokasyon = (data.get('lokasyon') or request.args.get('lokasyon') or 'TK2').strip() or 'TK2'

    conn = get_db()
    _acik_n = 0
    try:
        # BÖLÜM+LOKASYONA KAPALI UPSERT: aynı (referans_kodu, bolum, lokasyon) varsa GÜNCELLE,
        # yoksa EKLE. (INSERT OR REPLACE kullanılmıyor → sure_teyit/kaynak/söktak gibi diğer
        # kolonlar korunur; diğer fabrikanın/bölümün aynı kodlu satırına ASLA dokunulmaz —
        # aynı kod birden fazla bölümde farklı cycle ile yaşayabilir.)
        mevcut = conn.execute(
            "SELECT id FROM referans_listesi "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
            (ref, bolum, lokasyon)
        ).fetchone()
        # AS400 depo kodları — GÖNDERİLMEDİYSE DOKUNULMAZ (None), gönderildiyse
        # (boş string dahil) yazılır. Kod alanı serbest metin değil ERP kodu:
        # büyük harfe çevrilip boşluklar atılır, 5 karakterle sınırlanır (ekran alanı).
        def _depo(x):
            if x is None:
                return None
            return str(x).strip().upper().replace(' ', '')[:5]
        d_kod = _depo(data.get('depo_kodu'))
        k_kod = _depo(data.get('karsi_depo_kodu'))
        # KALIP GÖZ SAYISI — yalnız metal; GÖNDERİLMEDİYSE DOKUNULMAZ (None).
        goz = None
        if bolum == 'metal' and data.get('kalip_goz') not in (None, ''):
            try:
                goz = max(1, min(KALIP_GOZ_UST, int(data.get('kalip_goz'))))
            except (TypeError, ValueError):
                goz = None

        if mevcut:
            conn.execute(
                "UPDATE referans_listesi SET aciklama=?, hedef_cycle_time_sn=?, "
                "depo_kodu=COALESCE(?, depo_kodu), "
                "karsi_depo_kodu=COALESCE(?, karsi_depo_kodu), "
                "kalip_goz=COALESCE(?, kalip_goz) WHERE id=?",
                (desc, ct, d_kod, k_kod, goz, mevcut['id'])
            )
        else:
            conn.execute(
                "INSERT INTO referans_listesi (referans_kodu, aciklama, hedef_cycle_time_sn, "
                "bolum, lokasyon, depo_kodu, karsi_depo_kodu, kalip_goz) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ref, desc, ct, bolum, lokasyon, d_kod or '', k_kod or '', goz or 1)
            )

        # AÇIK SAYAÇ KAYITLARINA HEMEN UYGULA (2026-09-14): göz sayısı düzeltilince
        # o referansın o an otomatik sayan metal kayıtları da yeni çarpanla sayar
        # (sayaç her senkronda ham baskıdan yeniden hesaplar → kayıt baştan ×göz olur;
        # kalıp zaten o gözlüydü, yanlış olan tanımdı). KAPANMIŞ / elle girilmiş
        # kayıtlara dokunulmaz — geçmiş adetler kendiliğinden değişmez.
        if goz is not None:
            _acik_n = conn.execute(
                "UPDATE uretim_kayitlari SET paket_adedi=? "
                "WHERE sayac_otomatik=1 "
                "AND UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                "                   AND COALESCE(bolum,'kaynak')='metal')",
                (goz, ref, lokasyon)).rowcount

        # Geriye dönük: aynı referansın geçmiş üretim kayıtlarının cycle'ını güncelle —
        # AMA sadece bu lokasyonun + bu bölümün vardiyalarına ait olanları
        # (diğer fabrikayı/bölümü ezme — aynı kodun bölüm başına cycle'ı farklı olabilir).
        if ct > 0:
            conn.execute(
                "UPDATE uretim_kayitlari SET cycle_time_sn = ? "
                "WHERE UPPER(REPLACE(referans_kodu, ' ', '')) = UPPER(REPLACE(?, ' ', '')) "
                "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? AND COALESCE(bolum,'kaynak')=?)",
                (ct, ref, lokasyon, bolum)
            )

        conn.commit()
    except Exception as e:
        conn.close()
        return jsonify({'hata': str(e)}), 400
    conn.close()

    # Excel auto-sync: SADECE TK2 (uretim_verileri.xlsx). TK1 referansları cycle time
    # kullanmaz ve ayrı Excel'dedir → TK1'de export atlanır (TK1 verisi TK2 dosyasına sızmaz).
    # zorla_ekle: Ana Veri'de panelden bilerek açılan referans süresiz de olsa listeye girer
    # (girmezse sonraki Ana Veri yüklemesi onu "listede yok" diye silerdi).
    try:
        export_referans_cycle_times(bolum=bolum, lokasyon=lokasyon, zorla_ekle={ref})
    except Exception as e:
        print(f'[referans_ekle] Excel auto-sync hatası ({bolum}/{lokasyon}): {e}')

    return jsonify({'basarili': True, 'acik_kayit': _acik_n}), 201


# ── Referans KODU değiştirme (rename) — TÜM ilgili tablolarda ──
# Referans kodu 11 tablo.kolonda serbest string (FK yok); rename her yeri günceller.
# as400_teyit_log (audit) DOKUNULMAZ.
_REFERANS_KOD_TABLOLARI = [
    ('referans_listesi', 'referans_kodu'), ('uretim_kayitlari', 'referans_kodu'),
    ('referans_takip', 'referans_kodu'), ('referans_robot_uyumu', 'referans_kodu'),
    ('robot_programlari', 'referans_kodu'), ('robot_programlari_eski', 'referans_kodu'),
    ('robot_is_atamalari', 'referans_kodu'), ('fikstur_adresleri', 'referans_kodu'),
    ('fikstur_raf', 'referans_kodu'), ('test_sonuclari', 'referans_kodu'),
    ('test_sonuclari', 'referans_norm'),
]


def _guvenli_kod_replace(s, eski, yeni):
    """s içindeki 'eski' kodunu 'yeni' ile değiştirir AMA 'eski' daha büyük bir
    kodun parçasıysa (öncesi/sonrası alfasayısal veya - / ) o eşleşmeyi KORUR.
    Örn: eski='10.300.4081' → '10.300.4081W' DOKUNULMAZ (W devam), ama
    '10.300.4081 1. op' değişir (boşluk sınırı). Op etiketi hep korunur."""
    if not s or eski not in s:
        return s
    out = []
    i = 0
    n = len(eski)
    while True:
        j = s.find(eski, i)
        if j < 0:
            out.append(s[i:])
            break
        son = j + n
        onceki = s[j - 1] if j > 0 else ''
        sonraki = s[son] if son < len(s) else ''
        # DIKKAT: `sonraki in '-/'` KULLANMA — bos string ('' in '-/') True doner,
        # string SONUNDA biten tam eslesmeler asla degistirilemezdi (2026-07-22 bug).
        if onceki.isalnum() or sonraki.isalnum() or sonraki in ('-', '/'):
            out.append(s[i:son])          # daha büyük kodun parçası → dokunma
        else:
            out.append(s[i:j])
            out.append(yeni)
        i = son
    return ''.join(out)


def _referans_kodu_rename(conn, eski, yeni, uygula):
    """Tüm ilgili tablolarda kodu değiştirir. uygula=False → sadece önizleme (say + örnek).
    MASTER BİRLEŞTİRME (2026-07-20, 4081 dersi): referans_listesi'nde yeni kod aynı
    bölüm+lokasyonda ZATEN varsa (yazım hatası → doğru koda düzeltme senaryosu),
    hatalı master satırı SİLİNİR, hedef kayıt korunur (süreleri elle taşınabilir).
    Döner: (ozet {tablo.kolon: adet}, ornekler [{tablo, eski, yeni}])."""
    eski = (eski or '').strip()
    yeni = (yeni or '').strip()
    ozet = {}
    ornekler = []
    for t, k in _REFERANS_KOD_TABLOLARI:
        try:
            rows = conn.execute(f"SELECT rowid, {k} FROM {t} WHERE {k} LIKE ?", (f'%{eski}%',)).fetchall()
        except Exception:
            continue   # tablo yoksa atla
        say = 0
        for r in rows:
            rid, deger = r[0], r[1]
            yd = _guvenli_kod_replace(deger, eski, yeni)
            if yd != deger:
                if t == 'referans_listesi':
                    cakisan = conn.execute(
                        "SELECT rowid FROM referans_listesi WHERE rowid != ? "
                        "AND UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                        "AND COALESCE(bolum,'kaynak')=(SELECT COALESCE(bolum,'kaynak') FROM referans_listesi WHERE rowid=?) "
                        "AND COALESCE(lokasyon,'TK2')=(SELECT COALESCE(lokasyon,'TK2') FROM referans_listesi WHERE rowid=?)",
                        (rid, yd, rid, rid)).fetchone()
                    if cakisan:
                        say += 1
                        if len(ornekler) < 15:
                            ornekler.append({'tablo': t, 'eski': deger, 'yeni': yd + ' (BİRLEŞTİRME: hedef kayıt zaten var, hatalı tanım silinir)'})
                        if uygula:
                            conn.execute("DELETE FROM referans_listesi WHERE rowid=?", (rid,))
                        continue
                say += 1
                if len(ornekler) < 15:
                    ornekler.append({'tablo': t, 'eski': deger, 'yeni': yd})
                if uygula:
                    conn.execute(f"UPDATE {t} SET {k}=? WHERE rowid=?", (yd, rid))
        if say:
            ozet[f'{t}.{k}'] = say
    return ozet, ornekler


@app.route('/api/referans/kod_degistir', methods=['POST'])
@panel_gerekli(izin='referanslar')
def referans_kod_degistir():
    """Bir referans kodunu TÜM ilgili tablolarda değiştirir (rename).
    Body: {eski, yeni, onizleme?:bool}. onizleme=true → uygulamadan say+örnek döndürür."""
    data = request.get_json(silent=True) or {}
    eski = (data.get('eski') or '').strip()
    yeni = (data.get('yeni') or '').strip()
    onizleme = bool(data.get('onizleme'))
    if not eski or not yeni:
        return jsonify({'hata': 'eski ve yeni kod zorunlu'}), 400
    if eski == yeni:
        return jsonify({'hata': 'eski ve yeni kod aynı'}), 400
    conn = get_db()
    try:
        ozet, ornekler = _referans_kodu_rename(conn, eski, yeni, uygula=not onizleme)
        if onizleme:
            return jsonify({'onizleme': True, 'eski': eski, 'yeni': yeni,
                            'toplam': sum(ozet.values()), 'ozet': ozet, 'ornekler': ornekler})
        conn.commit()
        # Ana Veri'deki kod da aynı kuralla değişir (yoksa sonraki yüklemede eski kod geri
        # gelir, yenisi "listede yok" diye silinirdi)
        excel_uyari = None
        try:
            from import_excel import ana_veri_kod_degistir
            excel_uyari = ana_veri_kod_degistir(lambda s: _guvenli_kod_replace(s, eski, yeni))
        except Exception as e:
            excel_uyari = str(e)
        if excel_uyari:
            print(f'[kod_degistir] Ana Veri sync hatası: {excel_uyari}')
        return jsonify({'basarili': True, 'eski': eski, 'yeni': yeni,
                        'toplam': sum(ozet.values()), 'ozet': ozet, 'excel_uyari': excel_uyari})
    except Exception as e:
        conn.rollback()
        msg = str(e)
        if 'UNIQUE' in msg.upper():
            return jsonify({'hata': f'Hedef kod aynı bölüm/lokasyonda zaten var: {msg}'}), 409
        return jsonify({'hata': msg}), 400


@app.route('/api/referanslar/eksik', methods=['GET'])
def referans_eksik_listesi():
    """Süresi tanımlanmamış (0 veya NULL) referansları getirir. ?bolum= ve ?lokasyon= ile filtrelenebilir."""
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    conn = get_db()
    c = conn.cursor()
    sql = ("SELECT referans_kodu FROM referans_listesi "
           "WHERE (hedef_cycle_time_sn IS NULL OR hedef_cycle_time_sn = 0)")
    params = []
    if bolum:
        sql += " AND COALESCE(bolum, 'kaynak') = ?"
        params.append(bolum)
    if lokasyon:
        sql += " AND COALESCE(lokasyon, 'TK2') = ?"
        params.append(lokasyon)
    sql += " ORDER BY referans_kodu"
    rows = c.execute(sql, params).fetchall()
    conn.close()
    return jsonify([r['referans_kodu'] for r in rows])


@app.route('/api/referanslar/indir_excel', methods=['GET'])
@panel_gerekli(izin='referanslar')
def referans_excel_indir():
    """Bölümün referanslarını SÜRELERİYLE birlikte .xlsx olarak İNDİRİR.

    Amaç (kullanıcı 2026-08-04): mevcut referansları planlama bölümüyle paylaşmak.
    'Excel'e Yaz'dan FARKI: o, sunucudaki kaynak dosyayı (data/uretim_verileri.xlsx)
    günceller; bu ise tarayıcıya indirilen BAĞIMSIZ bir dosya üretir — paylaşmak
    için kaynak dosyaya dokunmak gerekmez.

    SÜRESİ TANIMSIZ OLANLAR LİSTEYE GİRMEZ (hedef_cycle_time_sn <= 0): planlama
    süresiz satırla hesap yapamaz; boş süre gönderilirse 0 sanılıp yanlış kapasite
    çıkarılır. Kaç satırın bu yüzden atlandığı dosyanın altında yazar ki eksik
    olduğu görünsün.

    Query: ?bolum=kaynak&lokasyon=TK2
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    import io as _io

    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper()
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400

    conn = get_db()
    satirlar = conn.execute(
        "SELECT referans_kodu, COALESCE(aciklama,'') aciklama, "
        "       COALESCE(hedef_cycle_time_sn,0) ct, "
        "       COALESCE(kaynak_suresi_sn,0) ks, COALESCE(soktak_suresi_sn,0) ss, "
        "       COALESCE(sure_teyit,0) teyit, COALESCE(sure_teyit_tarihi,'') teyit_tarih "
        "FROM referans_listesi "
        "WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? "
        "ORDER BY referans_kodu", (bolum, lokasyon)).fetchall()
    dolu = [r for r in satirlar if (r['ct'] or 0) > 0]
    atlanan = len(satirlar) - len(dolu)

    wb = Workbook()
    ws = wb.active
    ws.title = (BOLUM_AD.get(bolum, bolum))[:31]      # Excel sayfa adı en fazla 31 karakter
    # Kaynak bölümünde süre kaynak+söktak olarak ayrışır — planlama ikisini de ister.
    kaynak_mi = (bolum == 'kaynak')
    basliklar = ['Referans Kodu', 'Açıklama', 'Cycle Time (sn)']
    if kaynak_mi:
        basliklar += ['Kaynak Süresi (sn)', 'Söktak Süresi (sn)']
    basliklar += ['Süre Teyitli', 'Teyit Tarihi']
    ws.append(basliklar)
    _bas_font = Font(bold=True, color='FFFFFF')
    _bas_dolgu = PatternFill('solid', fgColor='6D28D9')
    for h in ws[1]:
        h.font, h.fill = _bas_font, _bas_dolgu
        h.alignment = Alignment(horizontal='center', vertical='center')
    for r in dolu:
        satir = [r['referans_kodu'], r['aciklama'], round(float(r['ct']), 1)]
        if kaynak_mi:
            satir += [round(float(r['ks']), 1), round(float(r['ss']), 1)]
        satir += ['Evet' if r['teyit'] else 'Hayır', r['teyit_tarih']]
        ws.append(satir)
    # Kolon genişlikleri: içeriğe göre (planlama dosyayı açar açmaz okusun)
    for i, _b in enumerate(basliklar, start=1):
        en = max([len(str(_b))] + [len(str(c.value or '')) for c in ws[chr(64 + i)]][:400])
        ws.column_dimensions[chr(64 + i)].width = min(max(en + 3, 12), 45)
    ws.freeze_panes = 'A2'
    # Atlananları dosyanın SONUNA not düş — "liste eksik mi?" sorusu doğsun
    if atlanan:
        ws.append([])
        ws.append([f'NOT: süresi tanımlı olmadığı için {atlanan} referans bu listeye '
                   f'alınmadı (toplam {len(satirlar)} referans var).'])
        ws.cell(row=ws.max_row, column=1).font = Font(italic=True, color='9D174D')

    bellek = _io.BytesIO()
    wb.save(bellek)
    bellek.seek(0)
    _ad = f"referanslar_{bolum}_{lokasyon}_{date.today().isoformat()}.xlsx"
    return send_file(bellek, as_attachment=True, download_name=_ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ── TOPLU SÜRE GİRİŞİ: ŞABLON İNDİR + DOLDURULMUŞ DOSYAYI YÜKLE (kullanıcı 2026-09-16) ──
# "TK1'de süreleri tanımlamaya başlayacağım; toplu girebilmek için mevcut kodları ve
#  süreleri Excel'e kaydedip, doldurup geri yüklemem gerekiyor."
# FARKI: /indir_excel süresi TANIMSIZ olanları dosyaya KOYMAZ (planlama paylaşımı için) —
# doldurulacak şablon tam da onlara lazım. TK1'in kendi Excel'i tek kolondur ve
# 'Excel'e Yaz' TK1'de kapalıdır; bu yüzden yükleme sunucudaki dosyaya DEĞİL,
# tarayıcıdan gelen dosyaya bakar (multipart) — sunucudaki Excel'e dokunulmaz.
_SURE_SUTUN = {
    'kod': ('referans kodu', 'referans', 'kod', 'kodu', 'ürün kodu', 'urun kodu', 'parça kodu', 'parca kodu'),
    'ct': ('cycle time (sn)', 'cycle time', 'cycle', 'süre (sn)', 'sure (sn)', 'süre', 'sure', 'hedef cycle time (sn)'),
    'ks': ('kaynak süresi (sn)', 'kaynak suresi (sn)', 'kaynak süresi', 'kaynak suresi'),
    'ss': ('söktak süresi (sn)', 'soktak süresi (sn)', 'soktak suresi (sn)', 'söktak süresi', 'soktak suresi'),
    'goz': ('kalıp göz', 'kalip goz', 'kalıp göz sayısı', 'kalip goz sayisi', 'göz', 'goz'),
}
_SURE_UST = 100000.0        # saçma değer koruması (yanlış kolon / tarih hücresi)


def _sure_basliklar(bolum):
    b = ['Referans Kodu', 'Açıklama', 'Cycle Time (sn)']
    if bolum == 'kaynak':
        b += ['Kaynak Süresi (sn)', 'Söktak Süresi (sn)']
    if bolum == 'metal':
        b += ['Kalıp Göz']
    return b


def _sure_sayi(v):
    """Hücre → (deger, hata). Boş = (None, None) 'dokunma'."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, None
    try:
        f = float(str(v).strip().replace(',', '.'))
    except (TypeError, ValueError):
        return None, f'sayı değil: {str(v)[:20]}'
    if f < 0 or f > _SURE_UST:
        return None, f'geçersiz değer: {f:g}'
    return f, None


# ── HAT / MAKİNE CYCLE SÜRESİ (kullanıcı 2026-09-16) ────────────────────────
# "TK1 tel hattı özelinde makinelere süre tanımlamak nasıl fikir — yeni ürünler de
#  eklense, kapama hattında işlem görüyorsa süresi 102 sn olacak."
# Süre ürüne değil MAKİNEYE ait: referansın kendi süresi yoksa OEE hattın süresini
# kullanır (oee.hesapla_oee). Böylece yeni referansta süre tanımı gerekmez.
def _hat_cycle_satirlari(conn, lokasyon, bolum):
    return {(int(r['istasyon'] or 0), str(r['hat'] or '')): r for r in conn.execute(
        "SELECT * FROM hat_cycle_time WHERE COALESCE(lokasyon,'TK2')=? AND bolum=?",
        (lokasyon, bolum)).fetchall()}


@app.route('/api/hat_cycle', methods=['GET'])
def hat_cycle_listesi():
    """Bölümün hat/makine süreleri + kullanım özeti.
    ?bolum=tel&lokasyon=TK1 → {'etiket','sabit_hat','hatlar':[{istasyon,ad,adim,cycle_time_sn}],
                               'bolum_geneli', 'vardiya_hatlari':[{hat,cycle_time_sn}]}"""
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    bolum = (request.args.get('bolum') or '').strip()
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    conn = get_db()
    kayitli = _hat_cycle_satirlari(conn, lokasyon, bolum)
    sh = sabit_hat_adi(lokasyon, bolum)
    hatlar = []
    if sh:
        for i, ad in enumerate(HAT_MAKINELERI.get(sh, [])):
            if ad in GIZLI_HATLAR:
                continue
            r = kayitli.get((i + 1, ''))
            hatlar.append({'istasyon': i + 1, 'ad': ad, 'adim': (tel_hat_adimi(ad) or '') if bolum == 'tel' else '',
                           'cycle_time_sn': float(r['cycle_time_sn']) if r else 0})
    # Hattı VARDİYADA seçilen bölümler: kayıtlı satırlar (serbest liste; hat adı = robot_no)
    vardiya_hatlari = [{'hat': h, 'cycle_time_sn': float(r['cycle_time_sn'])}
                       for (i, h), r in sorted(kayitli.items()) if not i and h]
    genel = kayitli.get((0, ''))
    return jsonify({'bolum': bolum, 'lokasyon': lokasyon, 'sabit_hat': sh,
                    'etiket': kayit_makine_etiketi(lokasyon, bolum) or 'Hat',
                    'hatlar': hatlar, 'vardiya_hatlari': vardiya_hatlari,
                    'bolum_geneli': float(genel['cycle_time_sn']) if genel else 0})


@app.route('/api/hat_cycle', methods=['POST'])
@panel_gerekli(izin='referanslar')
def hat_cycle_kaydet():
    """Hat/makine sürelerini yazar. Body: {bolum, lokasyon, kayitlar:[{istasyon|hat, cycle_time_sn}]}
    cycle_time_sn 0 → tanım SİLİNİR (o hat için hat süresi kullanılmaz)."""
    d = request.get_json(silent=True) or {}
    bolum = (d.get('bolum') or '').strip()
    lokasyon = (d.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    kayitlar = d.get('kayitlar')
    if not isinstance(kayitlar, list) or not kayitlar:
        return jsonify({'hata': 'kayitlar listesi boş'}), 400
    kim = g.panel_ku['kullanici_adi']
    conn = get_db()
    yazilan, silinen = 0, 0
    for k in kayitlar[:400]:
        try:
            ist = int(k.get('istasyon') or 0)
        except (TypeError, ValueError):
            ist = 0
        hat = str(k.get('hat') or '').strip()[:60]
        if ist and hat:
            hat = ''                      # istasyon verildiyse hat alanı kullanılmaz
        try:
            ct = float(str(k.get('cycle_time_sn') if k.get('cycle_time_sn') not in (None, '') else 0).replace(',', '.'))
        except (TypeError, ValueError):
            return jsonify({'hata': f'Geçersiz süre: {k.get("cycle_time_sn")!r}'}), 400
        if ct < 0 or ct > 100000:
            return jsonify({'hata': f'Geçersiz süre: {ct:g}'}), 400
        if ct > 0:
            conn.execute(
                "INSERT INTO hat_cycle_time (lokasyon, bolum, istasyon, hat, cycle_time_sn, guncelleyen) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(lokasyon, bolum, istasyon, hat) DO UPDATE SET "
                "cycle_time_sn=excluded.cycle_time_sn, guncelleyen=excluded.guncelleyen, "
                "updated_at=datetime('now','localtime')",
                (lokasyon, bolum, ist, hat, ct, kim))
            yazilan += 1
        else:
            silinen += conn.execute(
                "DELETE FROM hat_cycle_time WHERE COALESCE(lokasyon,'TK2')=? AND bolum=? AND istasyon=? AND hat=?",
                (lokasyon, bolum, ist, hat)).rowcount
    conn.commit()
    mesaj = f'{yazilan} hat süresi kaydedildi'
    if silinen:
        mesaj += f', {silinen} tanım silindi'
    return jsonify({'basarili': True, 'mesaj': mesaj, 'yazilan': yazilan, 'silinen': silinen})


# ══ TOPLU REFERANS ŞABLONU (kullanıcı 2026-10-26, Aspanda) ══════════════════════
# "Her bölümü ayrı bir sayfa yap; Aspanda toplu güncellemek isterse o şablon üzerinden
# ilerlesin." Biçim toplu_sablon.py'de (tek seferlik dönüştürme betikleriyle ORTAK).
# Yükleme önce ÖNİZLEME döner, onay=1 ile uygulanır; yeni kod = yeni referans, boş hücre
# = dokunma, hiçbir referans silinmez.
def _toplu_bolum_adlari(lokasyon):
    adlar = dict(BOLUM_AD)
    adlar.update(KUR.yukle().get('bolum_adlari') or {})
    bl = KUR.bolumler()
    if bl is None:                       # Cofle: bu tesiste referansı olan bölümler
        var = {r[0] for r in get_db().execute(
            "SELECT DISTINCT COALESCE(bolum,'kaynak') FROM referans_listesi WHERE COALESCE(lokasyon,'TK2')=?",
            (lokasyon,))}
        bl = [b for b in GECERLI_BOLUMLER if b in var]
    return {b: adlar.get(b, b) for b in bl if b not in KUR.FAALIYET_BOLUMLERI}


_TOPLU_SQL = ("SELECT id, referans_kodu, COALESCE(aciklama,'') aciklama, COALESCE(hedef_cycle_time_sn,0) ct, "
              "COALESCE(kalip_goz,1) goz, COALESCE(kaynak_suresi_sn,0) ks, COALESCE(soktak_suresi_sn,0) ss "
              "FROM referans_listesi WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? "
              "ORDER BY referans_kodu")


@app.route('/api/referanslar/toplu_sablon', methods=['GET'])
@panel_gerekli(izin='referanslar')
def referans_toplu_sablon():
    import io as _io
    import toplu_sablon as TS
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    adlar = _toplu_bolum_adlari(lokasyon)
    conn = get_db()
    veri = {b: [{'kod': r['referans_kodu'], 'aciklama': r['aciklama'], 'ct': r['ct'], 'goz': r['goz'],
                 'ks': r['ks'], 'ss': r['ss']} for r in conn.execute(_TOPLU_SQL, (b, lokasyon))]
            for b in adlar}
    ham = TS.yaz(veri, adlar, f"{KUR.marka()['ad']} · {lokasyon} · {date.today().strftime('%d.%m.%Y')}")
    return send_file(_io.BytesIO(ham), as_attachment=True,
                     download_name=f'referans_sablonu_{lokasyon}_{date.today().isoformat()}.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/referanslar/toplu_yukle', methods=['POST'])
@panel_gerekli(izin='referanslar')
def referans_toplu_yukle():
    """multipart 'dosya'. onay=1 YOKSA önizleme (hiçbir şey yazılmaz).
    sil=isleme,montaj → o bölümlerde DOSYADA OLMAYAN referanslar silinir (kullanıcı 2026-10-27:
    Aspanda'nın yanlış gruplanmış CNC / montaj kodları). Önizleme her bölüm için dosyada olmayan
    sayısını verir; seçim panelde bölüm bölüm yapılır. Üretim kaydı olan referans SİLİNMEZ."""
    import toplu_sablon as TS
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    onay = (request.args.get('onay') or request.form.get('onay') or '') == '1'
    sil_bolum = {x.strip() for x in (request.args.get('sil') or request.form.get('sil') or '').split(',') if x.strip()}
    f = request.files.get('dosya')
    if not f or not (f.filename or '').lower().endswith(('.xlsx', '.xlsm')):
        return jsonify({'hata': 'Yalnız .xlsx dosyası yükleyin'}), 400
    adlar = _toplu_bolum_adlari(lokasyon)
    try:
        veri, hatali, tanimsiz = TS.oku(f, adlar)
    except Exception as e:
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    if not veri:
        return jsonify({'hata': 'Dosyada bölüm sayfası bulunamadı — sayfa adları: '
                                + ', '.join(adlar.values())}), 400
    conn = get_db()
    ozet, uyarilar = [], []
    for bolum, satirlar in veri.items():
        mevcut = {TS.kod_norm(r['referans_kodu']): r for r in conn.execute(_TOPLU_SQL, (bolum, lokasyon))}
        d = {'bolum': bolum, 'ad': adlar[bolum], 'yeni': 0, 'degisen': 0, 'ayni': 0,
             'ornek_yeni': [], 'ornek_degisen': [], 'mevcut': len(mevcut)}
        gorulen, bos_dolum = set(), {}
        for s_ in satirlar:
            n = TS.kod_norm(s_['kod'])
            if n in gorulen:
                hatali.append({'sayfa': adlar[bolum], 'satir': s_['satir'], 'kod': s_['kod'],
                               'sebep': 'aynı sayfada tekrar eden kod'})
                continue
            gorulen.add(n)
            r = mevcut.get(n)
            goz = max(1, min(KALIP_GOZ_UST, int(s_['goz']))) if s_['goz'] is not None else None
            ct = s_['ct']
            if bolum in TS.GOZLU and s_['baski'] is not None:
                # Baskı süresi yalnız DEĞİŞTİYSE (ya da göz değiştiyse) esas: şablon baskıyı bir ondalığa
                # yuvarlı yazar (9,56 × 4 = 38,2) — dokunulmamış satır sahte değişiklik saymasın; yalnız
                # 'Parça Başı Süre' değiştirildiyse o kullanılır.
                _g = goz or (int(r['goz'] or 1) if r else 1)
                _baski_ayni = r is not None and abs(s_['baski'] - float(r['ct']) * int(r['goz'] or 1)) <= 0.051
                _goz_ayni = goz is None or (r is not None and goz == int(r['goz'] or 1))
                if ct is None or not (_baski_ayni and _goz_ayni):
                    ct = round(s_['baski'] / _g, 4)
            if bolum == 'kaynak' and ct is None and (s_['ks'] is not None or s_['ss'] is not None):
                ct = round((s_['ks'] if s_['ks'] is not None else (float(r['ks']) if r else 0.0)) +
                           (s_['ss'] if s_['ss'] is not None else (float(r['ss']) if r else 0.0)), 2)
            yeni = {}
            if ct is not None:
                yeni['hedef_cycle_time_sn'] = ct
            if s_['aciklama'] is not None:
                yeni['aciklama'] = s_['aciklama'][:200]
            if bolum in TS.GOZLU and goz is not None:
                yeni['kalip_goz'] = goz
            if bolum == 'kaynak':
                if s_['ks'] is not None:
                    yeni['kaynak_suresi_sn'] = s_['ks']
                if s_['ss'] is not None:
                    yeni['soktak_suresi_sn'] = s_['ss']
            if r is None:
                d['yeni'] += 1
                if len(d['ornek_yeni']) < 12:
                    d['ornek_yeni'].append({'kod': s_['kod'], 'sure': ct})
                if onay:
                    conn.execute(
                        "INSERT INTO referans_listesi (referans_kodu, aciklama, hedef_cycle_time_sn, bolum, "
                        "lokasyon, kalip_goz, kaynak_suresi_sn, soktak_suresi_sn) VALUES (?,?,?,?,?,?,?,?)",
                        (s_['kod'].strip(), yeni.get('aciklama', ''), yeni.get('hedef_cycle_time_sn', 0),
                         bolum, lokasyon, yeni.get('kalip_goz', 1), yeni.get('kaynak_suresi_sn', 0),
                         yeni.get('soktak_suresi_sn', 0)))
                continue
            eski = {'hedef_cycle_time_sn': float(r['ct']), 'aciklama': r['aciklama'], 'kalip_goz': int(r['goz'] or 1),
                    'kaynak_suresi_sn': float(r['ks']), 'soktak_suresi_sn': float(r['ss'])}
            fark = {}
            for k, v in yeni.items():
                if k == 'aciklama':
                    if (eski[k] or '').strip() != v:
                        fark[k] = v
                elif abs(float(eski[k] or 0) - float(v)) > 0.001:
                    fark[k] = v
            if not fark:
                d['ayni'] += 1
                continue
            d['degisen'] += 1
            if len(d['ornek_degisen']) < 12:
                d['ornek_degisen'].append({'kod': r['referans_kodu'],
                                           'alanlar': {k: [eski[k], v] for k, v in fark.items()}})
            if not eski['hedef_cycle_time_sn'] and fark.get('hedef_cycle_time_sn'):
                _v = round(float(fark['hedef_cycle_time_sn']), 2)
                bos_dolum[_v] = bos_dolum.get(_v, 0) + 1
            if onay:
                conn.execute(f"UPDATE referans_listesi SET {', '.join(k + '=?' for k in fark)} WHERE id=?",
                             list(fark.values()) + [r['id']])
                # Geçmiş üretim kayıtlarının cycle'ı — sure_yukle / tek referans kaydıyla AYNI kural
                if fark.get('hedef_cycle_time_sn', 0) > 0:
                    conn.execute(
                        "UPDATE uretim_kayitlari SET cycle_time_sn=? "
                        "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                        "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                        "                   AND COALESCE(bolum,'kaynak')=?)",
                        (fark['hedef_cycle_time_sn'], r['referans_kodu'], lokasyon, bolum))
                if 'kalip_goz' in fark and bolum == 'metal':
                    conn.execute(
                        "UPDATE uretim_kayitlari SET paket_adedi=? WHERE sayac_otomatik=1 "
                        "AND UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                        "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                        "                   AND COALESCE(bolum,'kaynak')='metal')",
                        (fark['kalip_goz'], r['referans_kodu'], lokasyon))
        for _v, _n in sorted(bos_dolum.items(), key=lambda x: -x[1]):
            if _n >= _ANA_VERI_TOPLU_DOLUM_ESIK:      # 2026-10-26 Hızlı Doldurma dersi
                uyarilar.append(f"{adlar[bolum]}: süresi BOŞ olan {_n} referansa AYNI süre ({_v:g} sn) "
                                "yazılacak — Excel'de otomatik doldurma / sürükleme olabilir.")
        # DOSYADA OLMAYANLAR — bölüm seçilirse silinir; boş sayfa bir bölümü silemez
        olmayan, korunan = [], []
        if gorulen:
            for n_, r in mevcut.items():
                if n_ in gorulen:
                    continue
                if conn.execute(
                        "SELECT 1 FROM uretim_kayitlari k JOIN vardiyalar v ON v.id=k.vardiya_id "
                        "WHERE UPPER(REPLACE(k.referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                        "AND COALESCE(v.lokasyon,'TK2')=? AND COALESCE(v.bolum,'kaynak')=? LIMIT 1",
                        (r['referans_kodu'], lokasyon, bolum)).fetchone():
                    korunan.append(r['referans_kodu'])
                else:
                    olmayan.append(r)
        d['dosyada_olmayan'] = len(olmayan)
        d['ornek_olmayan'] = [r['referans_kodu'] for r in olmayan[:15]]
        d['uretimi_olan'] = len(korunan)
        d['sil'] = bolum in sil_bolum
        if d['sil'] and onay:
            for r in olmayan:
                conn.execute("DELETE FROM referans_listesi WHERE id=?", (r['id'],))
        if d['sil'] and len(mevcut) and len(olmayan) > len(mevcut) * 0.5:
            uyarilar.append(f"{adlar[bolum]}: mevcut {len(mevcut)} referansın {len(olmayan)} tanesi SİLİNECEK — "
                            "dosyanın o bölüm için eksiksiz olduğundan emin olun.")
        ozet.append(d)
    if onay:
        conn.commit()
        try:                             # Cofle TK2: Ana Veri dosyası da veritabanıyla eşitlensin
            from import_excel import ana_veri_aktif
            if lokasyon == 'TK2' and ana_veri_aktif():
                export_referans_cycle_times()
        except Exception as e:
            print(f'[toplu_yukle] Ana Veri eşitlenemedi: {e}')
    return jsonify({'onay': onay, 'bolumler': ozet, 'uyarilar': uyarilar, 'tanimsiz_sayfa': tanimsiz,
                    'hatali': hatali[:60], 'hatali_sayi': len(hatali),
                    'toplam': {'yeni': sum(d['yeni'] for d in ozet), 'degisen': sum(d['degisen'] for d in ozet),
                               'silinecek': sum(d['dosyada_olmayan'] for d in ozet if d['sil'])}})


@app.route('/api/referanslar/sure_sablonu', methods=['GET'])
@panel_gerekli(izin='referanslar')
def referans_sure_sablonu():
    """Bölüm+lokasyonun TÜM referansları (süresi BOŞ olanlar dahil) — doldurup
    /api/referanslar/sure_yukle ile geri yüklemek için. Süresi olmayanlar ÜSTTE."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    import io as _io
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    conn = get_db()
    satirlar = conn.execute(
        "SELECT referans_kodu, COALESCE(aciklama,'') aciklama, COALESCE(hedef_cycle_time_sn,0) ct, "
        "       COALESCE(kaynak_suresi_sn,0) ks, COALESCE(soktak_suresi_sn,0) ss, COALESCE(kalip_goz,1) goz "
        "FROM referans_listesi WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? "
        "ORDER BY CASE WHEN COALESCE(hedef_cycle_time_sn,0) > 0 THEN 1 ELSE 0 END, referans_kodu",
        (bolum, lokasyon)).fetchall()
    basliklar = _sure_basliklar(bolum)
    wb = Workbook()
    ws = wb.active
    ws.title = (BOLUM_AD.get(bolum, bolum))[:31]
    ws.append(basliklar)
    for h in ws[1]:
        h.font, h.fill = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='6D28D9')
        h.alignment = Alignment(horizontal='center', vertical='center')
    _bos = Font(color='B45309', bold=True)
    for r in satirlar:
        satir = [r['referans_kodu'], r['aciklama'], (round(float(r['ct']), 2) or None)]
        if bolum == 'kaynak':
            satir += [round(float(r['ks']), 2) or None, round(float(r['ss']), 2) or None]
        if bolum == 'metal':
            satir += [int(r['goz'] or 1)]
        ws.append(satir)
        if not (r['ct'] or 0) > 0:
            ws.cell(row=ws.max_row, column=1).font = _bos      # süresi girilecek satır
    for i, _b in enumerate(basliklar, start=1):
        en = max([len(str(_b))] + [len(str(c.value or '')) for c in ws[chr(64 + i)]][:600])
        ws.column_dimensions[chr(64 + i)].width = min(max(en + 3, 12), 45)
    ws.freeze_panes = 'A2'
    yg = wb.create_sheet('Nasıl doldurulur')
    for sat in [
        ['Bu dosya Cofle Forge tarafından üretildi — doldurup panelden geri yükleyin.'],
        [f'Bölüm: {BOLUM_AD.get(bolum, bolum)}   Tesis: {lokasyon}   Tarih: {date.today().isoformat()}'],
        [''],
        ['1) İlk sayfada "Cycle Time (sn)" sütununu doldurun. Kodu ve başlık satırını DEĞİŞTİRMEYİN.'],
        ['2) Boş bıraktığınız satır değişmez — dosyayı parça parça doldurup birden çok kez yükleyebilirsiniz.'],
        ['3) Panel → Referanslar → "⬆️ Süreleri Yükle" ile bu dosyayı seçin.'],
        ['4) Tanımadığı kodlar rapor edilir; yeni referans OLUŞTURULMAZ, hiçbir satır silinmez.'],
        ['5) Süre PARÇA BAŞINA girilir. Metalde kalıp çok gözlüyse "Kalıp Göz" sütununu da doldurun.'],
        [''],
        [f'Süresi girilecek (boş) referans sayısı: {sum(1 for r in satirlar if not (r["ct"] or 0) > 0)} / {len(satirlar)}'],
    ]:
        yg.append(sat)
    yg.column_dimensions['A'].width = 105
    yg['A1'].font = Font(bold=True)
    bellek = _io.BytesIO()
    wb.save(bellek)
    bellek.seek(0)
    ad = f"sure_sablonu_{bolum}_{lokasyon}_{date.today().isoformat()}.xlsx"
    return send_file(bellek, as_attachment=True, download_name=ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/referanslar/sure_yukle', methods=['POST'])
@panel_gerekli(izin='referanslar')
def referans_sure_yukle():
    """Doldurulmuş şablonu (multipart 'dosya') okur ve süreleri TOPLU günceller.
    Eşleşme: referans kodu (büyük harf + boşluksuz) + bölüm + lokasyon.
    Boş hücre = dokunma. Yeni referans AÇMAZ, satır SİLMEZ. Süre girilince o
    bölüm+lokasyonun geçmiş üretim kayıtlarının cycle'ı da güncellenir (tek
    referans kaydıyla aynı kural)."""
    from openpyxl import load_workbook
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    f = request.files.get('dosya')
    if not f or not (f.filename or '').lower().endswith(('.xlsx', '.xlsm')):
        return jsonify({'hata': 'Yalnız .xlsx dosyası yükleyin'}), 400
    try:
        wb = load_workbook(f, data_only=True, read_only=True)
    except Exception as e:
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    ws = wb.worksheets[0]
    satir_iter = ws.iter_rows(values_only=True)
    try:
        basliklar = [str(x or '').strip().lower() for x in next(satir_iter)]
    except StopIteration:
        return jsonify({'hata': 'Dosya boş'}), 400
    kolon = {}
    for ad, adaylar in _SURE_SUTUN.items():
        for i, b in enumerate(basliklar):
            if b in adaylar:
                kolon[ad] = i
                break
    if 'kod' not in kolon or 'ct' not in kolon:
        return jsonify({'hata': "Başlık satırı bulunamadı — 'Referans Kodu' ve 'Cycle Time (sn)' "
                                "sütunları şart (şablonu indirip doldurun)"}), 400
    conn = get_db()
    mevcut = {}
    for r in conn.execute("SELECT id, referans_kodu, COALESCE(hedef_cycle_time_sn,0) ct, "
                          "COALESCE(kaynak_suresi_sn,0) ks, COALESCE(soktak_suresi_sn,0) ss, "
                          "COALESCE(kalip_goz,1) goz FROM referans_listesi "
                          "WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
                          (bolum, lokasyon)).fetchall():
        mevcut[_kayit_ref_norm(r['referans_kodu'])] = r
    guncel, ayni, bulunamayan, hatali, goz_kayit = 0, 0, [], [], 0
    for no, satir in enumerate(satir_iter, start=2):
        if satir is None:
            continue
        kod = str(satir[kolon['kod']] or '').strip() if kolon['kod'] < len(satir) else ''
        if not kod:
            continue
        al = lambda ad: (satir[kolon[ad]] if (ad in kolon and kolon[ad] < len(satir)) else None)
        ct, e1 = _sure_sayi(al('ct'))
        ks, e2 = _sure_sayi(al('ks'))
        ss, e3 = _sure_sayi(al('ss'))
        goz, e4 = _sure_sayi(al('goz'))
        hata = e1 or e2 or e3 or e4
        if hata:
            hatali.append({'satir': no, 'kod': kod, 'sebep': hata})
            continue
        r = mevcut.get(_kayit_ref_norm(kod))
        if not r:
            bulunamayan.append(kod)
            continue
        yeni = {}
        if ct is not None and abs(float(r['ct']) - ct) > 0.001:
            yeni['hedef_cycle_time_sn'] = ct
        if bolum == 'kaynak':
            if ks is not None and abs(float(r['ks']) - ks) > 0.001:
                yeni['kaynak_suresi_sn'] = ks
            if ss is not None and abs(float(r['ss']) - ss) > 0.001:
                yeni['soktak_suresi_sn'] = ss
        if bolum == 'metal' and goz is not None:
            g = max(1, min(KALIP_GOZ_UST, int(goz)))
            if int(r['goz'] or 1) != g:
                yeni['kalip_goz'] = g
        if not yeni:
            ayni += 1
            continue
        conn.execute(f"UPDATE referans_listesi SET {', '.join(k + '=?' for k in yeni)} WHERE id=?",
                     list(yeni.values()) + [r['id']])
        # Geçmiş üretim kayıtlarının cycle'ı (yalnız bu bölüm+lokasyon) — /api/referanslar ile aynı kural
        if 'hedef_cycle_time_sn' in yeni and yeni['hedef_cycle_time_sn'] > 0:
            conn.execute(
                "UPDATE uretim_kayitlari SET cycle_time_sn=? "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                "                   AND COALESCE(bolum,'kaynak')=?)",
                (yeni['hedef_cycle_time_sn'], kod, lokasyon, bolum))
        # Açık otomatik sayaç kayıtları göz çarpanı (metal) — /api/referanslar ile aynı
        if 'kalip_goz' in yeni:
            goz_kayit += conn.execute(
                "UPDATE uretim_kayitlari SET paket_adedi=? WHERE sayac_otomatik=1 "
                "AND UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                "                   AND COALESCE(bolum,'kaynak')='metal')",
                (yeni['kalip_goz'], kod, lokasyon)).rowcount
        guncel += 1
    conn.commit()
    # Ana Veri (tek liste) varsa yeni süreler oraya da yazılır — eski bölüm sayfalarına
    # bu uç bilerek dokunmuyordu; Ana Veri'de ise liste ile veritabanı ayrışmamalı.
    excel_uyari = None
    if guncel and lokasyon == 'TK2':
        try:
            from import_excel import ana_veri_aktif
            if ana_veri_aktif():
                _s = export_referans_cycle_times(bolum=bolum, lokasyon=lokasyon)
                if not _s.get('basarili'):
                    excel_uyari = _s.get('hata')
        except Exception as e:
            excel_uyari = str(e)
    kalan = conn.execute("SELECT COUNT(*) FROM referans_listesi WHERE COALESCE(bolum,'kaynak')=? "
                         "AND COALESCE(lokasyon,'TK2')=? AND COALESCE(hedef_cycle_time_sn,0) <= 0",
                         (bolum, lokasyon)).fetchone()[0]
    mesaj = f'{guncel} referans güncellendi'
    if ayni:
        mesaj += f', {ayni} satır zaten aynıydı'
    if bulunamayan:
        mesaj += f', {len(bulunamayan)} kod listede yok'
    if hatali:
        mesaj += f', {len(hatali)} satır hatalı'
    return jsonify({'basarili': True, 'mesaj': mesaj, 'guncellenen': guncel, 'degismeyen': ayni,
                    'bulunamayan': bulunamayan[:100], 'bulunamayan_sayi': len(bulunamayan),
                    'hatali': hatali[:100], 'hatali_sayi': len(hatali),
                    'suresiz_kalan': kalan, 'sayac_kayit': goz_kayit,
                    'bolum': bolum, 'lokasyon': lokasyon, 'excel_uyari': excel_uyari})


def _kayit_ref_norm(s):
    """Referans süzgeci için normalize: büyük harf + boşluksuz ('94.pbl 83' = '94.PBL83').
    Panel (kyRefNorm) aynı kuralı uygular — ekran ile Excel aynı kümeyi versin."""
    return ''.join(str(s or '').split()).upper()


def kayit_grubu(bolum, robot_no, istasyon):
    """Üretim kaydının GRUP etiketi — Kayıtlar sayfasındaki kırılım ve Excel için.

    Kullanıcı 2026-08-25: "tk1'de tel üretimi kısmında kapama makineleri
    üretimlerini bir arada gruplanmış şekilde görelim ve dilersek filtre ile
    sadece kapama bölümünün üretim verilerini excel ile indirebilelim."

    TEL'de grup = PROSES ADIMI ('Kapama 5' → 'Kapama'): 12 kapama presi tek
    başlıkta toplanır, kullanıcı "kapama ne üretti" sorusunu tek bakışta görür.
    Diğer bölümlerde grup = MAKİNE (pres/plastik/lazer'de makine üretim
    kaydındadır); makinesiz bölümlerde (kaynak/montaj) vardiyanın hattı.
    """
    if bolum == 'tel':
        adim = tel_adim_etiketi(kayit_hatti(robot_no, istasyon))
        if adim:
            return adim
    return kayit_makine_ad(robot_no, istasyon) or str(robot_no or '').strip() or '—'


@app.route('/api/kayitlar/uretim_excel', methods=['GET'])
@panel_gerekli(izin='kayitlar')
def kayitlar_uretim_excel():
    """Kayıtlar sayfasındaki üretim listesini .xlsx olarak indirir.

    Query: ?tarih_bas&tarih_bit&bolum&lokasyon&robot&grup
    'grup' verilirse YALNIZ o grup (tel'de proses adımı, diğerlerinde makine)
    dışa aktarılır — ekrandaki filtre ile birebir aynı küme iner.

    İki sayfa: 'Üretim' (satır satır, grup sütunlu) + 'Özet' (grup × gün).
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    import io as _io

    # ÇOKLU (2026-08-25): 'bolum' virgüllü liste olabilir; 'makine'/'grup' de
    # çoğul karşılıklarıyla ('makineler'/'gruplar') gelebilir. Tekil biçimler
    # KORUNDU — eski bağlantılar ve dış çağrılar bozulmasın.
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper()
    bolumler = [b.strip() for b in bolum.split(',') if b.strip()] or ['kaynak']
    gecersiz = [b for b in bolumler if b not in GECERLI_BOLUMLER]
    if gecersiz:
        return jsonify({'hata': f'Geçersiz bölüm: {", ".join(gecersiz)}'}), 400
    bugun = date.today().isoformat()
    t_bas = (request.args.get('tarih_bas') or bugun).strip()
    t_bit = (request.args.get('tarih_bit') or bugun).strip()
    robot = (request.args.get('robot') or '').strip()
    # 'makine' = ekrandaki makine/masa filtresi (2026-08-25). 'robot' vardiyanın
    # hattına bakar; hattı üretim kaydında seçilen bölümlerde o değer sabit
    # olduğundan süzmez — ekranla aynı küme insin diye ayrı parametre.
    # ÇOĞUL BİÇİM: ekranda birden fazla makine/adım seçilebiliyor. Virgülle
    # ayrılır; tekil 'grup'/'makine' de kabul edilir (eski bağlantılar).
    def _csv(*adlar):
        out = []
        for a in adlar:
            for p in (request.args.get(a) or '').split(','):
                p = p.strip()
                if p and p not in out:
                    out.append(p)
        return out

    grup_f = _csv('gruplar', 'grup')
    makine_f = _csv('makineler', 'makine')
    # REFERANS SÜZGECİ (kullanıcı 2026-09-08): panele referans kodu süzgeci
    # eklendi; Excel ekrandaki kümeyle aynı insin (parça eşleşme, boşluk/harf duyarsız).
    referans_f = _kayit_ref_norm(request.args.get('referans'))

    def _eslesir(secim, satir_bolum, deger):
        """Seçim boşsa her şey geçer. Seçim 'bolum|ad' biçiminde de olabilir —
        panel bölümlü biçimi gönderir ki iki bölümde aynı adlı makine varsa
        biri diğerinin kayıtlarını da indirmesin. Düz ad da kabul edilir."""
        if not secim:
            return True
        for p in secim:
            if '|' in p:
                b, d = p.split('|', 1)
                if b == satir_bolum and d == deger:
                    return True
            elif p == deger:
                return True
        return False

    kosul = ["v.tarih BETWEEN ? AND ?",
             "COALESCE(v.bolum,'kaynak') IN (%s)" % ','.join('?' * len(bolumler)),
             "COALESCE(v.lokasyon,'TK2')=?"]
    parm = [t_bas, t_bit] + bolumler + [lokasyon]
    if robot:
        kosul.append("v.robot_no=?")
        parm.append(robot)

    conn = get_db()
    rows = conn.execute(
        "SELECT v.tarih, v.vardiya_turu, v.robot_no, "
        "       COALESCE(v.bolum,'kaynak') bolum, v.operator_adi, "
        "       COALESCE(u.istasyon,0) istasyon, u.referans_kodu, "
        "       COALESCE(u.ok_adet,0) ok_adet, COALESCE(u.nok_adet,0) nok_adet, "
        "       COALESCE(u.cycle_time_sn,0) ct, COALESCE(u.aciklama,'') aciklama "
        "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id=u.vardiya_id "
        "WHERE " + " AND ".join(kosul) +
        " ORDER BY v.tarih, u.referans_kodu", parm).fetchall()

    satirlar = []
    for r in rows:
        g = kayit_grubu(r['bolum'], r['robot_no'], r['istasyon'])
        if not _eslesir(grup_f, r['bolum'], g):
            continue
        mk = kayit_hatti(r['robot_no'], r['istasyon'])
        if not _eslesir(makine_f, r['bolum'], mk):
            continue
        if referans_f and referans_f not in _kayit_ref_norm(r['referans_kodu']):
            continue
        satirlar.append({
            'tarih': r['tarih'], 'vardiya': r['vardiya_turu'],
            'bolum': BOLUM_AD.get(r['bolum'], r['bolum']), 'grup': g,
            'hat': mk,
            'operator': r['operator_adi'], 'ref': r['referans_kodu'],
            'ok': int(r['ok_adet']), 'nok': int(r['nok_adet']),
            'ct': round(float(r['ct'] or 0), 1), 'aciklama': r['aciklama'],
        })

    wb = Workbook()
    ws = wb.active
    ws.title = 'Üretim'
    basliklar = ['Tarih', 'Vardiya', 'Bölüm', 'Grup', 'Makine / Hat', 'Operatör',
                 'Referans', 'OK', 'NOK', 'CT (sn)', 'Açıklama']
    ws.append(basliklar)
    _bf, _bd = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='6D28D9')
    for h in ws[1]:
        h.font, h.fill = _bf, _bd
        h.alignment = Alignment(horizontal='center', vertical='center')
    for s in satirlar:
        ws.append([s['tarih'], s['vardiya'], s['bolum'], s['grup'], s['hat'],
                   s['operator'], s['ref'], s['ok'], s['nok'], s['ct'], s['aciklama']])
    for i, _b in enumerate(basliklar, start=1):
        en = max([len(str(_b))] + [len(str(c.value or '')) for c in ws[chr(64 + i)]][:500])
        ws.column_dimensions[chr(64 + i)].width = min(max(en + 3, 10), 42)
    ws.freeze_panes = 'A2'

    # ── ÖZET: grup × gün (kullanıcının asıl istediği "bir arada gruplanmış" görünüm)
    # ÇOKLU BÖLÜMDE anahtar 'Bölüm · Grup': 'Kapama' telde proses adımı, başka
    # bölümde makine adı olabilir — tek adla toplansalar iki bölümün üretimi
    # aynı satıra yığılırdı.
    ws2 = wb.create_sheet('Özet')
    _cok_bolum = len({s['bolum'] for s in satirlar}) > 1
    for s in satirlar:
        s['ozet_ad'] = (f"{s['bolum']} · {s['grup']}" if _cok_bolum else s['grup'])
    gunler = sorted({s['tarih'] for s in satirlar})
    gruplar = sorted({s['ozet_ad'] for s in satirlar})
    ws2.append(['Bölüm · Grup' if _cok_bolum else 'Grup'] + gunler
               + ['TOPLAM OK', 'TOPLAM NOK'])
    for h in ws2[1]:
        h.font, h.fill = _bf, _bd
        h.alignment = Alignment(horizontal='center', vertical='center')
    for g in gruplar:
        satir = [g]
        for gun in gunler:
            satir.append(sum(s['ok'] for s in satirlar
                             if s['ozet_ad'] == g and s['tarih'] == gun))
        satir.append(sum(s['ok'] for s in satirlar if s['ozet_ad'] == g))
        satir.append(sum(s['nok'] for s in satirlar if s['ozet_ad'] == g))
        ws2.append(satir)
    if gruplar:
        gt = ['GENEL TOPLAM']
        for gun in gunler:
            gt.append(sum(s['ok'] for s in satirlar if s['tarih'] == gun))
        gt.append(sum(s['ok'] for s in satirlar))
        gt.append(sum(s['nok'] for s in satirlar))
        ws2.append(gt)
        for c in ws2[ws2.max_row]:
            c.font = Font(bold=True)
    ws2.column_dimensions['A'].width = 34
    ws2.freeze_panes = 'B2'

    bellek = _io.BytesIO()
    wb.save(bellek)
    bellek.seek(0)
    # Dosya adı: tek seçimde adı yazılır, çoklu seçimde sayısı — 12 presin adı
    # dosya adına sığmaz ve Windows'ta ad uzunluğu sınırına takılır.
    def _ekle(deger, cogul_ad):
        if not deger:
            return ''
        if len(deger) == 1:
            # 'bolum|ad' geldiyse dosya adına yalnız ad girer: '|' Windows'ta
            # geçersiz karakter, indirme adı bozulurdu.
            ad = deger[0].split('|')[-1]
            return '_' + ad.replace(' ', '_')
        return f'_{len(deger)}{cogul_ad}'

    _ek = _ekle(grup_f, 'adim') + _ekle(makine_f, 'makine')
    # Çoklu bölümde adlar yerine sayı: virgüllü uzun ad hem çirkin hem de
    # bölüm sayısı arttıkça Windows'un dosya adı sınırına yaklaşıyor.
    _bad = bolumler[0] if len(bolumler) == 1 else f'{len(bolumler)}bolum'
    _ad = f"uretim_{lokasyon}_{_bad}{_ek}_{t_bas}_{t_bit}.xlsx"
    return send_file(bellek, as_attachment=True, download_name=_ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route('/api/referanslar/export_excel', methods=['POST'])
@panel_gerekli(izin='referanslar')
def referans_excel_export():
    """Veritabanındaki referans listesini data/uretim_verileri.xlsx'in
    aktif bölüm sayfasına yazar.

    Body: { bolum: 'kaynak' | 'montaj' | 'metal' } — yoksa kaynak.
    """
    # Sayfa adları import_excel.BOLUM_SAYFA'dan (tek kaynak) — yeni bölümler dahil.
    from import_excel import BOLUM_SAYFA as _IE_SAYFA
    BOLUM_SAYFA = {b: v['ref'] for b, v in _IE_SAYFA.items()}
    body = request.get_json(silent=True) or {}
    bolum = body.get('bolum', 'kaynak')
    lokasyon = (body.get('lokasyon') or request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    if bolum not in BOLUM_SAYFA:
        return jsonify({'hata': f"Geçersiz bölüm: {bolum}"}), 400
    # TK1 referansları cycle time kullanmaz ve ayrı dosyadadır (tek kolon) → TK2 Excel'ine yazma
    if lokasyon == 'TK1':
        return jsonify({'basarili': True, 'mesaj': 'TK1 referansları için cycle time Excel aktarımı yok.'}), 200
    # TEK implementasyon: import_excel.export_referans_cycle_times — kaynak sayfasında
    # 4+1 kolon (Kaynak/Söktak/Toplam/Süre Teyit), montaj/metal'de 2 kolon yazar.
    # (Eski yerel kopya kaynak'ta B kolonuna toplam cycle yazıp Kaynak Süresi'ni eziyordu.)
    try:
        sonuc = export_referans_cycle_times(bolum=bolum, lokasyon=lokasyon)
        if not sonuc.get('basarili'):
            return jsonify({'hata': sonuc.get('hata', 'Excel yazılamadı')}), 500
        mesaj = f"{sonuc.get('yazilan', 0)} referans Excel'e yazıldı."
        if sonuc.get('uyari'):
            # Ana dosya bozuktu, yedekten devam edildi — kullanıcı BUNU görmeli
            mesaj += ' ⚠ ' + sonuc['uyari']
        return jsonify({'basarili': True, 'mesaj': mesaj, 'uyari': sonuc.get('uyari', '')})
    except Exception as e:
        return jsonify({'hata': str(e)}), 500


# ── ANA VERİ: TK2 referanslarının tek listesi (kullanıcı 2026-10-05) ─────────
# data/AnaVeri.xlsx sunucuda; panelden indirilip düzenlenip geri yüklenir (RDP ile
# dosya taşımaya gerek kalmasın). Yükleme ÖNCE önizleme döner, onayla uygulanır.
# Ayrıntı: import_excel.py 'ANA VERİ' bölümü.
_ANA_VERI_SILME_UYARI_ORAN = 0.2      # bir bölümün %20'sinden fazlası silinecekse uyar
_ANA_VERI_TOPLU_DOLUM_ESIK = 20       # boş süreli bu kadar referansa aynı değer yazılıyorsa uyar


@app.route('/api/ana_veri/durum', methods=['GET'])
@panel_gerekli(izin='referanslar')
def ana_veri_durum():
    import import_excel as _ie
    if not _ie.ana_veri_aktif():
        return jsonify({'aktif': False})
    st = os.stat(_ie.ANA_VERI_YOL)
    return jsonify({'aktif': True, 'dosya': os.path.basename(_ie.ANA_VERI_YOL),
                    'degisme': datetime.fromtimestamp(st.st_mtime).strftime('%d.%m.%Y %H:%M'),
                    'boyut_kb': round(st.st_size / 1024)})


@app.route('/api/ana_veri/indir', methods=['GET'])
@panel_gerekli(izin='referanslar')
def ana_veri_indir():
    """Ana Veri'nin EN GÜNCEL hâli: önce veritabanındaki süre/teyit/göz değişiklikleri
    dosyaya yazılır, sonra dosya iner."""
    import import_excel as _ie
    import io as _io
    if not _ie.ana_veri_aktif():
        return jsonify({'hata': 'Ana Veri henüz yüklenmedi — önce "Ana Veri Yükle" ile listeyi yükleyin'}), 404
    uyari = ''
    try:
        s = export_referans_cycle_times()
        if not s.get('basarili'):
            uyari = s.get('hata') or ''
    except Exception as e:
        uyari = str(e)
    if uyari:
        print(f'[ana_veri/indir] dosya tazelenemedi, mevcut hâli iniyor: {uyari}')
    # Damga + indirilen hâlin sunucu kopyası → yüklemede üç yönlü karşılaştırma
    # (o arada panelden/operatörden gelen değişiklikler geri alınmaz)
    try:
        veri, _damga = _ie.ana_veri_damgali_indir()
    except Exception as e:
        print(f'[ana_veri/indir] damga yazılamadı, damgasız iniyor: {e}')
        with open(_ie.ANA_VERI_YOL, 'rb') as fh:
            veri = fh.read()
    resp = send_file(_io.BytesIO(veri), as_attachment=True,
                     download_name='AnaVeri-' + datetime.now().strftime('%Y%m%d-%H%M') + '.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    if uyari:
        resp.headers['X-Ana-Veri-Uyari'] = 'tazelenemedi'
    return resp


@app.route('/api/ana_veri/yukle', methods=['POST'])
@panel_gerekli(izin='referanslar')
def ana_veri_yukle():
    """multipart 'dosya' (.xlsx). onay=1 YOKSA önizleme: veritabanında ne ekleneceği /
    değişeceği / SİLİNECEĞİ hesaplanır, hiçbir şey kaydedilmez. onay=1 → dosya
    data/AnaVeri.xlsx olur (öncekisi ana_veri_yedek/'e) ve altı TK2 bölümü uygulanır."""
    import import_excel as _ie
    f = request.files.get('dosya')
    if not f or not (f.filename or '').lower().endswith(('.xlsx', '.xlsm')):
        return jsonify({'hata': 'Yalnız .xlsx dosyası yükleyin'}), 400
    ham = f.read()
    if len(ham) > 30 * 1024 * 1024:
        return jsonify({'hata': 'Dosya çok büyük (30 MB üstü)'}), 400
    try:
        hz = _ie.ana_veri_hazirla(ham)
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    except Exception as e:
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    satirlar, rapor = hz['satirlar'], hz['rapor']
    if not any(satirlar.values()):
        return jsonify({'hata': 'Dosyada bölümü tanınan satır yok — E sütununa Montaj / Kaynak / '
                                'Metal Enjeksiyon / Lazer Kesim / Büküm / İşleme yazın'}), 400
    onay = (request.form.get('onay') or request.args.get('onay') or '') == '1'
    if onay and _gelistirme_kopyasi():
        return jsonify({'hata': 'Bu bir geliştirme kopyası — Ana Veri yalnız canlı sunucuda yüklenir'}), 403
    durus = _ie.ana_veri_durus_farki(hz['kume'], hz['mevcut'])   # uygulamadan ÖNCE (mevcut liste)
    try:
        _kim = (getattr(g, 'panel_ku', None) or {}).get('kullanici_adi', '')
    except Exception:
        _kim = ''
    try:
        sonuc = _ie.ana_veri_uygula(
            satirlar, uygula=onay, kume=hz['kume'], taban=hz['taban'], kullanici=_kim, teller=rapor.get('teller'),
            commit_oncesi=(lambda: _ie.ana_veri_dosya_kaydet(hz['kaydedilecek'])) if onay else None)
    except PermissionError:
        return jsonify({'hata': 'AnaVeri.xlsx sunucuda açık/kilitli — kaydedilemedi, hiçbir şey değişmedi'}), 409
    except Exception as e:
        traceback.print_exc()
        return jsonify({'hata': f'Uygulanamadı, hiçbir şey değişmedi: {e}'}), 500
    if onay:
        # Bu yükleme bir sonrakinin TABANI olur (masaüstündeki dosyayı düzenleyip tekrar
        # yükleme düzeni): yalnız bundan sonra değiştirilen hücreler uygulanacak.
        try:
            _ie.ana_veri_taban_kaydet(hz['damga_kodu'], ham)
        except Exception as e:
            print(f'[ana_veri/yukle] taban kaydedilemedi: {e}')
        # Kaydedilen dosyayı veritabanıyla eşitle: korunan (sonradan açılmış) referanslar
        # eklenir, dokunulmadığı için veritabanında kalan değerler (ör. mobilden değişen
        # büküm op.) dosyaya da yazılır — dosya ile veritabanı yükleme sonrası AYNI olur.
        try:
            _s = export_referans_cycle_times()
            if not _s.get('basarili'):
                print(f"[ana_veri/yukle] dosya veritabanıyla eşitlenemedi: {_s.get('hata')}")
        except Exception as e:
            print(f'[ana_veri/yukle] dosya veritabanıyla eşitlenemedi: {e}')
    detay = sonuc['bolumler']
    bolumler, uyarilar = [], []
    toplam = {'eklenen': 0, 'degisen': 0, 'silinen': 0, 'korunan': 0}
    for b, d in detay.items():
        toplam['korunan'] += d['referanslar_korunan']
        ad = _ie.ANA_VERI_ETIKET[b]
        bolumler.append({'bolum': b, 'ad': ad, 'dosyada': d['dosyada'], 'mevcut': d['mevcut'],
                         'eklenen': d['referanslar_eklenen'], 'degisen': d['referanslar_guncellenen'],
                         'ayni': d['referanslar_ayni'], 'silinen': d['referanslar_silinen'],
                         'korunan': d['referanslar_korunan'],
                         'geri_eklenmeyen': d['referanslar_geri_eklenmeyen'],
                         'ornek_eklenen': d['ornek_eklenen'], 'ornek_degisen': d['ornek_degisen'],
                         'ornek_silinen': d['ornek_silinen'], 'ornek_korunan': d['ornek_korunan'],
                         'uyari': d.get('uyari', '')})
        toplam['eklenen'] += d['referanslar_eklenen']
        toplam['degisen'] += d['referanslar_guncellenen']
        toplam['silinen'] += d['referanslar_silinen']
        if d.get('uyari'):
            uyarilar.append(f'{ad}: {d["uyari"]}')
        if d['mevcut'] and d['referanslar_silinen'] > d['mevcut'] * _ANA_VERI_SILME_UYARI_ORAN:
            uyarilar.append(f'{ad}: mevcut {d["mevcut"]} referansın {d["referanslar_silinen"]} tanesi '
                            f'SİLİNECEK — dosyanın eksik/eski olmadığından emin olun')
        # 2026-10-26: Excel'in otomatik doldurması süresiz 179 montaj referansına 924 yazdı;
        # süre değişince GEÇMİŞ üretim kayıtları da güncellendiği için OEE geriye dönük bozuldu
        for _v, _n in sorted((d.get('bos_dolum') or {}).items(), key=lambda x: -x[1]):
            if _n >= _ANA_VERI_TOPLU_DOLUM_ESIK:
                uyarilar.append(f'{ad}: süresi BOŞ olan {_n} referansa AYNI süre ({_v:g} sn) yazılacak — '
                                "Excel'de otomatik doldurma / sürükleme olabilir. Onaylarsanız bu referansların "
                                f'GEÇMİŞ üretim kayıtlarının süresi de değişir (OEE geriye dönük).')
    if onay:
        try:
            kim = g.panel_ku['kullanici_adi']
        except Exception:
            kim = '?'
        print(f"[ANA VERİ] yüklendi: {kim} — +{toplam['eklenen']} "
              f"~{toplam['degisen']} -{toplam['silinen']}")
    for x in durus:
        if x['cikan']:
            uyarilar.append(f"{x['sayfa']}: {len(x['cikan'])} duruş sebebi listeden ÇIKACAK "
                            f"({', '.join(x['cikan'][:5])}) — operatör ekranında görünmeyecek")
    operatorler = [{'bolum': b, 'ad': _ie.operator_anahtar_etiketi(b), 'eklenen': adlar}
                   for b, adlar in sonuc['operatorler'].items() if adlar]
    uyarilar.extend('Operatörler › ' + u for u in (sonuc.get('operator_uyari') or []))
    _tel = sonuc.get('tel') or {}
    if _tel.get('mevcut') and _tel.get('cikan', 0) > _tel['mevcut'] * _ANA_VERI_SILME_UYARI_ORAN:
        uyarilar.append(f"Teller: mevcut {_tel['mevcut']} telin {_tel['cikan']} tanesi SİLİNECEK — "
                        f"dosyanın 93.* satırlarının eksik/eski olmadığından emin olun")
    try:                                   # fictitious (A0PROD=2) kodlar listede olmamalı (2026-10-13)
        import satis_plani as _SP
        _hay = _SP.hayali_kumesi(get_db())
        if _hay:
            _dosya = ({_ie._norm_kod(x['kod']) for l in satirlar.values() for x in l} |
                      {_ie._norm_kod(x['kod']) for x in rapor['tk2_disi'] + rapor['bolumsuz']})
            _fic = sorted(_dosya & _hay)
            if _fic:
                uyarilar.append(f"AS400'de fictitious (Product.Explos. 2) {len(_fic)} kod Ana Veri'de — listeden "
                                f"çıkarın: {', '.join(_fic[:25])}{' …' if len(_fic) > 25 else ''}")
    except Exception as e:
        print(f'[ana_veri/yukle] fictitious kontrolü yapılamadı: {e}')
    if rapor.get('tel_eski_duzen'):
        uyarilar.append(f"Teller: dosyada {rapor['tel_eski_duzen']} adet 93.* satırı var ama 'TK2 mekanizma teli' / "
                        f"'Zor/Kolay' sütunu yok (eski düzen) — tel listesine dokunulmadı")
    return jsonify({'basarili': True, 'onizleme': not onay, 'sayfa': rapor['sayfa'],
                    'satir': rapor['satir'], 'bolumler': bolumler, 'toplam': toplam,
                    'uyarilar': uyarilar, 'eksik_sayfa': hz['eksik'], 'durus': durus, 'damga': hz['damga'],
                    'operatorler': operatorler, 'robot': sonuc['robot'], 'fikstur': sonuc['fikstur'],
                    'tel': sonuc.get('tel'), 'ncs': sonuc.get('ncs'),
                    'bolumsuz': rapor['bolumsuz'][:60], 'bolumsuz_sayi': len(rapor['bolumsuz']),
                    'tk2_disi': rapor['tk2_disi'][:80], 'tk2_disi_sayi': len(rapor['tk2_disi']),
                    'tekrar': rapor['tekrar'][:40], 'tekrar_sayi': len(rapor['tekrar']),
                    'hatali': rapor['hatali'][:40], 'hatali_sayi': len(rapor['hatali'])})


@app.route('/api/referanslar/<string:kod>', methods=['DELETE'])
@panel_gerekli(izin='referanslar')
def referans_sil(kod):
    """Referansı listeden sil — SADECE aktif lokasyonun satırı (diğer fabrikanın aynı kodlu
    referansına dokunma). lokasyon query/body'den; verilmezse TK2.
    ?bolum= verilirse yalnız o bölümün satırı silinir (aynı kod birden fazla bölümde
    yaşayabilir); verilmezse eski davranış (koddaki tüm TK2 satırları)."""
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    bolum = (request.args.get('bolum') or '').strip()
    conn = get_db()
    try:
        if bolum:
            conn.execute(
                "DELETE FROM referans_listesi WHERE referans_kodu = ? AND COALESCE(bolum,'kaynak') = ? AND COALESCE(lokasyon,'TK2') = ?",
                (kod, bolum, lokasyon)
            )
        else:
            conn.execute(
                "DELETE FROM referans_listesi WHERE referans_kodu = ? AND COALESCE(lokasyon,'TK2') = ?",
                (kod, lokasyon)
            )
        conn.commit()
    except Exception as e:
        conn.close()
        return jsonify({'hata': str(e)}), 400
    conn.close()
    # Ana Veri (tek liste) varsa satır oradan da kalkar — yoksa sonraki yüklemede geri gelir
    excel_uyari = None
    if lokasyon == 'TK2':
        try:
            from import_excel import ana_veri_satir_sil
            excel_uyari = ana_veri_satir_sil(kod, bolum or None)
        except Exception as e:
            excel_uyari = str(e)
        if excel_uyari:
            print(f'[referans_sil] Ana Veri sync hatası ({kod}): {excel_uyari}')
    return jsonify({'basarili': True, 'excel_uyari': excel_uyari}), 200


@app.route('/api/import_excel', methods=['POST'])
@yazma_yetkisi(izin=('referanslar', 'operatorler'))
def excel_import():
    """Excel dosyalarından verileri çeker.
    ?bolum=kaynak|montaj|metal → sadece o bölümün dosyası;
    parametre yoksa: hepsi.
    """
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    # TK1: ayrı Excel + import_tk1 (mirror-sync YOK, TK2 verisini silmez)
    if lokasyon == 'TK1':
        try:
            return jsonify(import_tk1()), 200
        except Exception as e:
            return jsonify({'hata': str(e), 'basarili': False}), 500
    if bolum and bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f"Geçersiz bölüm: {bolum}", 'basarili': False}), 400
    try:
        sonuc = import_data(bolum=bolum)
        # Kaynak bölümü aktarımı ek sayfaları da kapsar: Robot Program Listesi + Fikstür
        # Raf (eski 'Toplu Veri Yönetimi' butonundan taşındı — tek buton, tek akış).
        if sonuc.get('basarili') and (bolum == 'kaynak' or not bolum):
            from import_excel import kaynak_ek_import
            sonuc.update(kaynak_ek_import())
        return jsonify(sonuc), 200
    except Exception as e:
        return jsonify({'hata': str(e), 'basarili': False}), 500


@app.route('/api/veri/import_tum', methods=['POST'])
@yazma_yetkisi(admin=True)
def veri_import_tum():
    """Tüm Excel sayfalarını okuyup DB'yi günceller (tek tıkla import).
    Kapsam: referans + operatör (3 bölüm), robot program, fikstür raf.
    Duruş sebepleri her API isteğinde Excel'den okunur, import gerekmez.
    """
    # TK1: ayrı Excel + import_tk1 (TK2 dosyasını okumaz, TK2 verisini silmez)
    lokasyon = request.args.get('lokasyon')
    try:
        if lokasyon == 'TK1':
            return jsonify(import_tk1()), 200
        sonuc = import_tum()
        return jsonify(sonuc), 200
    except Exception as e:
        return jsonify({'hata': str(e), 'basarili': False}), 500


@app.route('/api/referans/teyit', methods=['PATCH'])
@panel_gerekli(izin='referanslar')
def referans_teyit_guncelle():
    """Bir referansın süre teyidi bayrağını aç/kapat.
    Body: {referans_kodu, sure_teyit: 0|1, lokasyon?} — lokasyon ile o fabrikanın
    satırı hedeflenir (diğer fabrikanın aynı kodlu referansının teyidi değişmez)."""
    data = request.get_json() or {}
    kod = (data.get('referans_kodu') or '').strip()
    teyit = 1 if data.get('sure_teyit') else 0
    lokasyon = (data.get('lokasyon') or request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    # Süre teyidi kaynak bölümüne özgü bir özellik — aynı kod başka bölümde de (lazer/pres)
    # yaşayabildiğinden güncelleme bölümle kapatılır (body'de bolum gelirse o, yoksa kaynak).
    bolum = (data.get('bolum') or 'kaynak').strip()
    if bolum not in GECERLI_BOLUMLER:
        bolum = 'kaynak'
    if not kod:
        return jsonify({'hata': 'referans_kodu zorunlu'}), 400
    conn = get_db()
    try:
        if teyit == 1:
            conn.execute(
                "UPDATE referans_listesi SET sure_teyit=1, sure_teyit_tarihi=datetime('now','localtime') "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
                (kod, bolum, lokasyon)
            )
        else:
            conn.execute(
                "UPDATE referans_listesi SET sure_teyit=0, sure_teyit_tarihi=NULL "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
                (kod, bolum, lokasyon)
            )
        conn.commit()
        ref_row = {'bolum': bolum}
    finally:
        conn.close()
    # Excel auto-sync: teyit bilgisi artık Excel'de 'Süre Teyit' (E) kolonunda tutulur.
    # (Eskiden teyit yalnız DB'ye yazılıyor, kullanıcı Excel'de değişiklik göremiyordu.)
    excel_uyari = None
    if lokasyon != 'TK1' and ref_row:
        try:
            sonuc = export_referans_cycle_times(bolum=ref_row['bolum'], lokasyon=lokasyon)
            if not sonuc.get('basarili'):
                excel_uyari = sonuc.get('hata')
        except Exception as e:
            excel_uyari = str(e)
        if excel_uyari:
            print(f'[referans/teyit] Excel sync hatası: {excel_uyari}')
    return jsonify({'basarili': True, 'referans_kodu': kod, 'sure_teyit': teyit,
                    'excel_uyari': excel_uyari}), 200


def _kolon_var(conn, tablo, kolon):
    """Migration güvenliği — kolon var mı kontrol."""
    try:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({tablo})").fetchall()]
        return kolon in cols
    except Exception:
        return False


@app.route('/api/referans/teyit_ozet', methods=['GET'])
def referans_teyit_ozet():
    """Bölüm bazında teyit özeti: toplam / teyitli / teyitsiz / süresiz sayıları.
    ?lokasyon= ile tesise göre filtrelenir (montaj çağrısında TK1/TK2 karışmasın)."""
    bolum = request.args.get('bolum', 'kaynak')
    lokasyon = request.args.get('lokasyon')
    sql = '''
        SELECT
          COUNT(*) as toplam,
          SUM(CASE WHEN COALESCE(sure_teyit,0)=1 THEN 1 ELSE 0 END) as teyitli,
          SUM(CASE WHEN COALESCE(sure_teyit,0)=0 AND COALESCE(hedef_cycle_time_sn,0)>0 THEN 1 ELSE 0 END) as teyitsiz,
          SUM(CASE WHEN COALESCE(hedef_cycle_time_sn,0)=0 THEN 1 ELSE 0 END) as suresiz
        FROM referans_listesi
        WHERE COALESCE(bolum,'kaynak')=?
    '''
    params = [bolum]
    if lokasyon:
        sql += " AND COALESCE(lokasyon,'TK2')=?"
        params.append(lokasyon)
    conn = get_db()
    rows = conn.execute(sql, params).fetchone()
    conn.close()
    d = dict(rows) if rows else {}
    return jsonify({
        'bolum': bolum,
        'lokasyon': lokasyon or '',
        'toplam': d.get('toplam', 0) or 0,
        'teyitli': d.get('teyitli', 0) or 0,
        'teyitsiz': d.get('teyitsiz', 0) or 0,
        'suresiz': d.get('suresiz', 0) or 0,
    }), 200


@app.route('/api/pair_cycle', methods=['GET'])
def api_pair_cycle():
    """Robot kaynak — iki istasyona atanan referansların gerçek paralel çevrim
    süresini hesaplar.

    Query: ?ist1=10.130.X&ist2=10.130.Y (her ikisi de opsiyonel)

    Mantık: max(K1, S2) + max(K2, S1)
      K1=İst1 kaynak süresi, S1=İst1 söktak süresi (referans bazlı)
    """
    from oee import pair_cycle_hesapla
    ist1 = (request.args.get('ist1') or '').strip()
    ist2 = (request.args.get('ist2') or '').strip()
    sonuc = pair_cycle_hesapla(ist1 or None, ist2 or None)
    return jsonify(sonuc), 200


@app.route('/api/referans/sureler', methods=['PATCH'])
@yazma_yetkisi(izin='referanslar')
def referans_sureler_guncelle():
    """Bir referansın kaynak ve söktak sürelerini günceller.
    Body: {referans_kodu, kaynak_suresi_sn, soktak_suresi_sn}
    Excel'in 'Kaynak Referans' sayfasını da otomatik günceller.
    """
    data = request.get_json() or {}
    kod = (data.get('referans_kodu') or '').strip()
    if not kod:
        return jsonify({'hata': 'referans_kodu zorunlu'}), 400
    try:
        kaynak = float(data.get('kaynak_suresi_sn', 0) or 0)
        soktak = float(data.get('soktak_suresi_sn', 0) or 0)
    except (ValueError, TypeError):
        return jsonify({'hata': 'kaynak/soktak sayısal olmalı'}), 400
    toplam = round(kaynak + soktak, 2)

    conn = get_db()
    try:
        # Bu endpoint kaynak (TK2) içindir → kaynak bölümü + TK2'ye kapat
        # (aynı kodlu TK1 satırına ya da başka bölümün — lazer/pres — satırına dokunma)
        c = conn.cursor()
        c.execute(
            "UPDATE referans_listesi SET kaynak_suresi_sn=?, soktak_suresi_sn=?, hedef_cycle_time_sn=? "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(bolum,'kaynak')='kaynak' AND COALESCE(lokasyon,'TK2')='TK2'",
            (kaynak, soktak, toplam, kod)
        )
        # Geriye dönük: bu kodla mevcut TK2 KAYNAK üretim kayıtlarındaki cycle_time'ı güncelle
        c.execute(
            "UPDATE uretim_kayitlari SET cycle_time_sn=? "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')='TK2' AND COALESCE(bolum,'kaynak')='kaynak')",
            (toplam, kod)
        )
        conn.commit()
    finally:
        conn.close()

    # Excel'e yaz (Kaynak Referans sayfası — kolon B=kaynak, C=söktak; Ana Veri varsa H/G)
    try:
        from import_excel import EXCEL_YOL, BOLUM_SAYFA, ana_veri_aktif
        import openpyxl, os
        if ana_veri_aktif():
            s = export_referans_cycle_times(bolum='kaynak')
            if not s.get('basarili'):
                print(f"[referans/sureler] Ana Veri sync hatası: {s.get('hata')}")
        elif os.path.exists(EXCEL_YOL):
            wb = openpyxl.load_workbook(EXCEL_YOL)
            sayfa_adi = BOLUM_SAYFA['kaynak']['ref']
            if sayfa_adi in wb.sheetnames:
                ws = wb[sayfa_adi]
                norm_target = kod.upper().replace(' ', '')
                for r in range(2, ws.max_row + 1):
                    cell = ws.cell(row=r, column=1).value
                    if cell and str(cell).upper().replace(' ', '') == norm_target:
                        ws.cell(row=r, column=2, value=kaynak)
                        ws.cell(row=r, column=3, value=soktak)
                        ws.cell(row=r, column=4, value=f'=B{r}+C{r}')
                        break
                wb.save(EXCEL_YOL)
    except Exception as e:
        print(f'[referans/sureler] Excel sync hatası: {e}')

    return jsonify({'basarili': True, 'kaynak': kaynak, 'soktak': soktak, 'toplam': toplam}), 200
