# -*- coding: utf-8 -*-
"""Fikstür, robot uyumu, robot programları, kaynak EOQ."""
import traceback
from datetime import datetime

import kurulum as KUR
from flask import jsonify, render_template, request

from forge.cekirdek import app, get_db, panel_gerekli, yazma_yetkisi
from forge.hatlar import (
    ISLEME_ETIKET, ISLEME_MAKINELERI, KAYNAK_ROBOTLARI, PLASTIK_SABIT_HAT, PRES_SABIT_HAT,
    TEL_SABIT_HAT, TK1_MONTAJ_SABIT_HAT)


# ODS dosyası yolu
FIKSTUR_ODS_YOLU = r'C:\Users\selcu\OneDrive\Masaüstü\KAYNAKHANE FİKSTÜR RAF LİSTESİ.ods'
UYUM_ODS_YOLU = r'C:\Users\selcu\OneDrive\Masaüstü\RAF ve PROGRAM..ods'

def _ods_uyum_oku():
    """ODS dosyasındaki referans-robot uyum bilgilerini döndürür. (ref, robot_no, ist_no) listesi"""
    try:
        from odf.opendocument import load as ods_load
        from odf.table import Table, TableRow, TableCell
        from odf.text import P
        
        doc = ods_load(UYUM_ODS_YOLU)
        sh = doc.spreadsheet.getElementsByType(Table)[0]
        rows = sh.getElementsByType(TableRow)
        
        col_map = {}
        for r_idx in range(1, 15):
            base = 2 + (r_idx - 1) * 2
            col_map[base] = (f'ABB-{r_idx}', 1)
            col_map[base + 1] = (f'ABB-{r_idx}', 2)
            
        kayitlar = []
        for idx, row in enumerate(rows):
            if idx < 2: continue # basliklari atla
            cells = row.getElementsByType(TableCell)
            vals = []
            for c in cells:
                ps = c.getElementsByType(P)
                text = str(ps[0]).strip() if ps else ''
                rep = c.getAttribute('numbercolumnsrepeated')
                cnt = min(int(rep) if rep else 1, 35 - len(vals))
                vals.extend([text] * cnt)
                if len(vals) >= 35: break
            while len(vals) < 35: vals.append('')
            
            ref = vals[0].strip()
            if not ref or len(ref) < 3 or ref == 'ROBOT' or ref == 'İSTASYON': continue
            
            for col_idx, (r_no, ist) in col_map.items():
                if col_idx < len(vals):
                    val = vals[col_idx].strip()
                    if val and len(val) > 0:
                        kayitlar.append((ref, r_no, ist))
        return kayitlar
    except Exception as e:
        print('ODS Uyum Okuma Hatası:', e)
        return []

def _ods_kayitlari_oku():
    """ODS dosyasından tüm fikstür kayıtlarını {referans_kodu: raf_adresi} dict olarak döndürür."""
    try:
        from odf.opendocument import load as ods_load
        from odf.table import Table, TableRow, TableCell
        from odf.text import P

        doc = ods_load(FIKSTUR_ODS_YOLU)
        sh = doc.spreadsheet.getElementsByType(Table)[0]
        rows = sh.getElementsByType(TableRow)
        kayitlar = {}
        for row in rows:
            cells = row.getElementsByType(TableCell)
            vals = []
            for c in cells:
                ps = c.getElementsByType(P)
                text = str(ps[0]).strip() if ps else ''
                rep = c.getAttribute('numbercolumnsrepeated')
                cnt = min(int(rep) if rep else 1, 12 - len(vals))
                vals.extend([text] * cnt)
                if len(vals) >= 12:
                    break
            while len(vals) < 12:
                vals.append('')
            # Her 3 sütun grubunda 0=ref, 1=raf
            skip = {'A RAFI','B RAFI','C RAFI','D RAFI','REFERANS','RAF',''}
            for start in [0, 3, 6, 9]:
                ref = vals[start].strip()
                raf = vals[start + 1].strip() if start + 1 < 12 else ''
                if ref and ref not in skip and len(ref) > 2:
                    kayitlar[ref] = raf
        return kayitlar
    except Exception:
        return {}


def _ods_guncelle(tum_kayitlar):
    """
    tum_kayitlar: list of (referans_kodu, raf_adresi, notlar) tuples
    ODS dosyasını tamamen yeniden yazar.
    """
    try:
        from odf.opendocument import OpenDocumentSpreadsheet
        from odf.table import Table, TableRow, TableCell
        from odf.text import P
        from odf.style import Style, TextProperties, TableColumnProperties

        doc = OpenDocumentSpreadsheet()
        sheet = Table(name='Fikstür Listesi')
        doc.spreadsheet.addElement(sheet)

        # Başlık satırı
        hrow = TableRow()
        sheet.addElement(hrow)
        for baslik in ['Referans Kodu', 'Raf Adresi', 'Notlar']:
            tc = TableCell(valuetype='string')
            tc.addElement(P(text=baslik))
            hrow.addElement(tc)

        # Veri satırları
        for ref, raf, notlar in tum_kayitlar:
            row = TableRow()
            sheet.addElement(row)
            for val in [ref, raf, notlar]:
                tc = TableCell(valuetype='string')
                tc.addElement(P(text=str(val) if val else ''))
                row.addElement(tc)

        doc.save(FIKSTUR_ODS_YOLU)
    except Exception as e:
        print(f'ODS güncelleme hatası: {e}')


@app.route('/api/robotlar', methods=['GET'])
def robot_listesi():
    """Bölüm bazlı robot/hat/makine listesi.
    - kaynak: ABB1..ABB9 (sabit)
    - metal: 300T, 400T, 550T, Şerit Testere (sabit)
    - lazer: tek sabit hat 'Lazer' — makine (Lazer 1..6) vardiyada DEĞİL üretim kaydında
      seçilir (istasyon kolonu 1..6; operatör aynı anda birden fazla makine çalıştırır)
    - pres: tek sabit hat 'Pres Abkant' (2026-07-28) — makine (Abkant 1-3 / Pres 1-5 /
      Hidrolik Pres / Bros) vardiyada DEĞİL üretim kaydında seçilir (istasyon 1..10);
      operatör gün içinde
      makine değiştirebildiği için lazer modeline geçildi. Eski vardiyaların makine
      adları (Abkant 2, Pres...) listede KALIR → dashboard geçmiş filtreleri çalışsın.
    - montaj/isleme: vardiyalardan distinct robot_no — operatörler girdikçe dinamik büyür
    """
    bolum = request.args.get('bolum', 'kaynak')
    lokasyon = request.args.get('lokasyon', 'TK2')
    # KURULUM PROFİLİ: profilde makine listesi varsa o (sabit taban) + bu bölümde
    # geçmişte kullanılmış adlar (eski kayıtlar filtrelerden düşmesin).
    _km = KUR.makineler(bolum)
    if _km:
        rows = get_db().execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'kaynak')=? "
            "AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no", (bolum,)).fetchall()
        return jsonify(_km + [r['robot_no'] for r in rows if r['robot_no'] not in _km])
    # Plastik enjeksiyon (TK1, 2026-07-23): sabit 2 makine + operatörün eklediği ekstralar.
    # TK1 montaj-hat kısayolundan ÖNCE — aksi halde plastik montaj hatlarıyla ezilirdi.
    if bolum == 'plastik':
        # 2026-08-18: makine artık VARDİYADA DEĞİL ÜRETİM KAYDINDA seçilir (pres modeli
        # — kullanıcı: "makine seçimini referansı seçtikten sonra yapalım, abkant gibi").
        # Vardiya hattı tek ve sabit: PLASTIK_SABIT_HAT. Mobil bu listeyi kullanmaz
        # (hat gizli/sabit); dashboard GEÇMİŞ filtreleri kullanır → eski vardiyaların
        # makine adları ('320T', 'Yapistirma' …) listede KALIR.
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'')='plastik' "
            "AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no").fetchall()
        conn.close()
        return jsonify([PLASTIK_SABIT_HAT]
                       + [r['robot_no'] for r in rows if r['robot_no'] != PLASTIK_SABIT_HAT])
    # Tel üretimi (TK1, 2026-08-04): hat = PROSES ADIMI. Operatör vardiyasında
    # hangi adımda çalıştığını seçer; aynı referans gün içinde farklı adımlarda
    # farklı operatörler tarafından kaydedilir (üretim yalnız SON adımda sayılır).
    if bolum == 'tel':
        # 2026-08-18: proses adımı (hat) artık VARDİYADA DEĞİL ÜRETİM KAYDINDA seçilir —
        # bir operatör aynı gün aynı referansın hem kapamasını hem son montajını
        # yapabiliyor. Vardiya hattı tek ve sabit: TEL_SABIT_HAT.
        # Mobil bu listeyi kullanmaz (hat gizli/sabit); dashboard GEÇMİŞ filtreleri
        # kullanır → eski vardiyaların hat adları listede KALIR.
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'')='tel' "
            "AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no").fetchall()
        conn.close()
        return jsonify([TEL_SABIT_HAT]
                       + [r['robot_no'] for r in rows if r['robot_no'] != TEL_SABIT_HAT])
    if lokasyon == 'TK1' and bolum == 'montaj':
        # 2026-08-18: TK1 montajda da hat ÜRETİM KAYDINDA seçilir (operatör gün içinde
        # masa/hat değiştirebiliyor). Vardiya hattı tek ve sabit: TK1_MONTAJ_SABIT_HAT.
        # TK2 montaj DEĞİŞMEDİ — orada hat vardiyada seçilir.
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'')='montaj' "
            "AND COALESCE(lokasyon,'TK2')='TK1' AND robot_no IS NOT NULL AND robot_no != '' "
            "ORDER BY robot_no").fetchall()
        conn.close()
        return jsonify([TK1_MONTAJ_SABIT_HAT]
                       + [r['robot_no'] for r in rows if r['robot_no'] != TK1_MONTAJ_SABIT_HAT])
    if lokasyon == 'TK1':
        # TK1 (yan tesis) sabit hatları — montaj mantığı.
        # 2026-07-31: 7 masaya sayaç modülü takıldı (TK1-M1..TK1-M7). TK2'deki
        # M1..M12 modeli: MASA = hat → operatör masasını seçince otomatik sayaç
        # çalışır. Eski 4 hat adı KALDI (geçmiş vardiyalar + hat bazlı çalışma).
        # Pull / Push-Pull ÇIKARILDI (kullanıcı 2026-08-04): bunlar TEL ÜRÜNÜ adları,
        # montaj hattı değil — telin kendisi 'tel' bölümünde proses adımlarında üretilir.
        # Geçmiş vardiyalar bu isimlerle kayıtlı kalır (TK1_ROBOT_NOLARI'nda duruyorlar).
        return jsonify(['LF-LFP', 'Iveco']
                       + [f'TK1-M{i}' for i in range(1, 8)])
    # İŞLEME (Cofle, 2026-12-02): sabit makine listesi, ad = bakım kodu. secim=1 (mobil
    # vardiya açılışı) → YALNIZ güncel makineler, bakım adıyla etiketli; parametresiz
    # (dashboard filtreleri) → güncel makineler + geçmiş vardiyaların adları ('Tezgah 1').
    if bolum == 'isleme' and KUR.cofle_mi():
        if request.args.get('secim'):
            return jsonify([{'ad': m, 'etiket': ISLEME_ETIKET.get(m, '')} for m in ISLEME_MAKINELERI])
        rows = get_db().execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'')='isleme' "
            "AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no").fetchall()
        return jsonify(ISLEME_MAKINELERI + [r['robot_no'] for r in rows
                                            if r['robot_no'] not in ISLEME_MAKINELERI])
    # Sabit makine tabanı olan bölümler (liste her zaman tam görünür; DISTINCT ekstraları eklenir)
    # pres BURADA DEĞİL: hattı sabit (aşağıda), makineleri üretim kaydında seçilir.
    # plastik BURADA DEĞİL (2026-08-18): pres gibi hattı sabit, makineleri üretim
    # kaydında seçilir — yukarıdaki erken dönüşte karşılanır.
    SABIT_TABAN = {}
    # Dinamik bölümlerde hiç vardiya yokken gösterilecek varsayılan makine/hat adı
    DINAMIK_VARSAYILAN = {'montaj': 'HAT 1', 'isleme': 'Tezgah 1'}
    if bolum == 'metal':
        robotlar = ['300T', '400T', '550T', 'Şerit Testere']
    elif bolum == 'lazer':
        robotlar = ['Lazer']
    elif bolum == 'pres':
        # Sabit hat + GEÇMİŞ vardiyaların makine adları (eski model: makine vardiyadaydı).
        # Mobil bu listeyi kullanmaz (hat gizli/sabit); dashboard geçmiş filtreleri kullanır.
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'')='pres' "
            "AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no").fetchall()
        conn.close()
        robotlar = [PRES_SABIT_HAT] + [r['robot_no'] for r in rows if r['robot_no'] != PRES_SABIT_HAT]
    elif bolum in SABIT_TABAN or bolum in DINAMIK_VARSAYILAN:
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum, 'kaynak') = ? "
            "AND COALESCE(lokasyon, 'TK2') = ? AND robot_no IS NOT NULL AND robot_no != '' ORDER BY robot_no",
            (bolum, lokasyon or 'TK2')
        ).fetchall()
        conn.close()
        kullanilan = [r['robot_no'] for r in rows]
        taban = SABIT_TABAN.get(bolum, [])
        robotlar = taban + [r for r in kullanilan if r not in taban]
        # Hiç kayıt yoksa varsayılanı göster — operatör formundan ilk girişte yenileri otomatik eklenir
        if not robotlar:
            robotlar = [DINAMIK_VARSAYILAN[bolum]]
    else:
        # kaynak — sabit liste + o bölümde GEÇMİŞTE kullanılmış adlar (eski kayıtlar
        # filtrelerden düşmesin). Sabit liste app.KAYNAK_ROBOTLARI'dır: punta kaynak
        # gibi yeni makineler tek yerden eklenir.
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT robot_no FROM vardiyalar WHERE COALESCE(bolum,'kaynak')='kaynak' "
            "AND COALESCE(lokasyon,'TK2')=? AND robot_no IS NOT NULL AND robot_no != '' "
            "ORDER BY robot_no", (lokasyon or 'TK2',)
        ).fetchall()
        conn.close()
        robotlar = KAYNAK_ROBOTLARI + [r['robot_no'] for r in rows
                                       if r['robot_no'] not in KAYNAK_ROBOTLARI]
    return jsonify(robotlar)


# ─────────────────────────────────────────────────────────────
# EOQ (AS400 sipariş miktarı) — kullanıcı 2026-08-19
# AS400 07/10/01 "SITUAZIONE ARTICOLO" ekranında her ürün için tanımlı EOQ var
# ve kullanıcıya göre çoğu ESKİ. Hepsini bir arada görebilmek için referans
# başına saklanır (referans_listesi.eoq / eoq_tarih / eoq_kaynak).
# Değer İKİ yoldan gelir: AS400 okuyucusu (as400/eoq_kesif.js ile keşfedilen
# akış) ya da panelden elle giriş. eoq_tarih = son güncelleme anı → listede
# hangi bilginin bayat olduğu görünür.
# ─────────────────────────────────────────────────────────────

@app.route('/kaynak_eoq')
@panel_gerekli()
def kaynak_eoq_sayfasi():
    """Kaynak referanslarının EOQ listesi (panel girişi gerekir)."""
    return render_template('kaynak_eoq.html')


@app.route('/api/kaynak_eoq', methods=['GET'])
def kaynak_eoq_listesi():
    """Bir bölümün referansları + EOQ değerleri. Varsayılan: kaynak / TK2."""
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    conn = get_db()
    rows = conn.execute(
        "SELECT referans_kodu, aciklama, hedef_cycle_time_sn, eoq, eoq_tarih, eoq_kaynak "
        "FROM referans_listesi "
        "WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? "
        "ORDER BY referans_kodu",
        (bolum, lokasyon)
    ).fetchall()
    liste = [dict(r) for r in rows]
    resp = jsonify({
        'bolum': bolum, 'lokasyon': lokasyon,
        'referanslar': liste,
        'ozet': {
            'toplam':  len(liste),
            'eoq_var': sum(1 for r in liste if (r['eoq'] or 0) > 0),
            'eoq_yok': sum(1 for r in liste if not (r['eoq'] or 0)),
        },
    })
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/kaynak_eoq', methods=['POST'])
@yazma_yetkisi(ic_ag=True)
def kaynak_eoq_kaydet():
    """EOQ yaz. Tek kayıt (panelden elle) ya da TOPLU (AS400 okuyucusu).

    Gövde: {'kaynak': 'as400'|'elle', 'lokasyon': 'TK2',
            'kayitlar': [{'referans_kodu': '10.300.3059W', 'eoq': 850}, ...]}
    Tek kayıt için 'referans_kodu' + 'eoq' doğrudan gövdede de olabilir.
    Eşleşme NORMALİZE koda göre (boşluk/harf farkı): AS400 kodu '10.300.3059 W'
    yazsa bile aynı referansa düşer. Bulunamayan kod 'eslesmeyen'de döner —
    sessizce yutulmaz, hangi kodun sistemde olmadığı görülür.
    """
    data = request.get_json(silent=True) or {}
    kayitlar = data.get('kayitlar')
    if not kayitlar:
        if data.get('referans_kodu') is None:
            return jsonify({'hata': 'kayitlar veya referans_kodu zorunlu'}), 400
        kayitlar = [{'referans_kodu': data.get('referans_kodu'), 'eoq': data.get('eoq')}]
    kaynak = (data.get('kaynak') or 'elle').strip()[:20]
    lokasyon = (data.get('lokasyon') or 'TK2').strip() or 'TK2'
    simdi = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    guncellenen, eslesmeyen = 0, []
    conn = get_db()
    try:
        c = conn.cursor()
        for k in kayitlar:
            kod = (k.get('referans_kodu') or '').strip()
            if not kod:
                continue
            try:
                # Boş/None → EOQ temizle (elle silme mümkün olsun)
                deger = k.get('eoq')
                deger = None if deger in (None, '', '-') else int(deger)
            except (TypeError, ValueError):
                eslesmeyen.append(kod)
                continue
            cur = c.execute(
                "UPDATE referans_listesi SET eoq=?, eoq_tarih=?, eoq_kaynak=? "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "  AND COALESCE(lokasyon,'TK2')=?",
                (deger, simdi, kaynak, kod, lokasyon)
            )
            if cur.rowcount:
                guncellenen += cur.rowcount
            else:
                eslesmeyen.append(kod)
        conn.commit()
    except Exception as e:
        print(f'HATA (kaynak_eoq_kaydet): {traceback.format_exc()}')
        return jsonify({'hata': str(e)}), 500
    return jsonify({'basarili': True, 'guncellenen': guncellenen,
                    'eslesmeyen': eslesmeyen}), 200


# ─────────────────────────────────────────────────────────────
# FİKSTÜR ADRESLERİ API
# ─────────────────────────────────────────────────────────────

@app.route('/api/fikstur', methods=['GET'])
def get_fikstur_listesi():
    """Tüm fikstür adreslerini getir."""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM fikstur_adresleri ORDER BY referans_kodu ASC")
    kayitlar = [dict(r) for r in c.fetchall()]
    conn.close()
    return jsonify(kayitlar)

@app.route('/api/fikstur', methods=['POST'])
@yazma_yetkisi(izin='fikstur', operator=True)
def kaydet_fikstur():
    """Yeni fikstür adresi ekle veya mevcut olanı güncelle, ODS'yi de güncelle."""
    data = request.json
    ref = data.get('referans_kodu', '').strip()
    raf = data.get('raf_adresi', '').strip()
    notlar = data.get('notlar', '').strip()

    if not ref:
        return jsonify({'error': 'Referans kodu zorunludur.'}), 400

    conn = get_db()
    c = conn.cursor()
    
    # Eger referans varsa Guncelle, yoksa Ekle
    c.execute("SELECT id FROM fikstur_adresleri WHERE referans_kodu=?", (ref,))
    row = c.fetchone()
    if row:
        c.execute("UPDATE fikstur_adresleri SET raf_adresi=?, notlar=?, created_at=datetime('now', 'localtime') WHERE id=?", 
                  (raf, notlar, row['id']))
    else:
        c.execute("INSERT INTO fikstur_adresleri (referans_kodu, raf_adresi, notlar) VALUES (?,?,?)", 
                  (ref, raf, notlar))
    
    conn.commit()

    # ODS'yi güncelle
    c.execute("SELECT referans_kodu, raf_adresi, notlar FROM fikstur_adresleri ORDER BY referans_kodu ASC")
    tum_kayitlar = [(r['referans_kodu'], r['raf_adresi'], r['notlar']) for r in c.fetchall()]
    conn.close()
    _ods_guncelle(tum_kayitlar)

    return jsonify({'message': 'Fikstür adresi kaydedildi.'})


@app.route('/api/fikstur/ods_import', methods=['POST'])
@yazma_yetkisi(izin='fikstur')
def fikstur_ods_import():
    """ODS dosyasındaki tüm kayıtları DB'ye aktarır (zaten varsa atlar)."""
    kayitlar = _ods_kayitlari_oku()
    if not kayitlar:
        return jsonify({'error': 'ODS dosyası okunamadı veya boş.'}), 400

    conn = get_db()
    c = conn.cursor()
    eklenen, atlanan = 0, 0
    for ref, raf in kayitlar.items():
        c.execute("SELECT id FROM fikstur_adresleri WHERE referans_kodu=?", (ref,))
        if c.fetchone():
            atlanan += 1
        else:
            c.execute("INSERT INTO fikstur_adresleri (referans_kodu, raf_adresi, notlar) VALUES (?,?,?)",
                      (ref, raf, ''))
            eklenen += 1
    conn.commit()
    conn.close()
    return jsonify({'eklenen': eklenen, 'atlanan': atlanan,
                    'mesaj': f'{eklenen} yeni kayıt eklendi, {atlanan} kayıt zaten mevcuttu.'})


@app.route('/api/fikstur/<int:id>', methods=['DELETE'])
@yazma_yetkisi(izin='fikstur', operator=True)
def sil_fikstur(id):
    """Fikstür adresini sil ve ODS'yi güncelle."""
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM fikstur_adresleri WHERE id=?", (id,))
    conn.commit()
    # ODS güncelle
    c.execute("SELECT referans_kodu, raf_adresi, notlar FROM fikstur_adresleri ORDER BY referans_kodu ASC")
    tum_kayitlar = [(r['referans_kodu'], r['raf_adresi'], r['notlar']) for r in c.fetchall()]
    conn.close()
    _ods_guncelle(tum_kayitlar)
    return jsonify({'message': 'Fikstür silindi.'})


# ─────────────────────────────────────────────────────────────
# ROBOT İSTASYON PROGRAMLARI API
# ─────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────
# REFERANS ROBOT UYUMU API
# ─────────────────────────────────────────────────────────────

@app.route('/api/referans_uyum', methods=['GET'])
def get_referans_uyum():
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM referans_robot_uyumu ORDER BY referans_kodu ASC")
    kayitlar = [dict(r) for r in c.fetchall()]
    conn.close()
    return jsonify(kayitlar)

@app.route('/api/referans_uyum', methods=['POST'])
@yazma_yetkisi(izin='fikstur', operator=True)
def kaydet_referans_uyum():
    data = request.json
    ref = data.get('referans_kodu', '').strip()
    robot_no = data.get('robot_no', '').strip()
    istasyon = int(data.get('istasyon', 0))
    
    if not ref or not robot_no or not istasyon:
        return jsonify({'error': 'Eksik bilgi.'}), 400
        
    conn = get_db()
    c = conn.cursor()
    # Aynı eşleşme var mı kontrol et
    c.execute("SELECT id FROM referans_robot_uyumu WHERE referans_kodu=? AND robot_no=? AND istasyon=?", (ref, robot_no, istasyon))
    if not c.fetchone():
        c.execute("INSERT INTO referans_robot_uyumu (referans_kodu, robot_no, istasyon) VALUES (?,?,?)", (ref, robot_no, istasyon))
    conn.commit()
    conn.close()
    return jsonify({'message': 'Uyum kaydedildi.'})

@app.route('/api/referans_uyum/<int:id>', methods=['DELETE'])
@yazma_yetkisi(izin='fikstur', operator=True)
def sil_referans_uyum(id):
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM referans_robot_uyumu WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return jsonify({'message': 'Silindi.'})

@app.route('/api/referans_uyum/ods_import', methods=['POST'])
@yazma_yetkisi(izin='fikstur')
def referans_uyum_ods_import():
    kayitlar = _ods_uyum_oku()
    if not kayitlar:
        return jsonify({'error': 'ODS okunamadı veya eşleşme bulunamadı.'}), 400
        
    conn = get_db()
    c = conn.cursor()
    eklenen, atlanan = 0, 0
    # Eski kayıtları temizleyelim (Opsiyonel: Veya mevcutları koruyup üstüne ekleyebiliriz)
    # Hızlı kurulum için temizlemek faydalı olabilir ancak manuel eklenenleri silmemek adına sadece yeni ekleyelim.
    for ref, r_no, ist in kayitlar:
        c.execute("SELECT id FROM referans_robot_uyumu WHERE referans_kodu=? AND robot_no=? AND istasyon=?", (ref, r_no, ist))
        if c.fetchone():
            atlanan += 1
        else:
            c.execute("INSERT INTO referans_robot_uyumu (referans_kodu, robot_no, istasyon) VALUES (?,?,?)", (ref, r_no, ist))
            eklenen += 1
    conn.commit()
    conn.close()
    return jsonify({'eklenen': eklenen, 'atlanan': atlanan, 'mesaj': f'{eklenen} yeni uyum eklendi, {atlanan} kayıt zaten mevcuttu.'})

@app.route('/api/robot_programlari', methods=['GET'])
def get_robot_programlari():
    """Robot istasyon programlarını getir (tüm kayıtlar, robot+istasyon sırası ile)."""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT * FROM robot_programlari ORDER BY robot_no ASC, istasyon ASC, guncelleme_tarihi DESC")
    kayitlar = [dict(r) for r in c.fetchall()]
    conn.close()
    return jsonify(kayitlar)

@app.route('/api/robot_programlari', methods=['POST'])
@yazma_yetkisi(izin=('fikstur', 'referanslar'))
def ekle_robot_programi():
    """Robot istasyon programı ekle (çoklu kayıt - INSERT)."""
    data = request.json
    robot_no = data.get('robot_no')
    istasyon = data.get('istasyon')
    ref = data.get('referans_kodu', '').strip()
    operator = data.get('guncelleyen', '').strip()

    if not robot_no or istasyon is None:
        return jsonify({'error': 'Robot no ve istasyon zorunludur.'}), 400
    if not ref:
        return jsonify({'error': 'Referans kodu zorunludur.'}), 400

    conn = get_db()
    c = conn.cursor()
    c.execute("""
        INSERT INTO robot_programlari (robot_no, istasyon, referans_kodu, guncelleyen)
        VALUES (?, ?, ?, ?)
    """, (robot_no, istasyon, ref, operator))
    new_id = c.lastrowid
    conn.commit()
    conn.close()
    
    return jsonify({'message': 'Robot programı eklendi.', 'id': new_id})

@app.route('/api/robot_programlari/<int:id>', methods=['DELETE'])
@yazma_yetkisi(izin=('fikstur', 'referanslar'))
def sil_robot_programi(id):
    """Robot programı kaydını sil."""
    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM robot_programlari WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return jsonify({'message': 'Kayıt silindi.'})



# ─────────────────────────────────────────────────────────────
# ROBOT İŞ ATAMA API
# ─────────────────────────────────────────────────────────────

@app.route('/api/robot_is_atamalari', methods=['GET'])
def is_atamalari_listesi():
    """Tüm aktif iş atamalarını döndür."""
    conn = get_db()
    rows = conn.execute(
        'SELECT * FROM robot_is_atamalari WHERE durum="bekliyor" ORDER BY atama_tarihi DESC'
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/robot_is_atamalari', methods=['POST'])
@yazma_yetkisi(izin='is-yonetimi')
def is_atamasi_ekle():
    """Yeni iş ataması ekle."""
    data = request.get_json() or {}
    robot_no = data.get('robot_no', '').strip()
    referans_kodu = data.get('referans_kodu', '').strip()
    if not robot_no or not referans_kodu:
        return jsonify({'error': 'robot_no ve referans_kodu zorunludur'}), 400
    conn = get_db()
    c = conn.cursor()
    c.execute('''
        INSERT INTO robot_is_atamalari (robot_no, istasyon, referans_kodu, aciklama, atayan)
        VALUES (?, ?, ?, ?, ?)
    ''', (
        robot_no,
        int(data.get('istasyon', 0)),
        referans_kodu,
        data.get('aciklama', ''),
        data.get('atayan', '')
    ))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True}), 201

@app.route('/api/robot_is_atamalari/<int:id>', methods=['DELETE'])
@yazma_yetkisi(izin='is-yonetimi')
def is_atamasi_sil(id):
    """İş atamasını tamamlandı olarak işaretle (sil)."""
    conn = get_db()
    conn.execute('DELETE FROM robot_is_atamalari WHERE id=?', (id,))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})
