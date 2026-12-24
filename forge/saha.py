# -*- coding: utf-8 -*-
"""Saha cihazları, test cihazları, sinyal analizi."""
from datetime import datetime

from flask import jsonify, request
from tel_proses import TEL_ADIMLARI, tel_hat_adimi

from forge.cekirdek import app, get_db, kisa_onbellek, panel_gerekli
from forge.hatlar import (
    GIZLI_HATLAR, HAT_MAKINELERI, HAT_SAYAC_CIHAZI, TK1_ROBOT_NOLARI, kayit_ist_no,
    sabit_hat_adi, test_cihaz_eslemesi)
from forge.referans import _kolon_var
from forge.sayac import METAL_CALISIYOR_ESIK_SN, _pilot_db_yolu


@app.route('/api/kayit_hatlari', methods=['GET'])
def kayit_hatlari_api():
    """Hattı/makinesi ÜRETİM KAYDINDA seçilen bölümlerin hat listesi (mobil ekran D).

    ?lokasyon=TK1&bolum=tel →
      {'sabit_hat': 'Tel Üretimi', 'etiket': 'Proses Adımı',
       'hatlar': [{'no': 1, 'ad': 'Halat Kesme 1'}, ...]}
    sabit_hat '' ise bu bölümde hat VARDİYADA seçilir → 'hatlar' boş döner.
    'no' = uretim_kayitlari.istasyon değeri (listedeki sıra) — mobil bu numarayı
    gönderir, ad çözümü SUNUCUDA yapılır (tek kaynak: HAT_MAKINELERI).
    """
    lokasyon = request.args.get('lokasyon') or 'TK2'
    bolum = (request.args.get('bolum') or '').strip()
    sh = sabit_hat_adi(lokasyon, bolum)
    etiket = {'tel': 'Proses Adımı', 'montaj': 'Hat'}.get(bolum, 'Makine')
    # Kullanılmayan hatlar listede GÖSTERİLMEZ ama POZİSYONLARI listede DURUR
    # (istasyon numaraları kaymasın): kodu bekleyen slotlar (TEL_GIZLI_HATLAR) ve
    # tel son montaja devredilen montaj butonları (GIZLI_MONTAJ_HATLARI).
    hatlar = [{'no': i + 1, 'ad': ad, 'adim': tel_hat_adimi(ad) or ''}
              for i, ad in enumerate(HAT_MAKINELERI.get(sh, []))
              if ad not in GIZLI_HATLAR] if sh else []
    # GİZLİ ama KAYDI OLAN hatlar (2026-12-16: iptal edilen 'Halat Kesme 3'): seçim
    # listesine GİRMEZ; mobil yalnız o hatta yazılmış ESKİ kaydı düzenlerken adını
    # göstermek için kullanır (yoksa seçici boş görünürdü).
    gizli = [{'no': i + 1, 'ad': ad}
             for i, ad in enumerate(HAT_MAKINELERI.get(sh, []))
             if ad in GIZLI_HATLAR] if sh else []
    # TEL: LİSTE SIRASI ≠ POZİSYON (kullanıcı 2026-08-20). Yeni makine listenin
    # SONUNA eklenir (pozisyon = istasyon no, asla kaymamalı) ama operatör onu
    # kendi proses adımının yanında görmeli — 'Soyma' kesimin altında, dropdown'ın
    # dibinde değil. Çözüm: GÖNDERİM SIRASI proses sırasına göre, 'no' aynen kalır.
    # Kayda giden değer 'no' olduğu için sıralama tamamen görsel, risksiz.
    if bolum == 'tel':
        _sira = {a: i for i, a in enumerate(TEL_ADIMLARI)}
        hatlar.sort(key=lambda h: (_sira.get(h['adim'], len(_sira)), h['no']))
    resp = jsonify({'sabit_hat': sh, 'etiket': etiket, 'hatlar': hatlar, 'gizli': gizli})
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/api/test_cihazlari', methods=['GET'])
def test_cihazlari():
    """Cofle test cihazı listesi (operatör mobil dropdown'u için). Token sunucuda
    kalır — mobil API'ye doğrudan erişmez. Entegrasyon kapalıysa boş liste döner.

    ?lokasyon=&bolum=&hat= verilirse liste TEST_CIHAZ_ESLEME'ye göre SÜZÜLÜR:
    o hatta hangi cihaz(lar) kullanılıyorsa yalnız onlar döner. Tek cihaz varsa
    'otomatik' alanında o cihazın id'si gelir → mobil kendiliğinden seçer.
    'eslesme_var' False ise bölüm için eşleme tanımlanmamıştır (eski davranış).
    """
    try:
        import cofle_test
        if not cofle_test.etkin():
            return jsonify({'etkin': False, 'cihazlar': [], 'eslesme_var': False,
                            'otomatik': None})
        tum = cofle_test.cihaz_listesi()
        lokasyon = request.args.get('lokasyon')
        bolum = request.args.get('bolum')
        hat = request.args.get('hat')
        if not bolum:
            # Bağlam verilmediyse eski davranış (dashboard/tanı çağrıları)
            return jsonify({'etkin': True, 'cihazlar': tum, 'eslesme_var': False,
                            'otomatik': None})
        idler, eslesme_var = test_cihaz_eslemesi(lokasyon, bolum, hat)
        if not eslesme_var:
            return jsonify({'etkin': True, 'cihazlar': tum, 'eslesme_var': False,
                            'otomatik': None})
        # SVP listesi geçici olarak boş/bayat gelse bile eşlenmiş cihaz KAYBOLMASIN:
        # adı bulunamayanı id'siyle göster (kutuyu gizlemek, sayımı durdurmaktır).
        ad_map = {c['id']: c.get('ad') for c in tum}
        cihazlar = [{'id': i, 'ad': ad_map.get(i) or f'Cihaz {i}'} for i in idler]
        return jsonify({'etkin': True, 'cihazlar': cihazlar, 'eslesme_var': True,
                        'otomatik': (cihazlar[0]['id'] if len(cihazlar) == 1 else None)})
    except Exception as e:
        print(f"[test_cihazlari] hata: {e}")
        return jsonify({'etkin': False, 'cihazlar': [], 'eslesme_var': False,
                        'otomatik': None})


@app.route('/api/saha_cihazlari', methods=['GET'])
@kisa_onbellek(2)
def saha_cihazlari():
    """Beklenen tüm saha cihazlarının durumu (kaynak/montaj/metal).

    Beklenen cihaz listesi sabit:
      - 9 robot:    ABB1-IO ... ABB9-IO       (bolum: kaynak, TK2)
      - 12 montaj:  MONTAJ-M1 ... MONTAJ-M12  (bolum: montaj, TK2)
                    + MONTAJ-TK1-M1..M3 (TK1 montaj butonları)
                    (TK1-M4 ve YF1 butonları 2026-08-20'de 'tel' grubuna geçti)
      - 3 metal:    300T-IO, 400T-IO, 550T-IO (bolum: metal, TK2)
      - 10 pres:    ABKANT-A1/A2/A3, PRES-P1..P5,
                    PRES-HIDROLIK, PRES-BROS   (bolum: pres, TK2)
      - 3 plastik:  PLASTIK-320T/407T/YAPISTIRMA (bolum: plastik, TK1)

    Her cihaz için pilot.db'deki cihaz_kayitlari ile eşleştirilir.
    Eşleşme yoksa 'beklemede' (hiç bağlanmamış). ?lokasyon= ile tesise göre süzülür.
    """
    import os
    pilot_db = _pilot_db_yolu()   # yol TEK yerden (2026-08-28)

    # ?lokasyon= verilirse sadece o tesisin cihazları döner (saha cihazları + sinyal
    # analizi TK1/TK2'ye özel). Entry'de lokasyon yoksa 'TK2' varsayılır.
    lokasyon = request.args.get('lokasyon')
    BEKLENEN = {
        'kaynak': [{'cihaz_id': f'ABB{i}-IO', 'robot_no': f'ABB{i}'} for i in range(1, 10)],
        'montaj': [{'cihaz_id': f'MONTAJ-M{i}', 'robot_no': f'M{i}'} for i in range(1, 13)]
                  # TK1 montaj masaları (2026-07-31): cihaz_id/robot_no firmware ile
                  # birebir (generate.py DEVICES['montaj']).
                  # 2026-08-20: TK1 MONTAJ hattında 3 BUTON kaldı (MONTAJ - 1..3 =
                  # TK1-M1..M3). 4 ve 5 numaralı modüller tel SON MONTAJ hattına
                  # taşındı → aşağıda 'tel' grubunda izlenirler (cihaz, çalıştığı
                  # bölümün panelinde görünmeli).
                  # TK1-M5/M6/M7 buton DEĞİL → beklenenler listesinde YOK: sahada
                  # olmayan cihaz burada dururken panelde kalıcı "beklemede" görünür
                  # ve GERÇEK arızayı gizler.
                  + [{'cihaz_id': f'MONTAJ-TK1-M{i}', 'robot_no': f'TK1-M{i}',
                      'lokasyon': 'TK1'} for i in range(1, 4)],
        'metal':  [
            {'cihaz_id': '300T-IO', 'robot_no': '300T'},
            {'cihaz_id': '400T-IO', 'robot_no': '400T'},
            {'cihaz_id': '550T-IO', 'robot_no': '550T'},
        ],
        # 2026-07-27 saha rollout — abkant (pres bölümü, TK2) + plastik enjeksiyon &
        # yapıştırma (plastik bölümü, TK1). cihaz_id + robot_no firmware ile birebir
        # (generate.py DEVICES). 2026-07-31: pres bölümünün kalan makineleri de eklendi
        # (5 eksantrik + hidrolik + broş) — hepsi makinenin kendi sayacındaki röleyi izler.
        'pres':   [
            {'cihaz_id': 'ABKANT-A1', 'robot_no': 'Abkant 1'},
            {'cihaz_id': 'ABKANT-A2', 'robot_no': 'Abkant 2'},
            {'cihaz_id': 'ABKANT-A3', 'robot_no': 'Abkant 3'},
            {'cihaz_id': 'PRES-P1', 'robot_no': 'Pres 1'},
            {'cihaz_id': 'PRES-P2', 'robot_no': 'Pres 2'},
            {'cihaz_id': 'PRES-P3', 'robot_no': 'Pres 3'},
            {'cihaz_id': 'PRES-P4', 'robot_no': 'Pres 4'},
            {'cihaz_id': 'PRES-P5', 'robot_no': 'Pres 5'},
            {'cihaz_id': 'PRES-HIDROLIK', 'robot_no': 'Hidrolik Pres'},
            {'cihaz_id': 'PRES-BROS',     'robot_no': 'Bros'},
        ],
        'plastik': [
            {'cihaz_id': 'PLASTIK-320T',       'robot_no': '320T',       'lokasyon': 'TK1'},
            {'cihaz_id': 'PLASTIK-407T',       'robot_no': '407T',       'lokasyon': 'TK1'},
            {'cihaz_id': 'PLASTIK-YAPISTIRMA', 'robot_no': 'Yapistirma', 'lokasyon': 'TK1'},
        ],
        # 2026-08-07 TK1 kapama presleri — İLK ÇOK KANALLI KURULUM.
        # 12 pres üçerli ortak panolarda: 1 ESP32 = 3 makine (GPIO25/26/27).
        # Bu yüzden burada ÜÇ satır AYNI cihaz_id'yi paylaşır; onları ayıran
        # 'kanal' (= firmware'in gönderdiği istasyon 1..3). Sayım/reset kanala
        # göre süzülür, cihaz sağlığı (online/RSSI/firmware) üçünde de aynıdır —
        # 'modul' etiketi panoda hangi modülün baktığını gösterir.
        # cihaz_id + robot_no firmware ile BİREBİR (generate.py DEVICES['tel_kapama']).
        'tel': [
            # 2026-08-19 otomatik hazırlık makinesi — TEK kanallı (kapama modülleri
            # üçerli, bu değil). Modül montajı kullanıcıda; takılana kadar panelde
            # "beklemede" görünür.
            {'cihaz_id': 'TEL-HAZIRLIK', 'robot_no': 'Otomatik Hazirlik',
             'lokasyon': 'TK1'},
            # 2026-08-20 SON MONTAJ butonları — montaj hattından taşınan iki modül
            # (buton 4 = TK1-M4, buton 5 = YF1). cihaz_id/robot_no firmware'de
            # MONTAJ-* olarak KALDI (yeniden flash YOK) ve pilot.db'ye bolum='montaj'
            # yazarlar — çeviri _CIHAZ_FW_BOLUM'da. Panelde 'tel' altındalar çünkü
            # sayaç sıfırlama referansı (aktif vardiya / operatör baseline) TEL
            # vardiyasından gelmeli; montaj grubunda kalsalardı tel vardiyası açıkken
            # bile 0 sayarlardı.
            {'cihaz_id': 'MONTAJ-TK1-M4', 'robot_no': 'TK1-M4', 'lokasyon': 'TK1'},
            {'cihaz_id': 'MONTAJ-YF1',    'robot_no': 'YF1',    'lokasyon': 'TK1'},
        ] + [
            {'cihaz_id': f'TEL-KAPAMA-{m}',
             'robot_no': f'Kapama {(m - 1) * 3 + kn}',
             'lokasyon': 'TK1',
             'kanal':    kn,
             'modul':    f'Kapama {(m - 1) * 3 + 1}-{(m - 1) * 3 + 3}'}
            for m in range(1, 5) for kn in (1, 2, 3)
        ],
    }

    # Pilot DB'den mevcut cihaz_kayitlari + bugünün ist1/ist2 sayıları
    mevcut = {}
    reset_map = {}       # {(cihaz_id, istasyon): reset_ts}
    kurtarma24 = {}      # {robot_no: {'toplam', 'kirilim'}} — pilot.db yoksa bos kalir
    if os.path.exists(pilot_db):
        import sqlite3
        c = sqlite3.connect(pilot_db)
        c.row_factory = sqlite3.Row
        try:
            rows = c.execute('''
                SELECT *,
                       CAST((julianday('now','localtime') - julianday(son_heartbeat)) * 1440 AS INTEGER) as son_heartbeat_dk
                FROM cihaz_kayitlari
            ''').fetchall()
            for r in rows:
                d = dict(r)
                d['durum'] = 'offline' if (d.get('son_heartbeat_dk') or 0) > 2 else 'online'
                mevcut[d['cihaz_id']] = d

            # GERÇEK KURTARMALAR — son 24 saat (kullanıcı 2026-08-28: rapordan
            # kalktı, "gerçekten sorun varsa dashboardda görelim"). 'baseline'
            # HARİÇ: o, ~10 dk'da bir gelen rutin telemetri kalp atışıdır; sayılırsa
            # her cihaz günde ~144 "kurtarma" yapmış görünür (eski raporun hatası).
            try:
                for r in c.execute(
                        "SELECT robot_no, sebep, COUNT(*) n FROM saglik_olaylari "
                        "WHERE sebep != 'baseline' "
                        "AND ts >= datetime('now','localtime','-1 day') "
                        "GROUP BY robot_no, sebep").fetchall():
                    d2 = kurtarma24.setdefault(r['robot_no'], {'toplam': 0, 'kirilim': []})
                    d2['toplam'] += r['n']
                    d2['kirilim'].append(f"{r['sebep']} {r['n']}")
            except Exception as _e:
                print(f'[saha_cihazlari] kurtarma sorgusu: {_e}')

            # Manuel reset noktalari — dashboard'dan "sayaci sifirla" tıklayınca yazıldı
            # Sayım sırasında filtre olarak kullanılır (ts > reset_ts olanları say)
            try:
                for r in c.execute('SELECT cihaz_id, istasyon, reset_ts FROM sayac_reset_noktalari').fetchall():
                    reset_map[(r['cihaz_id'], int(r['istasyon'] or 0))] = r['reset_ts']
            except Exception:
                pass  # Tablo henüz yoksa (pilot_app.py yeniden başlatılmamışsa) — atla
        except Exception as e:
            print(f'[saha_cihazlari] DB hata: {e}')
        finally:
            c.close()

    # ─── Aktif referans bilgisi (durum='uretimde') ──────────────────
    # Her robot+istasyon icin: hangi referans uretimde + ne zamandir + simdiye
    # kadar kac pulse var. Operator yeni referans secince uretime_baslama_ts
    # yenilenir, sayim sifirdan baslamis gibi gorunur.
    aktif_ref_map = {}  # {(robot_no, istasyon): {referans_kodu, basla_ts}}
    # Aktif vardiyalar — sayac sifirlama icin ek baslangic referansi
    aktif_vardiya_map = {}  # {(bolum, robot_no): vardiya_basla_ts ISO}
    # Operator uretim baseline — yeni referans kaydi acinca sayac sifirlanir
    op_baseline_map = {}  # {(bolum, robot_no, istasyon): sayac_baslangic_ts}
    try:
        conn_main = get_db()
        for r in conn_main.execute('''
            SELECT robot_no, istasyon, referans_kodu,
                   COALESCE(uretime_baslama_ts, olusturma_tarihi) as basla_ts
            FROM referans_takip
            WHERE durum='uretimde' AND robot_no <> ''
        ''').fetchall():
            key = (r['robot_no'], int(r['istasyon'] or 0))
            # Eger ayni robot+istasyon icin birden fazla varsa en sonuncuyu al
            mevcut_ref = aktif_ref_map.get(key)
            if (not mevcut_ref) or ((r['basla_ts'] or '') > (mevcut_ref['basla_ts'] or '')):
                aktif_ref_map[key] = {'referans_kodu': r['referans_kodu'], 'basla_ts': r['basla_ts']}

        # Bugun acik vardiyalari cek — operator vardiya acince sayim o andan
        # itibaren olur (yeni referans secilmemis bile olsa sifirdan baslar)
        bugun_str = datetime.now().strftime('%Y-%m-%d')
        for r in conn_main.execute('''
            SELECT robot_no, COALESCE(bolum,'kaynak') as bolum, baslangic_saati, tarih
            FROM vardiyalar
            WHERE durum != 'kapali' AND tarih=?
        ''', (bugun_str,)).fetchall():
            bs = (r['baslangic_saati'] or '').strip()
            if bs and r['robot_no']:
                # baslangic_saati 'HH:MM' formatinda — tarih ile birlestir ISO yap
                try:
                    ts_iso = f"{r['tarih']} {bs}:00" if len(bs) == 5 else f"{r['tarih']} {bs}"
                    # Ayni (bolum, robot_no) icin birden fazla aktif vardiya varsa
                    # en sonra acilmis olani al (en buyuk ts)
                    key = (r['bolum'], r['robot_no'])
                    if (key not in aktif_vardiya_map) or (ts_iso > aktif_vardiya_map[key]):
                        aktif_vardiya_map[key] = ts_iso
                except Exception:
                    pass

        # Operatör üretim baseline — operatör yeni referans kaydı açınca sayac_baslangic_ts
        # set edilir; andon o andan sonrasını sayar (operatör aksiyonuyla sayaç sıfırlanır).
        # (bolum, robot_no, istasyon) -> en son baseline ts
        for r in conn_main.execute('''
            SELECT COALESCE(v.bolum,'kaynak') as bolum, v.robot_no, u.istasyon,
                   MAX(u.sayac_baslangic_ts) as bts
            FROM uretim_kayitlari u
            JOIN vardiyalar v ON u.vardiya_id = v.id
            WHERE v.durum != 'kapali' AND v.tarih=? AND u.sayac_baslangic_ts IS NOT NULL
            GROUP BY v.bolum, v.robot_no, u.istasyon
        ''', (bugun_str,)).fetchall():
            if r['robot_no'] and r['bts']:
                op_baseline_map[(r['bolum'], r['robot_no'], int(r['istasyon'] or 0))] = r['bts']
        # NOT: conn_main = get_db() g-paylaşımlı — istek ortasında KAPATMA (teardown kapatır).
        # Erken close, sonrasına get_db kullanan kod eklenirse 'closed database' 500 üretir.
    except Exception as e:
        print(f'[saha_cihazlari] referans_takip/vardiyalar hata: {e}')

    # ─── Pulse sayımı (pilot DB'den, baslangic_ts sonrası) ───
    def _aktif_pulse_say(cihaz_id, istasyon, basla_ts):
        """Verilen cihaz/istasyon icin basla_ts'den sonraki pulse sayisi."""
        if not basla_ts or not os.path.exists(pilot_db):
            return 0
        try:
            import sqlite3
            pc = sqlite3.connect(pilot_db)
            try:
                q = '''SELECT COUNT(*) FROM sayac_olaylari
                       WHERE cihaz_id=? AND ts >= ?'''
                params = [cihaz_id, basla_ts]
                if istasyon and istasyon > 0:
                    q += ' AND istasyon=?'
                    params.append(istasyon)
                row = pc.execute(q, params).fetchone()
                return row[0] if row else 0
            finally:
                pc.close()
        except Exception:
            return 0

    def _en_son_ts(*candidates):
        """Verilen ISO timestamp string'lerinden en buyugunu (en son) dondur.
        None/bos olanlar atlanir. Hicbiri yoksa None."""
        gecerli = [t for t in candidates if t]
        return max(gecerli) if gecerli else None

    sonuc = {}
    for bolum, cihazlar in BEKLENEN.items():
        liste = []
        for beklenen_cihaz in cihazlar:
            cid = beklenen_cihaz['cihaz_id']
            rno = beklenen_cihaz['robot_no']
            dev_lok = beklenen_cihaz.get('lokasyon', 'TK2')
            # ÇOK KANALLI MODÜL (kapama presleri): 3 makine 1 cihaz_id paylaşır.
            # kanal = firmware'in gönderdiği istasyon (1..3); sayım/reset buna göre
            # süzülür. Tek makineli cihazlarda 0 → filtre yok, eski davranış aynen.
            kanal = int(beklenen_cihaz.get('kanal') or 0)
            if lokasyon and dev_lok != lokasyon:
                continue   # bu tesisin cihazı değil — atla
            kayit = mevcut.get(cid)

            # PRES (2026-07-28) / PLASTIK (2026-08-18): makine artik VARDIYADA degil
            # URETIM KAYDINDA secilir. Cihaz 'Abkant 2' → vardiya hatti sabit hat,
            # baseline istasyonu = 2. ESKI kayitlar (vardiya.robot_no='Abkant 2' /
            # '320T', istasyon=0) icin fallback var.
            # Cihazın makine adı hangi sabit hattın listesinde? (LF-LFP→YF1 gibi
            # takma adlı cihazlar için ALIAS'a da bakılır: cihaz robot_no'su YF1 ama
            # operatörün seçtiği hat 'LF-LFP'dir.)
            v_rno, mak_ist = rno, 0
            _sabit_hat, _hat_ad = '', ''
            # ÖNCE alias: cihaz 'Kapama 4' hattı 'Kapama 30'dur; ham adla arasak
            # listedeki 'Kapama 4' HATTINI (cihaz 'Kapama 3') yanlışlıkla bulurduk.
            # EMEKLİ adlar ATLANIR (2026-08-20): TK1-M4/YF1 modülleri hem eski
            # 'MONTAJ - 4/5' hem yeni 'Son Montaj 4/5' adıyla eşleşir; gizli olanı
            # elemezsek panel modülü hâlâ montaj masasındaymış gibi etiketler ve
            # sayaç sıfırlama referansını YANLIŞ vardiyadan alır.
            _aliaslar = [k for k, v in HAT_SAYAC_CIHAZI.items()
                         if v == rno and k not in GIZLI_HATLAR] or [rno]
            for _sh in HAT_MAKINELERI:
                for _al in _aliaslar:
                    _pi = kayit_ist_no(_sh, _al)
                    if _pi:
                        v_rno, mak_ist, _sabit_hat, _hat_ad = _sh, _pi, _sh, _al
                        break
                if _sabit_hat:
                    break

            # Aktif vardiya baslangic ts (varsa) — sayac sifirlama referansi
            # (yeni model once; bulunamazsa eski makine-adli vardiyaya dus)
            vardiya_ts = aktif_vardiya_map.get((bolum, v_rno)) or aktif_vardiya_map.get((bolum, rno))
            # Manuel reset ts'leri (varsa) — dashboard'dan butonla sifirlanmis
            reset_ist1 = reset_map.get((cid, 1))
            reset_ist2 = reset_map.get((cid, 2))
            reset_all  = reset_map.get((cid, 0))  # tum istasyonlari kapsar
            # Cok kanalli modulde SADECE bu presin reset'i (kanal=3 ise ist1/ist2 degil)
            reset_kanal = reset_map.get((cid, kanal)) if kanal else None

            # Aktif referans tespiti — kaynakta her istasyon ayri olabilir,
            # montaj/metal'de tek istasyon (genelde 0 veya 1).
            # Sayim icin filtre = max(vardiya_ts, referans_ts, manuel_reset_ts):
            # hangisi daha sonraysa o andan itibaren sayim baslar.
            aktif_referanslar = []
            if bolum == 'kaynak':
                for ist in (1, 2):
                    a = aktif_ref_map.get((rno, ist))
                    if a:
                        reset_ist = reset_ist1 if ist == 1 else reset_ist2
                        op_bl = op_baseline_map.get((bolum, rno, ist))
                        filt_ts = _en_son_ts(vardiya_ts, a['basla_ts'], reset_ist, reset_all, op_bl)
                        aktif_referanslar.append({
                            'istasyon':      ist,
                            'referans_kodu': a['referans_kodu'],
                            'basla_ts':      filt_ts,
                            'pulse_sayisi':  _aktif_pulse_say(cid, ist, filt_ts),
                        })
            else:
                # Montaj/metal: istasyon belirtilmemis (0) veya 1 — her ikisini de yakala
                a = None
                for ist in (0, 1):
                    a = aktif_ref_map.get((rno, ist))
                    if a:
                        break
                # Montaj fallback: operator hat secmez, robot_no='MONTAJ' default (eski kayitlar)
                if not a and bolum == 'montaj':
                    for fallback_rno in ('MONTAJ', ''):
                        for ist in (0, 1):
                            a = aktif_ref_map.get((fallback_rno, ist))
                            if a:
                                break
                        if a:
                            break
                if a:
                    op_bl = op_baseline_map.get((bolum, rno, 0)) or op_baseline_map.get((bolum, rno, 1))
                    # Cok kanalli modulde ist1 reset'i DIGER presi ilgilendirmez —
                    # kanal varsa yalniz kendi reset'i (reset_kanal) hesaba katilir.
                    _r_ist = reset_kanal if kanal else reset_ist1
                    filt_ts = _en_son_ts(vardiya_ts, a['basla_ts'], reset_all, _r_ist, op_bl)
                    aktif_referanslar.append({
                        'istasyon':      kanal or None,
                        'referans_kodu': a['referans_kodu'],
                        'basla_ts':      filt_ts,
                        # kanal>0: SADECE bu presin pulse'lari (modulun ucu birden degil)
                        'pulse_sayisi':  _aktif_pulse_say(cid, kanal, filt_ts),
                    })

            # Sayac degerlerini hesapla — uretim kapisi = AKTIF VARDIYA (bkz. vardiya_acik):
            # - Aktif vardiya varsa: vardiya basindan (veya daha gec reset/baseline'dan) say
            # - Aktif vardiya yoksa: 0 (vardiya acilmadan gelen sinyal = hat paraziti, uretim degil)
            if kayit:
                # Istasyon basina baslangic referanslari (operator uretim baseline'i)
                op_bl_1 = op_baseline_map.get((bolum, rno, 1))
                op_bl_2 = op_baseline_map.get((bolum, rno, 2))
                op_bl_0 = op_baseline_map.get((bolum, rno, 0))
                # PRES/PLASTIK: baseline anahtarinda istasyon = MAKINE no (sabit hat + 1..N).
                # Cihaz tek makinedir → tek sayac (op_bl_0 gibi davranir); eski
                # makine-adli kayitlarin baseline'i (rno, 0) fallback olarak kalir.
                if mak_ist:
                    op_bl_0 = _en_son_ts(op_baseline_map.get((bolum, _sabit_hat, mak_ist)),
                                         op_bl_0)
                    op_bl_1 = op_bl_2 = None
                # ── URETIM KAPISI: AKTIF VARDIYA ──────────────────────────────
                # Sayim ancak ACIK bir vardiya (veya o vardiyada acilmis operator
                # uretim baseline'i) varsa yapilir. Aksi halde uretim baglami yoktur:
                # vardiya acilmadan gelen sinyaller (gece/hafta sonu hat paraziti)
                # uretim olarak SAYILMAZ.
                # NOT: gunler oncesinden kalan BAYAT manuel reset noktasi TEK BASINA
                # sayim baslatmaz; reset ancak acik vardiya icinde "su andan say" demektir.
                vardiya_acik = bool(vardiya_ts or op_bl_0 or op_bl_1 or op_bl_2)
                if not vardiya_acik:
                    ist1_v = 0
                    ist2_v = 0
                    toplam_v = 0
                elif kanal:
                    # COK KANALLI MODUL: bu satir modulun TEK bir presi. Sayim yalniz
                    # kendi kanalindan; modulun diger iki presi bu karta KARISMAZ
                    # (kanal filtresi olmasaydi uc presin toplami gorunurdu).
                    kanal_filt = _en_son_ts(vardiya_ts, reset_kanal, reset_all, op_bl_0)
                    ist1_v = _aktif_pulse_say(cid, kanal, kanal_filt) if kanal_filt else 0
                    ist2_v = 0
                    toplam_v = ist1_v
                else:
                    # En gec baslangic noktasindan say: vardiya / manuel reset / baseline
                    ist1_filt = _en_son_ts(vardiya_ts, reset_ist1, reset_all, op_bl_1)
                    ist2_filt = _en_son_ts(vardiya_ts, reset_ist2, reset_all, op_bl_2)
                    ist1_v = _aktif_pulse_say(cid, 1, ist1_filt) if ist1_filt else 0
                    ist2_v = _aktif_pulse_say(cid, 2, ist2_filt) if ist2_filt else 0
                    # toplam = cihazin TUM pulse'lari (istasyon farketmez).
                    # _aktif_pulse_say(cid, 0, ts) -> istasyon=0 falsy oldugu icin filtre
                    # UYGULAMAZ, tum pulse'lari sayar. ESKI BUG: ist1_v + ist2_v + toplam_0
                    # idi; montaj istasyon=1 gonderdigi icin o pulse hem ist1_v'de hem
                    # toplam_0'da sayiliyordu = 2x. Duzeltme: dogrudan toplam say.
                    toplam_ts = _en_son_ts(vardiya_ts, reset_all, op_bl_0)
                    toplam_v = _aktif_pulse_say(cid, 0, toplam_ts) if toplam_ts else (ist1_v + ist2_v)

                # ── "Makine calisiyor" durumu ──────────────────────────────────
                # Metal: sinyal akisindan TURETILIR. Her sinyal = makine-calisiyor rolesi
                # darbesi (400T o roleyi izler). Son sinyal ESIK sn icindeyse calisiyor;
                # sinyal kesilince durmus. Metal firmware robot_calisiyor=0 gonderir
                # (kullanmaz), o yuzden bu alani metal'de biz uretiyoruz. Vardiya sart:
                # vardiya yokken gelen sinyal hat parazitidir, "calisiyor" demek degildir.
                # Kaynak/montaj: cihazin gercek robot_calisiyor IO sinyali aynen gecer.
                if bolum == 'metal':
                    robot_calisiyor_deger = 0
                    son_sin = kayit.get('son_sinyal')
                    if vardiya_acik and son_sin:
                        try:
                            gecen_sn = (datetime.now() - datetime.strptime(son_sin, '%Y-%m-%d %H:%M:%S')).total_seconds()
                            if 0 <= gecen_sn < METAL_CALISIYOR_ESIK_SN:
                                robot_calisiyor_deger = 1
                        except (ValueError, TypeError):
                            pass
                else:
                    robot_calisiyor_deger = 1 if kayit.get('robot_calisiyor') else 0

                liste.append({
                    'cihaz_id':           cid,
                    'robot_no':           rno,
                    # OPERATÖRÜN GÖRDÜĞÜ ad (2026-08-18): kapama preslerinde firmware
                    # 'Kapama 1' der, sahadaki presin kodu 5'tir → panelde saha kodu
                    # gösterilmezse arıza takibi yanlış prese bakar.
                    'hat_adi':            _hat_ad or rno,
                    'bolum':              bolum,
                    'lokasyon':           dev_lok,
                    # Cok kanalli modulde kart, cihazi DIGER iki presle paylasir:
                    # online/RSSI/firmware ucunde AYNI, sayim ise kanala ozel.
                    'kanal':              kanal,
                    'modul':              beklenen_cihaz.get('modul', ''),
                    'durum':              kayit.get('durum', 'offline'),
                    'ip_adresi':          kayit.get('ip_adresi', ''),
                    'wifi_rssi':          kayit.get('wifi_rssi', 0),
                    # Son 24 saatteki GERÇEK kurtarma sayısı (reboot/radyo/buffer/
                    # httpfail — baseline kalp atışı DEĞİL). 0 ise kart hiç göstermez.
                    'kurtarma_24s':       (kurtarma24.get(rno) or {}).get('toplam', 0),
                    'kurtarma_detay':     ' · '.join((kurtarma24.get(rno) or {}).get('kirilim', [])),
                    'son_heartbeat':      kayit.get('son_heartbeat', ''),
                    'son_heartbeat_dk':   kayit.get('son_heartbeat_dk', 0),
                    'firmware_ver':       kayit.get('firmware_ver', ''),
                    'toplam_sinyal':      kayit.get('toplam_sinyal', 0),
                    'buffer_kuyruk':      kayit.get('buffer_kuyruk', 0),
                    'uptime_sn':          kayit.get('uptime_sn', 0),
                    'free_heap':          kayit.get('free_heap', 0),
                    'bugun_ist1':         ist1_v,
                    'bugun_ist2':         ist2_v,
                    'bugun_toplam':       toplam_v,
                    'robot_calisiyor':    robot_calisiyor_deger,
                    'aktif_vardiya_ts':   vardiya_ts,
                    'aktif_referanslar':  aktif_referanslar,
                    'kayitli':            True,
                })
            else:
                # Hiç bağlanmamış
                liste.append({
                    'cihaz_id':           cid,
                    'robot_no':           rno,
                    'hat_adi':            _hat_ad or rno,
                    'bolum':              bolum,
                    'lokasyon':           dev_lok,
                    'kanal':              kanal,
                    'modul':              beklenen_cihaz.get('modul', ''),
                    'durum':              'beklemede',
                    'aktif_vardiya_ts':   vardiya_ts,
                    'aktif_referanslar':  aktif_referanslar,
                    # Kurtarma alanlari bu dalda da olmali: kayit satiri silinmis/
                    # yeniden eslenmemis bir cihazin gecmis kurtarmalari kaybolmasin
                    # (panel iki daldan geleni ayni sablonla cizer).
                    'kurtarma_24s':       (kurtarma24.get(rno) or {}).get('toplam', 0),
                    'kurtarma_detay':     ' · '.join((kurtarma24.get(rno) or {}).get('kirilim', [])),
                    'kayitli':            False,
                })
        sonuc[bolum] = liste

    return jsonify(sonuc), 200


@app.route('/api/saha_cihazlari/sayac_reset', methods=['POST'])
@panel_gerekli(izin='saha-cihazlari')
def saha_cihazlari_sayac_reset():
    """Manuel sayaç sıfırlama — dashboard kartından çağrılır.

    Body:
      - cihaz_id: 'ABB2-IO', 'MONTAJ-M3', '400T-IO' vb. (zorunlu)
      - istasyon: 0 (tüm), 1..3 (tek kanal) — default 0
      - yapan:    opsiyonel, logging için

    İSTASYON 3 (2026-08-07): kapama presleri üçerli ortak panoda tek modüle bağlı
    (TEL-KAPAMA-N). Kanal başına sıfırlama olmasaydı bir presi sıfırlamak diğer
    ikisinin sayacını da silerdi — bu yüzden aralık 0/1/2'den 0..3'e genişletildi.

    Pilot.db.sayac_reset_noktalari'na INSERT OR REPLACE yapılır.
    /api/saha_cihazlari endpoint'i sayım sırasında bu ts'i de en sona dahil eder.
    """
    import os, sqlite3
    data = request.get_json() or {}
    cihaz_id = (data.get('cihaz_id') or '').strip()
    istasyon = int(data.get('istasyon') or 0)
    yapan    = (data.get('yapan') or '').strip()

    if not cihaz_id:
        return jsonify({'hata': 'cihaz_id zorunlu'}), 400
    if istasyon not in (0, 1, 2, 3):
        return jsonify({'hata': 'istasyon 0..3 olmalı'}), 400

    pilot_db = _pilot_db_yolu()   # yol TEK yerden (2026-08-28)
    if not os.path.exists(pilot_db):
        return jsonify({'hata': 'Pilot DB bulunamadı (pilot_app.py çalışıyor mu?)'}), 503

    try:
        pc = sqlite3.connect(pilot_db)
        try:
            # Tablo henüz yoksa (pilot_app.py yeniden başlatılmamışsa) oluştur
            pc.execute('''
                CREATE TABLE IF NOT EXISTS sayac_reset_noktalari (
                    cihaz_id   TEXT NOT NULL,
                    istasyon   INTEGER NOT NULL DEFAULT 0,
                    reset_ts   TEXT NOT NULL,
                    yapan      TEXT DEFAULT '',
                    PRIMARY KEY (cihaz_id, istasyon)
                )
            ''')
            cur = pc.execute('''
                INSERT OR REPLACE INTO sayac_reset_noktalari
                (cihaz_id, istasyon, reset_ts, yapan)
                VALUES (?, ?, datetime('now','localtime'), ?)
            ''', (cihaz_id, istasyon, yapan))
            pc.commit()
            # Yazılan ts'yi geri oku
            row = pc.execute(
                'SELECT reset_ts FROM sayac_reset_noktalari WHERE cihaz_id=? AND istasyon=?',
                (cihaz_id, istasyon)
            ).fetchone()
            reset_ts = row[0] if row else None
        finally:
            pc.close()
    except Exception as e:
        return jsonify({'hata': f'Reset yazılamadı: {str(e)}'}), 500

    ist_label = 'tüm istasyonlar' if istasyon == 0 else f'İstasyon {istasyon}'
    print(f"[sayac_reset] {cihaz_id} / {ist_label} → reset_ts={reset_ts} (yapan: {yapan or 'belirtilmemiş'})")
    return jsonify({
        'basarili': True,
        'cihaz_id': cihaz_id,
        'istasyon': istasyon,
        'reset_ts': reset_ts,
    }), 200


@app.route('/api/pilot/durus_tanimla', methods=['POST'])
@panel_gerekli(izin='andon-ayarlari')
def pilot_durus_tanimla():
    """Sinyal Analizi'nde 'Kaydedilmemiş' bir boşluğa sebep atar.
    Sinyalden gelen GERÇEK başlangıç saati + süre ile bir duruş kaydı oluşturur
    (baslangic_saati dolu → bir dahaki analizde tam eşleşir). Rapor SUM ile çalışır,
    bu yüzden saatli/ayrı kayıt Andon/OEE toplamlarını bozmaz."""
    data = request.get_json() or {}
    robot_no = (data.get('robot_no') or '').strip()
    tarih    = (data.get('tarih') or '').strip()
    bolum    = (data.get('bolum') or '').strip()
    basla    = (data.get('basla') or '').strip()   # ISO datetime (boşluğun başlangıcı)
    sebep    = (data.get('durus_sebebi') or '').strip()
    tip      = (data.get('durus_tipi') or 'plansiz').strip()
    try:
        sure_dk = int(round(float(data.get('sure_dk') or 0)))
    except (ValueError, TypeError):
        sure_dk = 0
    if not robot_no or not tarih or not sebep or sure_dk <= 0:
        return jsonify({'hata': 'robot_no, tarih, durus_sebebi, sure_dk zorunlu'}), 400
    # Başlangıç saatini HH:MM'e çevir (timed kayıt — gelecekte kesin eşleşme)
    hhmm = ''
    try:
        hhmm = datetime.fromisoformat(basla).strftime('%H:%M') if basla else ''
    except Exception:
        hhmm = ''
    conn = get_db()
    try:
        v = None
        if bolum and _kolon_var(conn, 'vardiyalar', 'bolum'):
            v = conn.execute("SELECT id FROM vardiyalar WHERE robot_no=? AND tarih=? AND bolum=? ORDER BY id DESC LIMIT 1",
                             (robot_no, tarih, bolum)).fetchone()
        if not v:
            v = conn.execute("SELECT id FROM vardiyalar WHERE robot_no=? AND tarih=? ORDER BY id DESC LIMIT 1",
                             (robot_no, tarih)).fetchone()
        if not v:
            return jsonify({'hata': 'Bu cihaz/tarih için vardiya bulunamadı'}), 404
        conn.execute('''INSERT INTO duruslar (vardiya_id, durus_sebebi, aciklama, sure_dk, baslangic_saati, durus_tipi)
                        VALUES (?, ?, ?, ?, ?, ?)''',
                     (v['id'], sebep, (data.get('aciklama') or '').strip(), sure_dk, hhmm, tip))
        conn.commit()
    finally:
        conn.close()
    return jsonify({'basarili': True, 'baslangic_saati': hhmm, 'sure_dk': sure_dk}), 201


@app.route('/api/pilot/sinyal_kalitesi', methods=['GET'])
@panel_gerekli(izin='sinyal-analizi')
def pilot_sinyal_kalitesi():
    """Sinyal Kalitesi / Tani paneli — cihaz başına sayım kararları + kayıp mutabakatı.
    Pilot.db'den okunur: cihaz_kayitlari (tani sayaçları + pulse_ist baseline) + sayac_olaylari.
      - sayildi  : gerçek sayım (firmware kararı)
      - parazit  : elenen gürültü (ham HIGH→LOW kenar) — sistemin ayıkladığı
      - erken    : MIN_PULSE_GAP altında reddedilen
      - kayip    : cihaz NVS sayımı − server'a ulaşan (transit/WiFi kaybı)
      - son_kararlar: son tani olayları (SAYILDI/ERKEN) zaman akışı
    """
    import os, sqlite3
    lokasyon = request.args.get('lokasyon')   # TK1/TK2'ye göre cihaz filtresi (robot_no eşlemesi)
    pilot_db = _pilot_db_yolu()   # yol TEK yerden (2026-08-28)
    cihazlar, son_kararlar = [], []
    if not os.path.exists(pilot_db):
        return jsonify({'cihazlar': [], 'son_kararlar': [], 'hata': 'Pilot DB yok'}), 200
    try:
        pc = sqlite3.connect(pilot_db)
        pc.row_factory = sqlite3.Row
        try:
            rows = pc.execute('''
                SELECT cihaz_id, bolum, robot_no, wifi_rssi,
                       tani_sayildi, tani_parazit, tani_erken,
                       pulse_ist1, pulse_ist2, base_ist1, base_ist2,
                       CAST((julianday('now','localtime')-julianday(son_heartbeat))*1440 AS INTEGER) hb_dk
                FROM cihaz_kayitlari
            ''').fetchall()
            for r in rows:
                cid = r['cihaz_id']
                sc1 = pc.execute("SELECT COUNT(*) FROM sayac_olaylari WHERE cihaz_id=? AND istasyon=1", (cid,)).fetchone()[0]
                sc2 = pc.execute("SELECT COUNT(*) FROM sayac_olaylari WHERE cihaz_id=? AND istasyon=2", (cid,)).fetchone()[0]
                b1 = r['base_ist1'] if r['base_ist1'] is not None else 0
                b2 = r['base_ist2'] if r['base_ist2'] is not None else 0
                kayip = max(0, (r['pulse_ist1'] or 0) + b1 - sc1) + max(0, (r['pulse_ist2'] or 0) + b2 - sc2)
                sayildi = r['tani_sayildi'] or 0
                parazit = r['tani_parazit'] or 0   # TÜM ham HIGH→LOW kenar (gerçek pulse kenarı dahil)
                erken   = r['tani_erken'] or 0
                # Elenen gürültü = ham kenar − sayılan − erken (gerçek pulse'ların kenarı düşülür)
                # Temiz sinyalde ~0 (her kenar sayıldı); 400T gibi gürültülü hatta yüksek.
                elenen_gurultu = max(0, parazit - sayildi - erken)
                cihazlar.append({
                    'cihaz_id': cid, 'bolum': r['bolum'], 'robot_no': r['robot_no'],
                    'wifi_rssi': r['wifi_rssi'], 'online': (r['hb_dk'] if r['hb_dk'] is not None else 999) <= 2,
                    'sayildi': sayildi, 'elenen_gurultu': elenen_gurultu, 'erken': erken,
                    'ham_kenar': parazit, 'kayip': kayip,
                })
            for r in pc.execute('''
                SELECT cihaz_id, robot_no, tip, gap_ms, low_ms, ts
                FROM tani_olaylari ORDER BY id DESC LIMIT 30
            ''').fetchall():
                son_kararlar.append(dict(r))
        finally:
            pc.close()
    except Exception as e:
        return jsonify({'cihazlar': [], 'son_kararlar': [], 'hata': str(e)}), 200
    # Lokasyon filtresi (TK1 = TK1_ROBOT_NOLARI; TK2 = geri kalan)
    if lokasyon == 'TK1':
        cihazlar = [c for c in cihazlar if c.get('robot_no') in TK1_ROBOT_NOLARI]
        son_kararlar = [k for k in son_kararlar if k.get('robot_no') in TK1_ROBOT_NOLARI]
    elif lokasyon == 'TK2':
        cihazlar = [c for c in cihazlar if c.get('robot_no') not in TK1_ROBOT_NOLARI]
        son_kararlar = [k for k in son_kararlar if k.get('robot_no') not in TK1_ROBOT_NOLARI]
    # En çok sinyal işleyen (tani verisi olan) cihazlar üstte
    cihazlar.sort(key=lambda x: (x['sayildi'] + x['ham_kenar']), reverse=True)
    return jsonify({'cihazlar': cihazlar, 'son_kararlar': son_kararlar})


@app.route('/api/pilot/sinyal_analiz', methods=['GET'])
@panel_gerekli(izin='sinyal-analizi')
def pilot_sinyal_analiz():
    """Pilot sayaç pulse'larının zaman analizi.

    Query parametreleri:
      - bolum:    'kaynak' | 'montaj' | 'metal' (zorunlu)
      - robot_no: 'ABB2', 'M3', '400T' vb. (zorunlu)
      - istasyon: '1' | '2' | '' (boş = tüm istasyonlar)
      - tarih:    'YYYY-MM-DD' (default bugün)

    Dönen:
      - olaylar:        her pulse {ts, istasyon, gap_sn}
      - ozet:           toplam_pulse, ort_gap_sn, en_uzun_gap, en_kisa_gap
      - saatlik:        [{hour, pulse_sayisi, ort_gap_sn}]
      - duruslar:       [{basla, biti, sebep, tip, sure_dk}]
      - referans_donemler: o gün üretilen referansların created_at timeline'ı
      - aktif_referanslar: şu an referans_takip'te uretimde olanlar
    """
    import os, sqlite3
    from datetime import datetime, timedelta

    bolum    = request.args.get('bolum', 'kaynak')
    robot_no = request.args.get('robot_no', '').strip()
    istasyon = request.args.get('istasyon', '').strip()
    tarih    = request.args.get('tarih', datetime.now().strftime('%Y-%m-%d'))

    if not robot_no:
        return jsonify({'hata': 'robot_no parametresi zorunlu'}), 400

    # ─── Pilot DB'den pulse'lar ───────────────────────────────────
    pilot_db = _pilot_db_yolu()   # yol TEK yerden (2026-08-28)
    olaylar = []
    if os.path.exists(pilot_db):
        pc = sqlite3.connect(pilot_db)
        pc.row_factory = sqlite3.Row
        try:
            q = '''SELECT ts, istasyon FROM sayac_olaylari
                   WHERE bolum=? AND robot_no=? AND date(ts)=?'''
            params = [bolum, robot_no, tarih]
            if istasyon:
                q += ' AND istasyon=?'
                params.append(int(istasyon))
            q += ' ORDER BY ts'
            rows = pc.execute(q, params).fetchall()

            # Her istasyon için ayrı gap takibi (ist1 ile ist2 birbirine karışmasın)
            son_ts_per_ist = {}
            for r in rows:
                try:
                    ts_dt = datetime.fromisoformat(r['ts'])
                except Exception:
                    continue
                ist = r['istasyon'] or 0
                prev = son_ts_per_ist.get(ist)
                gap_sn = round((ts_dt - prev).total_seconds(), 1) if prev else None
                olaylar.append({
                    'ts':       r['ts'],
                    'istasyon': ist,
                    'gap_sn':   gap_sn,
                })
                son_ts_per_ist[ist] = ts_dt
        except Exception as e:
            print(f'[sinyal_analiz] Pilot DB hata: {e}')
        finally:
            pc.close()

    # ─── Özet metrikleri ──────────────────────────────────────────
    # Duruş eşiği: bu süreyi aşan gap = duruş (gerçek cycle değil). ?durus_esik_sn ile ayarlanır.
    DURUS_ESIK_SN = max(60, int(request.args.get('durus_esik_sn', 300) or 300))
    # Kayıtlı duruşlar (SEBEP eşleştirmesi için). NOT: duruslar tablosu aynı vardiya+sebep'i
    # TOPLAR (Andon toplamı için doğru) → kayıt zamanı timeline'da yanıltıcı. O yüzden
    # duruşları SİNYALDEN (uzun gap) gerçek zamanında türetip sebebi buradan eşleştiriyoruz.
    conn = get_db()
    kayitli_duruslar = []
    try:
        for _r in conn.execute('''
            SELECT d.baslangic_saati, d.sure_dk, d.durus_sebebi, d.durus_tipi, d.aciklama
            FROM duruslar d JOIN vardiyalar v ON d.vardiya_id = v.id
            WHERE v.robot_no=? AND v.tarih=? ORDER BY d.baslangic_saati
        ''', (robot_no, tarih)).fetchall():
            # NOT: kayıtların ~%100'ünde baslangic_saati BOŞ — bu yüzden eşleştirme
            # öncelikle SÜRE ile yapılır (40dk gap ↔ 40dk kayıt). Saat varsa zaman da kullanılır.
            _bs = (_r['baslangic_saati'] or '').strip()
            _sure_sn = (_r['sure_dk'] or 0) * 60
            _bdt = None
            if _bs:
                try:
                    _iso = _bs if ('T' in _bs or len(_bs) > 8) else (f'{tarih}T{_bs}:00' if len(_bs) == 5 else f'{tarih}T{_bs}')
                    _bdt = datetime.fromisoformat(_iso)
                except Exception:
                    _bdt = None
            kayitli_duruslar.append({
                'basla_dt': _bdt,
                'biti_dt':  (_bdt + timedelta(seconds=_sure_sn)) if _bdt else None,
                'sure_sn':  _sure_sn,
                'sebep':    _r['durus_sebebi'] or '',
                'tip':      _r['durus_tipi'] or 'plansiz',
                'aciklama': _r['aciklama'] or '',
                'used':     False,
            })
    except Exception as _e:
        print(f'[sinyal_analiz] kayitli durus hata: {_e}')

    def _durus_gap_mi(prev_dt, cur_dt, gap_sn):
        """Gap bir duruşa mı denk geliyor? (eşik üstü VEYA kayıtlı duruşla örtüşen)"""
        if gap_sn is not None and gap_sn > DURUS_ESIK_SN:
            return True
        if prev_dt is None or cur_dt is None:
            return False
        for kd in kayitli_duruslar:
            if kd['basla_dt'] is not None and prev_dt < kd['biti_dt'] and cur_dt > kd['basla_dt']:
                return True
        return False

    # Cycle istatistikleri SADECE gerçek cycle gap'lerinden (duruş gap'leri hariç) hesaplanır
    cycle_gaps = []
    haric_durus = 0
    for o in olaylar:
        g = o['gap_sn']
        if g is None:
            o['durus'] = False
            continue
        try:
            _cur = datetime.fromisoformat(o['ts'])
            _prev = _cur - timedelta(seconds=g)
        except Exception:
            _cur = _prev = None
        _isdurus = _durus_gap_mi(_prev, _cur, g)
        o['durus'] = _isdurus            # grafik scatter bu bayrakla duruş noktasını atlar
        if _isdurus:
            haric_durus += 1
            continue
        cycle_gaps.append(g)
    gaps = cycle_gaps
    # Medyan
    _medyan = 0
    if gaps:
        _sorted = sorted(gaps)
        _mid = len(_sorted) // 2
        _medyan = round(_sorted[_mid] if len(_sorted) % 2 else (_sorted[_mid-1] + _sorted[_mid]) / 2, 1)
    # Mod (1 sn yuvarlanmış değerlerin en sık görüleni)
    _mod = 0
    if gaps:
        _counts = {}
        for v in gaps:
            r = round(v)
            _counts[r] = _counts.get(r, 0) + 1
        _mod = max(_counts, key=_counts.get)
    ozet = {
        'toplam_pulse':    len(olaylar),
        'ortalama_gap_sn': round(sum(gaps) / len(gaps), 1) if gaps else 0,
        'medyan_gap_sn':   _medyan,
        'mod_gap_sn':      _mod,
        'en_uzun_gap_sn':  round(max(gaps), 1) if gaps else 0,
        'en_kisa_gap_sn':  round(min(gaps), 1) if gaps else 0,
        'haric_durus_gap': haric_durus,   # cycle dışı bırakılan (duruş) gap sayısı
    }

    # ─── Saatlik dağılım ─────────────────────────────────────────
    saatlik_map = {}  # {hour: [gap1, gap2, ...]}
    saatlik_sayim = {}  # {hour: pulse_count}
    for o in olaylar:
        try:
            _cur = datetime.fromisoformat(o['ts'])
        except Exception:
            continue
        h = _cur.hour
        saatlik_sayim[h] = saatlik_sayim.get(h, 0) + 1
        g = o['gap_sn']
        if g is not None and not _durus_gap_mi(_cur - timedelta(seconds=g), _cur, g):
            saatlik_map.setdefault(h, []).append(g)
    saatlik = []
    for h in range(24):
        gaps_h = saatlik_map.get(h, [])
        if h in saatlik_sayim:
            saatlik.append({
                'hour':         h,
                'pulse_sayisi': saatlik_sayim[h],
                'ort_gap_sn':   round(sum(gaps_h) / len(gaps_h), 1) if gaps_h else 0,
            })

    # ─── Duruşlar (ana DB) ──────────────────────────────────────
    # SİNYALDEN türet: birleşik pulse akışında eşik üstü boşluk = bir duruş (GERÇEK zaman).
    # Kayıttaki toplanmış süre/zaman KULLANILMAZ; sebep, kayıtlı duruştan eşleştirilir.
    def _match_durus(prev_dt, cur_dt, gap_sn):
        # 1) Saati DOLU kayıtla zaman örtüşmesi (nadir — kayıtların çoğu saatsiz)
        for kd in kayitli_duruslar:
            if (not kd['used'] and kd['basla_dt'] is not None
                    and prev_dt < kd['biti_dt'] and cur_dt > kd['basla_dt']):
                kd['used'] = True
                return kd
        # 2) SÜRE eşleşmesi (saatsiz kayıtlar): süresi gap'e en yakın, tolerans içinde kayıt
        aday, en_fark = None, None
        tol = max(120, gap_sn * 0.25)   # ±%25 veya en az 2dk
        for kd in kayitli_duruslar:
            if kd['used']:
                continue
            fark = abs(kd['sure_sn'] - gap_sn)
            if fark <= tol and (en_fark is None or fark < en_fark):
                en_fark, aday = fark, kd
        if aday is not None:
            aday['used'] = True
        return aday
    tum_ts = []
    for o in olaylar:
        try:
            tum_ts.append(datetime.fromisoformat(o['ts']))
        except Exception:
            pass
    tum_ts.sort()
    # Kaydedilmemiş (sebebi olmayan) duruş ancak >=10dk ise timeline'a gelsin —
    # kısa boşluklar "Kaydedilmemiş duruş" olarak kalabalık yapmasın. ?kayitsiz_esik_sn ile ayarlanır.
    KAYITSIZ_DURUS_ESIK_SN = max(0, int(request.args.get('kayitsiz_esik_sn', 600) or 600))
    duruslar = []
    for _i in range(1, len(tum_ts)):
        prev_dt, cur_dt = tum_ts[_i-1], tum_ts[_i]
        gap_sn = (cur_dt - prev_dt).total_seconds()
        if gap_sn <= DURUS_ESIK_SN:
            continue
        kd = _match_durus(prev_dt, cur_dt, gap_sn)
        if kd is None and gap_sn < KAYITSIZ_DURUS_ESIK_SN:
            continue  # kısa + kaydedilmemiş → timeline'a ekleme
        duruslar.append({
            'basla':    prev_dt.isoformat(),
            'biti':     cur_dt.isoformat(),
            'sure_dk':  round(gap_sn / 60, 1),
            'sebep':    (kd['sebep'] if kd else '') or 'Kaydedilmemiş',
            'tip':      kd['tip'] if kd else 'plansiz',
            'aciklama': kd['aciklama'] if kd else '',
        })

    # ─── Referans dönemler (üretim kayıtları timeline'ı) ────────
    uretim_rows = conn.execute('''
        SELECT u.referans_kodu, u.ok_adet, u.nok_adet, u.cycle_time_sn, u.created_at,
               r.hedef_cycle_time_sn
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON u.vardiya_id = v.id
        LEFT JOIN referans_listesi r ON r.referans_kodu = u.referans_kodu
                                     AND COALESCE(r.bolum,'kaynak') = COALESCE(v.bolum,'kaynak')
        WHERE v.robot_no=? AND v.tarih=?
        ORDER BY u.created_at
    ''', (robot_no, tarih)).fetchall() if _kolon_var(conn, 'vardiyalar', 'bolum') else conn.execute('''
        SELECT u.referans_kodu, u.ok_adet, u.nok_adet, u.cycle_time_sn, u.created_at,
               r.hedef_cycle_time_sn
        FROM uretim_kayitlari u
        JOIN vardiyalar v ON u.vardiya_id = v.id
        LEFT JOIN referans_listesi r ON r.referans_kodu = u.referans_kodu
        WHERE v.robot_no=? AND v.tarih=?
        ORDER BY u.created_at
    ''', (robot_no, tarih)).fetchall()
    referans_donemler = []
    for r in uretim_rows:
        referans_donemler.append({
            'ts':              r['created_at'],
            'referans_kodu':   r['referans_kodu'],
            'ok_adet':         r['ok_adet'] or 0,
            'nok_adet':        r['nok_adet'] or 0,
            'cycle_time_sn':   r['cycle_time_sn'] or 0,
            'hedef_cycle_sn':  r['hedef_cycle_time_sn'] or 0,
        })

    # ─── Aktif referanslar (şu an üretimde olanlar) ─────────────
    aktif_ref_rows = conn.execute('''
        SELECT referans_kodu, istasyon, hedef_adet
        FROM referans_takip
        WHERE durum='uretimde' AND robot_no=?
    ''', (robot_no,)).fetchall()
    aktif_referanslar = [dict(r) for r in aktif_ref_rows]

    # ─── Referans değişim noktaları (o gün üretime giren referansların başlangıç anları) ───
    # Sinyal Analizi grafiginde dikey cizgi olarak gosterilir
    # Montaj icin robot_no='MONTAJ' veya bos olabilir — fallback ile yakala
    robot_filtre = "(robot_no=? OR robot_no='MONTAJ' OR robot_no='')" if bolum == 'montaj' else "robot_no=?"
    degisim_rows = conn.execute(f'''
        SELECT referans_kodu, uretime_baslama_ts, istasyon
        FROM referans_takip
        WHERE uretime_baslama_ts IS NOT NULL
          AND date(uretime_baslama_ts)=?
          AND {robot_filtre}
        ORDER BY uretime_baslama_ts
    ''', (tarih, robot_no)).fetchall()
    referans_degisim_noktalari = []
    for r in degisim_rows:
        ist = int(r['istasyon'] or 0)
        # Istasyon filtresi varsa eslesmeyenleri at
        if istasyon and ist > 0 and ist != int(istasyon):
            continue
        referans_degisim_noktalari.append({
            'ts':            r['uretime_baslama_ts'],
            'referans_kodu': r['referans_kodu'],
            'istasyon':      ist if ist > 0 else None,
        })

    conn.close()

    return jsonify({
        'cihaz_id':                   f'{robot_no}-IO' if bolum != 'montaj' else f'MONTAJ-{robot_no}',
        'robot_no':                   robot_no,
        'bolum':                      bolum,
        'istasyon':                   int(istasyon) if istasyon else None,
        'tarih':                      tarih,
        'ozet':                       ozet,
        'olaylar':                    olaylar,
        'saatlik':                    saatlik,
        'duruslar':                   duruslar,
        'referans_donemler':          referans_donemler,
        'referans_degisim_noktalari': referans_degisim_noktalari,
        'aktif_referanslar':          aktif_referanslar,
    }), 200
