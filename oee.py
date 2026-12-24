from datetime import datetime

from database import get_db

# Planli durus kategorileri
PLANLI_DURUS_KATEGORILER = {
    'Yemek Molasi',
    'Yemek Molası',
    'Cay Molasi',
    'Çay Molası',
    'Maden Tkv. ve Yemek Molası',
    'Maden Tkv. ve Çay Molası',
    'Planli Bakim',
    'Planli Temizlik',
}


def pair_cycle_hesapla(ist1_kod, ist2_kod):
    """Robot kaynak hattında iki istasyona atanan referansların gerçek paralel
    çevrim süresini hesaplar.

    Mantık:
      - Robot bir istasyonda kaynak yaparken operatör diğer istasyonda söktak yapar.
      - Her yarı cycle = max(robot_yapacağı_süre, operatörün_yapacağı_süre)
      - Toplam = max(K1, S2) + max(K2, S1)

    Tek istasyon kullanılıyorsa (diğer kod None/boş): tek-istasyon cycle = K + S

    Args:
      ist1_kod, ist2_kod: Referans kodları (str). None veya '' ise o istasyon boş.

    Returns:
      dict: {
        'pair_cycle_sn': toplam çevrim (sn),
        'ist1_kaynak_sn', 'ist1_soktak_sn',
        'ist2_kaynak_sn', 'ist2_soktak_sn',
        'ist1_bekleme_sn': operatör boş kaldığı süre (istasyon 1),
        'ist2_bekleme_sn': operatör boş kaldığı süre (istasyon 2),
        'verim_pct': bekleme/toplam oranı tersi (100%=hiç bekleme yok),
      }
    """
    def _ref(kod):
        if not kod:
            return None
        conn = get_db()
        # Pair-cycle SADECE robot kaynak (TK2) kavramı — composite UNIQUE sonrası aynı kod
        # TK1'de de olabilir (ct=0); yanlış tesisin satırı çekilmesin diye TK2'ye kapalı.
        r = conn.execute(
            "SELECT kaynak_suresi_sn, soktak_suresi_sn, hedef_cycle_time_sn "
            "FROM referans_listesi WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(lokasyon,'TK2')='TK2'",
            (str(kod),)
        ).fetchone()
        conn.close()
        if not r:
            return None
        k = float(r['kaynak_suresi_sn'] or 0)
        s = float(r['soktak_suresi_sn'] or 0)
        if k == 0 and s == 0 and r['hedef_cycle_time_sn']:
            # Eski referans — split yok, varsayılan %40/%60
            cyc = float(r['hedef_cycle_time_sn'])
            k = round(cyc * 0.4, 1)
            s = round(cyc * 0.6, 1)
        return {'kaynak': k, 'soktak': s, 'toplam': round(k + s, 2)}

    r1 = _ref(ist1_kod)
    r2 = _ref(ist2_kod)

    # ─── Tek istasyon hesaplari ─────────────────────────────────
    # Robot + operator SIRA ILE calisir (paralel calisma yok):
    #   K saniye boyunca robot kaynak yapar, op doldur-bosalt icin bekler
    #   S saniye boyunca op soktak yapar, robot bekler
    # Robot meşgul orani = K / (K + S) × 100
    #
    # Ornek: K=9dk, S=1dk -> verim = 9/10 = %90
    #        K=1dk, S=9dk -> verim = 1/10 = %10 (robot cok bekliyor)
    #        K=S          -> verim = %50 (dengeli ama paralel olamadigi icin yari)
    if r1 and not r2:
        K, S = r1['kaynak'], r1['soktak']
        toplam = K + S
        verim = round(K / toplam * 100, 1) if toplam > 0 else 0
        return {
            'pair_cycle_sn': r1['toplam'],
            'ist1_kaynak_sn': K, 'ist1_soktak_sn': S,
            'ist2_kaynak_sn': 0, 'ist2_soktak_sn': 0,
            'ist1_bekleme_sn': round(S, 1),  # Robot S sn op soktak ederken bekledi
            'ist2_bekleme_sn': 0,
            'verim_pct': verim,
            'mod': 'tek_istasyon_1',
        }
    if r2 and not r1:
        K, S = r2['kaynak'], r2['soktak']
        toplam = K + S
        verim = round(K / toplam * 100, 1) if toplam > 0 else 0
        return {
            'pair_cycle_sn': r2['toplam'],
            'ist1_kaynak_sn': 0, 'ist1_soktak_sn': 0,
            'ist2_kaynak_sn': K, 'ist2_soktak_sn': S,
            'ist1_bekleme_sn': 0,
            'ist2_bekleme_sn': round(S, 1),
            'verim_pct': verim,
            'mod': 'tek_istasyon_2',
        }
    if not r1 and not r2:
        return {
            'pair_cycle_sn': 0,
            'ist1_kaynak_sn': 0, 'ist1_soktak_sn': 0,
            'ist2_kaynak_sn': 0, 'ist2_soktak_sn': 0,
            'ist1_bekleme_sn': 0, 'ist2_bekleme_sn': 0,
            'verim_pct': 0,
            'mod': 'bos',
        }

    # İki istasyon paralel
    K1, S1 = r1['kaynak'], r1['soktak']
    K2, S2 = r2['kaynak'], r2['soktak']

    # Yarı cycle 1: Robot İst.1'de kaynak (K1), Op İst.2'de söktak (S2)
    yari1 = max(K1, S2)
    # Yarı cycle 2: Robot İst.2'de kaynak (K2), Op İst.1'de söktak (S1)
    yari2 = max(K2, S1)
    pair = yari1 + yari2

    # Bekleme süreleri (verim göstergesi)
    # Yarı 1'de robot İst.1'de kaynak yapıyor, op İst.2'de söktak. Hangisi
    # daha kısaysa o boş kalır.
    op_bos_yari1 = max(0, K1 - S2)   # Robot daha uzun → op boş bekledi (İst.2'de)
    rob_bos_yari1 = max(0, S2 - K1)  # Op daha uzun → robot boş bekledi
    op_bos_yari2 = max(0, K2 - S1)   # İst.1'de op boş
    rob_bos_yari2 = max(0, S1 - K2)

    toplam_bekleme = op_bos_yari1 + rob_bos_yari1 + op_bos_yari2 + rob_bos_yari2
    # Verim = (gerçek iş süresi) / (toplam toplam) ; toplam toplam = pair × 2 (hem robot hem op)
    toplam_kapasite = pair * 2
    verim = max(0, min(100, round((toplam_kapasite - toplam_bekleme) / toplam_kapasite * 100, 1))) \
            if toplam_kapasite > 0 else 0

    return {
        'pair_cycle_sn': round(pair, 2),
        'ist1_kaynak_sn': K1, 'ist1_soktak_sn': S1,
        'ist2_kaynak_sn': K2, 'ist2_soktak_sn': S2,
        'ist1_bekleme_sn': round(rob_bos_yari2 + op_bos_yari2, 1),  # İst.1'de op'un + robotun beklemesi
        'ist2_bekleme_sn': round(rob_bos_yari1 + op_bos_yari1, 1),
        'verim_pct': verim,
        'mod': 'paralel',
    }


def durus_tipi_belirle(sebep):
    """Durus sebebine gore planli/plansiz tipini belirle."""
    return 'planli' if sebep in PLANLI_DURUS_KATEGORILER else 'plansiz'


def hesapla_oee(vardiya_id):
    """Tek bir vardiya icin OEE hesapla."""
    conn = get_db()
    c = conn.cursor()

    vardiya = c.execute('SELECT * FROM vardiyalar WHERE id = ?', (vardiya_id,)).fetchone()
    if not vardiya:
        conn.close()
        return None

    # Vardiya süresi paydası:
    #  - KAPALI vardiya: toplam_sure_dk (gerçek açılış→kapanış, kapatırken yazılır)
    #  - AÇIK vardiya (bugün): başlangıçtan ŞU ANA kadar geçen dakika → performans
    #    "o ana kadar üretilen ürün / o ana kadar geçen süre" olarak CANLI hesaplanır
    #    ve süre ilerledikçe değişir (sayaçlı makineler + manuel adet teyidi aynı).
    toplam_vardiya_dk = vardiya['toplam_sure_dk'] or 0
    try:
        durum_v = (vardiya['durum'] or 'kapali')
    except Exception:
        durum_v = 'kapali'
    if durum_v != 'kapali' and (vardiya['tarih'] or '') == datetime.now().strftime('%Y-%m-%d'):
        try:
            bas_s = (vardiya['baslangic_saati'] or '').strip()[:5]
            bas_t = datetime.strptime(bas_s, '%H:%M').time()
            simdi = datetime.now().time()
            gecen = (simdi.hour * 60 + simdi.minute) - (bas_t.hour * 60 + bas_t.minute)
            if gecen < 0:
                gecen += 1440
            toplam_vardiya_dk = max(0, gecen)
        except ValueError:
            pass    # bozuk saat — kayıtlı süre ile devam

    # Planli duruslar (mola, planli bakim) — Net Plan Suresi'nden dusulur
    planli_row = c.execute(
        "SELECT COALESCE(SUM(sure_dk), 0) as toplam FROM duruslar WHERE vardiya_id = ? AND durus_tipi = 'planli'",
        (vardiya_id,)
    ).fetchone()
    planli_durus_dk = planli_row['toplam']

    # Plansiz duruslar (ariza, setup) — Availability kaybi olarak gorunur
    plansiz_row = c.execute(
        "SELECT COALESCE(SUM(sure_dk), 0) as toplam FROM duruslar WHERE vardiya_id = ? AND durus_tipi = 'plansiz'",
        (vardiya_id,)
    ).fetchone()
    plansiz_durus_dk = plansiz_row['toplam']

    # Net Planli Uretim Suresi = Toplam Vardiya - Planli Duruslar
    net_plan_dk = max(0, toplam_vardiya_dk - planli_durus_dk)

    # Fiili Calisma Suresi = Net Plan - Plansiz Duruslar (ariza kayiplari)
    calisma_suresi_dk = max(0, net_plan_dk - plansiz_durus_dk)

    # Kullanilabilirlik (Availability) = Fiili Calisma / Net Plan
    availability = (calisma_suresi_dk / net_plan_dk) if net_plan_dk > 0 else 0

    # Uretim verileri + guncel cycle time.
    #
    # ⚠ CYCLE TIME SKALAR ALT-SORGUYLA ALINIR, **LEFT JOIN İLE DEĞİL** (2026-08-04).
    # LEFT JOIN referans_listesi ON referans_kodu: ayni kod birden fazla satirda
    # olabildigi icin (TK1+TK2, farkli bolumler — olcum: 2328 kod cift kayitli)
    # uretim satiri O KADAR KEZ donuyordu ve toplam_ok / toplam_nok / hedef ve
    # gercek_uretim_sn KATLANIYORDU. Sonuc: 200 adetlik vardiya 400 gorunuyor,
    # performans 2 kat cikiyordu (OEE'de min(P,1.0) kirpmasi bunu kismen
    # maskeledigi icin uzun sure fark edilmemis).
    # gun_uretimi()'nde ayni tuzak 2026-07-30'da duzeltilmisti; burasi atlanmis.
    #
    # Once vardiyanin KENDI bolum+lokasyonundaki cycle; yoksa (eski kayit / kod
    # baska tesiste tanimli) koda gore herhangi biri — eski davranisa duser,
    # boylece hicbir vardiyanin suresi aniden kaybolmaz.
    try:
        _v_bolum = vardiya['bolum'] or 'kaynak'
    except Exception:
        _v_bolum = 'kaynak'
    try:
        _v_lok = vardiya['lokasyon'] or 'TK2'
    except Exception:
        _v_lok = 'TK2'
    uretim_rows = c.execute('''
        SELECT u.*,
               COALESCE(
                 (SELECT MAX(r.hedef_cycle_time_sn) FROM referans_listesi r
                   WHERE UPPER(REPLACE(r.referans_kodu,' ','')) = UPPER(REPLACE(u.referans_kodu,' ',''))
                     AND COALESCE(r.bolum,'kaynak') = ?
                     AND COALESCE(r.lokasyon,'TK2') = ?),
                 (SELECT MAX(r2.hedef_cycle_time_sn) FROM referans_listesi r2
                   WHERE UPPER(REPLACE(r2.referans_kodu,' ','')) = UPPER(REPLACE(u.referans_kodu,' ','')))
               ) AS guncel_ct
        FROM uretim_kayitlari u
        WHERE u.vardiya_id = ?
    ''', (_v_bolum, _v_lok, vardiya_id)).fetchall()

    # HAT / MAKİNE SÜRESİ (kullanıcı 2026-09-16): referansın kendi süresi yoksa kaydın
    # çalışıldığı hattın süresi kullanılır (tel'de süre ürüne değil makineye ait).
    # Sıra: referans (güncel) → kayıttaki süre → hat süresi. Bölüm geneli varsayılan da
    # aynı tablodadır (istasyon=0, hat='').
    try:
        _v_lok2 = vardiya['lokasyon'] or 'TK2'
    except Exception:
        _v_lok2 = 'TK2'
    try:
        _v_hat = str(vardiya['robot_no'] or '').strip()
    except Exception:
        _v_hat = ''
    hat_ct = {}
    for hr in c.execute("SELECT istasyon, hat, cycle_time_sn FROM hat_cycle_time "
                        "WHERE COALESCE(lokasyon,'TK2')=? AND bolum=?", (_v_lok2, _v_bolum)).fetchall():
        hat_ct[(int(hr['istasyon'] or 0), str(hr['hat'] or ''))] = float(hr['cycle_time_sn'] or 0)

    def _hat_suresi(istasyon):
        """Kaydın hat süresi: önce kaydın makinesi (istasyon), sonra vardiyanın hattı,
        sonra bölüm geneli. 0 = tanımsız."""
        try:
            ist = int(istasyon or 0)
        except (TypeError, ValueError):
            ist = 0
        for anahtar in ((ist, ''), (0, _v_hat), (0, '')):
            if anahtar[0] or anahtar[1] or anahtar == (0, ''):
                v = hat_ct.get(anahtar, 0)
                if v > 0:
                    return v
        return 0

    toplam_ok = sum(r['ok_adet'] for r in uretim_rows)
    toplam_nok = sum(r['nok_adet'] for r in uretim_rows)
    toplam_uretim = toplam_ok + toplam_nok
    toplam_hedef = sum(r['hedef_adet'] for r in uretim_rows)

    calisma_suresi_sn = calisma_suresi_dk * 60

    # Gercek uretim suresi (sn) = her referans icin adet x cycle_time
    gercek_uretim_sn = 0.0
    
    for r in uretim_rows:
        # Oncelikle referans listesindeki guncel sureyi kullan (retroaktif duzeltme)
        # Eger listede yoksa uretim kayidindaki eski sureyi kullan
        ct = r['guncel_ct'] if (r['guncel_ct'] and r['guncel_ct'] > 0) else (r['cycle_time_sn'] or 0)
        if not (ct and ct > 0):
            ct = _hat_suresi(r['istasyon'] if 'istasyon' in r.keys() else 0)
        
        adet = r['ok_adet'] + r['nok_adet']
        if ct > 0:
            gercek_uretim_sn += adet * ct
        else:
            # Fallback: Eger hic sure tanimli degilse 1 birim = 1 sn sayilmasin (performans 0 cikar)
            # Ama kullanici performansi dusuk cikacak dediği için 0 birakiyoruz ki sure tanimlandiginda duzelsin
            gercek_uretim_sn += 0 

    # Performans = Gercek uretim suresi / Fiili calisma suresi
    # 100% asimi mumkun
    # ÖLÇÜLEBİLİRLİK (kullanıcı 2026-09-15: "1 operatör 2 makine çalıştırdı, OEE 43
    # olmamalı"): cycle süresi TANIMSIZ referansın üretimi performansa SIFIR katkı verir
    # → vardiya %0 görünür ve bölüm ortalamasını yarıya indirir (300T %86 + 550T %0 =
    # %43). Bu SIFIR değil BİLİNMİYOR demektir: üretimi olup HİÇ süresi tanımlı olmayan
    # vardiya olculebilir=False → ortalamalara GİRMEZ (hesapla_oee_ozet, /api/ozet,
    # operatör raporu). Kısmen tanımsızsa vardiya sayılır, ct_tanimsiz_* ile işaretlenir.
    ct_tanimsiz_adet, ct_tanimsiz_ref = 0, set()
    for r in uretim_rows:
        _ct = r['guncel_ct'] if (r['guncel_ct'] and r['guncel_ct'] > 0) else (r['cycle_time_sn'] or 0)
        if not (_ct and _ct > 0):
            _ct = _hat_suresi(r['istasyon'] if 'istasyon' in r.keys() else 0)
        _adet = (r['ok_adet'] or 0) + (r['nok_adet'] or 0)
        if _adet > 0 and not (_ct and _ct > 0):
            ct_tanimsiz_adet += _adet
            ct_tanimsiz_ref.add((r['referans_kodu'] or '?').strip())
    olculebilir = not (toplam_uretim > 0 and gercek_uretim_sn <= 0)
    olculemez_neden = '' if olculebilir else 'cycle'
    # SÜRESİ BİLİNMEYEN vardiya (2026-12-23): geçmiş günde AÇIK unutulmuş vardiyanın süresi
    # 0'dır → A ve P sıfır çıkar, OEE %0 ortalamaya girerdi (Ağustos TK1 montaj %84,9
    # yerine %54,6). Bu da sıfır değil BİLİNMİYOR'dur; üretim adedi yine sayılır.
    if toplam_vardiya_dk <= 0 and (toplam_uretim > 0 or (
            durum_v != 'kapali' and (vardiya['tarih'] or '') < datetime.now().strftime('%Y-%m-%d'))):
        olculebilir, olculemez_neden = False, 'sure'

    performance = (gercek_uretim_sn / calisma_suresi_sn) if calisma_suresi_sn > 0 else 0

    # Kalite (Quality)
    quality = (toplam_ok / toplam_uretim) if toplam_uretim > 0 else 0

    # OEE = A x P(cap 1.0) x Q
    oee = availability * min(performance, 1.0) * quality

    try:
        durum = vardiya['durum'] or 'kapali'
    except Exception:
        durum = 'kapali'

    conn.close()

    return {
        'vardiya_id': vardiya_id,
        'operator': vardiya['operator_adi'],
        'robot_no': vardiya['robot_no'],
        'baslangic_saati': vardiya['baslangic_saati'],
        'bitis_saati': vardiya['bitis_saati'],
        'tarih': vardiya['tarih'],
        'vardiya_turu': vardiya['vardiya_turu'],
        'durum': durum,
        'toplam_vardiya_dk': toplam_vardiya_dk,
        'planli_durus_dk': planli_durus_dk,
        'plansiz_durus_dk': plansiz_durus_dk,
        'net_plan_dk': net_plan_dk,
        'calisma_suresi_dk': calisma_suresi_dk,
        'toplam_ok': toplam_ok,
        'toplam_nok': toplam_nok,
        'toplam_uretim': toplam_uretim,
        'toplam_hedef': toplam_hedef,
        'gercek_uretim_sn': round(gercek_uretim_sn, 1),
        'availability': round(availability * 100, 1),
        'performance': round(performance * 100, 1),
        'quality': round(quality * 100, 1),
        'oee': round(oee * 100, 1),
        'olculebilir': olculebilir,
        'olculemez_neden': olculemez_neden,      # '' | 'cycle' (süre tanımsız) | 'sure' (vardiya kapatılmamış)
        'ct_tanimsiz_adet': ct_tanimsiz_adet,
        'ct_tanimsiz_ref': sorted(ct_tanimsiz_ref),
    }


def hesapla_oee_ozet(tarih_baslangic=None, tarih_bitis=None, robot_no=None, bolum=None, lokasyon=None):
    """Tarih araligi, robot ve bolum icin OEE ozeti hesapla.
    lokasyon verilirse o tesise kapali (TK1/TK2 montaj OEE'si karismasin)."""
    conn = get_db()
    c = conn.cursor()

    query = 'SELECT id FROM vardiyalar WHERE 1=1'
    params = []

    if tarih_baslangic:
        query += ' AND tarih >= ?'
        params.append(tarih_baslangic)
    if tarih_bitis:
        query += ' AND tarih <= ?'
        params.append(tarih_bitis)
    if robot_no:
        query += ' AND robot_no = ?'
        params.append(robot_no)
    if bolum:
        query += " AND COALESCE(bolum, 'kaynak') = ?"
        params.append(bolum)
    else:
        # BÖLÜMSÜZ = GENEL görünüm → cycle süresi tanımsız bölümler (işleme)
        # havuza girmez; her vardiyaları %0 performans üretip ortalamayı
        # anlamsızca düşürüyordu. Bölüm AÇIKÇA istenirse yukarıdaki dal çalışır
        # ve dahil edilir. Kaynak kural: analiz.OEE_DISI_BOLUMLER.
        try:
            from analiz import OEE_DISI_BOLUMLER as _disi
        except Exception:
            _disi = ('isleme',)
        if _disi:
            query += (" AND COALESCE(bolum, 'kaynak') NOT IN ("
                      + ','.join('?' * len(_disi)) + ")")
            params.extend(_disi)
    if lokasyon:
        query += " AND COALESCE(lokasyon, 'TK2') = ?"
        params.append(lokasyon)

    query += ' ORDER BY tarih DESC, id DESC'
    vardiya_ids = [row['id'] for row in c.execute(query, params).fetchall()]
    conn.close()

    sonuclar = []
    for vid in vardiya_ids:
        oee_data = hesapla_oee(vid)
        if oee_data:
            sonuclar.append(oee_data)

    if not sonuclar:
        return {
            'vardiya_sayisi': 0,
            'ort_availability': 0,
            'ort_performance': 0,
            'ort_quality': 0,
            'ort_oee': 0,
            'vardiyalar': []
        }

    # Ortalamalar yalnız ÖLÇÜLEBİLİR vardiyalardan (cycle süresi tanımsız üretim = bilinmiyor)
    havuz = [s for s in sonuclar if s.get('olculebilir', True)]
    ort = (lambda k: round(sum(s[k] for s in havuz) / len(havuz), 1) if havuz else 0)
    return {
        'vardiya_sayisi': len(sonuclar),
        'olculen_vardiya_sayisi': len(havuz),
        'olculemeyen': [{'vardiya_id': s['vardiya_id'], 'robot_no': s['robot_no'],
                         'ct_tanimsiz_ref': s.get('ct_tanimsiz_ref', [])}
                        for s in sonuclar if not s.get('olculebilir', True)],
        'ort_availability': ort('availability'),
        'ort_performance': ort('performance'),
        'ort_quality': ort('quality'),
        'ort_oee': ort('oee'),
        'vardiyalar': sonuclar
    }
