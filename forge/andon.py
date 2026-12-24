# -*- coding: utf-8 -*-
"""Andon verisi ve duyurusu."""
from datetime import date

from flask import jsonify, request
from tel_proses import TEL_HATLARI, tel_hat_adimi

from forge.ayarlar import _acik_ayarlar
from forge.cekirdek import app, get_db, kisa_onbellek, yazma_yetkisi
from forge.hatlar import HAT_SAYAC_CIHAZI, TEL_SABIT_HAT, TK1_MONTAJ_HATLARI, TK1_MONTAJ_SABIT_HAT
from forge.sayac import _acik_auto_vardiyalari_senkronla, _otomatik_mola_uygula, _vardiya_efektif_dk


# ─────────────────────────────────────────────────────────────

# Bellekte tutulan kayan duyuru mesajı
_andon_mesaj = {'metin': '', 'yazar': ''}

# ── TK1 BİRLEŞİK ANDON (kullanıcı 2026-10-08) ─────────────────────────────
# Montaj masaları (MONTAJ - 1..3) + tel Son Montaj masaları (Son Montaj 4/5) tek
# ekranda. TK1'de vardiyanın hattı SABİT ('TK1 Montaj' / 'Tel Üretimi'), masa her
# üretim kaydında istasyon numarasıyla seçilir → andon kartı vardiya değil MASA.
def _andon_tk1_masa(v_bolum, istasyon):
    """Üretim kaydının istasyon no'su → masa/makine adı ('' = çözülemedi)."""
    try:
        i = int(istasyon or 0)
    except (TypeError, ValueError):
        return ''
    liste = TK1_MONTAJ_HATLARI if v_bolum == 'montaj' else TEL_HATLARI
    return liste[i - 1] if 1 <= i <= len(liste) else ''


def _andon_tk1_suz(vardiyalar, uretim_rows):
    """Tel vardiyalarından YALNIZ Son Montaj kayıtları kalır (kapama/kesim bu
    ekranın işi değil); Son Montaj kaydı olmayan tel vardiyası ekrana girmez."""
    satirlar = {}
    for u in uretim_rows:
        satirlar.setdefault(u['vardiya_id'], []).append(u)
    v_out, u_out = [], []
    for v in vardiyalar:
        rows = satirlar.get(v['id'], [])
        if v['bolum'] == 'tel':
            if v['robot_no'] == TEL_SABIT_HAT:
                rows = [u for u in rows
                        if tel_hat_adimi(_andon_tk1_masa('tel', u['istasyon'])) == 'Son Montaj']
            elif tel_hat_adimi(v['robot_no']) != 'Son Montaj':   # eski: hat vardiyada
                rows = []
            if not rows:
                continue
        v_out.append(v)
        u_out.extend(rows)
    return v_out, u_out


def _andon_tk1_kartlar(vardiyalar, uretim_rows, vardiya_durus_map):
    """Açık vardiyalar → MASA kartları. Vardiyanın her masası ayrı kart; operatör
    başka masaya geçmişse, işi bitmiş eski masa kartı gösterilmez (operatör orada
    değil). Duruşlar vardiyaya ait → operatörün ŞU AN çalıştığı masanın kartında."""
    kartlar = []
    for v in vardiyalar:
        if v['durum'] == 'kapali':
            continue
        rows = sorted((u for u in uretim_rows if u['vardiya_id'] == v['id']), key=lambda u: u['id'])
        sabit = v['robot_no'] in (TK1_MONTAJ_SABIT_HAT, TEL_SABIT_HAT)
        gruplar = {}
        for u in rows:
            masa = (_andon_tk1_masa(v['bolum'], u['istasyon']) if sabit else '') or v['robot_no']
            gruplar.setdefault(masa, []).append(u)
        acik = [u for u in rows if not u['tamamlandi']]
        son = (acik or rows)[-1] if rows else None
        aktif_masa = ((_andon_tk1_masa(v['bolum'], son['istasyon']) if sabit else '') or v['robot_no']) \
            if son else v['robot_no']
        if not gruplar:                    # vardiya açık, henüz kayıt yok: operatör görünsün
            gruplar[v['robot_no']] = []
        durus = vardiya_durus_map.get(v['id'], {'toplam_durus_dk': 0, 'durus_adet': 0, 'detay': []})
        for masa, us in gruplar.items():
            if masa != aktif_masa and us and all(u['tamamlandi'] for u in us):
                continue
            bu = masa == aktif_masa
            kartlar.append({
                'vardiya_id': v['id'], 'robot_no': masa, 'bolum': v['bolum'],
                'sayac_cihaz': HAT_SAYAC_CIHAZI.get(masa, masa),
                'operator': v['operator_adi'], 'vardiya': v['vardiya_turu'],
                'baslangic': v['baslangic_saati'], 'bitis': v['bitis_saati'],
                'istasyon_1': [], 'istasyon_2': [], 'atamalar': [],
                'diger': [{'ref': u['referans_kodu'], 'launch': u['launch_adet'] or 0,
                           'tamamlandi': 1 if u['tamamlandi'] else 0, 'teyit': 0, 'suresiz': 0,
                           'ct': u['cycle_time_sn'] or 0, 'ok': u['ok_adet'] or 0,
                           'test_cihaz': 1 if ('test_cihaz_id' in u.keys() and u['test_cihaz_id']) else 0}
                          for u in us],
                'durus_dk': durus['toplam_durus_dk'] if bu else 0,
                'durus_adet': durus['durus_adet'] if bu else 0,
                'durus_detay': durus['detay'] if bu else [],
                'robotla_calisiyor': 0, 'pair_cycle': None,
            })
    return kartlar


@app.route('/api/andon', methods=['GET'])
@kisa_onbellek(3)
def andon_veri():
    """Andon TV için bugünün tüm üretim verilerini tek sorguda döndürür. ?bolum= ile filtrelenebilir.
    ?ekran=tk1 → TK1 birleşik ekranı (montaj + tel Son Montaj, masa kartları)."""
    bugun = date.today().isoformat()
    bolum = request.args.get('bolum', '')
    lokasyon = request.args.get('lokasyon', '')
    tk1_ekran = (request.args.get('ekran') or '') == 'tk1'
    if tk1_ekran:
        # Aşağısı montaj mantığıyla akar (atama yok, iş emirleri TK1 montaj)
        bolum, lokasyon = 'montaj', 'TK1'
    conn = get_db()
    c = conn.cursor()

    # Bölüm + lokasyon filtresi
    bolum_sart = ''
    bolum_params = [bugun]
    if tk1_ekran:
        bolum_sart += " AND v.bolum IN ('montaj','tel')"
    elif bolum:
        bolum_sart += ' AND v.bolum = ?'
        bolum_params.append(bolum)
    if lokasyon:
        bolum_sart += " AND COALESCE(v.lokasyon,'TK2') = ?"
        bolum_params.append(lokasyon)

    # Bugünkü tüm vardiyalar
    vardiyalar = c.execute(
        f'SELECT * FROM vardiyalar v WHERE v.tarih = ?{bolum_sart} ORDER BY v.baslangic_saati',
        bolum_params
    ).fetchall()

    # Otomatik molalar (çay/yemek) — saati gelenleri bu vardiyalara işle (idempotent, canlı)
    for _v in vardiyalar:
        _otomatik_mola_uygula(c, _v)
    conn.commit()

    # SAYAÇ SENKRONU — açık vardiyaların TÜM auto kayıtları (ESP32 + test cihazı).
    # Andon 30sn'de bir çağrılır: canlı makine adetleri üretim/performans hesabına
    # da anlık yansır (eskiden yalnız operatör mobili açıkken tazeleniyordu →
    # pilot rozeti canlı ama adet/performans bayat görünüyordu).
    if tk1_ekran:
        for _b in ('montaj', 'tel'):
            _acik_auto_vardiyalari_senkronla(conn, bolum=_b, lokasyon='TK1')
    else:
        _acik_auto_vardiyalari_senkronla(conn, bolum=bolum or None, lokasyon=lokasyon or None)

    # Vardiya id'leri
    vardiya_ids = [v['id'] for v in vardiyalar]
    if not vardiya_ids:
        vardiya_ids_placeholder = '(-1)'
    else:
        vardiya_ids_placeholder = '(' + ','.join(str(v) for v in vardiya_ids) + ')'

    # Bugünkü tüm üretim kayıtları
    uretim_rows = c.execute(f'''
        SELECT u.* FROM uretim_kayitlari u
        WHERE u.vardiya_id IN {vardiya_ids_placeholder}
    ''').fetchall()
    if tk1_ekran:
        # Toplamlar/duruşlar da yalnız bu ekrandaki masalardan hesaplansın
        vardiyalar, uretim_rows = _andon_tk1_suz(vardiyalar, uretim_rows)
        vardiya_ids = [v['id'] for v in vardiyalar]
        vardiya_ids_placeholder = ('(' + ','.join(str(v) for v in vardiya_ids) + ')') if vardiya_ids else '(-1)'

    # Bugünkü duruşlar
    durus_rows = c.execute(f'''
        SELECT d.* FROM duruslar d
        WHERE d.vardiya_id IN {vardiya_ids_placeholder}
        ORDER BY d.sure_dk DESC
    ''').fetchall()

    # Toplamlar
    toplam_ok  = sum(r['ok_adet']  for r in uretim_rows)
    toplam_nok = sum(r['nok_adet'] for r in uretim_rows)
    toplam_hedef = sum(r['hedef_adet'] for r in uretim_rows)
    toplam_uretim = toplam_ok + toplam_nok
    kalite_pct = round((toplam_ok / toplam_uretim * 100), 1) if toplam_uretim > 0 else 0

    # Toplam planlı süre ve duruş
    # Açık vardiyalarda "o ana kadar geçen süre" (canlı), kapalılarda gerçek süre
    toplam_planli_dk = sum(_vardiya_efektif_dk(v) for v in vardiyalar)
    toplam_durus_dk  = sum(d['sure_dk'] or 0 for d in durus_rows)
    planli_durus_dk  = sum(d['sure_dk'] or 0 for d in durus_rows if d['durus_tipi'] == 'planli')
    plansiz_durus_dk = toplam_durus_dk - planli_durus_dk

    # Basit OEE (birleşik)
    if toplam_planli_dk > 0:
        kullanilabilirlik = max(0, (toplam_planli_dk - plansiz_durus_dk) / toplam_planli_dk * 100)
    else:
        kullanilabilirlik = 0

    # Performans (Adet bazlı basitleştirilmiş)
    performans = (toplam_ok / toplam_hedef * 100) if toplam_hedef > 0 else 0
    if performans > 100: performans = 100 # %100'ü geçmesin görsel amaçlı
    
    # OEE = K * P * Q
    oee = (kullanilabilirlik / 100) * (performans / 100) * (kalite_pct / 100) * 100
    
    # Plansız duruşlar (uyarı bandı için)
    plansiz_duruslar = [
        {'sebep': d['durus_sebebi'], 'sure_dk': d['sure_dk']}
        for d in durus_rows if d['durus_tipi'] == 'plansiz'
    ]

    # ── İş atamaları (aktif) — bölüme göre filtrelenir ──
    if bolum:
        atama_rows = c.execute('''
            SELECT id, istasyon, referans_kodu, aciklama, olusturan as atayan, robot_no
            FROM referans_takip
            WHERE robot_no != '' AND robot_no IS NOT NULL
              AND durum != 'uretim_tamamlandi'
              AND COALESCE(bolum, 'kaynak') = ?
            ORDER BY guncelleme_tarihi DESC
        ''', (bolum,)).fetchall()
    else:
        atama_rows = c.execute('''
            SELECT id, istasyon, referans_kodu, aciklama, olusturan as atayan, robot_no
            FROM referans_takip
            WHERE robot_no != '' AND robot_no IS NOT NULL
              AND durum != 'uretim_tamamlandi'
            ORDER BY guncelleme_tarihi DESC
        ''').fetchall()

    # Robot bazlı duruşları çek (bölüm filtresine uygun)
    robot_durus_rows = c.execute(f'''
        SELECT v.robot_no, COALESCE(SUM(d.sure_dk), 0) as toplam_durus_dk, COUNT(d.id) as durus_adet
        FROM vardiyalar v
        LEFT JOIN duruslar d ON d.vardiya_id = v.id
        WHERE v.id IN {vardiya_ids_placeholder}
        GROUP BY v.robot_no
    ''').fetchall()

    robot_durus_detay = c.execute(f'''
        SELECT v.robot_no, d.durus_sebebi, d.durus_tipi, d.sure_dk
        FROM duruslar d
        JOIN vardiyalar v ON d.vardiya_id = v.id
        WHERE v.id IN {vardiya_ids_placeholder}
        ORDER BY v.robot_no, d.sure_dk DESC
    ''').fetchall()

    robot_durus_map = {}
    for r in robot_durus_rows:
        robot_durus_map[r['robot_no']] = {'toplam_durus_dk': r['toplam_durus_dk'], 'durus_adet': r['durus_adet'], 'detay': []}
    for d in robot_durus_detay:
        rn = d['robot_no']
        if rn not in robot_durus_map: robot_durus_map[rn] = {'toplam_durus_dk': 0, 'durus_adet': 0, 'detay': []}
        robot_durus_map[rn]['detay'].append({'sebep': d['durus_sebebi'], 'sure_dk': d['sure_dk'], 'tip': d['durus_tipi']})

    # Vardiya bazlı duruş haritası (her vardiya için ayrı duruş istatistiği)
    # — montaj/metal'de aynı hat/makinede birden fazla vardiya açıkken duruşları
    # operatörler arasında karıştırmamak için.
    vardiya_durus_rows = c.execute(f'''
        SELECT v.id as vid, COALESCE(SUM(d.sure_dk), 0) as toplam_durus_dk, COUNT(d.id) as durus_adet
        FROM vardiyalar v
        LEFT JOIN duruslar d ON d.vardiya_id = v.id
        WHERE v.id IN {vardiya_ids_placeholder}
        GROUP BY v.id
    ''').fetchall()
    vardiya_durus_detay = c.execute(f'''
        SELECT d.vardiya_id as vid, d.durus_sebebi, d.durus_tipi, d.sure_dk
        FROM duruslar d
        WHERE d.vardiya_id IN {vardiya_ids_placeholder}
        ORDER BY d.vardiya_id, d.sure_dk DESC
    ''').fetchall()
    vardiya_durus_map = {}
    for r in vardiya_durus_rows:
        vardiya_durus_map[r['vid']] = {'toplam_durus_dk': r['toplam_durus_dk'], 'durus_adet': r['durus_adet'], 'detay': []}
    for d in vardiya_durus_detay:
        vid = d['vid']
        if vid not in vardiya_durus_map:
            vardiya_durus_map[vid] = {'toplam_durus_dk': 0, 'durus_adet': 0, 'detay': []}
        vardiya_durus_map[vid]['detay'].append({'sebep': d['durus_sebebi'], 'sure_dk': d['sure_dk'], 'tip': d['durus_tipi']})

    # ── aktif_vardiyalar: her açık vardiya = ayrı kart ──
    # Bu, andon ekranında aynı hat/makineye birden fazla operatör açtığında
    # her operatörün kendi kartını ve kendi üretim/duruş kayıtlarını görmesini sağlar.
    aktif_vardiyalar = []
    for v in vardiyalar:
        if v['durum'] == 'kapali':   # 'acik' VEYA 'aktif' (yeniden acilan) goster; sadece 'kapali' gizle
            continue
        durus_info = vardiya_durus_map.get(v['id'], {'toplam_durus_dk': 0, 'durus_adet': 0, 'detay': []})
        # robotla_calisiyor — sütun yoksa eski DB; güvenli erişim
        try:
            rc = 1 if v['robotla_calisiyor'] else 0
        except (KeyError, IndexError):
            rc = 0
        item = {
            'vardiya_id': v['id'],
            'robot_no': v['robot_no'],
            'operator': v['operator_adi'],
            'vardiya': v['vardiya_turu'],
            'baslangic': v['baslangic_saati'],
            'bitis': v['bitis_saati'],
            'istasyon_1': [], 'istasyon_2': [], 'diger': [], 'atamalar': [],
            'durus_dk': durus_info['toplam_durus_dk'],
            'durus_adet': durus_info['durus_adet'],
            'durus_detay': durus_info['detay'],
            'robotla_calisiyor': rc,
            'pair_cycle': None,  # kaynak için iki istasyondaki aktif referansların gerçek çevrimi
        }
        for u in uretim_rows:
            if u['vardiya_id'] == v['id']:
                # test_cihaz_id: eski DB'de kolon olmayabilir — güvenli erişim
                try:
                    _tc = u['test_cihaz_id']
                except (KeyError, IndexError):
                    _tc = None
                row = {
                    'ref': u['referans_kodu'],
                    'launch': u['launch_adet'] or 0,
                    'tamamlandi': 1 if u['tamamlandi'] else 0,
                    'teyit': 0,        # aşağıda ref_durum_map'ten doldurulacak
                    'suresiz': 0,
                    'ct': u['cycle_time_sn'] or 0,   # metal andon CT gösterimi (referans_listesi hedefi ile override edilir)
                    'ok': u['ok_adet'] or 0,
                    # Test cihazı sayaç kaynağı — andon ref satırında canlı adet rozeti göstermek için
                    'test_cihaz': 1 if _tc else 0,
                }
                ist = u['istasyon'] or 0
                if ist == 1:   item['istasyon_1'].append(row)
                elif ist == 2: item['istasyon_2'].append(row)
                else:          item['diger'].append(row)
        aktif_vardiyalar.append(item)
    if tk1_ekran:
        aktif_vardiyalar = _andon_tk1_kartlar(vardiyalar, uretim_rows, vardiya_durus_map)

    # Referans durumu (teyit / süresiz) — andonda işaretlemek için
    # Tek SQL ile tüm bölüm için map oluştur, sonra her satıra ekle
    ref_durum_map = {}
    if bolum == 'kaynak':
        for r in c.execute(
            "SELECT referans_kodu, COALESCE(sure_teyit,0) as teyit, COALESCE(hedef_cycle_time_sn,0) as ct "
            "FROM referans_listesi WHERE COALESCE(bolum,'kaynak')='kaynak'"
        ).fetchall():
            norm = str(r['referans_kodu'] or '').upper().replace(' ', '')
            ref_durum_map[norm] = {
                'teyit': int(r['teyit'] or 0),
                'suresiz': 1 if (r['ct'] or 0) <= 0 else 0,
            }
        # Her aktif_vardiya'nın her ref satırına teyit/süresiz bayraklarını yaz
        for it in aktif_vardiyalar:
            for koleksiyon in ('istasyon_1', 'istasyon_2', 'diger'):
                for row in it[koleksiyon]:
                    norm = str(row.get('ref') or '').upper().replace(' ', '')
                    durum = ref_durum_map.get(norm)
                    if durum:
                        row['teyit'] = durum['teyit']
                        row['suresiz'] = durum['suresiz']
    elif bolum == 'metal':
        # Metal andon: her referans satırına güncel hedef cycle time'ı yaz.
        # referans_listesi hedefi varsa o önceliklidir (panelden güncellenince andon yansır);
        # yoksa row['ct'] zaten kayıttaki cycle_time_sn (fallback) olarak kalır.
        ref_ct_map = {}
        for r in c.execute(
            "SELECT referans_kodu, COALESCE(hedef_cycle_time_sn,0) as ct "
            "FROM referans_listesi WHERE COALESCE(bolum,'kaynak')='metal'"
        ).fetchall():
            norm = str(r['referans_kodu'] or '').upper().replace(' ', '')
            ref_ct_map[norm] = r['ct']
        for it in aktif_vardiyalar:
            for koleksiyon in ('istasyon_1', 'istasyon_2', 'diger'):
                for row in it[koleksiyon]:
                    norm = str(row.get('ref') or '').upper().replace(' ', '')
                    hedef = ref_ct_map.get(norm)
                    if hedef and hedef > 0:
                        row['ct'] = hedef

    # Atamaları her uygun shift kartına ekle (aynı robot_no'lu kartlara)
    # Montaj'da "atama" kavramı kullanılmıyor — operatöre sıradaki iş olarak
    # bireysel atama yansımaz (öncelik listesi yalnızca yönetici görünümünde anlamlı).
    if bolum != 'montaj':
        for a in atama_rows:
            rn = a['robot_no']
            atama_item = {'id': a['id'], 'istasyon': a['istasyon'], 'referans_kodu': a['referans_kodu'], 'aciklama': a['aciklama'], 'atayan': a['atayan']}
            for it in aktif_vardiyalar:
                if it['robot_no'] == rn:
                    it['atamalar'].append(atama_item)

    # Pair cycle hesabı (sadece kaynak bölümü için).
    # Her vardiyada İst.1 ve İst.2'deki en son üretim referansını al, çevrim hesapla.
    if bolum == 'kaynak':
        from oee import pair_cycle_hesapla
        for it in aktif_vardiyalar:
            ist1_kod = it['istasyon_1'][-1]['ref'] if it['istasyon_1'] else None
            ist2_kod = it['istasyon_2'][-1]['ref'] if it['istasyon_2'] else None
            if ist1_kod or ist2_kod:
                try:
                    it['pair_cycle'] = pair_cycle_hesapla(ist1_kod, ist2_kod)
                except Exception as e:
                    print(f'[andon pair_cycle] hata: {e}')
                    it['pair_cycle'] = None

    # Eski 'robotlar' alanı (legacy andon.html için backward compat — robot bazında ilk vardiya)
    robotlar = {}
    for v in vardiyalar:
        if v['durum'] == 'kapali':   # 'acik' VEYA 'aktif' (yeniden acilan) goster; sadece 'kapali' gizle
            continue
        r = v['robot_no']
        durus_info = robot_durus_map.get(r, {'toplam_durus_dk': 0, 'durus_adet': 0, 'detay': []})
        if r not in robotlar:
            robotlar[r] = {
                'robot_no': r, 'operator': v['operator_adi'], 'vardiya': v['vardiya_turu'],
                'baslangic': v['baslangic_saati'], 'bitis': v['bitis_saati'],
                'istasyon_1': [], 'istasyon_2': [], 'diger': [], 'atamalar': [],
                'durus_dk': durus_info['toplam_durus_dk'], 'durus_adet': durus_info['durus_adet'],
                'durus_detay': durus_info.get('detay', [])
            }
        for u in uretim_rows:
            if u['vardiya_id'] == v['id']:
                row = {'ref': u['referans_kodu'], 'launch': u['launch_adet'] or 0, 'tamamlandi': 1 if u['tamamlandi'] else 0}
                ist = u['istasyon'] or 0
                if ist == 1: robotlar[r]['istasyon_1'].append(row)
                elif ist == 2: robotlar[r]['istasyon_2'].append(row)
                else: robotlar[r]['diger'].append(row)

    for a in atama_rows:
        rn = a['robot_no']
        if rn not in robotlar:
            robotlar[rn] = {'robot_no':rn, 'operator':'', 'vardiya':'', 'baslangic':'', 'bitis':'', 'istasyon_1':[], 'istasyon_2':[], 'diger':[], 'atamalar':[]}
        robotlar[rn]['atamalar'].append({'id': a['id'], 'istasyon': a['istasyon'], 'referans_kodu': a['referans_kodu'], 'aciklama': a['aciklama'], 'atayan': a['atayan']})

    # Referans takip listesi — bölüm VE lokasyona göre filtrelenir
    # (TK1 andonunda TK2 montaj iş emirleri görünmesin / tersi)
    # GROUP BY rt.id — fan-out koruması (normalize-duplike referans satırları JOIN'de
    # tek iş emrini çoğaltmasın; bkz. /api/referans_takip'teki aynı koruma)
    rt_sql = '''
        SELECT rt.*, MAX(rl.hedef_cycle_time_sn) as hedef_cycle_time_sn
        FROM referans_takip rt
        LEFT JOIN referans_listesi rl ON REPLACE(rt.referans_kodu, ' ', '') = REPLACE(rl.referans_kodu, ' ', '')
            AND COALESCE(rl.lokasyon,'TK2') = COALESCE(rt.lokasyon,'TK2')
        WHERE 1=1
    '''
    rt_params = []
    if bolum:
        rt_sql += " AND COALESCE(rt.bolum, 'kaynak') = ?"
        rt_params.append(bolum)
    if lokasyon:
        rt_sql += " AND COALESCE(rt.lokasyon, 'TK2') = ?"
        rt_params.append(lokasyon)
    rt_sql += " GROUP BY rt.id ORDER BY rt.olusturma_tarihi DESC"
    rt_rows = c.execute(rt_sql, rt_params).fetchall()
    referans_takip_list = [dict(row) for row in rt_rows]

    # Tum ayarlari yukle
    ayarlar = _acik_ayarlar(conn)
    
    response_data = {
        'tarih': bugun,
        'toplam_ok': toplam_ok,
        'toplam_nok': toplam_nok,
        'toplam_hedef': toplam_hedef,
        'kalite_pct': kalite_pct,
        'kullanilabilirlik_pct': round(kullanilabilirlik, 1),
        'performans_pct': round(performans, 1),
        'oee_pct': round(oee, 1),
        'toplam_durus_dk': toplam_durus_dk,
        'plansiz_durus_dk': plansiz_durus_dk,
        'vardiya_sayisi': len(vardiyalar),
        'robotlar': list(robotlar.values()),
        'aktif_vardiyalar': aktif_vardiyalar,
        'plansiz_duruslar': plansiz_duruslar,
        'referans_takip': referans_takip_list,
        'duyuru': _andon_mesaj
    }
    
    # Ayarlari response_data'ya entegre et
    response_data.update(ayarlar)
        
    return jsonify(response_data)




@app.route('/api/andon/mesaj', methods=['POST'])
@yazma_yetkisi(izin='andon-ayarlari', ic_ag=True)
def andon_mesaj_guncelle():
    """Andon TV kayan duyuru mesajını güncelle."""
    data = request.get_json() or {}
    _andon_mesaj['metin'] = data.get('metin', '')
    _andon_mesaj['yazar'] = data.get('yazar', '')
    return jsonify({'basarili': True})
