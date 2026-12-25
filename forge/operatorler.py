# -*- coding: utf-8 -*-
"""Operatör listesi ve PIN girişi."""
import kurulum as KUR
from flask import g, jsonify, request

from forge.cekirdek import ADMIN_ADI, _operator_pin_dogrula, app, get_db, panel_gerekli
from forge.hatlar import GECERLI_BOLUMLER


@app.route('/api/operatorler', methods=['GET'])
def operator_listesi():
    """Operatör listesini döndür. ?bolum= ile filtrelenebilir.
    PIN bilgisi bu endpoint'te VERİLMEZ (operatör mobile bunu çağırır).
    Yönetim için /api/operatorler/yonetim kullanın.
    """
    bolum = request.args.get('bolum', '')
    lokasyon = request.args.get('lokasyon', '')
    conn = get_db()
    sql = "SELECT id, ad, bolum, COALESCE(lokasyon,'TK2') as lokasyon FROM operatorler WHERE 1=1"
    params = []
    if bolum:
        # Admin her bölümün listesinde görünür (PIN modal + vardiya formu dropdown'u)
        sql += " AND (bolum = ? OR ad = ?)"
        params.extend([bolum, ADMIN_ADI])
    if lokasyon:
        sql += " AND COALESCE(lokasyon,'TK2') = ?"
        params.append(lokasyon)
    sql += " ORDER BY ad"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/operatorler/yonetim', methods=['GET'])
@panel_gerekli(izin='operatorler')
def operator_listesi_yonetim():
    """Yönetici için operatör listesi + PIN bilgisi. ?lokasyon= ile tesise göre filtrelenir.
    Dashboard'da PIN tanımlama panelinde kullanılır (aktif lokasyona göre).
    """
    lokasyon = request.args.get('lokasyon')
    conn = get_db()
    sql = ("SELECT id, ad, bolum, pin, COALESCE(lokasyon,'TK2') as lokasyon, "
           "COALESCE(yemek_grubu,'') as yemek_grubu FROM operatorler WHERE 1=1")
    params = []
    if lokasyon:
        sql += " AND COALESCE(lokasyon,'TK2') = ?"
        params.append(lokasyon)
    sql += " ORDER BY COALESCE(lokasyon,'TK2'), bolum, ad"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# Türkçe büyütme: Python'un upper()'ı 'i' harfini 'I' yapar ('YASIN'), oysa
# listedeki isimler 'YASİN'. İki özel harf elle çevrilir, gerisini upper() halleder.
def _ad_buyut(ad):
    return str(ad or '').replace('i', 'İ').replace('ı', 'I').upper()


def _ad_esitle(ad):
    """Ad karşılaştırma anahtarı — Türkçe harfler sadeleşir (import_excel._ad_normal'in eşi).
    'Ramazan Yasin Demir' ile 'RAMAZAN YASİN DEMİR' aynı kişidir; SQLite UNIQUE
    büyük/küçük harfe duyarlı olduğu için mükerrer satır bu kontrolle önlenir."""
    t = str(ad or '').strip().upper()
    for a, b in (('İ', 'I'), ('Ş', 'S'), ('Ğ', 'G'), ('Ü', 'U'), ('Ö', 'O'), ('Ç', 'C')):
        t = t.replace(a, b)
    return ' '.join(t.split())


@app.route('/api/operatorler', methods=['POST'])
@panel_gerekli(izin='operatorler')
def operator_ekle():
    """Yeni operatör ekler (dashboard Operatör panelinden).

    Body: {ad, bolum, pin?}  ·  lokasyon querystring'den gelir (dashboard fetch
    sarmalayıcısı aktif tesisi her /api/ isteğine ekler), yoksa body'den.

    NEDEN VAR (kullanıcı 2026-08-20): operatör listesi Excel'den içe aktarılıyordu
    ve sunucuda Excel yok — tek kişi eklemek için dosyayı laptopa çekip düzenleyip
    geri kopyalamak gerekiyordu. Bu uç nokta o zinciri kısaltır.

    EXCEL'İ BOZMAZ: içe aktarma INSERT OR IGNORE ile çalışır ve hiçbir operatörü
    SİLMEZ — buradan eklenen kişi bir sonraki Excel aktarımında yerinde kalır.
    Ana Veri (TK2 tek Excel) varsa kişi '<Bölüm> Operator' sayfasına da yazılır —
    liste ile veritabanı ayrışmaz (2026-10-05)."""
    data = request.get_json() or {}
    ad = ' '.join(str(data.get('ad') or '').split())
    if len(ad) < 3:
        return jsonify({'hata': 'Ad soyad en az 3 karakter olmalı'}), 400
    ad = _ad_buyut(ad)
    bolum = (data.get('bolum') or '').strip()
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum or "(boş)"}'}), 400
    lokasyon = (request.args.get('lokasyon') or data.get('lokasyon') or 'TK2').strip().upper()
    if lokasyon not in ('TK1', 'TK2'):
        return jsonify({'hata': f'Geçersiz lokasyon: {lokasyon}'}), 400
    pin = (data.get('pin') or '0000').strip()
    if len(pin) != 4 or not pin.isdigit():
        return jsonify({'hata': "PIN 4 haneli rakam olmalı (boş bırakılırsa 0000)"}), 400

    conn = get_db()
    # Mükerrer kontrolü Türkçe-duyarsız: UNIQUE(ad,bolum,lokasyon) kısıtı harf
    # büyüklüğüne duyarlı olduğundan 'Ali Şen' ile 'ALI SEN' iki satır olurdu.
    hedef = _ad_esitle(ad)
    for r in conn.execute(
            "SELECT ad, bolum FROM operatorler WHERE COALESCE(lokasyon,'TK2')=?",
            (lokasyon,)).fetchall():
        if _ad_esitle(r['ad']) == hedef and (r['bolum'] or '') == bolum:
            return jsonify({'hata': f"{r['ad']} zaten {lokasyon} · {bolum} listesinde kayıtlı"}), 409
    # Aynı kişi başka bölümde varsa PIN'i ORADAN devral — "bir kişi = tek PIN"
    # kuralı (operator_pin_guncelle ile aynı model); yeni satır 0000'a düşmesin.
    for r in conn.execute(
            "SELECT ad, COALESCE(pin,'0000') AS pin FROM operatorler "
            "WHERE COALESCE(lokasyon,'TK2')=?", (lokasyon,)).fetchall():
        if _ad_esitle(r['ad']) == hedef:
            ad = r['ad']                    # mevcut yazımı koru (liste tek isim göstersin)
            if pin == '0000':
                pin = r['pin']
            break
    import sqlite3   # modül düzeyinde import YOK (dosya kalıbı: yerel import)
    try:
        cur = conn.execute(
            "INSERT INTO operatorler (ad, bolum, pin, lokasyon) VALUES (?, ?, ?, ?)",
            (ad, bolum, pin, lokasyon))
        # Yemek grubu (profilde varsa): formdan seçildiyse kişinin bütün satırlarına; seçilmediyse
        # aynı kişinin başka bölüm satırındaki grup devralınır (PIN ile aynı "bir kişi" modeli)
        _gruplar = (KUR.molalar() or {}).get('yemek_gruplari') or {}
        _grup = str(data.get('yemek_grubu') or '').strip()
        if _gruplar and _grup in _gruplar:
            conn.execute("UPDATE operatorler SET yemek_grubu=? WHERE ad=? AND COALESCE(lokasyon,'TK2')=?",
                         (_grup, ad, lokasyon))
        elif _gruplar:
            conn.execute("UPDATE operatorler SET yemek_grubu=(SELECT yemek_grubu FROM operatorler "
                         "WHERE ad=? AND COALESCE(lokasyon,'TK2')=? AND COALESCE(yemek_grubu,'')<>'' LIMIT 1) "
                         "WHERE id=?", (ad, lokasyon, cur.lastrowid))
        conn.commit()
    except sqlite3.IntegrityError as e:
        return jsonify({'hata': f'Eklenemedi (kayıt çakışması): {e}'}), 409

    # TK1 TUZAĞI: TK1 operatörünün bölümü Excel aktarımında İSİMDEN türetiliyor
    # (import_excel.tk1_operator_bolumu — montaj listesi SABİT, kalan herkes tel).
    # Listede olmayan bir isim 'montaj' olarak eklenirse bir sonraki aktarım onu
    # sessizce tel'e taşır. Engellemiyoruz ama söylüyoruz.
    uyari = ''
    if lokasyon == 'TK1' and bolum == 'montaj':
        try:
            from import_excel import tk1_operator_bolumu
            if tk1_operator_bolumu(ad) != 'montaj':
                uyari = (f'{ad} TK1 montaj listesinde tanımlı değil — bir sonraki '
                         f'Excel içe aktarımı bu kişiyi TEL bölümüne taşır. Kalıcı '
                         f'montaj için import_excel.TK1_MONTAJ_OPERATORLERI güncellenmeli.')
        except Exception:
            pass
    excel_uyari = None
    try:                                   # Ana Veri › Operatörler (TK1 dahil; eski düzende yalnız TK2)
        from import_excel import ana_veri_operator_ekle
        excel_uyari = ana_veri_operator_ekle(ad, bolum, lokasyon)
    except Exception as e:
        excel_uyari = str(e)
    if excel_uyari:
        print(f'[operator_ekle] Ana Veri sync hatası ({ad}): {excel_uyari}')
    return jsonify({'basarili': True, 'id': cur.lastrowid, 'ad': ad,
                    'bolum': bolum, 'lokasyon': lokasyon, 'pin': pin,
                    'uyari': uyari, 'excel_uyari': excel_uyari}), 201


@app.route('/api/operator/oturum_ac', methods=['POST'])
def operator_oturum_ac():
    """Operatör mobile'da PIN ile oturum açma.
    Body: {operator_adi, pin}
    Return 200 ok / 403 hata
    """
    data = request.get_json() or {}
    op = (data.get('operator_adi') or '').strip()
    pin = (data.get('pin') or '').strip()
    lokasyon = (data.get('lokasyon') or request.args.get('lokasyon') or '').strip()
    if not op or not pin:
        return jsonify({'hata': 'operator_adi ve pin zorunlu'}), 400
    # Listeden seçilen ad kayıtta aynen vardır, OLDUĞU GİBİ denenir. Elle yazılmışsa kayıttaki
    # yazılış(lar)ına çevrilir (deneme kilidi de kayıtlı yazılıştan sayılır; harf değiştirerek
    # aşılamaz). Aynı kişi iki yazılışla ve ayrı PIN'lerle kayıtlı olabilir ('İbrahim Nak' /
    # 'İBRAHİM NAK'): seçilen adı öbürüne çevirmek doğru PIN'i reddettiriyordu (2026-12-25).
    adlar = [r['ad'] for r in get_db().execute("SELECT DISTINCT ad FROM operatorler").fetchall()]
    if op not in adlar:
        hedef = _ad_esitle(op)
        adlar = [a for a in adlar if _ad_esitle(a) == hedef] or [op]
    else:
        adlar = [op]
    # lokasyon verildiyse o tesisteki operatör; ÇOKLU BÖLÜM: aynı kişinin bölüm başına
    # satırı olabilir, herhangi birinin PIN'i tutarsa giriş başarılı (satırlar tek PIN paylaşır).
    for op in adlar:
        eslesen, hata = _operator_pin_dogrula(op, pin, lokasyon)
        if not hata:
            break
    if hata:
        return jsonify({'hata': hata[0]}), hata[1]
    g.telefon_tanindi = True        # forge/okuma.py: bu telefon ad listesini bundan sonra da görür
    return jsonify({
        'basarili':     True,
        'operator_adi': op,
        'bolum':        eslesen['bolum'] or '',
        'lokasyon':     eslesen['lokasyon'] or 'TK2',
    }), 200


@app.route('/api/operator/<int:oid>/pin', methods=['PATCH'])
@panel_gerekli(izin='operatorler')
def operator_pin_guncelle(oid):
    """Yönetici operatörün PIN'ini günceller. Body: {pin}
    PIN 4 haneli rakam olmalıdır.
    """
    data = request.get_json() or {}
    yeni_pin = (data.get('pin') or '').strip()
    if not yeni_pin or len(yeni_pin) != 4 or not yeni_pin.isdigit():
        return jsonify({'hata': "PIN 4 haneli rakam olmalı (örn: '1234')"}), 400
    conn = get_db()
    row = conn.execute("SELECT ad, COALESCE(lokasyon,'TK2') as lokasyon FROM operatorler WHERE id=?", (oid,)).fetchone()
    if not row:
        conn.close()
        return jsonify({'hata': 'Operatör bulunamadı'}), 404
    # Bir kişi = tek PIN: aynı kişinin tüm bölüm satırlarına yaz (aynı tesiste).
    # (Çoklu bölüm modeli: UNIQUE(ad, bolum, lokasyon) — kişi başına bölüm satırları var.)
    conn.execute(
        "UPDATE operatorler SET pin=? WHERE ad=? AND COALESCE(lokasyon,'TK2')=?",
        (yeni_pin, row['ad'], row['lokasyon'])
    )
    conn.commit()
    conn.close()
    return jsonify({'basarili': True, 'operator_adi': row['ad']}), 200


@app.route('/api/operator/<int:oid>/yemek', methods=['PATCH'])
@panel_gerekli(izin='operatorler')
def operator_yemek_guncelle(oid):
    """Operatörün yemek molası grubu (kullanıcı 2026-10-26, Aspanda: "yemek molası 2 şekilde —
    bir grup 12:00–12:30, ikinci grup 12:30–13:00; operatör tanımlama ekranında admin
    belirlesin"). Body: {grup} — profildeki yemek_gruplari anahtarı ya da '' (varsayılan
    = 1. grup). PIN gibi kişinin o tesisteki TÜM bölüm satırlarına yazılır."""
    gruplar = (KUR.molalar() or {}).get('yemek_gruplari') or {}
    if not gruplar:
        return jsonify({'hata': 'Bu kurulumda yemek grubu tanımlı değil'}), 400
    grup = str((request.get_json() or {}).get('grup') or '').strip()
    if grup and grup not in gruplar:
        return jsonify({'hata': f'Geçersiz grup: {grup}'}), 400
    conn = get_db()
    row = conn.execute("SELECT ad, COALESCE(lokasyon,'TK2') lokasyon FROM operatorler WHERE id=?", (oid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Operatör bulunamadı'}), 404
    conn.execute("UPDATE operatorler SET yemek_grubu=? WHERE ad=? AND COALESCE(lokasyon,'TK2')=?",
                 (grup or None, row['ad'], row['lokasyon']))
    conn.commit()
    return jsonify({'basarili': True, 'operator_adi': row['ad'], 'grup': grup,
                    'ad': (gruplar.get(grup) or {}).get('ad', '')})


@app.route('/api/operator/<int:oid>/ad', methods=['PATCH'])
@panel_gerekli(izin='operatorler')
def operator_ad_guncelle(oid):
    """Operatörün adını düzeltir (yazım hatası vb.). Body: {ad}

    Kişinin aynı tesisteki TÜM bölüm satırları ve o tesisteki vardiyaları yeni ada
    geçer: vardiya sahipliği ad üzerinden kontrol edildiği için yalnız operatör
    satırını değiştirmek kişiyi kendi açık vardiyasından kilitlerdi."""
    # Eklemeyle aynı yazım (operator_ekle de büyük harfe çevirir — 'Ali Yılmaz' → 'ALİ YILMAZ')
    yeni = _ad_buyut(' '.join(str((request.get_json() or {}).get('ad') or '').split()))
    if len(yeni) < 2 or len(yeni) > 60:
        return jsonify({'hata': 'Ad 2–60 karakter olmalı'}), 400
    conn = get_db()
    row = conn.execute("SELECT ad, COALESCE(lokasyon,'TK2') lokasyon FROM operatorler WHERE id=?", (oid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Operatör bulunamadı'}), 404
    eski, lok = row['ad'], row['lokasyon']
    if eski == ADMIN_ADI:
        return jsonify({'hata': f"'{ADMIN_ADI}' sistem hesabıdır, adı değiştirilemez"}), 400
    if yeni == eski:
        return jsonify({'basarili': True, 'degisti': False})
    if _ad_esitle(yeni) == _ad_esitle(ADMIN_ADI) or any(
            _ad_esitle(r['ad']) == _ad_esitle(yeni) and r['ad'] != eski
            for r in conn.execute("SELECT DISTINCT ad FROM operatorler WHERE COALESCE(lokasyon,'TK2')=?", (lok,))):
        return jsonify({'hata': f'"{yeni}" adında bir operatör zaten var'}), 409
    conn.execute("UPDATE operatorler SET ad=? WHERE ad=? AND COALESCE(lokasyon,'TK2')=?", (yeni, eski, lok))
    n_vardiya = conn.execute("UPDATE vardiyalar SET operator_adi=? WHERE operator_adi=? AND COALESCE(lokasyon,'TK2')=?",
                             (yeni, eski, lok)).rowcount
    conn.commit()
    print(f'[OPERATOR] ad düzeltildi: {eski} → {yeni} ({lok}, {n_vardiya} vardiya)')
    return jsonify({'basarili': True, 'degisti': True, 'eski': eski, 'yeni': yeni, 'vardiya': n_vardiya})


@app.route('/api/operator/<int:oid>', methods=['DELETE'])
@panel_gerekli(izin='operatorler')
def operator_sil(oid):
    """Operatörü listeden kaldırır (aynı tesisteki tüm bölüm satırları). Geçmiş
    vardiya ve üretim kayıtları adıyla kalır, raporlar bozulmaz. Açık vardiyası
    olan kişi silinmez — önce vardiyası kapatılmalı."""
    conn = get_db()
    row = conn.execute("SELECT ad, COALESCE(lokasyon,'TK2') lokasyon FROM operatorler WHERE id=?", (oid,)).fetchone()
    if not row:
        return jsonify({'hata': 'Operatör bulunamadı'}), 404
    ad, lok = row['ad'], row['lokasyon']
    if ad == ADMIN_ADI:
        return jsonify({'hata': f"'{ADMIN_ADI}' sistem hesabıdır, silinemez"}), 400
    if conn.execute("SELECT 1 FROM vardiyalar WHERE operator_adi=? AND COALESCE(lokasyon,'TK2')=? "
                    "AND COALESCE(durum,'aktif') != 'kapali' LIMIT 1", (ad, lok)).fetchone():
        return jsonify({'hata': f'{ad} kişisinin açık vardiyası var — önce vardiya kapatılmalı'}), 409
    n = conn.execute("DELETE FROM operatorler WHERE ad=? AND COALESCE(lokasyon,'TK2')=?", (ad, lok)).rowcount
    conn.commit()
    print(f'[OPERATOR] silindi: {ad} ({lok}, {n} bölüm satırı)')
    return jsonify({'basarili': True, 'ad': ad, 'satir': n})
