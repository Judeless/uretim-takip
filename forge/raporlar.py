# -*- coding: utf-8 -*-
"""Fabrika özeti, raporlar, analiz, arşiv."""
import os
from datetime import date, datetime, timedelta

from export_excel import export_arsiv
from flask import jsonify, request
from oee import hesapla_oee
from tel_proses import TEL_ADIMLARI, tel_adim_etiketi, tel_ek_ayikla, tel_hat_adimi, tel_koddan_adim

from forge.ayarlar import _mail_uyari
from forge.cekirdek import app, get_db, panel_gerekli, yazma_yetkisi
from forge.hatlar import (
    BOLUM_AD, GECERLI_BOLUMLER, HAT_MAKINELERI, HAT_SAYAC_CIHAZI, TK1_MONTAJ_RAPOR_EK_MASALAR,
    TK1_ROBOT_NOLARI, kayit_hatti, kayit_makine_ad, kayit_makine_etiketi, sabit_hat_adi)
from forge.referans import kayit_grubu
from forge.sayac import _acik_auto_vardiyalari_senkronla, _pilot_db_yolu, _vardiya_efektif_dk


@app.route('/api/veri/arsivle_simdi', methods=['POST'])
@yazma_yetkisi(admin=True)
def veri_arsivle_simdi():
    """Manuel tetik — 18:00'lık otomatik arşivin elle çalıştırılması."""
    try:
        from scheduler import gunluk_arsiv_calistir
        gunluk_arsiv_calistir()
        return jsonify({'basarili': True}), 200
    except Exception as e:
        return jsonify({'hata': str(e), 'basarili': False}), 500


@app.route('/api/export_arsiv', methods=['POST'])
@yazma_yetkisi(admin=True)
def export_arsiv_endpoint():
    """Verileri masaüstündeki UretimTakipArsiv.xlsx dosyasina yaz."""
    data = request.get_json() or {}
    tarih_bas = data.get('tarih_bas')  # opsiyonel, orn: '2026-02-01'
    tarih_bit = data.get('tarih_bit')  # opsiyonel, orn: '2026-03-10'
    try:
        sonuc = export_arsiv(tarih_bas=tarih_bas, tarih_bit=tarih_bit)
        return jsonify(sonuc), 200
    except Exception as e:
        return jsonify({'basarili': False, 'hata': str(e)}), 500


# ─────────────────────────────────────────────────────────────
# SAHA SAYAÇ TOPLAMI (kullanıcı 2026-08-21)
# ─────────────────────────────────────────────────────────────
# "Dashboard'da makine sayaçlarından aldığımız total veriyi gösteren bir sayaç da
#  koyalım ekranın bir köşesinde."
#
# HAM SİNYAL sayısıdır — üretim adedi DEĞİL. İkisi bilerek ayrı: üretim adedi
# vardiyaya/referansa kapılı, bölenlerden (bukum_operasyon, MAKINE_SINYAL_BOLEN)
# ve paket çarpanından geçer. Buradaki sayaç "saha modülleri bugün kaç kez
# tetiklendi" sorusunu yanıtlar; sistemin canlı olduğunun tek bakışta kanıtıdır.
# Bu yüzden vardiya kapısı da UYGULANMAZ (bkz. project_sayim_vardiya_kapisi):
# vardiya açılmamışken gelen sinyal üretime yazılmaz ama BURADA görünür — zaten
# aranan şey odur.


@app.route('/api/sayac_toplam', methods=['GET'])
def sayac_toplam_api():
    """Saha sayaç modüllerinden BUGÜN gelen toplam sinyal (+ bölüm kırılımı).

    ?lokasyon=TK1 verilirse yalnız o tesisin cihazları sayılır (pilot.db'de
    lokasyon kolonu yok — TK1_ROBOT_NOLARI ile eşlenir, saha_cihazlari ile aynı
    kalıp)."""
    import sqlite3
    lokasyon = (request.args.get('lokasyon') or '').strip().upper()
    tarih = (request.args.get('tarih') or date.today().isoformat()).strip()
    pilot_db = _pilot_db_yolu()
    bos = {'tarih': tarih, 'toplam': 0, 'bugun': 0, 'ilk_gun': None,
           'bolumler': [], 'cihaz_sayisi': 0, 'okunabildi': False}
    if not os.path.exists(pilot_db):
        return jsonify(bos)
    try:
        pc = sqlite3.connect(pilot_db, timeout=5.0)
        pc.row_factory = sqlite3.Row
        try:
            pc.execute('PRAGMA busy_timeout=5000')
            # TOPLAM = BUGÜNE KADARKİ HER ŞEY (kullanıcı 2026-08-25: "sadece
            # günlük olmasın"). Günlük değer ayrıca döner (rozet ipucunda).
            rows = pc.execute(
                "SELECT bolum, robot_no, COUNT(*) AS n, "
                "       SUM(CASE WHEN date(ts)=? THEN 1 ELSE 0 END) AS bugun "
                "FROM sayac_olaylari GROUP BY bolum, robot_no", (tarih,)
            ).fetchall()
            ilk = pc.execute("SELECT MIN(date(ts)) FROM sayac_olaylari").fetchone()
            ilk_gun = ilk[0] if ilk else None
        finally:
            pc.close()
    except Exception as e:
        print(f'[sayac_toplam] pilot.db okunamadı: {e}')
        return jsonify(bos)

    bolum_top, toplam, bugun_top, cihazlar = {}, 0, 0, set()
    for r in rows:
        cihaz = r['robot_no']
        if lokasyon:
            tk1_mi = cihaz in TK1_ROBOT_NOLARI or cihaz in set(HAT_SAYAC_CIHAZI.values())
            if (lokasyon == 'TK1') != bool(tk1_mi):
                continue
        n = int(r['n'] or 0)
        b = r['bolum'] or '—'
        bolum_top[b] = bolum_top.get(b, 0) + n
        toplam += n
        bugun_top += int(r['bugun'] or 0)
        cihazlar.add(cihaz)
    return jsonify({
        'tarih': tarih,
        'toplam': toplam,          # BUGÜNE KADARKİ tüm sinyaller
        'bugun': bugun_top,        # yalnız bugün (ipucunda gösterilir)
        'ilk_gun': ilk_gun,        # "… tarihinden beri" etiketi için
        'cihaz_sayisi': len(cihazlar),
        'bolumler': sorted(
            [{'bolum': b, 'ad': BOLUM_AD.get(b, b), 'sinyal': n} for b, n in bolum_top.items()],
            key=lambda x: -x['sinyal']),
        'okunabildi': True,
    })


# ─────────────────────────────────────────────────────────────
# ÖZET / DASHBOARD VERİSİ
# ─────────────────────────────────────────────────────────────

@app.route('/api/ozet', methods=['GET'])
def ozet():
    """Dashboard için kapsamlı özet verisi."""
    conn = get_db()
    c = conn.cursor()

    bugun = date.today().isoformat()
    tarih_bas = request.args.get('tarih_bas', bugun)
    tarih_bit = request.args.get('tarih_bit', bugun)
    robot = request.args.get('robot')
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    # ÇOKLU BÖLÜM (kullanıcı 2026-08-25): "birden fazla bölüm … seçilebilsin;
    # TK1'de plastik enjeksiyon, montaj ve telin bazı hatlarını tek filtrede
    # görebileyim." 'bolum' virgülle ayrılmış liste kabul eder; TEK değer
    # verildiğinde davranış birebir eskisi gibidir (regresyon yok).
    bolumler = [b.strip() for b in (bolum or '').split(',') if b.strip()]

    # Sorgu bugünü kapsıyorsa: açık vardiyaların auto sayaçlarını ÖNCE tazele —
    # dashboard performans/OEE'si canlı makine adetleriyle hesaplansın
    # (andon rozeti canlıyken performansın bayat kalması sorunu).
    if tarih_bas <= bugun <= tarih_bit:
        # Bölüm başına ayrı çağrı: fonksiyon tek bölüm alıyor ve None geçmek
        # SEÇİLMEYEN bölümleri de senkronlardı (gereksiz yazma + yavaşlık).
        for _b in (bolumler or [None]):
            _acik_auto_vardiyalari_senkronla(conn, bolum=_b, lokasyon=lokasyon or None)

    param_vardiya = [tarih_bas, tarih_bit]
    sart_vardiya = 'tarih BETWEEN ? AND ?'
    if robot:
        sart_vardiya += ' AND robot_no = ?'
        param_vardiya.append(robot)
    if len(bolumler) == 1:
        sart_vardiya += " AND COALESCE(v.bolum, 'kaynak') = ?"
        param_vardiya.append(bolumler[0])
    elif bolumler:
        sart_vardiya += (" AND COALESCE(v.bolum, 'kaynak') IN (%s)"
                         % ','.join('?' * len(bolumler)))
        param_vardiya.extend(bolumler)
    if lokasyon:
        sart_vardiya += " AND COALESCE(v.lokasyon, 'TK2') = ?"
        param_vardiya.append(lokasyon)

    # Vardiya sayıları
    vardiya_sayisi = c.execute(
        f'SELECT COUNT(*) as cnt FROM vardiyalar v WHERE {sart_vardiya}',
        param_vardiya
    ).fetchone()['cnt']

    # Robot bazlı üretim özeti
    robot_uretim = c.execute(f'''
        SELECT v.robot_no,
               SUM(u.ok_adet)  AS toplam_ok,
               SUM(u.nok_adet) AS toplam_nok,
               SUM(u.ok_adet + u.nok_adet) AS toplam_uretim
        FROM vardiyalar v
        LEFT JOIN uretim_kayitlari u ON u.vardiya_id = v.id
        WHERE {sart_vardiya}
        GROUP BY v.robot_no
        ORDER BY v.robot_no
    ''', param_vardiya).fetchall()

    # ── GRUP BAZLI ÜRETİM (2026-08-25) ────────────────────────────────────
    # robot_uretim v.robot_no ile gruplar; hattı üretim kaydında seçilen
    # bölümlerde bu TEK satır demek ('Tel Üretimi' 10 vardiya → tek bar, tek
    # rakam). Kullanıcı: "toplam bir adet yazıyor fakat o adete kesim, kapama,
    # otomatik pres, son montaj dahil, o yüzden işe yarar bir veri olmuyor."
    # Burada kırılım kayit_grubu ile yapılır: tel'de PROSES ADIMI, diğer
    # bölümlerde makine — yani Fabrika Özeti kartındaki barlar adım/makine bazlı.
    _grup_ham = c.execute(f'''
        SELECT v.robot_no,
               COALESCE(v.bolum, 'kaynak') AS bolum,
               COALESCE(u.istasyon, 0) AS istasyon,
               SUM(u.ok_adet)  AS toplam_ok,
               SUM(u.nok_adet) AS toplam_nok,
               COUNT(*)        AS kayit_sayisi
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON v.id = u.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY v.robot_no, COALESCE(v.bolum, 'kaynak'), COALESCE(u.istasyon, 0)
    ''', param_vardiya).fetchall()
    # ÇOKLU BÖLÜMDE grup adı tek başına yetmez: 'Kapama' telde proses adımı,
    # başka bölümde bir makine adı olabilir. Anahtar (bölüm, grup); satırda
    # bölüm de döner ki panel başlığında yazabilsin.
    _grup_top = {}
    for _r in _grup_ham:
        _b = _r['bolum']
        _g = kayit_grubu(_b, _r['robot_no'], _r['istasyon'])
        _d = _grup_top.setdefault((_b, _g), {'grup': _g, 'bolum': _b,
                                             'toplam_ok': 0, 'toplam_nok': 0,
                                             'kayit_sayisi': 0, 'makineler': []})
        _d['toplam_ok'] += int(_r['toplam_ok'] or 0)
        _d['toplam_nok'] += int(_r['toplam_nok'] or 0)
        _d['kayit_sayisi'] += int(_r['kayit_sayisi'] or 0)
        _m = kayit_hatti(_r['robot_no'], _r['istasyon'])
        if _m and _m not in _d['makineler']:
            _d['makineler'].append(_m)
    grup_uretim = sorted(_grup_top.values(), key=lambda x: -x['toplam_ok'])

    # Referans bazlı üretim
    referans_uretim = c.execute(f'''
        SELECT u.referans_kodu,
               SUM(u.ok_adet)  as toplam_ok,
               SUM(u.nok_adet) as toplam_nok,
               SUM(u.ok_adet + u.nok_adet) as toplam_uretim,
               ROUND(AVG(u.cycle_time_sn), 0) as ort_cycle_time_sn
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON v.id = u.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY u.referans_kodu
        ORDER BY toplam_uretim DESC
    ''', param_vardiya).fetchall()

    # NOT (2026-08-04): tel bölümünde ayrıca bir "son adım" süzgeci YOK.
    # Her proses adımı kendi referans ekiyle kaydedildiği için ('93.TK.464 KESIM',
    # '93.TK.464 KAPAMA'…) adımlar zaten ayrı satırlarda toplanır — aynı iş birden
    # çok kez sayılmaz. Kapaması/son montajı dışarıda yapılacak ürünler sabit
    # olmadığından referans bazlı son-adım tanımı da kullanılmıyor.

    # ── OPERATÖR × ADIM × REFERANS ÜRETİMİ (2026-08-04) ───────────────────────
    # Kullanıcı isteği (tel üretimi): "1 referans o gün kesim, yarı otomatik ve
    # kapama işlemlerinden geçtiyse ve 200 adet üretildiyse, kesimi yapan
    # operatörün bu referanstan 200 adet KESİM yaptığını görelim."
    # Bu, "üretim yalnız son adımda sayılır" kuralıyla ÇELİŞMEZ: orası ürünün
    # toplam üretimi, burası KİMİN NE İŞ YAPTIĞI. Her adım kendi adediyle görünür.
    # Tel dışındaki bölümlerde de anlamlı (operatör performans kırılımı) → hepsinde
    # döner; frontend yalnız gerekli sayfada gösterir.
    operator_uretim = [dict(r) for r in c.execute(f'''
        SELECT v.operator_adi,
               v.robot_no,
               COALESCE(v.bolum, 'kaynak') AS bolum,
               COALESCE(u.istasyon, 0) AS istasyon,
               u.referans_kodu,
               SUM(u.ok_adet)  as toplam_ok,
               SUM(u.nok_adet) as toplam_nok,
               COUNT(*)        as kayit_sayisi
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON v.id = u.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY v.operator_adi, v.robot_no, COALESCE(v.bolum, 'kaynak'),
                 COALESCE(u.istasyon, 0), u.referans_kodu
        ORDER BY toplam_ok DESC
    ''', param_vardiya).fetchall()]
    # Hattı ÜRETİM KAYDINDA seçilen bölümlerde (2026-08-18: TK1 montaj + tel,
    # plastik/pres) 'robot_no' sabit hattır — kırılım kaydın istasyonundan gelir.
    # 'hat' alanı gerçek hattı taşır; eski istemciler robot_no'yu okumaya devam eder.
    for _o in operator_uretim:
        _o['hat'] = kayit_hatti(_o.get('robot_no'), _o.get('istasyon'))
    # Tel'de adım karşılığı da verilir ('Kapama 3' → 'Kapama') — frontend adım
    # bazlı gruplayabilsin, hat numarasını ayrıca gösterebilsin.
    if 'tel' in bolumler or not bolumler:
        for _o in operator_uretim:
            if (_o.get('bolum') or '') != 'tel':
                continue
            _o['adim'] = (tel_koddan_adim(_o.get('referans_kodu'))
                          or tel_hat_adimi(_o.get('hat')) or '')

    # Duruş sebep bazlı dağılım
    durus_dagilim = c.execute(f'''
        SELECT d.durus_sebebi,
               d.durus_tipi,
               SUM(d.sure_dk) as toplam_sure,
               COUNT(*) as adet
        FROM duruslar d
        JOIN vardiyalar v ON v.id = d.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY d.durus_sebebi
        ORDER BY toplam_sure DESC
    ''', param_vardiya).fetchall()

    # Planlı / Plansız duruş tip özeti
    durus_tipi_ozet = c.execute(f'''
        SELECT d.durus_tipi,
               SUM(d.sure_dk) as toplam_sure,
               COUNT(*) as adet
        FROM duruslar d
        JOIN vardiyalar v ON v.id = d.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY d.durus_tipi
    ''', param_vardiya).fetchall()

    # Üretim Kayıtları (Detaylı - Düzenlenebilir)
    # istasyon: lazer bölümünde makine (1..6) — frontend 'Lazer N' kırılımı bundan çıkar
    # (lazer'de v.robot_no hep 'Lazer'; makine ayrımı yalnız u.istasyon'da).
    uretim_detay_listesi = c.execute(f'''
        SELECT u.id as uretim_id,
               v.tarih,
               v.robot_no,
               COALESCE(v.bolum, 'kaynak') as bolum,
               v.operator_adi,
               u.referans_kodu,
               u.ok_adet,
               u.nok_adet,
               u.hedef_adet,
               u.cycle_time_sn,
               COALESCE(u.istasyon, 0) as istasyon,
               COALESCE(u.aciklama, '') as aciklama,
               COALESCE(u.baslangic_ts, u.created_at) as kayit_ts
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON v.id = u.vardiya_id
        WHERE {sart_vardiya}
        ORDER BY v.tarih DESC, u.referans_kodu ASC, v.robot_no ASC, v.operator_adi ASC
    ''', param_vardiya).fetchall()
    # PROSES ADIMI (2026-08-21): 'Üretim Detayı' tablosu tel'de adım sütunu
    # gösteriyor (eski 'Operatör Bazlı Üretim' paneli kaldırıldı, sütunu buraya
    # taşındı). Adım hat adından türer — tel_proses tek kaynak, istemci kendi
    # kopyasını tutmaz.
    # 'grup' = Kayıtlar sayfasındaki kırılım başlığı (tel'de proses adımı, diğer
    # bölümlerde makine) — Excel indirmesiyle BİREBİR aynı kural (kayit_grubu).
    # 'makine' = OPERATÖRÜN SEÇTİĞİ ad (2026-08-25). Hattı üretim kaydında
    # seçilen bölümlerde v.robot_no sabit hattır ('TK1 Montaj', 'Tel Üretimi') ve
    # ekranda onu göstermek operatörün gördüğü adla ('MONTAJ - 3', 'Kapama 5')
    # tutmuyordu; filtre de vardiyanın robot_no'suna baktığı için artık
    # kullanılmayan eski hat adları ('LF-LFP', 'Pull', 'Kapama 1') listede
    # kalıyordu. Diğer bölümlerde kayit_hatti zaten robot_no'yu döndürür → fark yok.
    # grup/adim SATIRIN KENDİ bölümünden hesaplanır — çoklu bölüm seçiliyken
    # istek parametresi tek bir bölümü göstermez.
    uretim_detay_listesi = [
        {**dict(r),
         'makine': kayit_hatti(r['robot_no'], r['istasyon']),
         'adim': tel_adim_etiketi(kayit_hatti(r['robot_no'], r['istasyon'])),
         'grup': kayit_grubu(r['bolum'], r['robot_no'], r['istasyon'])}
        for r in uretim_detay_listesi
    ]

    # Robot + Referans bazlı üretim kırılımı
    # İSTASYON DA KIRILIMA GİRER (2026-08-25): hattı üretim kaydında seçilen
    # bölümlerde v.robot_no sabit hattır — yalnız onunla gruplayınca bu tablo
    # 'Tel Üretimi' başlığı altında TEK öbek oluyordu. 'makine' alanı kaydın
    # gerçek makinesini taşır; panel başlığı ondan yazılır.
    # 'grup' de eklenir: panel bu tabloyu üretim listesiyle AYNI süzgeçten
    # geçiriyor (makine + proses adımı) — alanlar aynı adlarda olmalı.
    robot_referans_uretim = [
        {**dict(r),
         'makine': kayit_hatti(r['robot_no'], r['istasyon']),
         'grup': kayit_grubu(r['bolum'], r['robot_no'], r['istasyon'])}
        for r in c.execute(f'''
        SELECT v.robot_no,
               COALESCE(v.bolum, 'kaynak') as bolum,
               COALESCE(u.istasyon, 0) as istasyon,
               u.referans_kodu,
               SUM(u.ok_adet)  as toplam_ok,
               SUM(u.nok_adet) as toplam_nok,
               SUM(u.ok_adet + u.nok_adet) as toplam_uretim,
               ROUND(AVG(u.cycle_time_sn), 0) as ort_cycle_time_sn
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON v.id = u.vardiya_id
        WHERE {sart_vardiya}
        GROUP BY v.robot_no, COALESCE(v.bolum, 'kaynak'),
                 COALESCE(u.istasyon, 0), u.referans_kodu
        ORDER BY COALESCE(v.bolum, 'kaynak'), v.robot_no,
                 COALESCE(u.istasyon, 0), toplam_uretim DESC
    ''', param_vardiya).fetchall()]

    # Robot + Duruş bazlı kırılım (Güncellendi: Tekil kayıt - Düzenlenebilir)
    robot_durus_kirilim = c.execute(f'''
        SELECT d.id as durus_id,
               v.robot_no,
               d.durus_sebebi,
               d.durus_tipi,
               d.sure_dk as toplam_sure,
               v.operator_adi,
               1 as adet
        FROM duruslar d
        JOIN vardiyalar v ON v.id = d.vardiya_id
        WHERE {sart_vardiya}
        ORDER BY v.robot_no, d.sure_dk DESC
    ''', param_vardiya).fetchall()

    # Vardiya kayıtları (OEE listesi). LİMİT VAR çünkü her satır için hesapla_oee
    # ayrı sorgu kümesi çalıştırıyor — sınırsız aralık paneli dondurur.
    # ?vardiya_limit= ile yükseltilebilir (Kayıtlar sayfası yükseltir): eski sabit
    # 50, geniş tarih aralığında ARANAN VARDİYAYI LİSTEDEN DÜŞÜRÜYORDU ve
    # kullanıcı "sil butonu çıkmıyor" diye bildiriyordu — satırın kendisi yoktu.
    try:
        _v_limit = int(request.args.get('vardiya_limit', 50) or 50)
    except (TypeError, ValueError):
        _v_limit = 50
    _v_limit = max(1, min(1000, _v_limit))
    son_vardiyalar = c.execute(
        f"SELECT v.id, COALESCE(v.bolum,'kaynak') bolum FROM vardiyalar v "
        f'WHERE {sart_vardiya} ORDER BY v.tarih DESC, v.id DESC LIMIT ?',
        param_vardiya + [_v_limit]
    ).fetchall()

    # HANGİ MAKİNEDE ÜRETİLDİ (kullanıcı 2026-08-21) — TK1'de ve pres/plastik/
    # lazer'de vardiyanın robot_no'su SABİT HAT adıdır ('Tel Üretimi',
    # 'Pres Abkant'); gerçek makine her ÜRETİM KAYDINDA (istasyon) durur.
    # Kayıtlar listesi bölüm adını gösterince "hangi makinede üretildi" bilgisi
    # kayboluyordu. Bir vardiyada birden çok makine kullanılabildiği için TEKİL
    # değil LİSTE döner (operatör gün içinde makine değiştirebiliyor).
    vid_listesi = [r['id'] for r in son_vardiyalar]
    makine_map = {}
    if vid_listesi:
        _yer = ','.join('?' * len(vid_listesi))
        for _r in c.execute(
                f"SELECT u.vardiya_id, v.robot_no, u.istasyon, SUM(COALESCE(u.ok_adet,0)) ok "
                f"FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id "
                f"WHERE u.vardiya_id IN ({_yer}) GROUP BY u.vardiya_id, u.istasyon",
                vid_listesi).fetchall():
            ad = kayit_makine_ad(_r['robot_no'], _r['istasyon'] or 0)
            if not ad:
                continue          # sabit hatlı değil → vardiyanın hattı zaten doğru
            makine_map.setdefault(_r['vardiya_id'], []).append((ad, _r['ok'] or 0))
    # En çok üretilen makine başa — listede ilk görünen o olsun
    for _vid, _lst in makine_map.items():
        _lst.sort(key=lambda x: -x[1])

    oee_listesi = []
    for row in son_vardiyalar:
        oee_data = hesapla_oee(row['id'])
        if oee_data:
            _mak = [ad for ad, _ in makine_map.get(row['id'], [])]
            oee_listesi.append({
                'vardiya_id': oee_data['vardiya_id'],
                'tarih': oee_data['tarih'],
                'vardiya': oee_data['vardiya_turu'],
                'robot': oee_data['robot_no'],
                'bolum': row['bolum'],        # çoklu bölüm seçiliyken satır hangi bölüm
                # cycle süresi tanımsız üretim → OEE BİLİNMİYOR; ortalama/havuza girmez (2026-09-15)
                'olculebilir': oee_data.get('olculebilir', True),
                'ct_tanimsiz_ref': oee_data.get('ct_tanimsiz_ref', []),
                'ct_tanimsiz_adet': oee_data.get('ct_tanimsiz_adet', 0),
                'olculemez_neden': oee_data.get('olculemez_neden', ''),

                'makineler': _mak,            # boşsa robot_no zaten makinedir
                'operator': oee_data['operator'],
                'baslangic_saati': oee_data.get('baslangic_saati', ''),
                'bitis_saati': oee_data.get('bitis_saati', ''),
                'oee': oee_data['oee'],
                'availability': oee_data['availability'],
                'performance': oee_data['performance'],
                'quality': oee_data['quality'],
                # OEE BİLEŞENLERİ (2026-08-21): Fabrika Özeti'ndeki "Genel OEE"
                # bölüm ortalamalarının ORTALAMASI OLARAK hesaplanamaz — 1
                # vardiyalık bir bölüm 12 vardiyalık bölümle aynı ağırlığı taşır
                # ve rakam anlamını yitirir. İstemci bu bileşenleri TÜM bölümler
                # boyunca toplayıp formülü bir kez uygular (analiz._topla kalıbı).
                'net_plan_dk': oee_data.get('net_plan_dk', 0),
                'calisma_dk': oee_data.get('calisma_suresi_dk', 0),
                # KIRPILMIŞ gönderilir (kullanıcı 2026-08-25): bir vardiya kendi
                # çalışma süresinden fazlasını üretmiş sayılamaz. Ham değer
                # gönderilseydi cycle time'ı cömert bir vardiya (%199) havuzda
                # cycle'ı tanımsız vardiyaları sübvanse eder ve Genel OEE
                # olduğundan ~30 puan yüksek çıkardı. Kural analiz._topla ile AYNI.
                'gercek_uretim_sn': min(oee_data.get('gercek_uretim_sn', 0),
                                        oee_data.get('calisma_suresi_dk', 0) * 60),
                'gercek_uretim_sn_ham': oee_data.get('gercek_uretim_sn', 0),
                'ok': oee_data['toplam_ok'],
                'nok': oee_data['toplam_nok'],
                'hedef': oee_data['toplam_hedef'],
                'planli_durus_dk': oee_data.get('planli_durus_dk', 0),
                'plansiz_durus_dk': oee_data.get('plansiz_durus_dk', 0),
                'durus_dk': oee_data.get('planli_durus_dk', 0) + oee_data.get('plansiz_durus_dk', 0),
            })


    conn.close()

    # GENEL OEE'YE İŞLEME GİRMEZ (kullanıcı 2026-08-27 tekrar istedi; kural
    # analiz.OEE_DISI_BOLUMLER ile AYNI): cycle süreleri tanımsız olduğu için
    # işlemenin her vardiyası %0 performans üretir ve bölümsüz çağrıda ortalamayı
    # aşağı çekerdi. Dashboard kahramanı bunu istemcide zaten dışlıyordu; burada
    # sunucudaki ort_oee da aynı kurala bağlanır — iki taraf ayrışmasın.
    # BÖLÜM AÇIKÇA SEÇİLDİYSE dahil: 'isleme'yi filtrede seçen kişi onun
    # rakamını istemektedir; vardiya LİSTESİNE dokunulmaz (Kayıtlar satırları
    # eksiksiz kalır), yalnız ortalama havuzu daralır.
    try:
        from analiz import OEE_DISI_BOLUMLER as _oee_disi
    except Exception:
        _oee_disi = ('isleme',)
    _havuz = (oee_listesi if bolumler
              else [o for o in oee_listesi if o.get('bolum') not in _oee_disi])
    # ÖLÇÜLEMEYEN vardiya (üretimi var, hiçbir referansın cycle süresi yok) ortalamaya
    # GİRMEZ (2026-09-15 metal: 300T %86 + 550T %0 → %43 görünüyordu). Liste aşağıda.
    _havuz = [o for o in _havuz if o.get('olculebilir', True)]
    ort_oee = round(sum(o['oee'] for o in _havuz) / len(_havuz), 1) if _havuz else 0

    return jsonify({
        'tarih_aralik': {'bas': tarih_bas, 'bit': tarih_bit},
        'vardiya_sayisi': vardiya_sayisi,
        'ort_oee': ort_oee,
        # ort_oee'ye GİRMEYEN ölçülemeyen vardiyalar (cycle süresi tanımsız) — panel yazar
        'ort_oee_olculemeyen': [{'robot': o.get('robot'), 'makineler': o.get('makineler') or [],
                                 'bolum': o.get('bolum'), 'ct_tanimsiz_ref': o.get('ct_tanimsiz_ref', []),
                                 'tarih': o.get('tarih'), 'neden': o.get('olculemez_neden', '')}
                                for o in oee_listesi if not o.get('olculebilir', True)],
        # Son günlük rapor maili gönderilemediyse Fabrika Özeti bandında görünür
        'mail_uyari': _mail_uyari(),
        # ort_oee havuzundan dışlanan bölümler — panel dürüstçe yazabilsin
        'ort_oee_haric': ([] if bolumler else
                          sorted({o.get('bolum') for o in oee_listesi
                                  if o.get('bolum') in _oee_disi})),
        'robot_uretim': [dict(r) for r in robot_uretim],
        # Kırılım için robot_uretim yerine BUNU kullanın: hattı üretim kaydında
        # seçilen bölümlerde robot_uretim tek satırdır (bkz. grup_uretim açıklaması).
        'grup_uretim': grup_uretim,
        # Bu bölümde makine/hat ÜRETİM KAYDINDA mı seçiliyor? Panel filtresi ve
        # tablo başlığı buna göre kurulur (etiket boşsa hat vardiyada seçilir).
        'makine_etiketi': kayit_makine_etiketi(
            lokasyon, (bolumler[0] if len(bolumler) == 1 else (bolum or 'kaynak')),
            [r['robot_no'] for r in robot_uretim]),
        # Çoklu bölümde tek etiket anlamsız — her bölümün kendi terimi
        # ('Masa' / 'Makine' / '' = hat vardiyada seçilir).
        'makine_etiketleri': {_b: kayit_makine_etiketi(lokasyon, _b)
                              for _b in (bolumler or [])},
        'secili_bolumler': bolumler,
        'referans_uretim': [dict(r) for r in referans_uretim],
        'operator_uretim': operator_uretim,   # operatör × hat/adım × referans (2026-08-04)
        'uretim_detay_listesi': uretim_detay_listesi,
        'robot_referans_uretim': robot_referans_uretim,
        'durus_dagilim': [dict(r) for r in durus_dagilim],
        'durus_tipi_ozet': [dict(r) for r in durus_tipi_ozet],
        'robot_durus_kirilim': [dict(r) for r in robot_durus_kirilim],
        'vardiyalar': oee_listesi
    })


# ─────────────────────────────────────────────────────────────
# OPERATÖR SÜRE BİRLEŞTİRME (kullanıcı 2026-08-21)
# ─────────────────────────────────────────────────────────────
# Gerekçe ve kurallar analiz.py'de (bkz. _operator_zamani açıklaması). Burası
# Raporlar sayfasının operatör tablosu için aynı hesabı yapar; formül tek yerde
# dursun diye analiz.py'nin yardımcıları kullanılır.


def _operator_sure_birlestir(conn, v_rows):
    """(calisma_dk, planli_dk, plansiz_dk) — robot destekli paralel vardiyalarda
    süre BİR KEZ sayılır. 'Robotla Çalışıyor' işaretsiz vardiyalarda toplama."""
    import analiz as _an
    kayitlar = []
    for x in v_rows:
        try:
            robotlu = int(x['robotla_calisiyor'] or 0) == 1
        except (KeyError, IndexError, TypeError):
            robotlu = False       # eski DB (kolon yok) → eski davranış
        kayitlar.append({
            'tarih': x['tarih'],
            'baslangic': x['baslangic_saati'],
            'toplam_dk': _vardiya_efektif_dk(x),
            'planli_dk': 0, 'plansiz_dk': 0, 'robotlu': robotlu, 'duruslar': [],
            '_id': x['id'],
        })
    kmap = {k['_id']: k for k in kayitlar}
    if kmap:
        yer = ','.join('?' * len(kmap))
        for d in conn.execute(
                f"SELECT vardiya_id, COALESCE(sure_dk,0) AS sure_dk, durus_tipi, "
                f"       baslangic_ts, bitis_ts FROM duruslar WHERE vardiya_id IN ({yer})",
                list(kmap)).fetchall():
            k = kmap.get(d['vardiya_id'])
            if not k:
                continue
            tip = 'planli' if (d['durus_tipi'] or 'plansiz') == 'planli' else 'plansiz'
            k[tip + '_dk'] += d['sure_dk']
            k['duruslar'].append({'tip': tip, 'dk': d['sure_dk'],
                                  'bas_ts': d['baslangic_ts'], 'bit_ts': d['bitis_ts']})
    return _an._operator_zamani(kayitlar)


# ─────────────────────────────────────────────────────────────
# RAPOR API
# ─────────────────────────────────────────────────────────────

@app.route('/api/rapor', methods=['GET'])
def rapor_api():
    """Rapor verisi: operator, referans veya teep."""
    rapor_tipi = request.args.get('rapor_tipi', 'operator')
    tarih_bas = request.args.get('tarih_bas', date.today().isoformat())
    tarih_bit = request.args.get('tarih_bit', date.today().isoformat())
    robot = request.args.get('robot', '')
    operator_filtre = request.args.get('operator', '')
    bolum = request.args.get('bolum', '')
    lokasyon = request.args.get('lokasyon', '')

    conn = get_db()
    c = conn.cursor()

    # Temel vardiya filtresi
    sart = 'v.tarih BETWEEN ? AND ?'
    params = [tarih_bas, tarih_bit]
    if robot:
        sart += ' AND v.robot_no = ?'
        params.append(robot)
    if operator_filtre:
        sart += ' AND v.operator_adi = ?'
        params.append(operator_filtre)
    if bolum:
        sart += " AND COALESCE(v.bolum, 'kaynak') = ?"
        params.append(bolum)
    if lokasyon:
        # TK1/TK2 montaj raporları karışmasın (operatör/referans/TEEP tüm tipler bu sartı paylaşır)
        sart += " AND COALESCE(v.lokasyon, 'TK2') = ?"
        params.append(lokasyon)

    # Rapor bugünü kapsıyorsa: açık vardiyaların auto sayaçlarını ÖNCE tazele —
    # operatör/referans/TEEP raporları canlı makine adetleriyle hesaplansın
    _bugun_r = date.today().isoformat()
    if tarih_bas <= _bugun_r <= tarih_bit:
        _acik_auto_vardiyalari_senkronla(conn, bolum or None, lokasyon or None)

    if rapor_tipi == 'operator':
        # Operator bazli rapor
        rows = c.execute(f'''
            SELECT v.operator_adi,
                   COUNT(DISTINCT v.id) as vardiya_sayisi,
                   SUM(v.toplam_sure_dk) as toplam_calisma_dk,
                   COALESCE(SUM(u.ok_adet), 0) as toplam_ok,
                   COALESCE(SUM(u.nok_adet), 0) as toplam_nok
            FROM vardiyalar v
            LEFT JOIN uretim_kayitlari u ON u.vardiya_id = v.id
            WHERE {sart}
            GROUP BY v.operator_adi
            ORDER BY toplam_ok DESC
        ''', params).fetchall()

        sonuclar = []
        for r in rows:
            op = r['operator_adi']
            # Bu operatorun vardiya id'lerini al
            vp = list(params)
            v_sart = sart + " AND v.operator_adi = ?"
            vp.append(op)
            v_rows = c.execute(
                f'SELECT v.* FROM vardiyalar v WHERE {v_sart}', vp
            ).fetchall()
            vids = [x['id'] for x in v_rows]
            # ── 1 OPERATÖR ÷ 2 MAKİNE (kullanıcı 2026-08-21) ──────────────────
            # Metal enjeksiyonda robot parçayı aldığı için bir operatör iki
            # makineye bakabiliyor ve İKİ vardiya açıyor. Süreleri TOPLANIRSA
            # 07:00-16:00 çalışan kişi 18 saat görünür; adet/saat ve performans
            # yarıya iner. 'Robotla Çalışıyor' işaretli vardiyalarda süre ve duruş
            # BİRLEŞTİRİLİR (union), toplanmaz. İşaretsiz vardiyalar eskisi gibi.
            # Aynı kural analiz.py'de de var (_operator_zamani) — Operatör
            # Performansı sayfası ile bu rapor aynı sayıyı göstermeli.
            efektif_calisma_dk, planli, plansiz = _operator_sure_birlestir(conn, v_rows)

            # OEE ortalamasi
            oee_list = []
            avail_list = []
            perf_list = []
            qual_list = []
            for vid in vids:
                oee_d = hesapla_oee(vid)
                if oee_d and oee_d.get('olculebilir', True):     # ölçülemeyen vardiya ortalamaya girmez
                    oee_list.append(oee_d['oee'])
                    avail_list.append(oee_d['availability'])
                    perf_list.append(oee_d['performance'])
                    qual_list.append(oee_d['quality'])

            ort_oee = round(sum(oee_list) / len(oee_list), 1) if oee_list else 0
            ort_avail = round(sum(avail_list) / len(avail_list), 1) if avail_list else 0
            ort_perf = round(sum(perf_list) / len(perf_list), 1) if perf_list else 0
            ort_qual = round(sum(qual_list) / len(qual_list), 1) if qual_list else 0

            toplam_uretim = (r['toplam_ok'] or 0) + (r['toplam_nok'] or 0)
            sonuclar.append({
                'operator': op,
                'vardiya_sayisi': r['vardiya_sayisi'],
                'toplam_calisma_dk': efektif_calisma_dk,
                'toplam_ok': r['toplam_ok'] or 0,
                'toplam_nok': r['toplam_nok'] or 0,
                'toplam_uretim': toplam_uretim,
                'planli_durus_dk': planli,
                'plansiz_durus_dk': plansiz,
                'ort_oee': ort_oee,
                'ort_availability': ort_avail,
                'ort_performance': ort_perf,
                'ort_quality': ort_qual,
            })
        conn.close()
        return jsonify({'rapor_tipi': 'operator', 'tarih': {'bas': tarih_bas, 'bit': tarih_bit}, 'veriler': sonuclar})

    elif rapor_tipi == 'referans':
        # Referans bazli rapor
        rows = c.execute(f'''
            SELECT u.referans_kodu,
                   SUM(u.ok_adet) as toplam_ok,
                   SUM(u.nok_adet) as toplam_nok,
                   SUM(u.ok_adet + u.nok_adet) as toplam_uretim,
                   ROUND(AVG(u.cycle_time_sn), 1) as ort_ct,
                   GROUP_CONCAT(DISTINCT v.robot_no) as robotlar,
                   GROUP_CONCAT(DISTINCT v.operator_adi) as operatorler,
                   COUNT(DISTINCT v.id) as vardiya_sayisi
            FROM uretim_kayitlari u
            JOIN vardiyalar v ON v.id = u.vardiya_id
            WHERE {sart}
            GROUP BY u.referans_kodu
            ORDER BY toplam_uretim DESC
        ''', params).fetchall()

        sonuclar = []
        for r in rows:
            toplam = (r['toplam_ok'] or 0) + (r['toplam_nok'] or 0)
            kalite = round((r['toplam_ok'] or 0) / toplam * 100, 1) if toplam > 0 else 0
            # Hedef CT'yi referans listesinden al — rapor lokasyon filtreliyse o tesisin satırı
            # (composite UNIQUE sonrası aynı kod TK1+TK2'de olabilir)
            # Kod yazımı (boşluk/harf) farkı ve başka bölümün süresi karışmasın: önce
            # raporun bölümündeki satır, yoksa süresi tanımlı herhangi biri.
            ref_row = c.execute(
                "SELECT hedef_cycle_time_sn FROM referans_listesi "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND (?='' OR COALESCE(lokasyon,'TK2')=?) "
                "ORDER BY (COALESCE(bolum,'kaynak')=?) DESC, (COALESCE(hedef_cycle_time_sn,0)>0) DESC LIMIT 1",
                (r['referans_kodu'], lokasyon, lokasyon, bolum)).fetchone()
            hedef_ct = ref_row['hedef_cycle_time_sn'] if ref_row else 0

            sonuclar.append({
                'referans_kodu': r['referans_kodu'],
                'toplam_ok': r['toplam_ok'] or 0,
                'toplam_nok': r['toplam_nok'] or 0,
                'toplam_uretim': toplam,
                'kalite_pct': kalite,
                'ort_ct': r['ort_ct'] or 0,
                'hedef_ct': hedef_ct or 0,
                'robotlar': r['robotlar'] or '',
                'operatorler': r['operatorler'] or '',
                'vardiya_sayisi': r['vardiya_sayisi'],
            })
        conn.close()
        return jsonify({'rapor_tipi': 'referans', 'tarih': {'bas': tarih_bas, 'bit': tarih_bit}, 'veriler': sonuclar})

    elif rapor_tipi == 'teep':
        # TEEP Selalesi
        # 2026-12-23 DÜZELTME: (1) takvim süresi MAKİNE SAYISIYLA çarpılır — tek makinelik
        # takvime 40 makinenin vardiyası sığdırılıyor, TEEP %516 çıkıyordu; (2) süreler
        # hesapla_oee'den gelir — eski LEFT JOIN aynı kod birden çok bölümde kayıtlıysa
        # üretimi katlıyor (TK1 plastik 1,37 kat), telin adım/hat süresini hiç görmüyordu;
        # (3) vardiya başına kırpma ve 'ölçülemeyen vardiya' kuralı diğer OEE'lerle aynı.
        from datetime import timedelta
        d_bas = datetime.strptime(tarih_bas, '%Y-%m-%d').date()
        d_bit = datetime.strptime(tarih_bit, '%Y-%m-%d').date()
        gun_sayisi = max((d_bit - d_bas).days + 1, 1)

        tum = [o for o in (hesapla_oee(r['id']) for r in c.execute(
            f'SELECT v.id FROM vardiyalar v WHERE {sart}', params).fetchall()) if o]
        olculen = [o for o in tum if o.get('olculebilir', True)]
        olculen_id = {o['vardiya_id'] for o in olculen}

        # Çalışan makineler: hattı üretim kaydında seçilen bölümlerde kaydın makinesi
        makineler = set()
        for r in c.execute(f'''
                SELECT DISTINCT v.id, COALESCE(v.lokasyon,'TK2') AS lok, COALESCE(v.bolum,'kaynak') AS bolum,
                       v.robot_no, COALESCE(u.istasyon,0) AS istasyon
                FROM vardiyalar v LEFT JOIN uretim_kayitlari u ON u.vardiya_id = v.id
                WHERE {sart}''', params).fetchall():
            if r['id'] in olculen_id:
                makineler.add((r['lok'], r['bolum'], kayit_hatti(r['robot_no'], r['istasyon'])))
        # Hattı seçilmemiş eski kayıt, aynı bölümde makinesi belli kayıt varken ayrı makine sayılmaz
        makineler = {m for m in makineler
                     if m[2] not in HAT_MAKINELERI
                     or not any(n[:2] == m[:2] and n[2] != m[2] for n in makineler)}
        makine_sayisi = max(len(makineler), 1)
        takvim_dk = gun_sayisi * 24 * 60 * makine_sayisi

        # 2-6) Vardiya, duruş ve çalışma süreleri
        toplam_vardiya_dk = sum(o['toplam_vardiya_dk'] for o in olculen)
        net_plan_dk = sum(o['net_plan_dk'] for o in olculen)
        planli_durus_dk = toplam_vardiya_dk - net_plan_dk
        fiili_calisma_dk = sum(o['calisma_suresi_dk'] for o in olculen)
        plansiz_durus_dk = net_plan_dk - fiili_calisma_dk

        # 7) Üretim: ölçülemeyen vardiyaların adedi de TOPLAMDA görünür
        toplam_ok = sum(o['toplam_ok'] for o in tum)
        toplam_nok = sum(o['toplam_nok'] for o in tum)
        toplam_uretim = toplam_ok + toplam_nok
        ideal_uretim_dk = sum(min(o['gercek_uretim_sn'] / 60, o['calisma_suresi_dk']) for o in olculen)

        # Performans kaybi
        performans_kaybi_dk = max(0, fiili_calisma_dk - ideal_uretim_dk)

        # Kalite kaybi
        kalite_kaybi_dk = (toplam_nok / toplam_uretim * ideal_uretim_dk) if toplam_uretim > 0 else 0

        # Net degerli uretim suresi
        net_uretim_dk = max(0, ideal_uretim_dk - kalite_kaybi_dk)

        # TEEP
        teep_pct = round((net_uretim_dk / takvim_dk) * 100, 1) if takvim_dk > 0 else 0
        # OEE (referans)
        oee_pct = round((net_uretim_dk / net_plan_dk) * 100, 1) if net_plan_dk > 0 else 0
        # Loading (kullanim orani)
        loading_pct = round((toplam_vardiya_dk / takvim_dk) * 100, 1) if takvim_dk > 0 else 0
        # Kullanilabilirlik icin dururm sayilari
        plansiz_durus_kalemler = c.execute(f'''
            SELECT d.durus_sebebi, SUM(d.sure_dk) as toplam, COUNT(*) as adet
            FROM duruslar d JOIN vardiyalar v ON v.id = d.vardiya_id
            WHERE {sart} AND d.durus_tipi = 'plansiz'
            GROUP BY d.durus_sebebi ORDER BY toplam DESC
        ''', params).fetchall()
        planli_durus_kalemler = c.execute(f'''
            SELECT d.durus_sebebi, SUM(d.sure_dk) as toplam, COUNT(*) as adet
            FROM duruslar d JOIN vardiyalar v ON v.id = d.vardiya_id
            WHERE {sart} AND d.durus_tipi = 'planli'
            GROUP BY d.durus_sebebi ORDER BY toplam DESC
        ''', params).fetchall()

        conn.close()

        # Uretilmeyen sure (takvimde olup vardiyaya alinmamis)
        uretilmeyen_dk = max(0, takvim_dk - toplam_vardiya_dk)

        return jsonify({
            'rapor_tipi': 'teep',
            'tarih': {'bas': tarih_bas, 'bit': tarih_bit},
            'gun_sayisi': gun_sayisi,
            'makine_sayisi': makine_sayisi,
            'olculemeyen_vardiya': len(tum) - len(olculen),
            'selale': {
                'takvim_dk': takvim_dk,
                'uretilmeyen_dk': round(uretilmeyen_dk, 1),
                'toplam_vardiya_dk': round(toplam_vardiya_dk, 1),
                'planli_durus_dk': round(planli_durus_dk, 1),
                'net_plan_dk': round(net_plan_dk, 1),
                'plansiz_durus_dk': round(plansiz_durus_dk, 1),
                'fiili_calisma_dk': round(fiili_calisma_dk, 1),
                'performans_kaybi_dk': round(performans_kaybi_dk, 1),
                'kalite_kaybi_dk': round(kalite_kaybi_dk, 1),
                'net_uretim_dk': round(net_uretim_dk, 1),
            },
            'yuzde': {
                'teep': teep_pct,
                'oee': oee_pct,
                'loading': loading_pct,
            },
            'uretim': {
                'toplam_ok': toplam_ok,
                'toplam_nok': toplam_nok,
                'toplam_uretim': toplam_uretim,
            },
            'plansiz_kalemler': [dict(r) for r in plansiz_durus_kalemler],
            'planli_kalemler': [dict(r) for r in planli_durus_kalemler],
        })

    conn.close()
    return jsonify({'hata': 'Gecersiz rapor_tipi'}), 400


# ─────────────────────────────────────────────────────────────
# GÜNLÜK ÜRETİM RAPORU (Excel Görünümü) API
# ─────────────────────────────────────────────────────────────

def _tk1_montaj_ek_satirlar(conn, tarih, vardiya_turu):
    """TK1 montaj raporuna eklenecek Son Montaj 4/5 (tel) satırları —
    gunluk_rapor_detay ile aynı gruplama (hat, operatör, kod, istasyon).
    Kod eki ('SON MONTAJ') atılır: montaj raporunda adım zaten masa adından
    belli. Bkz. TK1_MONTAJ_RAPOR_EK_MASALAR."""
    rows = conn.execute("""
        SELECT v.robot_no, v.operator_adi, u.referans_kodu,
               SUM(u.ok_adet) as ok_toplam, SUM(u.nok_adet) as nok_toplam,
               SUM(u.tamir_adet) as tamir_toplam, COALESCE(u.istasyon, 0) as istasyon
        FROM vardiyalar v
        JOIN uretim_kayitlari u ON v.id = u.vardiya_id
        WHERE v.tarih = ?
          AND UPPER(REPLACE(REPLACE(v.vardiya_turu,'ü','u'),'Ü','U')) =
              UPPER(REPLACE(REPLACE(?,'ü','u'),'Ü','U'))
          AND COALESCE(v.bolum, 'kaynak') = 'tel'
          AND COALESCE(v.lokasyon, 'TK2') = 'TK1'
        GROUP BY v.robot_no, v.operator_adi, u.referans_kodu, COALESCE(u.istasyon, 0)
        ORDER BY istasyon, v.operator_adi
    """, (tarih, vardiya_turu)).fetchall()
    out = []
    for r in rows:
        if kayit_hatti(r['robot_no'], r['istasyon']) not in TK1_MONTAJ_RAPOR_EK_MASALAR:
            continue
        d = dict(r)
        d['referans_kodu'] = tel_ek_ayikla(r['referans_kodu'] or '') or (r['referans_kodu'] or '')
        out.append(d)
    return out


def _rapor_duruslari(conn, tarih, vardiya_turu, bolum, lokasyon, adim='', hat=''):
    """Günlük raporun 2. sayfası (kullanıcı 2026-09-08): o gün/vardiya/bölüm/
    tesisteki duruşlar. Saat: zaman damgası (baslangic_ts/bitis_ts) varsa
    ondan, yoksa operatörün yazdığı başlangıç saati + süre. Sıra: hat, saat.

    MAKİNE/ADIM BAZLI RAPOR (kullanıcı 2026-09-09: "makine bazlı üretim raporu
    paylaşırken bütün bölümlerin duruşları geliyor"): duruş VARDİYAYA yazılır,
    makinesi yoktur. Seçili adım/hat için vardiyanın o günkü ÜRETİM kayıtlarının
    makinesine bakılır: seçilen adımda/hatta kaydı olan vardiyaların duruşları
    kalır. Aynı vardiyada iki adım çalışıldıysa duruş ikisinde de görünür
    (bölünemez); hiç üretim kaydı olmayan vardiyanın makinesi bilinemez, o
    yalnız bölüm raporunda kalır."""
    try:
        rows = conn.execute("""
            SELECT v.id vid, v.robot_no, v.operator_adi, d.durus_sebebi, COALESCE(d.aciklama,'') aciklama,
                   COALESCE(d.sure_dk,0) sure_dk, COALESCE(d.baslangic_saati,'') baslangic_saati,
                   COALESCE(d.durus_tipi,'plansiz') durus_tipi,
                   COALESCE(d.baslangic_ts,'') baslangic_ts, COALESCE(d.bitis_ts,'') bitis_ts
            FROM duruslar d JOIN vardiyalar v ON v.id = d.vardiya_id
            WHERE v.tarih = ?
              AND UPPER(REPLACE(REPLACE(v.vardiya_turu,'ü','u'),'Ü','U')) =
                  UPPER(REPLACE(REPLACE(?,'ü','u'),'Ü','U'))
              AND COALESCE(v.bolum,'kaynak') = ?
              AND COALESCE(v.lokasyon,'TK2') = ?
            ORDER BY v.robot_no, COALESCE(NULLIF(d.baslangic_ts,''), d.baslangic_saati), d.id
        """, (tarih, vardiya_turu, bolum, lokasyon or 'TK2')).fetchall()
    except Exception as e:
        print(f'[RAPOR] duruş listesi okunamadı: {e}')
        return []
    if (adim or hat) and rows:
        try:
            vids = sorted({r['vid'] for r in rows})
            uygun = set()
            for u in conn.execute(
                    f"SELECT u.vardiya_id, v.robot_no, COALESCE(u.istasyon,0) istasyon "
                    f"FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id "
                    f"WHERE u.vardiya_id IN ({','.join('?' * len(vids))})", vids).fetchall():
                h = kayit_hatti(u['robot_no'], u['istasyon'])
                if hat and h != hat:
                    continue
                if adim and tel_hat_adimi(h) != adim:
                    continue
                uygun.add(u['vardiya_id'])
            rows = [r for r in rows if r['vid'] in uygun]
        except Exception as e:
            print(f'[RAPOR] duruş makine süzgeci atlandı: {e}')
    out = []
    for r in rows:
        bas = (r['baslangic_ts'] or '')[11:16] or (r['baslangic_saati'] or '')[:5]
        bit = (r['bitis_ts'] or '')[11:16]
        if not bit and bas and r['sure_dk']:
            try:
                t0 = datetime.strptime(bas, '%H:%M')
                bit = (t0 + timedelta(minutes=int(r['sure_dk']))).strftime('%H:%M')
            except ValueError:
                bit = ''
        out.append({'hat': r['robot_no'] or '', 'operator': r['operator_adi'] or '',
                    'sebep': r['durus_sebebi'] or '', 'aciklama': r['aciklama'] or '',
                    'sure_dk': int(r['sure_dk'] or 0), 'tip': r['durus_tipi'] or 'plansiz',
                    'baslangic': bas, 'bitis': bit})
    return out


@app.route('/api/rapor/gunluk_detay', methods=['GET'])
def gunluk_rapor_detay():
    """Belirli bir tarih, vardiya ve bolum icin uretim detaylarini getirir.
    Sira (key) bolume gore degisir:
      - kaynak: 1..9, M
      - montaj: o gun calisan distinct hat'lar (HAT 1, HAT 2 ...)
      - metal:  300T, 400T, 550T, Şerit Testere
    """
    tarih = request.args.get('tarih')
    vardiya_turu = request.args.get('vardiya')
    bolum = (request.args.get('bolum') or 'kaynak').strip()
    if bolum not in GECERLI_BOLUMLER:
        bolum = 'kaynak'
    # Lokasyon verilmezse TK2 varsay: TK1 vardiyaları da bolum='montaj' olduğundan
    # filtresiz sorgu TK1 operatörlerini TK2 montaj raporuna karıştırıyordu.
    # (TK1 raporu isteyen istemciler — mobil/rapor sayfası — lokasyon=TK1 gönderir.)
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'

    # ALT GRUP FILTRESI (kullanici 2026-08-21): "tel uretimi icin gunluk uretim
    # paylasilirken alt grup ozelinde de rapor paylasilabilsin — tam otomatik
    # makine icin ayri uretim raporu uretilebilsin."
    # Deger PROSES ADIMI'dir ('Kapama', 'Tam Otomatik'...), hat adi DEGIL: bir
    # adimin birden cok makinesi var (Kapama'da 12 pres) ve kullanici genelde
    # adimin tamamini istiyor. Tek makine istenirse ?hat= ile daraltilir.
    adim_filtre = (request.args.get('adim') or '').strip()
    hat_filtre = (request.args.get('hat') or '').strip()

    if not tarih or not vardiya_turu:
        return jsonify({'hata': 'tarih ve vardiya parametreleri zorunludur'}), 400

    try:
        conn = get_db()

        # Bugünün detayı isteniyorsa auto sayaçları tazele (canlı adetlerle raporla)
        if tarih == date.today().isoformat():
            _acik_auto_vardiyalari_senkronla(conn, bolum or None, lokasyon or None)

        # LAZER: makine vardiyada değil ÜRETİM KAYDINDA seçilir (istasyon 1..6) —
        # rapor makine bazında kırılır, gruplamaya istasyon eklenir.
        lazer_modu = (bolum == 'lazer')
        # HATTI ÜRETİM KAYDINDA SEÇİLEN BÖLÜMLER (2026-08-18: TK1 montaj + tel,
        # ayrıca plastik/pres): vardiya.robot_no sabit hattır, GERÇEK hat kaydın
        # istasyonundadır → gruplama istasyona göre yapılmalı, yoksa raporun
        # tamamı tek satıra ('TK1 Montaj') çöker.
        kayitta_hat = sabit_hat_adi(lokasyon, bolum)
        ist_modu = lazer_modu or bool(kayitta_hat)
        ist_kolon = ", COALESCE(u.istasyon, 0) as istasyon" if ist_modu else ""
        sql = f"""
            SELECT
                v.robot_no,
                v.operator_adi,
                u.referans_kodu,
                SUM(u.ok_adet)    as ok_toplam,
                SUM(u.nok_adet)   as nok_toplam,
                SUM(u.tamir_adet) as tamir_toplam{ist_kolon}
            FROM vardiyalar v
            LEFT JOIN uretim_kayitlari u ON v.id = u.vardiya_id
            WHERE v.tarih = ?
              AND UPPER(REPLACE(REPLACE(v.vardiya_turu,'ü','u'),'Ü','U')) =
                  UPPER(REPLACE(REPLACE(?,'ü','u'),'Ü','U'))
              AND COALESCE(v.bolum, 'kaynak') = ?
        """
        params = [tarih, vardiya_turu, bolum]
        if lokasyon:
            sql += " AND COALESCE(v.lokasyon, 'TK2') = ?"
            params.append(lokasyon)
        if ist_modu:
            sql += " GROUP BY v.robot_no, v.operator_adi, u.referans_kodu, COALESCE(u.istasyon, 0) ORDER BY istasyon, v.operator_adi"
        else:
            sql += " GROUP BY v.robot_no, v.operator_adi, u.referans_kodu ORDER BY v.robot_no, v.operator_adi"
        rows = conn.execute(sql, params).fetchall()
        # get_db() istek kapsamlıdır — burada KAPATILMAZ (teardown kapatır);
        # aşağıdaki duruş sorgusu da aynı bağlantıyı kullanır.

        # TK1 MONTAJ + SON MONTAJ 4/5 (kullanıcı 2026-09-08): tel bölümünde
        # kayıtlı iki masa montaj raporunun sonuna eklenir (yalnız rapor).
        if lokasyon == 'TK1' and bolum == 'montaj' and not (adim_filtre or hat_filtre):
            rows = list(rows) + _tk1_montaj_ek_satirlar(conn, tarih, vardiya_turu)

        # ── ALT GRUP SÜZGECİ (2026-08-21) ───────────────────────────────────
        # Adım, kaydın istasyonundan türüyor (istasyon → makine → tel adımı);
        # SQL'de çözülemez çünkü eşleme tel_proses'te. Satırlar kurulduktan
        # sonra Python'da süzülür — hem 'adim' (Kapama, Tam Otomatik…) hem tek
        # makine ('hat') destekli. ist_modu YOKSA (kaynak/metal gibi hattı
        # vardiyada seçilen bölümler) süzgeç ANLAMSIZDIR, uygulanmaz.
        # SEÇENEK LİSTESİ SÜZMEDEN ÖNCE hesaplanır — süzülmüş satırlardan
        # üretilseydi seçici tek seçeneğe çöker ve kullanıcı geri dönemezdi.
        _tum_adimlar = []
        if ist_modu and bolum == 'tel':
            for r in rows:
                _a = tel_hat_adimi(kayit_hatti(r['robot_no'], r['istasyon']))
                if _a and _a not in _tum_adimlar:
                    _tum_adimlar.append(_a)
            _tum_adimlar = ([a for a in TEL_ADIMLARI if a in _tum_adimlar]
                            + [a for a in _tum_adimlar if a not in TEL_ADIMLARI])

        if (adim_filtre or hat_filtre) and ist_modu:
            _suzulmus = []
            for r in rows:
                _h = kayit_hatti(r['robot_no'], r['istasyon'])
                if hat_filtre and _h != hat_filtre:
                    continue
                if adim_filtre and tel_hat_adimi(_h) != adim_filtre:
                    continue
                _suzulmus.append(r)
            rows = _suzulmus

        # Bolume gore robot/hat/makine sirasi
        if bolum == 'kaynak':
            robot_listesi = ['1','2','3','4','5','6','7','8','9','M']
        elif bolum == 'metal':
            robot_listesi = ['300T', '400T', '550T', 'Şerit Testere']
        elif lazer_modu:
            robot_listesi = [f'Lazer {i}' for i in range(1, 7)]
        elif kayitta_hat:
            # Yalnız O GÜN çalışılmış hatlar (22 tel hattının tamamını boş boş
            # listelemek raporu okunmaz yapar); sıra kanonik hat sırasıdır.
            _kanon = HAT_MAKINELERI.get(kayitta_hat, [])
            _gorulen = []
            for r in rows:
                _h = kayit_hatti(r['robot_no'], r['istasyon'])
                if _h and _h not in _gorulen:
                    _gorulen.append(_h)
            robot_listesi = ([h for h in _kanon if h in _gorulen]
                             + [h for h in _gorulen if h not in _kanon])
        else:  # montaj / isleme / pres
            # O gun calisan distinct hat'lari sirayla
            seen = []
            for r in rows:
                rn = (r['robot_no'] or '').strip()
                if rn and rn not in seen:
                    seen.append(rn)
            robot_listesi = seen

        rapor_data = {r: [] for r in robot_listesi}

        def normalize_robot_kaynak(r_no):
            r = str(r_no or '').strip().upper()
            for prefix in ('ABB-', 'ABB', 'ROBOT-', 'ROBOT'):
                if r.startswith(prefix):
                    tail = r[len(prefix):].strip()
                    if tail in robot_listesi:
                        return tail
            if r == 'M':
                return 'M'
            return r

        for row in rows:
            if bolum == 'kaynak':
                target_r = normalize_robot_kaynak(row['robot_no'])
            elif lazer_modu:
                # Kayıt hangi makinedeyse o gruba (istasyon 1..6 → 'Lazer N');
                # makinesiz eski/boş kayıtlar genel 'Lazer' grubuna düşer.
                ist = int(row['istasyon'] or 0)
                target_r = f'Lazer {ist}' if ist > 0 else 'Lazer'
            elif kayitta_hat:
                # Kaydın hattı (istasyon) — eski kayıtlarda vardiyanın hattına düşer
                target_r = kayit_hatti(row['robot_no'], row['istasyon'])
            else:
                target_r = (row['robot_no'] or '').strip()
            if not target_r:
                continue

            if not row['referans_kodu'] and (row['ok_toplam'] or 0) == 0:
                continue

            entry = {
                'operator':   row['operator_adi'] or '',
                'parca_kodu': row['referans_kodu'] or '',
                'adet':       row['ok_toplam']    or 0,
                'tamir':      row['tamir_toplam'] or 0,
                'hurda':      row['nok_toplam']   or 0,
            }

            if target_r not in rapor_data:
                rapor_data[target_r] = []
            rapor_data[target_r].append(entry)

        # ── TEL: ÜRÜN BAZLI ADIM KIRILIMI (kullanıcı 2026-08-18) ───────────────
        # Sorun: aynı 100 parçanın kapaması + son montajı ayrı satırlar olarak
        # yazılınca rapordaki TOPLAM 200 diyordu — adım adedi YAPILAN İŞTİR, ürün
        # adedi değil. Çözüm: satır = ÜRÜN (ek atılmış base kod), kolon = ADIM.
        # '93.TK.464 | Kapama 100 | Son Montaj 100' okunduğunda aynı 100 parçanın
        # iki adımı olduğu gözle görülür; kimse satırı toplamaz. Adım toplamları
        # ayrı verilir, TEK BİR genel toplam ÜRETİLMEZ.
        adim_kirilimi = None
        if bolum == 'tel':
            _satir = {}       # base kod -> {adim: adet}
            _op = {}          # base kod -> {adim: set(operatör)}
            _adim_toplam = {}
            for row in rows:
                kod = row['referans_kodu'] or ''
                adet = int(row['ok_toplam'] or 0)
                if not kod:
                    continue
                adim = tel_koddan_adim(kod) or tel_hat_adimi(
                    kayit_hatti(row['robot_no'], row['istasyon'])) or '—'
                base = tel_ek_ayikla(kod)
                _satir.setdefault(base, {}).setdefault(adim, 0)
                _satir[base][adim] += adet
                _op.setdefault(base, {}).setdefault(adim, set()).add(row['operator_adi'] or '')
                _adim_toplam[adim] = _adim_toplam.get(adim, 0) + adet
            adim_kirilimi = {
                'adimlar': [a for a in TEL_ADIMLARI if a in _adim_toplam]
                           + [a for a in _adim_toplam if a not in TEL_ADIMLARI],
                'satirlar': [
                    {'referans': b, 'adet': _satir[b],
                     'operatorler': {a: ', '.join(sorted(o)) for a, o in _op[b].items()}}
                    for b in sorted(_satir)
                ],
                'adim_toplam': _adim_toplam,
            }

        # ── DURUŞLAR (kullanıcı 2026-09-08): "TK1'de günlük üretim raporu
        # paylaşılırken ayrı bir sayfada duruşlar, duruş saatleri ve açıklamaları
        # da yazsın." Aynı gün/vardiya/bölüm/tesisin duruş kayıtları; 2. sayfa
        # kararı istemcide (rapor.html yalnız TK1'de ikinci görsel üretir).
        duruslar = _rapor_duruslari(conn, tarih, vardiya_turu, bolum, lokasyon,
                                    adim=(adim_filtre if ist_modu and bolum == 'tel' else ''),
                                    hat=(hat_filtre if ist_modu else ''))

        return jsonify({
            'tarih':   tarih,
            'vardiya': vardiya_turu,
            'bolum':   bolum,
            'siralama': robot_listesi,
            'duruslar': duruslar,
            'durus_toplam_dk': sum(int(d.get('sure_dk') or 0) for d in duruslar),
            'adim_kirilimi': adim_kirilimi,
            # Alt grup seçicisi için: o gün GERÇEKTEN çalışılmış adımlar
            # (22 hattın tamamını listelemek seçiciyi kullanışsız yapar).
            'adim_secenekleri': _tum_adimlar,
            'adim_filtre': adim_filtre or hat_filtre or '',
            'data':    rapor_data,
        })
    except Exception as e:
        # get_db() istek kapsamlı; burada kapatmak aynı istekteki sonraki
        # okumayı 'closed database' ile düşürürdü — teardown kapatır.
        return jsonify({'hata': f'Rapor hatasi: {str(e)}'}), 500


# ═════════════════════════════════════════════════════════════════════════════
#  OPERATÖR PERFORMANSI + OTOMATİK ANALİZ (kullanıcı 2026-08-21)
# ═════════════════════════════════════════════════════════════════════════════
# Hesap analiz.py'de: app.py, mail_raporu.py ve dashboard aynı bulguları oradan
# alır. Buradaki uç noktalar sadece parametre doğrulayıp JSON'a çevirir.

def _analiz_araligi(varsayilan_gun=7):
    """?bas=&bit= — verilmezse son N gün. Ters aralık gelirse düzeltilir."""
    bit = (request.args.get('bit') or '').strip() or datetime.now().strftime('%Y-%m-%d')
    bas = (request.args.get('bas') or '').strip()
    if not bas:
        bas = (datetime.strptime(bit, '%Y-%m-%d')
               - timedelta(days=varsayilan_gun - 1)).strftime('%Y-%m-%d')
    if bas > bit:
        bas, bit = bit, bas
    return bas, bit


@app.route('/api/rapor/operator_performans', methods=['GET'])
@panel_gerekli(izin='operator-performans')
def operator_performans_api():
    """Operatör bazlı performans + OEE tablosu.

    'hat_farki' sütunu ADİL KARŞILAŞTIRMA için: ham OEE makineye çok bağlıdır
    (yavaş hatta çalışan hep sonda çıkar), bu sütun kişinin kendi çalıştığı
    hatların dönem ortalamasına göre kaç puan yukarıda/aşağıda olduğunu verir.
    """
    import analiz as _an
    bas, bit = _analiz_araligi()
    lokasyon = (request.args.get('lokasyon') or '').strip() or None
    bolum = (request.args.get('bolum') or '').strip() or None
    if bolum and bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    conn = get_db()
    vardiyalar = _an.vardiya_metrikleri(conn, bas, bit, lokasyon, bolum)
    resp = jsonify({
        'donem': {'bas': bas, 'bit': bit, 'lokasyon': lokasyon or 'HEPSİ',
                  'bolum': bolum or 'HEPSİ',
                  # Bölüm seçilmediyse cycle süresi tanımsız bölümler hariç
                  # (bkz. analiz.OEE_DISI_BOLUMLER) — ekranda yazılır.
                  'haric_bolumler': ([] if bolum else list(_an.OEE_DISI_BOLUMLER)),
                  'gun': len({v['tarih'] for v in vardiyalar})},
        'ozet': _an._topla(vardiyalar),
        'operatorler': _an.operator_performans(vardiyalar),
        'hatlar': _an.hat_performans(vardiyalar),
    })
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/rapor/ct_yok', methods=['GET'])
@panel_gerekli(izin='operator-performans')
def ct_yok_api():
    """Hedef süresi TANIMSIZ üretimin referans kırılımı (kullanıcı 2026-08-26).

    Panelin 'ölçüm kapsamı %X' uyarısı buraya tıklanır: hangi kodların süresi
    eksik, kaç adet üretilmiş, hangi hat/operatörle. Aralık ve filtreler
    operatör performansı sayfasıyla AYNI parametrelerden okunur ki ekranda
    görünen yüzde ile liste birebir aynı kümeyi anlatsın."""
    import analiz as _an
    bas, bit = _analiz_araligi()
    lokasyon = (request.args.get('lokasyon') or '').strip() or None
    bolum = (request.args.get('bolum') or '').strip() or None
    if bolum and bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    conn = get_db()
    vardiyalar = _an.vardiya_metrikleri(conn, bas, bit, lokasyon, bolum)
    kirilim = _an.ct_yok_kirilimi(vardiyalar)
    ozet = _an._topla(vardiyalar)
    resp = jsonify({
        'donem': {'bas': bas, 'bit': bit, 'lokasyon': lokasyon or 'HEPSİ',
                  'bolum': bolum or 'HEPSİ',
                  'haric_bolumler': ([] if bolum else list(_an.OEE_DISI_BOLUMLER))},
        'olcum_kapsami': ozet.get('olcum_kapsami', 0),
        'ct_yok_adet': ozet.get('ct_yok_adet', 0),
        'toplam_adet': ozet.get('toplam', 0),
        'referanslar': kirilim,
    })
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/analiz', methods=['GET'])
@panel_gerekli(izin='analiz')
def analiz_api():
    """Dönem analizi: yerel bulgular (+ ?yorum=1 ise Claude yönetici özeti).

    Yorum katmanı ai_config.json'a bağlıdır ve HATASI ANALİZİ DURDURMAZ —
    'yorum_hata' alanında sebep döner, bulgular her hâlükârda gelir.
    """
    import analiz as _an
    bas, bit = _analiz_araligi()
    lokasyon = (request.args.get('lokasyon') or '').strip() or None
    bolum = (request.args.get('bolum') or '').strip() or None
    if bolum and bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    # Aralık üst sınırı: analiz her vardiyayı tek tek çözer; çok uzun aralık
    # hem yavaşlar hem de bulguları anlamsızca genelleştirir.
    if (datetime.strptime(bit, '%Y-%m-%d') - datetime.strptime(bas, '%Y-%m-%d')).days > 120:
        return jsonify({'hata': 'En fazla 120 günlük aralık analiz edilebilir'}), 400
    yorum = request.args.get('yorum') in ('1', 'true', 'evet')
    sonuc = _an.analiz_yap(bas, bit, lokasyon, bolum, yorum=yorum, conn=get_db())
    resp = jsonify(sonuc)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/analiz/gun_ozet', methods=['GET'])
@panel_gerekli(izin='ozet')
def analiz_gun_ozet_api():
    """Fabrika özeti sayfasının alt bloğu: ÖNCEKİ GÜNÜN özeti + öne çıkanlar.
    Yorum katmanı burada ÇALIŞMAZ (her sayfa açılışında çağrılır — ücret olurdu).
    """
    import analiz as _an
    gun = (request.args.get('gun') or '').strip() or \
        (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
    lokasyon = (request.args.get('lokasyon') or '').strip() or None
    sonuc = _an.gunluk_ozet(gun, lokasyon, conn=get_db())
    sonuc['gun'] = gun
    resp = jsonify(sonuc)
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/analiz/ai_durum', methods=['GET'])
@panel_gerekli(izin='analiz')
def analiz_ai_durum():
    """AI yorum katmanı kullanılabilir mi? (panelde butonun durumunu belirler)
    ANAHTAR DÖNDÜRÜLMEZ — yalnız var/yok bilgisi."""
    import analiz as _an
    cfg, cfg_hata = _an.ai_config(hata_ile=True)
    try:
        import anthropic  # noqa: F401
        paket = True
    except ImportError:
        paket = False
    # TANI ALANLARI (2026-08-21): "pip install yaptım ama hâlâ kurulu değil diyor"
    # vakası. Sebep genelde pip'in KULLANICI klasörüne kurması ve servisin BAŞKA
    # bir hesapla çalışması — o zaman paket ortada durur ama servis göremez.
    # Yorumcunun hangi python'u ve hangi hesabı kullandığını göstermek tek adımda
    # ayırt ettirir.
    import getpass, sys as _sys   # modül düzeyinde import YOK (dosya kalıbı)
    # SAĞLAYICIYA GÖRE HAZIRLIK (2026-08-21, "kredi yüklemek istemiyorum"):
    #   anthropic → paket + anahtar gerekir
    #   gemini    → yalnız anahtar (requests hep kurulu, paket şartı YOK)
    #   ollama    → ne paket ne anahtar; yerel servise erişilebilmeli
    saglayici = (cfg.get('saglayici') or 'anthropic').strip().lower()
    anahtar_var = bool((cfg.get('api_anahtari')
                        or os.environ.get('ANTHROPIC_API_KEY' if saglayici == 'anthropic'
                                          else 'GEMINI_API_KEY') or '').strip())
    ollama_erisim = None
    if saglayici == 'ollama':
        try:
            import requests as _rq
            _r = _rq.get((cfg.get('ollama_url') or 'http://localhost:11434').rstrip('/')
                         + '/api/version', timeout=2)
            ollama_erisim = (_r.status_code == 200)
        except Exception:
            ollama_erisim = False
    hazir = bool(cfg.get('etkin')) and (
        (saglayici == 'anthropic' and paket and anahtar_var)
        or (saglayici == 'gemini' and anahtar_var)
        or (saglayici == 'ollama' and bool(ollama_erisim)))
    etkin_model = {'anthropic': cfg.get('model'),
                   'gemini': cfg.get('gemini_model'),
                   'ollama': cfg.get('ollama_model')}.get(saglayici, cfg.get('model'))
    return jsonify({
        'config_var': os.path.exists(_an.AI_CONFIG),
        'config_hata': cfg_hata,          # JSON bozuksa/BOM'luysa sebebi
        'config_alanlar': cfg.get('_alanlar') or [],   # dosyada BULUNAN anahtar adları
        'python_yolu': _sys.executable,
        'servis_kullanici': (getpass.getuser() if hasattr(getpass, 'getuser') else ''),
        'saglayici': saglayici,
        'ollama_url': cfg.get('ollama_url') if saglayici == 'ollama' else None,
        'ollama_erisim': ollama_erisim,
        'etkin': bool(cfg.get('etkin')),
        'paket_kurulu': paket,
        'anahtar_var': anahtar_var,
        'model': etkin_model,
        'hazir': hazir,
    })


@app.route('/api/rapor/vardiya_listesi', methods=['GET'])
def rapor_vardiya_listesi():
    """Belirtilen tarihteki ve bolumdeki mevcut vardiya turlerini dondurur."""
    tarih = request.args.get('tarih')
    bolum = request.args.get('bolum')
    # Lokasyon verilmezse TK2 varsay (gunluk_rapor_detay ile aynı gerekçe:
    # TK1 vardiya türleri TK2 rapor dropdown'una karışmasın).
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    if not tarih:
        return jsonify({'hata': 'tarih zorunludur'}), 400
    try:
        conn = get_db()
        sql = "SELECT DISTINCT vardiya_turu FROM vardiyalar WHERE tarih = ?"
        params = [tarih]
        if bolum:
            sql += " AND COALESCE(bolum, 'kaynak') = ?"
            params.append(bolum)
        if lokasyon:
            sql += " AND COALESCE(lokasyon, 'TK2') = ?"
            params.append(lokasyon)
        sql += " ORDER BY vardiya_turu"
        rows = conn.execute(sql, params).fetchall()
        turler = [r['vardiya_turu'] for r in rows]
        # TK1 montaj raporu Son Montaj 4/5 masalarını (tel) da kapsar: o gün
        # montaj vardiyası yokken yalnız bu masalarda üretim varsa rapor yine
        # açılabilsin (bkz. TK1_MONTAJ_RAPOR_EK_MASALAR).
        if lokasyon == 'TK1' and bolum == 'montaj':
            for r in conn.execute(
                    "SELECT DISTINCT v.vardiya_turu FROM vardiyalar v "
                    "JOIN uretim_kayitlari u ON u.vardiya_id = v.id "
                    "WHERE v.tarih = ? AND COALESCE(v.bolum,'kaynak') = 'tel' "
                    "  AND COALESCE(v.lokasyon,'TK2') = 'TK1' ORDER BY v.vardiya_turu", (tarih,)).fetchall():
                if r['vardiya_turu'] not in turler and _tk1_montaj_ek_satirlar(conn, tarih, r['vardiya_turu']):
                    turler.append(r['vardiya_turu'])
        return jsonify(turler)
    except Exception as e:
        return jsonify({'hata': str(e)}), 500
