# -*- coding: utf-8 -*-
"""Vardiya, üretim ve duruş kaydı, zaman çizelgesi, OEE uçları."""
import os
import traceback
from datetime import date, datetime, timedelta

import hurda as HURDA
import kurulum as KUR
from database import get_db as db_connect
from flask import g, jsonify, request
from oee import hesapla_oee, hesapla_oee_ozet
from tel_proses import tel_hat_adimi, tel_referans_kodu

from forge.cekirdek import (
    ADMIN_ADI, _durus_vardiya_bul, _uretim_vardiya_bul, _vardiya_sahibi_kontrol, app, get_db,
    operator_required, yazma_yetkisi)
from forge.durus import _durus_sebep_listesi
from forge.hatlar import (
    BOLUM_AD, GECERLI_BOLUMLER, HAT_MAKINELERI, HAT_SAYAC_CIHAZI, SAYAC_AUTO_CIHAZLAR,
    TEL_SABIT_HAT, TK1_MONTAJ_SABIT_HAT, _fw_bolum, _sayac_cihazi, _sayac_destekli,
    _sayac_destekli_bolum, kayit_hatti, kayit_makine_ad, kaynak_istasyon_sayisi)
from forge.otonom import _otonom_kapanis_engeli, _otonom_kapanis_sonrasi, _otonom_kapanis_tetikle
from forge.sayac import (
    UNUTULMUS_VARDIYA_SAAT, _acik_auto_vardiyalari_senkronla, _bukum_bol, _bukum_op_coz,
    _devir_ekle, _otomatik_mola_uygula, _paket_carp, _paket_coz, _pilot_db_yolu,
    _pilot_son_pulse_dk, _sayac_oku, _sinyal_bolen, _tanimsiz_duruslar, _test_basari_say,
    _test_son_aktivite_dk, _uretim_sayac_senkron, _vardiya_baslangic_dt)
from forge.zaman import _durus_ts_hesapla, _saat_to_time, _ts_metin, _ts_parse, _vardiya_pencere


# ─────────────────────────────────────────────────────────────
# VARDİYA API
# ─────────────────────────────────────────────────────────────

@app.route('/api/vardiya', methods=['GET'])
def vardiya_listesi():
    """Vardiya listesini döndür (filtrelenebilir)."""
    conn = get_db()
    c = conn.cursor()

    tarih = request.args.get('tarih')
    robot = request.args.get('robot')
    vardiya_turu = request.args.get('vardiya_turu')
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    limit = int(request.args.get('limit', 100))

    query = 'SELECT * FROM vardiyalar WHERE 1=1'
    params = []

    if tarih:
        query += ' AND tarih = ?'
        params.append(tarih)
    if robot:
        query += ' AND robot_no = ?'
        params.append(robot)
    if vardiya_turu:
        query += ' AND vardiya_turu = ?'
        params.append(vardiya_turu)
    if bolum:
        query += " AND COALESCE(bolum, 'kaynak') = ?"
        params.append(bolum)
    if lokasyon:
        query += " AND COALESCE(lokasyon, 'TK2') = ?"
        params.append(lokasyon)

    query += ' ORDER BY tarih DESC, created_at DESC LIMIT ?'
    params.append(limit)

    rows = c.execute(query, params).fetchall()
    conn.close()

    return jsonify([dict(r) for r in rows])


@app.route('/api/vardiya', methods=['POST'])
@operator_required
def vardiya_ekle():
    """Yeni vardiya kaydı oluştur.
    Operatör mobile'dan gelirse X-Operator header'ı body'deki operator_adi ile eşleşmeli.
    """
    data = request.get_json()

    zorunlu = ['tarih', 'vardiya_turu', 'robot_no', 'operator_adi']
    for alan in zorunlu:
        if not data.get(alan):
            return jsonify({'hata': f'"{alan}" alanı zorunludur'}), 400

    # Operatör mobile'dan gelen istekte header'daki operator = body'deki operator olmalı
    # (başkasının adına vardiya açma engeli). Dashboard modunda g.operator_adi None.
    # Admin bu kısıttan muaf — başka operatör adına vardiya açabilir.
    if (getattr(g, 'operator_adi', None) and g.operator_adi != data['operator_adi']
            and g.operator_adi != ADMIN_ADI):
        return jsonify({'hata': f'Sadece kendi adınıza vardiya açabilirsiniz ({g.operator_adi})'}), 403

    # Başlangıç: verilmediyse ŞU AN (operatör vardiyayı açtığı saat — sabit 07:00 yok).
    # Bitiş: vardiya KAPATILINCA belli olur; açılışta boş kalabilir (toplam_sure_dk=0,
    # açık vardiyada performans zaten "o ana kadar geçen süre" üzerinden hesaplanır).
    bas_str = (data.get('baslangic_saati') or '').strip() or datetime.now().strftime('%H:%M')
    bit_str = (data.get('bitis_saati') or '').strip()
    try:
        bas = datetime.strptime(bas_str, '%H:%M')
    except ValueError:
        return jsonify({'hata': 'Başlangıç saat formatı HH:MM olmalıdır'}), 400
    fark_dk = 0
    if bit_str:
        try:
            bit = datetime.strptime(bit_str, '%H:%M')
        except ValueError:
            return jsonify({'hata': 'Bitiş saat formatı HH:MM olmalıdır'}), 400
        fark_dk = int((bit - bas).total_seconds() / 60)
        if fark_dk < 0:
            fark_dk += 1440  # Gece yarısı geçen vardiyalar için

    conn = get_db()
    c = conn.cursor()
    c.execute('''
        INSERT INTO vardiyalar (tarih, vardiya_turu, robot_no, operator_adi, baslangic_saati, bitis_saati, toplam_sure_dk, notlar, bolum, lokasyon)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (
        data['tarih'],
        data['vardiya_turu'],
        data['robot_no'],
        data['operator_adi'],
        bas_str,
        bit_str,
        fark_dk,
        data.get('notlar', ''),
        data.get('bolum', 'kaynak'),
        (data.get('lokasyon') or request.args.get('lokasyon') or 'TK2')
    ))
    vardiya_id = c.lastrowid
    conn.commit()
    conn.close()

    return jsonify({'basarili': True, 'vardiya_id': vardiya_id, 'sure_dk': fark_dk}), 201


@app.route('/api/vardiya/<int:vid>', methods=['GET'])
def vardiya_detay(vid):
    """Tek vardiya detayı (üretim + duruşlar dahil)."""
    conn = get_db()
    c = conn.cursor()

    vardiya = c.execute('SELECT * FROM vardiyalar WHERE id = ?', (vid,)).fetchone()
    if not vardiya:
        conn.close()
        return jsonify({'hata': 'Vardiya bulunamadı'}), 404

    # Otomatik molalar (çay/yemek) — saati gelmişse bu vardiyaya işle (idempotent)
    _otomatik_mola_uygula(c, vardiya)
    conn.commit()

    # Auto sayaç kayıtlarının ok_adet'ini sensör pulse sayımıyla tazele
    _uretim_sayac_senkron(conn, vid)

    uretim = c.execute('SELECT * FROM uretim_kayitlari WHERE vardiya_id = ?', (vid,)).fetchall()
    duruslar = c.execute('SELECT * FROM duruslar WHERE vardiya_id = ?', (vid,)).fetchall()

    # 10dk duruş uyarısı: son AKTİVİTE'den beri geçen dakika. İki kaynak:
    # ESP32 pulse (pilot.db) VE test cihazı başarılı testleri (test_sonuclari) —
    # test cihazıyla çalışan hatta pulse düşmez, yalnız pilot'a bakmak YANLIŞ duruş sayar.
    # En yakın (en küçük dk) aktivite geçerli.
    vbolum = (vardiya['bolum'] if 'bolum' in vardiya.keys() else None) or 'kaynak'
    # pres/plastik: makine üretim kaydında → o an çalışılan makineyi son auto kayıttan al
    # (duruş uyarısı doğru cihazın pulse'ına bakmalı; makine yoksa 0 = hat adı).
    _mak_ist = 0
    if vardiya['robot_no'] in HAT_MAKINELERI:
        _pr = c.execute(
            "SELECT istasyon FROM uretim_kayitlari WHERE vardiya_id=? "
            "AND sayac_baslangic_ts IS NOT NULL ORDER BY id DESC LIMIT 1", (vid,)).fetchone()
        _mak_ist = int((_pr['istasyon'] if _pr else 0) or 0)
    son_pulse_dk = _pilot_son_pulse_dk(vbolum, vardiya['robot_no'], istasyon=_mak_ist)
    test_dk = _test_son_aktivite_dk(conn, vid)
    if test_dk is not None:
        son_pulse_dk = test_dk if son_pulse_dk is None else min(son_pulse_dk, test_dk)
    conn.close()

    # Kaynakta istasyon sayısı MAKİNEYE bağlı (punta kaynak tek istasyonlu).
    # Mobil bunu vardiya yükünden okur — ayrı istek atmaz, kendi listesini tutmaz.
    _v_dict = dict(vardiya)
    _v_dict['kaynak_istasyon_sayisi'] = kaynak_istasyon_sayisi(vardiya['robot_no'])

    return jsonify({
        'vardiya': _v_dict,
        'uretim': [dict(r) for r in uretim],
        'duruslar': [dict(r) for r in duruslar],
        'son_pulse_dk': son_pulse_dk,
        # Bu cihazda sensör otomatik sayım destekli mi (allowlist) — mobil UI buna göre
        # sensör rozeti/ipucu/sıfırla butonu gösterir
        'sayac_destekli': _sayac_destekli_bolum(vbolum, vardiya['robot_no']),
    })


@app.route('/api/vardiya/<int:vid>/sayac_log', methods=['GET'])
def vardiya_sayac_log(vid):
    """Operatör mobil 'Sinyal Geçmişi' — vardiyanın sayaç olay logu (en yeni üstte, son 100).
    İki kaynak birleşik: ESP32 pulse (pilot.db sayac_olaylari, vardiya günü + cihaz)
    ve test cihazı kayıtları (test_sonuclari, referans başlangıcından beri)."""
    conn = get_db()
    v = conn.execute(
        "SELECT robot_no, COALESCE(bolum,'kaynak') as bolum, tarih FROM vardiyalar WHERE id=?",
        (vid,)
    ).fetchone()
    if not v:
        return jsonify({'hata': 'Vardiya bulunamadı'}), 404
    loglar = []

    # ── ESP32 pulse'ları (hat → cihaz eşlemesi: LF-LFP→YF1) ──
    robot = HAT_SAYAC_CIHAZI.get(v['robot_no'], v['robot_no'])
    pilot_db = _pilot_db_yolu()
    if os.path.exists(pilot_db):
        try:
            import sqlite3 as _sq
            pc = _sq.connect(pilot_db, timeout=5.0)
            pc.row_factory = _sq.Row
            try:
                pc.execute('PRAGMA busy_timeout=5000')
                for r in pc.execute(
                    "SELECT ts, istasyon FROM sayac_olaylari "
                    "WHERE bolum=? AND robot_no=? AND date(ts)=? ORDER BY ts DESC LIMIT 100",
                    (v['bolum'], robot, v['tarih'])
                ).fetchall():
                    loglar.append({
                        'ts': r['ts'], 'kaynak': 'sensor',
                        'detay': (f"İst.{r['istasyon']}" if (r['istasyon'] or 0) > 0 else 'Sayım'),
                    })
            finally:
                pc.close()
        except Exception as e:
            print(f"[sayac_log] pilot okuma hatası: {e}")

    # ── Test cihazı kayıtları (başarısızlar da listelenir — operatör tam geçmişi görsün) ──
    try:
        for u in conn.execute(
            "SELECT test_cihaz_id, referans_kodu, sayac_baslangic_ts FROM uretim_kayitlari "
            "WHERE vardiya_id=? AND test_cihaz_id IS NOT NULL", (vid,)
        ).fetchall():
            norm = (u['referans_kodu'] or '').strip().upper().replace(' ', '')
            bas_epoch = 0
            if u['sayac_baslangic_ts']:
                try:
                    bas_epoch = int(datetime.strptime(u['sayac_baslangic_ts'], '%Y-%m-%d %H:%M:%S').timestamp())
                except Exception:
                    pass
            for t in conn.execute(
                "SELECT ts_epoch, sonuc, basarili, cihaz_adi FROM test_sonuclari "
                "WHERE cihaz_id=? AND ts_epoch>=? AND (?='' OR referans_norm=?) "
                "ORDER BY ts_epoch DESC LIMIT 100",
                (u['test_cihaz_id'], bas_epoch, norm, norm)
            ).fetchall():
                loglar.append({
                    'ts': datetime.fromtimestamp(t['ts_epoch']).strftime('%Y-%m-%d %H:%M:%S'),
                    'kaynak': 'test',
                    'basarili': int(t['basarili'] or 0),
                    'detay': (t['sonuc'] or ('BAŞARILI' if t['basarili'] else 'BAŞARISIZ')),
                })
    except Exception as e:
        print(f"[sayac_log] test okuma hatası: {e}")

    loglar.sort(key=lambda x: x['ts'], reverse=True)
    return jsonify({'robot_no': v['robot_no'], 'loglar': loglar[:100]})


@app.route('/api/vardiya/<int:vid>', methods=['DELETE'])
@operator_required
def vardiya_sil(vid):
    """Vardiyayi sil (uretim ve duruslarla birlikte).
    Operatör sadece kendi vardiyasını silebilir.
    """
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    conn = get_db()
    conn.execute('DELETE FROM vardiyalar WHERE id = ?', (vid,))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/vardiya/bugun', methods=['GET'])
def vardiya_bugun():
    """Bugune ait tum vardiylari getirir (operatorn secim ekrani icin). ?bolum= ve ?lokasyon= ile filtrelenebilir."""
    from datetime import date as _date
    bugun = _date.today().isoformat()
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    q = 'SELECT * FROM vardiyalar WHERE tarih = ?'
    params = [bugun]
    if bolum:
        q += " AND COALESCE(bolum, 'kaynak') = ?"
        params.append(bolum)
    if lokasyon:
        q += " AND COALESCE(lokasyon, 'TK2') = ?"
        params.append(lokasyon)
    q += ' ORDER BY baslangic_saati DESC'
    conn = get_db()
    rows = conn.execute(q, params).fetchall()
    # HANGİ OPERATÖR HANGİ MAKİNEDE (kullanıcı 2026-08-27): vardiyanın robot_no'su
    # sabit hatlı bölümlerde ('TK1 Montaj', 'Tel Üretimi', 'Pres Abkant',
    # 'Plastik Enjeksiyon') MAKİNEYİ SÖYLEMEZ — gerçek makine her ÜRETİM KAYDINDA
    # (istasyon) durur. Operatör seçim ekranında herkes aynı hat adını görüyordu,
    # kimin hangi tezgâhta olduğu ancak Kayıtlar sayfasından anlaşılıyordu.
    # ÇOK MAKİNE OLABİLİR: operatör gün içinde tezgâh değiştirebiliyor → LİSTE.
    # En çok üretileni başa: kartta ilk görünen o olsun.
    sonuc = [dict(r) for r in rows]
    vid_listesi = [r['id'] for r in sonuc]
    if vid_listesi:
        _yer = ','.join('?' * len(vid_listesi))
        _mak = {}
        for _r in conn.execute(
                f"SELECT u.vardiya_id, v.robot_no, COALESCE(u.istasyon,0) istasyon, "
                f"       SUM(COALESCE(u.ok_adet,0)) ok "
                f"FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id "
                f"WHERE u.vardiya_id IN ({_yer}) "
                f"GROUP BY u.vardiya_id, COALESCE(u.istasyon,0)", vid_listesi).fetchall():
            ad = kayit_makine_ad(_r['robot_no'], _r['istasyon'])
            if not ad:
                continue      # sabit hatlı değil → vardiyanın robot_no'su zaten makine
            _mak.setdefault(_r['vardiya_id'], []).append((ad, _r['ok'] or 0))
        for _v in sonuc:
            _l = sorted(_mak.get(_v['id'], []), key=lambda x: -x[1])
            _v['makineler'] = [ad for ad, _ in _l]
    conn.close()
    return jsonify(sonuc)


# Açık kalan vardiyaların otomatik kapatılacağı saat (kullanıcı 2026-08-26:
# "16:30'dan sonra vardiya kapanmamış olursa açık olan vardiyaları kapat").
# Vardiya bu saatte kapanır; operatör unutsa bile sayaç ertesi güne taşmaz.
# Kuruluma göre değişir: profilde 'vardiya_oto_kapat' (Aspanda 18:30, 2026-11-03); yoksa 16:30.
VARDIYA_OTO_KAPAT_SAAT = KUR.vardiya_oto_kapat((16, 30))


def _vardiya_kapat_uygula(conn, vardiya, bitis, biti_ts=None):
    """Bir vardiyayı kapatır. (sure_dk, hata) döner; hata varsa kapatılmadı.
    biti_ts: geriye dönük kapanışta sayacın duracağı an (sonraki günün sinyali sayılmasın).

    ORTAK GÖVDE: hem operatörün kapat düğmesi hem otomatik kapatma işi (16:30) buradan
    geçer. Ayrı yazılsalardı biri güncellenip diğeri unutulurdu — kapanış
    sırasında yapılan işler (mola kesinleştirme, sayaç dondurma, pencere
    damgası) sessizce ayrışırdı."""
    c = conn.cursor()
    # Kapanmadan önce: vardiya boyunca geçen otomatik molaları kesinleştir
    _otomatik_mola_uygula(c, vardiya)
    # Saat parse KORUMALI: DB'de bozuk baslangic_saati varsa (eski/elle düzenlenmiş
    # kayıt) veya bozuk bitiş gelirse vardiya SONSUZA dek kapatılamaz hâle gelmesin.
    try:
        bas = datetime.strptime(str(vardiya['baslangic_saati'])[:5], '%H:%M')
        bit = datetime.strptime(str(bitis)[:5], '%H:%M')
    except (ValueError, TypeError):
        return None, (f"Saat formatı geçersiz (başlangıç='{vardiya['baslangic_saati']}', "
                      f"bitiş='{bitis}') — HH:MM olmalı")
    fark_dk = int((bit - bas).total_seconds() / 60)
    if fark_dk < 0:
        fark_dk += 1440
    # Auto sayaç kayıtlarını KAPANIŞ DEĞERİNDE DONDUR: son sensör/test sayımını yaz,
    # otomatik modu kapat. Yoksa kayıt sayac_otomatik=1 kaldığı için sonraki okumalar
    # (mobil GET/OEE) vardiya KAPANDIKTAN sonraki pulse'ları da bu kayda yazar —
    # yeni vardiyayla ÇİFT SAYIM olur.
    _uretim_sayac_senkron(conn, vardiya['id'], biti_ts=biti_ts)
    c.execute("UPDATE uretim_kayitlari SET sayac_otomatik=0 "
              "WHERE vardiya_id=? AND sayac_otomatik=1", (vardiya['id'],))
    # Hâlâ açık üretim kayıtlarının penceresi VARDİYANIN BİTİŞİNDE kapanır
    # (kullanıcı 2026-08-21). 'now' DEĞİL: vardiya geriye dönük kapatılıyorsa
    # (operatör unuttu, yönetici akşam kapattı) kayıtlar gerçekte olmadıkları
    # saatlere kadar uzardı. Gece vardiyasında bitiş ertesi güne taşınır.
    _kapanis_dt = _ts_parse(f"{vardiya['tarih']} {str(bitis)[:5]}")
    _bas_dt = _ts_parse(f"{vardiya['tarih']} {str(vardiya['baslangic_saati'])[:5]}")
    if _kapanis_dt and _bas_dt and _kapanis_dt < _bas_dt:
        _kapanis_dt += timedelta(days=1)
    c.execute("UPDATE uretim_kayitlari SET bitis_ts=? WHERE vardiya_id=? AND bitis_ts IS NULL",
              (_ts_metin(_kapanis_dt) or datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
               vardiya['id']))
    c.execute("UPDATE vardiyalar SET durum='kapali', bitis_saati=?, toplam_sure_dk=? WHERE id=?",
              (bitis, fark_dk, vardiya['id']))
    conn.commit()
    return fark_dk, None


def _vardiya_son_hareket(conn, vardiya):
    """Unutulmuş vardiyada iz bırakan SON işlem: üretim/duruş kaydı damgası ya da makinenin
    son sayaç sinyali. Vardiya başlangıcı ile ertesi sabah 06:00 arasında aranır (sabah
    vardiyasının hareketi buraya karışmasın). Hiç iz yoksa None."""
    bas = _vardiya_baslangic_dt(vardiya)
    if not bas:
        return None
    ust = datetime.combine(bas.date() + timedelta(days=1), datetime.min.time()) + timedelta(hours=6)
    kayitlar = conn.execute("SELECT * FROM uretim_kayitlari WHERE vardiya_id=?", (vardiya['id'],)).fetchall()
    adaylar = [r[k] for r in kayitlar for k in ('created_at', 'baslangic_ts', 'bitis_ts', 'tamamlandi_ts')]
    for r in conn.execute("SELECT created_at, bitis_ts FROM duruslar WHERE vardiya_id=?", (vardiya['id'],)):
        adaylar += [r['created_at'], r['bitis_ts']]
    pilot_db = _pilot_db_yolu()
    if os.path.exists(pilot_db):
        import sqlite3 as _sq
        pc = _sq.connect(pilot_db, timeout=5.0)
        try:
            for r in kayitlar:
                if not (r['sayac_otomatik'] and r['sayac_baslangic_ts']):
                    continue
                ist = int(r['istasyon'] or 0)
                cihaz = _sayac_cihazi(vardiya['bolum'] or 'kaynak', vardiya['robot_no'], ist)
                s = pc.execute("SELECT MAX(ts) FROM sayac_olaylari WHERE bolum=? AND robot_no=? AND ts>=? AND ts<?",
                               (_fw_bolum(vardiya['bolum'] or 'kaynak', cihaz), cihaz,
                                r['sayac_baslangic_ts'], _ts_metin(ust))).fetchone()
                adaylar.append(s[0] if s else None)
        except Exception as e:
            print(f'[OTO-KAPAT] son sinyal okunamadi: {e}')
        finally:
            pc.close()
    zamanlar = [z for z in (_ts_parse(x) for x in adaylar if x) if z and bas <= z < ust]
    return max(zamanlar) if zamanlar else None


# Unutulan vardiya en çok bu kadar gün geriye taranır: iş her gün koştuğu için bir gün
# yeter, hafta sonu/kesinti payı bırakıldı. Daha eski kayıtlara KENDİLİĞİNDEN dokunulmaz.
UNUTULAN_GERI_GUN = 7


def _unutulan_vardiyalari_kapat(conn, saat):
    """ÖNCEKİ günlerden açık kalanları kapatır (2026-12-23). Günlük iş yalnız BUGÜNÜN
    vardiyalarına bakıyor, akşam başlayanı atlıyordu: atlanan vardiya bir daha hiç
    kapanmıyordu (187 kayıt birikmiş). Gündüz başlayan → normal kapanış saati; akşam
    başlayan → bıraktığı son iz (yoksa başladığı an, süre 0 = OEE'ye girmez)."""
    n = 0
    for v in conn.execute(
            "SELECT * FROM vardiyalar WHERE tarih < date('now','localtime') "
            "AND tarih >= date('now','localtime',?) AND COALESCE(durum,'acik') != 'kapali'",
            ('-%d days' % UNUTULAN_GERI_GUN,)).fetchall():
        bas = _vardiya_baslangic_dt(v)
        if not bas or datetime.now() - bas <= timedelta(hours=UNUTULMUS_VARDIYA_SAAT):
            continue
        if (bas.hour, bas.minute) <= VARDIYA_OTO_KAPAT_SAAT:
            bitis = _ts_parse(f"{v['tarih']} {saat}")
        else:
            _son = _vardiya_son_hareket(conn, v)
            # +1 dk: bitiş anı sayıma dahil değil, son sinyalin kendisi dışarıda kalmasın
            bitis = _son + timedelta(minutes=1) if _son else bas
        sure, hata = _vardiya_kapat_uygula(conn, v, bitis.strftime('%H:%M'), biti_ts=_ts_metin(bitis))
        if hata:
            print(f"[OTO-KAPAT] unutulan kapatılamadı #{v['id']}: {hata}")
            continue
        n += 1
        print(f"[OTO-KAPAT] unutulan: {v['tarih']} {v['operator_adi']} / {v['robot_no']} "
              f"({v['baslangic_saati']}→{bitis:%H:%M}, {sure} dk)")
    return n


def vardiya_oto_kapat_job():
    """VARDIYA_OTO_KAPAT_SAAT (Cofle 16:30, Aspanda 18:30) — o güne ait AÇIK kalan tüm vardiyaları kapatır.

    Neden gerekli (kullanıcı 2026-08-26): operatör vardiyasını kapatmayı
    unuttuğunda kayıt AÇIK kalıyor; sayaç ertesi gün de o kayda yazmaya devam
    ediyor ve hem üretim hem OEE bozuluyor. Kapanış saati sabittir; 'şimdi'
    kullanılsaydı işin geç çalıştığı günlerde vardiya süresi şişerdi.

    GECE VARDİYASI: başlangıcı bitişten SONRA olan vardiya (22:00 → 16:30)
    ertesi güne taşan bir vardiyadır, AYNI GÜN kapatılmaz — 16:30'da kapatmak
    onu 18,5 saatlik gösterirdi. Operatör de kapatmazsa ertesi günkü koşu
    _unutulan_vardiyalari_kapat ile bıraktığı son izde kapatır."""
    saat = '%02d:%02d' % VARDIYA_OTO_KAPAT_SAAT
    conn = db_connect()
    try:
        _unutulan_vardiyalari_kapat(conn, saat)
        bugun = date.today().isoformat()
        acik = conn.execute(
            "SELECT * FROM vardiyalar WHERE tarih=? AND COALESCE(durum,'acik') != 'kapali'",
            (bugun,)).fetchall()
        kapanan, atlanan = 0, []
        for v in acik:
            _b = _saat_to_time(v['baslangic_saati'])
            if _b and (_b.hour, _b.minute) > VARDIYA_OTO_KAPAT_SAAT:
                atlanan.append(f"{v['operator_adi']} ({v['baslangic_saati']} başladı)")
                continue
            sure, hata = _vardiya_kapat_uygula(conn, v, saat)
            if hata:
                atlanan.append(f"{v['operator_adi']}: {hata}")
            else:
                kapanan += 1
                print(f"[OTO-KAPAT] {v['operator_adi']} / {v['robot_no']} "
                      f"({v['baslangic_saati']}→{saat}, {sure} dk)")
                # Otonom bakım: kesin özet + form boşsa push (kapalıysa hemen döner)
                _otonom_kapanis_sonrasi(v['id'])
        if kapanan or atlanan:
            print(f'[OTO-KAPAT] {kapanan} vardiya kapatıldı'
                  + (f' | atlanan: {"; ".join(atlanan)}' if atlanan else ''))
    except Exception as e:
        print(f'[OTO-KAPAT] hata: {e}')
    finally:
        try:
            conn.close()
        except Exception:
            pass


@app.route('/api/vardiya/<int:vid>/kapat', methods=['PATCH'])
@operator_required
def vardiya_kapat(vid):
    """Vardiyayi kapat ve bitis saatini guncelle.
    Operatör sadece kendi vardiyasını kapatabilir.
    """
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    data = request.get_json() or {}
    bitis = data.get('bitis_saati', datetime.now().strftime('%H:%M'))
    conn = get_db()
    c = conn.cursor()
    vardiya = c.execute('SELECT * FROM vardiyalar WHERE id = ?', (vid,)).fetchone()
    if not vardiya:
        conn.close()
        return jsonify({'hata': 'Vardiya bulunamadi'}), 404
    # OTONOM BAKIM (2026-10-19, Halil Bilgin v1.9.4 §5): o gün üretim yapılan
    # makinede vardiya sonu formu zorunlu. Kapalıysa/ulaşılamazsa engel yok.
    if (vardiya['durum'] or '') != 'kapali':
        engel = _otonom_kapanis_engeli(conn, vardiya, data, g.operator_adi or '')
        if engel:
            conn.close()
            return jsonify(engel), 409
    # Gövde ORTAK yardımcıda (16:30 otomatik kapatma işi de aynı yoldan geçer).
    fark_dk, hata = _vardiya_kapat_uygula(conn, vardiya, bitis)
    conn.close()
    if hata:
        return jsonify({'hata': hata}), 400
    _otonom_kapanis_tetikle(vid)
    return jsonify({'basarili': True, 'sure_dk': fark_dk})


@app.route('/api/vardiya/<int:vid>/robotla_calisiyor', methods=['PATCH'])
@operator_required
def vardiya_robotla_calisiyor(vid):
    """Vardiya 'robotla çalışıyor / tam otomasyon' bayrağını aç/kapat.
    Metal enjeksiyonda makine+robot otomatik çalışırken kullanılır.
    Body: { robotla_calisiyor: 0|1 }
    """
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    data = request.get_json() or {}
    yeni = 1 if data.get('robotla_calisiyor') else 0
    conn = get_db()
    c = conn.cursor()
    v = c.execute('SELECT id FROM vardiyalar WHERE id=?', (vid,)).fetchone()
    if not v:
        conn.close()
        return jsonify({'hata': 'Vardiya bulunamadı'}), 404
    c.execute('UPDATE vardiyalar SET robotla_calisiyor=? WHERE id=?', (yeni, vid))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True, 'robotla_calisiyor': yeni})


@app.route('/api/vardiya/<int:vid>/ac', methods=['PATCH'])
@operator_required
def vardiya_ac(vid):
    """Kapanmış vardiyayı yeniden aç."""
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    conn = get_db()
    c = conn.cursor()
    vardiya = c.execute('SELECT * FROM vardiyalar WHERE id = ?', (vid,)).fetchone()
    if not vardiya:
        conn.close()
        return jsonify({'hata': 'Vardiya bulunamadi'}), 404
    if vardiya['durum'] != 'kapali':
        conn.close()
        return jsonify({'hata': 'Vardiya zaten açık'}), 400
    # Vardiya yeniden açılıyor → KAPANIŞTA atılan üretim bitiş damgalarını geri al
    # (2026-08-21). Yoksa kayıtlar 'kapanmış' kalır ve zaman çizelgesinde barları
    # eski kapanış saatinde donardı. YALNIZ kapanışta atılanlar temizlenir:
    #   · tamamlandi_ts dolu   → operatör bitirdi, damga KORUNUR
    #   · bitis_ts ≠ kapanış anı → referans değişiminde donduruldu, KORUNUR
    _eski_kapanis = _ts_metin(_ts_parse(f"{vardiya['tarih']} {str(vardiya['bitis_saati'] or '')[:5]}"))
    _eski_kapanis_ertesi = None
    if _eski_kapanis:
        _b = _ts_parse(_eski_kapanis)
        _eski_kapanis_ertesi = _ts_metin(_b + timedelta(days=1))   # gece vardiyası karşılığı
    c.execute(
        "UPDATE uretim_kayitlari SET bitis_ts=NULL "
        "WHERE vardiya_id=? AND tamamlandi_ts IS NULL "
        "  AND bitis_ts IS NOT NULL AND bitis_ts IN (?, ?)",
        (vid, _eski_kapanis, _eski_kapanis_ertesi)
    )
    # bitis_saati / toplam_sure_dk NOT NULL kolonlar: açık vardiya '' ve 0 taşır
    # (yeni vardiya da böyle açılır). NULL yazmak IntegrityError veriyordu —
    # "Vardiyayı Geri Aç" hiç çalışmıyordu (2026-10-20, ABB4 otonom denemesi).
    c.execute(
        "UPDATE vardiyalar SET durum='aktif', bitis_saati='', toplam_sure_dk=0 WHERE id=?",
        (vid,)
    )
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/vardiya/<int:vid>/hat', methods=['PATCH'])
@operator_required
def vardiya_hat_degistir(vid):
    """Açık vardiyanın hattını (robot_no) değiştir — operatör masa değiştirince
    vardiyayı kapatmadan geçtiği masanın sayacına bağlanır.

    Eski masadaki AKTİF sayaç kayıtları o ana kadarki değerde DONDURULUR (yeni
    masanın pulse'ları eski referansa karışmasın); operatör yeni masada '+ Ekle'
    ile sayımı sıfırdan başlatır. Bölüm değişmez (montaj içinde masa değişimi).
    Body: { robot_no }
    """
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    data = request.get_json() or {}
    yeni_robot = (data.get('robot_no') or '').strip()
    if not yeni_robot:
        return jsonify({'hata': 'Hat (robot_no) zorunludur'}), 400

    conn = get_db()
    try:
        c = conn.cursor()
        v = c.execute(
            "SELECT COALESCE(bolum,'kaynak') as bolum, robot_no, durum, "
            "       COALESCE(lokasyon,'TK2') as lokasyon FROM vardiyalar WHERE id=?",
            (vid,)
        ).fetchone()
        if not v:
            return jsonify({'hata': 'Vardiya bulunamadı'}), 404
        if v['durum'] == 'kapali':
            return jsonify({'hata': 'Kapalı vardiyanın hattı değiştirilemez'}), 400
        # TK1 MONTAJ (2026-12-16): masa ÜRETİM KAYDINDA seçilir, vardiya hattı sabit
        # ('TK1 Montaj'). Eski mobil listesi (LF-LFP / Iveco / TK1-M…) vardiyayı sabit
        # hattan koparıyordu — 'Iveco' vardiyaları (5 adet, son 26.10) buradan doğdu.
        if (v['lokasyon'] == 'TK1' and v['bolum'] == 'montaj'
                and yeni_robot != TK1_MONTAJ_SABIT_HAT):
            return jsonify({'hata': 'TK1 montajda masa üretim kaydında seçilir'}), 400
        # TEL (2026-12-16, aynı sebep): makine üretim kaydında seçilir, vardiya hattı
        # 'Tel Üretimi'. Eski liste ('Kapama 1' …) 11.11'de bir vardiyayı hattan koparmıştı.
        if v['bolum'] == 'tel' and yeni_robot != TEL_SABIT_HAT:
            return jsonify({'hata': 'Telde makine üretim kaydında seçilir'}), 400

        eski_robot = v['robot_no']
        if yeni_robot == eski_robot:
            return jsonify({'basarili': True, 'degisti': False, 'robot_no': yeni_robot,
                            'sayac_destekli': (yeni_robot in SAYAC_AUTO_CIHAZLAR)})

        # Eski masadaki aktif sayaç kayıtlarını O ANA kadar dondur (eski robot_no ile say).
        # uretim_ekle'deki referans-değişimi dondurma mantığıyla aynı.
        simdi = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        aktif = c.execute(
            "SELECT id, istasyon, sayac_baslangic_ts, referans_kodu, "
            "       COALESCE(bukum_operasyon,1) AS bukum_operasyon, "
            "       COALESCE(paket_adedi,1) AS paket_adedi, "
            "       COALESCE(sayac_devir_adet,0) AS sayac_devir_adet "
            "FROM uretim_kayitlari "
            "WHERE vardiya_id=? AND sayac_otomatik=1 AND sayac_baslangic_ts IS NOT NULL",
            (vid,)
        ).fetchall()
        for o in aktif:
            fcnt = _sayac_oku(conn, vid, o['id'], v['bolum'], eski_robot,
                              o['istasyon'] or 0, o['sayac_baslangic_ts'],
                              o['referans_kodu'], biti_ts=simdi)
            # Dondurma da bölünmeli — yoksa kayıt kapanınca adet ham pulse'a fırlar
            fcnt = _paket_carp(_bukum_bol(fcnt, _sinyal_bolen(eski_robot, o['istasyon'] or 0,
                                                              o['bukum_operasyon'])),
                               o['paket_adedi'])
            # DEVİR: 'tamamlandı'dan geri alınan kaydın önceki adedi (uretim_ekle ile aynı;
            # 2026-12-23'e kadar burada unutulmuştu, masa değişince devir siliniyordu)
            fcnt = _devir_ekle(fcnt, o['sayac_devir_adet'])
            # BİTİŞ DAMGASI ŞART (2026-08-26): paylaşım hesabı pencereleri artık
            # bitis_ts ile sınırlıyor. Damgasız donan kayıt "hâlâ paylaşıyor"
            # sayılır ve ortağının payını gereksiz yere küçültürdü.
            if fcnt is not None:
                c.execute("UPDATE uretim_kayitlari SET ok_adet=?, sayac_otomatik=0, "
                          "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?",
                          (fcnt, simdi, o['id']))
            else:
                # pilot.db okunamadı — ok_adet'i SIFIRLAMA; mevcut değerle manuel'e al
                c.execute("UPDATE uretim_kayitlari SET sayac_otomatik=0, "
                          "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?", (simdi, o['id']))

        c.execute("UPDATE vardiyalar SET robot_no=? WHERE id=?", (yeni_robot, vid))
        conn.commit()
        return jsonify({'basarili': True, 'degisti': True, 'robot_no': yeni_robot,
                        'eski_robot': eski_robot, 'donduruldu': len(aktif),
                        'sayac_destekli': (yeni_robot in SAYAC_AUTO_CIHAZLAR)})
    finally:
        conn.close()


@app.route('/api/vardiya/<int:vid>', methods=['PUT'])
@operator_required
def vardiya_guncelle(vid):
    """Vardiya saatlerini ve detaylarını güncelle."""
    ok, hata = _vardiya_sahibi_kontrol(vid)
    if not ok:
        return jsonify({'hata': hata}), 403
    data = request.get_json()
    conn = get_db()
    c = conn.cursor()
    mevcut = c.execute('SELECT * FROM vardiyalar WHERE id = ?', (vid,)).fetchone()
    if not mevcut:
        conn.close()
        return jsonify({'hata': 'Vardiya bulunamadi'}), 404
        
    bas = data.get('baslangic_saati', mevcut['baslangic_saati'])
    bit = data.get('bitis_saati', mevcut['bitis_saati'])
    fark_dk = data.get('toplam_sure_dk')
    operator_adi = data.get('operator_adi', mevcut['operator_adi'])
    tarih = data.get('tarih', mevcut['tarih'])
    vardiya_turu = data.get('vardiya_turu', mevcut['vardiya_turu'])

    # Saat FORMAT DOĞRULAMA: bozuk değer DB'ye yazılırsa vardiya_kapat her denemede
    # patlar ve vardiya kapatılamaz hale gelir — bozuk formatı 400 ile reddet.
    # (Boş bitis_saati meşru: açık vardiya. 'HH:MM:SS' ilk 5 karaktere kırpılır.)
    def _saat_ok(s):
        if s is None or str(s).strip() == '':
            return ''
        try:
            datetime.strptime(str(s).strip()[:5], '%H:%M')
            return str(s).strip()[:5]
        except ValueError:
            return None
    bas = _saat_ok(bas)
    bit = _saat_ok(bit)
    if bas is None or bit is None or bas == '':
        conn.close()
        return jsonify({'hata': 'Saat formatı HH:MM olmalıdır (örn: 07:30)'}), 400

    if fark_dk is None:
        try:
            b1 = datetime.strptime(bas, '%H:%M')
            b2 = datetime.strptime(bit, '%H:%M')
            fark_dk = int((b2 - b1).total_seconds() / 60)
            if fark_dk < 0:
                fark_dk += 1440
        except Exception:
            fark_dk = mevcut['toplam_sure_dk']
            
    c.execute(
        "UPDATE vardiyalar SET baslangic_saati=?, bitis_saati=?, toplam_sure_dk=?, operator_adi=?, tarih=?, vardiya_turu=? WHERE id=?",
        (bas, bit, fark_dk, operator_adi, tarih, vardiya_turu, vid)
    )
    conn.commit()
    conn.close()
    return jsonify({'basarili': True, 'sure_dk': fark_dk})



# ─────────────────────────────────────────────────────────────
# ÜRETİM API
# ─────────────────────────────────────────────────────────────

def _sayi_hatasi(d, alanlar, ust, birim):
    """Eksi / sayı olmayan / aşırı büyük girişte kullanıcıya gösterilecek mesaj, yoksa None."""
    for alan, ad in alanlar:
        ham = d.get(alan)
        if ham in (None, ''):
            continue
        try:
            n = int(ham)
        except (ValueError, TypeError):
            return f'{ad} sayı olmalı: {ham!r}'
        if n < 0:
            return f'{ad} eksi olamaz ({n})'
        if n > ust:
            return f'{ad} çok büyük: {n} {birim} — en çok {ust} girilebilir'
    return None


_ADET_ALANLARI = (('ok_adet', 'OK adedi'), ('nok_adet', 'NOK adedi'), ('tamir_adet', 'Tamir adedi'))
_ADET_UST = 50000        # bugüne kadarki en yüksek kayıt 7.780
_DURUS_UST_DK = 1440     # bir duruş bir günü aşamaz (3000 dk girilmiş kayıt vardı)


@app.route('/api/uretim', methods=['POST'])
@operator_required
def uretim_ekle():
    """Üretim kaydı ekle."""
    data = request.get_json() or {}

    if not data.get('vardiya_id') or not data.get('referans_kodu'):
        return jsonify({'hata': 'vardiya_id ve referans_kodu zorunludur'}), 400
    try:
        vardiya_id_int = int(data['vardiya_id'])
    except (ValueError, TypeError):
        return jsonify({'hata': f"vardiya_id sayısal olmalı: {data.get('vardiya_id')!r}"}), 400

    # Operatör yetki kontrolü: header'da operator+pin geldiyse vardiya sahibi mi?
    ok, hata = _vardiya_sahibi_kontrol(vardiya_id_int)
    if not ok:
        return jsonify({'hata': hata}), 403

    conn = None
    try:
        conn = get_db()
        c = conn.cursor()

        # Vardiyanın bölümünü + robot_no'sunu + lokasyonunu öğren
        v_row = c.execute(
            "SELECT COALESCE(bolum, 'kaynak') as bolum, robot_no, COALESCE(lokasyon, 'TK2') as lokasyon FROM vardiyalar WHERE id = ?",
            (data['vardiya_id'],)
        ).fetchone()
        vardiya_bolum = v_row['bolum'] if v_row else 'kaynak'
        vardiya_robot = v_row['robot_no'] if v_row else ''
        vardiya_lokasyon = v_row['lokasyon'] if v_row else 'TK2'

        # Birden fazla kayıt gelebilir
        satirlar = data.get('satirlar', [data])
        for satir in satirlar:
            hata = _sayi_hatasi(satir, _ADET_ALANLARI, _ADET_UST, 'adet') or HURDA.dogrula(satir)[1]
            if hata:
                return jsonify({'hata': hata}), 400
        tek_satir = (len(satirlar) == 1)
        simdi = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        eklenen = 0
        for satir in satirlar:
            ref = (satir.get('referans_kodu') or data.get('referans_kodu') or '').strip()
            # ── PROSES ADIMI EKİ (kullanıcı 2026-08-04) ───────────────────────
            # KAYDIN HATTI — tel/TK1 montaj/plastik/pres'te hat ÜRETİM KAYDINDA seçilir
            # (kullanıcı 2026-08-18). Kod eki, kapama kısıtı ve sayaç eşlemesi artık
            # vardiyanın hattından DEĞİL bu değerden türer. istasyon 0 (eski kayıt ya
            # da hattı vardiyada seçilen bölüm) → vardiyanın hattına düşer.
            ist_val = int(satir.get('istasyon', data.get('istasyon', 0)) or 0)
            kayit_hat = kayit_hatti(vardiya_robot, ist_val)

            # Tel üretiminde HER adım kendi ekiyle kaydedilir ('93.TK.464 KAPAMA').
            # Böylece adımlar ayrı kodlarda toplanır: ne çoklu sayım olur ne de
            # kimin ne iş yaptığı kaybolur. "Son adım base kod alır" kuralı YOK —
            # kapaması/son montajı dışarıda yapılacak ürünler sabit değil (üretim
            # yoğunluğu + tedarikçi durumuna göre değişiyor), önceden tanımlanamaz.
            # OTOMATİK yapılır (operatör elle yazmaz): yazım hatası referansı
            # bambaşka bir koda çevirir ve kayıt kaybolurdu. Elle yazılmışsa da
            # tekrarlanmaz — tel_referans_kodu önce mevcut eki ayıklar.
            if vardiya_bolum == 'tel' and ref:
                ref = tel_referans_kodu(ref, kayit_hat)
            # ── KAPAMA: AYNI REFERANS = AYNI PRES (kullanıcı 2026-08-20) ───────
            # ESKİ KURAL (2026-08-04): "kapamada bir referansı tek operatör yapar"
            # → ikinci operatör 409 ile reddediliyordu.
            # YENİ KURAL: "Bir tel referansını iki operatör birden seçebilsin, fakat
            # birisi hangi presi seçtiyse diğeri de AYNI presi seçsin. Tek presten
            # sayı alınsın." Yani kısıt kalkmadı, YER DEĞİŞTİRDİ: artık engellenen
            # şey ikinci operatör değil, AYNI referansın BAŞKA bir preste açılması.
            # Sebep: sayaç payı sensör bazlı bölünüyor (bkz. _sayac_oku); iki ayrı
            # preste açılan aynı referans iki ayrı sinyal akışından TAM sayardı ve
            # üretim yine iki katı görünürdü.
            # Kesim/otomat/son montaj serbest — kısıt YALNIZ kapamaya özel.
            if vardiya_bolum == 'tel' and tel_hat_adimi(kayit_hat) == 'Kapama' and ref:
                # LIMIT YOK: aynı referansın o günkü TÜM tel kayıtları çekilir ve
                # kapama olanlar Python'da süzülür. (LIMIT 1 ile ilk satır kesim/otomat
                # olabiliyor, kapama filtresi boşa düşüyor ve kısıt hiç çalışmıyordu.)
                _cak = c.execute("""
                    SELECT v.operator_adi, v.robot_no, u.istasyon FROM uretim_kayitlari u
                    JOIN vardiyalar v ON v.id = u.vardiya_id
                    WHERE COALESCE(v.bolum,'')='tel'
                      AND v.tarih = (SELECT tarih FROM vardiyalar WHERE id=?)
                      AND UPPER(REPLACE(u.referans_kodu,' ','')) = UPPER(REPLACE(?,' ',''))
                      AND u.vardiya_id != ?
                """, (vardiya_id_int, ref, vardiya_id_int)).fetchall()
                # Karşı kaydın hattı da KAYITTAN çözülür (vardiya hattı artık sabit)
                _cak_hat = {id(r): kayit_hatti(r['robot_no'], r['istasyon']) for r in _cak}
                # BAŞKA PRESTE olanlar engellenir; AYNI preste olan serbesttir
                # (iki operatör tek presi paylaşıyor → sayaç ikiye bölünür).
                _baska = [r for r in _cak
                          if tel_hat_adimi(_cak_hat[id(r)]) == 'Kapama'
                          and _cak_hat[id(r)] != kayit_hat]
                if _baska:
                    return jsonify({'hata':
                        f"Bu referansın kapaması bugün {_baska[0]['operator_adi']} tarafından "
                        f"{_cak_hat[id(_baska[0])]} hattında girilmiş. Aynı referans iki ayrı "
                        f"preste kapanamaz — birlikte çalışıyorsanız siz de "
                        f"{_cak_hat[id(_baska[0])]} hattını seçin; sayaç ikinize eşit bölünür."}), 409
            ct_in = float(satir.get('cycle_time_sn', 0) or 0)
            # cycle_time gönderilmediyse ya da 0 ise referanslardan otomatik çek.
            # LOKASYON filtresi ŞART: composite UNIQUE sonrası aynı kod TK1+TK2'de
            # iki satır olabilir — vardiyanın tesisinin cycle'ı çekilmeli.
            # BÖLÜM TERCİHİ: aynı kod birden fazla bölümde farklı cycle ile olabilir —
            # önce vardiyanın bölümündeki satır; yoksa (eski davranış) herhangi biri.
            if ct_in <= 0 and ref:
                ref_row = c.execute(
                    "SELECT hedef_cycle_time_sn FROM referans_listesi "
                    "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) AND COALESCE(lokasyon,'TK2')=? "
                    "ORDER BY (COALESCE(bolum,'kaynak') = ?) DESC LIMIT 1",
                    (ref, vardiya_lokasyon, vardiya_bolum)
                ).fetchone()
                if ref_row:
                    ct_in = float(ref_row['hedef_cycle_time_sn'] or 0)
            if vardiya_bolum in KUR.FAALIYET_BOLUMLERI:
                ct_in = 0.0      # depo / kalite: iş sayımı, süre ve OEE yok

            ok_val  = int(satir.get('ok_adet', 0) or 0)

            # Test cihazı (Cofle/wicow) seçildiyse sayaç kaynağı o cihaz olur (ESP32 yerine)
            tc_raw = satir.get('test_cihaz_id', data.get('test_cihaz_id'))
            try:
                tc_id = int(tc_raw) if tc_raw not in (None, '', 0, '0') else None
            except (ValueError, TypeError):
                tc_id = None

            # Sayaç otomatik mod: tek satır + OK girilmemiş (0) + (cihaz allowlist'te VEYA
            # test cihazı seçilmiş). Operatör referansa YENİ başlıyor → sayaç o andan sıfırlanır.
            # (Toplu/geçmiş giriş, OK elle yazılmış veya desteklenmeyen kaynak → manuel mod.)
            # pres: allowlist kontrolü SATIRIN makinesine (istasyon) göre — makine
            # seçilmemişse otomatik sayaç YOK (manuel giriş; 0-ezme tuzağını önler).
            auto = 1 if (tek_satir and ok_val == 0
                         and (_sayac_destekli(vardiya_bolum, vardiya_robot, ist_val) or tc_id)) else 0

            if auto and tc_id:
                # Aynı test cihazında önceki auto kayıt(lar)ı dondur (referans değişti)
                onceki = c.execute(
                    "SELECT id, sayac_baslangic_ts, referans_kodu, "
                    "       COALESCE(sayac_devir_adet,0) AS sayac_devir_adet "
                    "FROM uretim_kayitlari "
                    "WHERE vardiya_id=? AND test_cihaz_id=? AND sayac_otomatik=1",
                    (data['vardiya_id'], tc_id)
                ).fetchall()
                for o in onceki:
                    fcnt = _test_basari_say(conn, tc_id, o['referans_kodu'],
                                            o['sayac_baslangic_ts'], biti_ts=simdi)
                    fcnt = _devir_ekle(fcnt, o['sayac_devir_adet'])
                    if fcnt is not None:
                        c.execute("UPDATE uretim_kayitlari SET ok_adet=?, sayac_otomatik=0, "
                                  "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?",
                                  (fcnt, simdi, o['id']))
                    else:
                        c.execute("UPDATE uretim_kayitlari SET sayac_otomatik=0, "
                                  "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?", (simdi, o['id']))
            elif auto:
                # Aynı vardiya+istasyon önceki ESP32 auto kayıt(lar)ı dondur (test-cihazı hariç)
                onceki = c.execute(
                    "SELECT id, istasyon, sayac_baslangic_ts, referans_kodu, "
                    "       COALESCE(bukum_operasyon,1) AS bukum_operasyon, "
                    "       COALESCE(paket_adedi,1) AS paket_adedi, "
                    "       COALESCE(sayac_devir_adet,0) AS sayac_devir_adet "
                    "FROM uretim_kayitlari "
                    "WHERE vardiya_id=? AND istasyon=? AND sayac_otomatik=1 AND test_cihaz_id IS NULL",
                    (data['vardiya_id'], ist_val)
                ).fetchall()
                for o in onceki:
                    # Dondurma da PAYLAŞIMLI okunur: kayıt kapanırken adet ham
                    # sinyale fırlarsa paylaşım anlamını yitirirdi.
                    fcnt = _sayac_oku(conn, data['vardiya_id'], o['id'], vardiya_bolum,
                                      vardiya_robot, ist_val, o['sayac_baslangic_ts'],
                                      o['referans_kodu'], biti_ts=simdi)
                    # Dondurma da bölünüp çarpılmalı (bkz. _bukum_bol / _paket_carp)
                    fcnt = _paket_carp(_bukum_bol(fcnt, _sinyal_bolen(vardiya_robot, ist_val,
                                                                     o['bukum_operasyon'])),
                                       o['paket_adedi'])
                    fcnt = _devir_ekle(fcnt, o['sayac_devir_adet'])
                    # DONDURMA ANI = O REFERANSIN BİTİŞİDİR (2026-08-21): operatör
                    # aynı makinede yeni referansa geçti, öncekinin üretim penceresi
                    # burada kapanır. bitis_ts zaten doluysa (tamamlandı işaretlenmiş)
                    # KORUNUR — ilk kapanış anı doğru olandır.
                    if fcnt is not None:
                        c.execute("UPDATE uretim_kayitlari SET ok_adet=?, sayac_otomatik=0, "
                                  "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?",
                                  (fcnt, simdi, o['id']))
                    else:
                        # pilot.db okunamadi — ok_adet'i SIFIRLAMA; mevcut degerle dondur (manuel'e al)
                        c.execute("UPDATE uretim_kayitlari SET sayac_otomatik=0, "
                                  "bitis_ts=COALESCE(bitis_ts, ?) WHERE id=?", (simdi, o['id']))

            # Referansı listeye otomatik ekle — VARDIYANIN bölümü VE lokasyonuyla etiketle
            # (montaj operatörü tanımsız bir kod girince montaj'a düşsün, kaynak'a değil;
            #  TK1 operatörünün girdiği kod TK1'e düşsün, TK2'ye karışmasın)
            # NORMALIZE kontrol: UNIQUE ham kod üzerinde — operatör '94. LTK. 341/10' gibi
            # boşluklu/farklı yazarsa INSERT OR IGNORE yeni VARYANT satır açıyordu; bu
            # duplike satırlar JOIN'lerde iş emirlerini çoğaltıyordu (fan-out). Normalize
            # eş (aynı lokasyonda) varsa yeni satır AÇMA.
            # SIRA: bu blok üretim INSERT'inden ÖNCE olmalı — _bukum_op_coz büküm
            # sayısını referans satırına yazıyor, satır henüz yoksa değer kaybolurdu.
            ref_var = c.execute(
                "SELECT 1 FROM referans_listesi "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND COALESCE(lokasyon,'TK2')=? LIMIT 1",
                (ref, vardiya_lokasyon)
            ).fetchone()
            if not ref_var:
                c.execute(
                    'INSERT OR IGNORE INTO referans_listesi (referans_kodu, bolum, lokasyon) VALUES (?, ?, ?)',
                    (ref, vardiya_bolum, vardiya_lokasyon)
                )

            # BÜKÜM OPERASYON SAYISI — yalnız pres (abkant) için anlamlı.
            # İstemci göndermediyse referansın hatırlanan değerine düşer; o da yoksa 1
            # (bölme yok = eski davranış). Kayda KOPYALANIR: referansın varsayılanı
            # sonradan değişse bile bu kaydın adedi retroaktif kaymasın.
            bop = _bukum_op_coz(c, satir.get('bukum_operasyon', data.get('bukum_operasyon')),
                                ref, vardiya_bolum, vardiya_lokasyon, kayit_hat)
            # Paket (montaj adet) çarpanı — TK1 montaj / tel Son Montaj dışında 1
            pak = _paket_coz(c, satir.get('paket_adedi', data.get('paket_adedi')),
                             ref, vardiya_bolum, vardiya_lokasyon, kayit_hat)

            c.execute('''
                INSERT INTO uretim_kayitlari (vardiya_id, referans_kodu, ok_adet, nok_adet, tamir_adet, hedef_adet, cycle_time_sn, istasyon, launch_adet, aciklama, sayac_baslangic_ts, sayac_otomatik, test_cihaz_id, bukum_operasyon, paket_adedi, baslangic_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                data['vardiya_id'],
                ref,
                ok_val,
                int(satir.get('nok_adet', 0) or 0),
                int(satir.get('tamir_adet', 0) or 0),
                int(satir.get('hedef_adet', 0) or 0),
                ct_in,
                ist_val,
                int(satir.get('launch_adet', data.get('launch_adet', 0)) or 0),
                (satir.get('aciklama') or data.get('aciklama') or '').strip(),
                simdi if auto else None,
                auto,
                tc_id,
                bop,
                pak,
                # baslangic_ts: SAYAÇTAN BAĞIMSIZ (kullanıcı 2026-08-21). sayac_baslangic_ts
                # yalnız otomatik sayaçlı kayıtlarda dolu; elle giren hatların tamamı
                # NULL kalıyordu ve zaman çizelgesinde hiç görünmezlerdi.
                simdi
            ))
            HURDA.kaydet(c, c.lastrowid, satir.get('nok_adet'), HURDA.dogrula(satir)[0])
            eklenen += 1

        conn.commit()
        return jsonify({'basarili': True, 'eklenen': eklenen}), 201
    except Exception as e:
        print(f"HATA (uretim_ekle): {traceback.format_exc()}")
        return jsonify({'hata': f'Üretim eklenemedi: {str(e)}'}), 500
    finally:
        if conn:
            conn.close()


@app.route('/api/uretim/<int:uid>/sayac_sifirla', methods=['POST'])
@operator_required
def uretim_sayac_sifirla(uid):
    """Operatör emniyet reseti — bu üretim kaydının sayacını ŞİMDİDEN sıfırlar.
    Deneme/test sinyalleri karışıklık yaratırsa operatör sayacı 0'lar.
    baseline=now → bu andan sonraki pulse'lar sayılır; otomatik mod yeniden aktif."""
    vid = _uretim_vardiya_bul(uid)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    conn = get_db()
    try:
        simdi = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        # DEVİR DE SIFIRLANIR: bu buton "her şeyi sıfırla"dır; devir kalsaydı
        # operatör 0 beklerken eski adet geri gelirdi.
        cur = conn.execute(
            "UPDATE uretim_kayitlari SET sayac_baslangic_ts=?, ok_adet=0, "
            "sayac_otomatik=1, sayac_devir_adet=0 WHERE id=?",
            (simdi, uid)
        )
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({'hata': 'Kayit bulunamadi'}), 404
        return jsonify({'basarili': True, 'sayac_baslangic_ts': simdi})
    except Exception as e:
        # DB kilidi/hata: mobil JSON bekler — HTML 500 yerine anlaşılır hata
        return jsonify({'hata': f'Sayaç sıfırlanamadı: {e}'}), 500
    finally:
        conn.close()


@app.route('/api/uretim/<int:uid>', methods=['DELETE'])
@operator_required
def uretim_sil(uid):
    vid = _uretim_vardiya_bul(uid)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    conn = get_db()
    conn.execute('DELETE FROM uretim_kayitlari WHERE id = ?', (uid,))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/uretim/<int:uid>', methods=['PUT'])
@operator_required
def uretim_guncelle(uid):
    """Uretim kaydini guncelle."""
    vid = _uretim_vardiya_bul(uid)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    data = request.get_json() or {}
    hata = _sayi_hatasi(data, _ADET_ALANLARI, _ADET_UST, 'adet') or HURDA.dogrula(data)[1]
    if hata:
        return jsonify({'hata': hata}), 400
    conn = None
    try:
        conn = get_db()
        c = conn.cursor()
        mevcut = c.execute(
            'SELECT id, vardiya_id, istasyon, sayac_otomatik, sayac_baslangic_ts '
            'FROM uretim_kayitlari WHERE id = ?', (uid,)
        ).fetchone()
        if not mevcut:
            return jsonify({'hata': 'Kayit bulunamadi'}), 404

        ref = (data.get('referans_kodu') or '').strip()
        ct = float(data.get('cycle_time_sn', 0) or 0)
        # Gelen CT 0 veya gönderilmediyse referanslardan çek — vardiyanın LOKASYONUYLA
        # (composite UNIQUE sonrası aynı kod iki tesiste olabilir; yanlış tesisin ct'si çekilmesin)
        if ct <= 0 and ref:
            v_lok_row = c.execute(
                "SELECT COALESCE(lokasyon,'TK2') as lok, COALESCE(bolum,'kaynak') as bolum "
                "FROM vardiyalar WHERE id = ?",
                (mevcut['vardiya_id'],)
            ).fetchone()
            v_lok = v_lok_row['lok'] if v_lok_row else 'TK2'
            v_bol = v_lok_row['bolum'] if v_lok_row else 'kaynak'
            ref_row = c.execute(
                "SELECT hedef_cycle_time_sn FROM referans_listesi "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) AND COALESCE(lokasyon,'TK2')=? "
                "ORDER BY (COALESCE(bolum,'kaynak') = ?) DESC LIMIT 1",   # uretim_ekle ile aynı tercih
                (ref, v_lok, v_bol)
            ).fetchone()
            if ref_row:
                ct = float(ref_row['hedef_cycle_time_sn'] or 0)

        submitted_ok = int(data.get('ok_adet', 0) or 0)
        # Sayaç otomatik modu: mobil 'ok_elle_degisti' bayrağı gönderirse (operatör
        # OK alanına dokundu) otomatik kapatılır (değer dondurulur). Sadece NOK/açıklama
        # değişip OK'e dokunulmadıysa bayrak gelmez → auto devam eder.
        yeni_otomatik = mevcut['sayac_otomatik'] or 0
        if data.get('ok_elle_degisti'):
            yeni_otomatik = 0

        # BÜKÜM OPERASYON SAYISI — operatör kaydı düzenlerken de değiştirebilir.
        # Vardiyanın bölüm/lokasyonuyla çözülür; pres dışında her zaman 1 döner.
        v_bl = c.execute(
            "SELECT COALESCE(bolum,'kaynak') AS bolum, COALESCE(lokasyon,'TK2') AS lokasyon, "
            "       robot_no "
            "FROM vardiyalar WHERE id=?", (mevcut['vardiya_id'],)
        ).fetchone()
        if v_bl and v_bl['bolum'] in KUR.FAALIYET_BOLUMLERI:
            ct = 0.0
        _duz_hat = kayit_hatti(v_bl['robot_no'] if v_bl else '',
                               int(data.get('istasyon', 0) or 0))
        bop = _bukum_op_coz(c, data.get('bukum_operasyon'), ref,
                            v_bl['bolum'] if v_bl else 'kaynak',
                            v_bl['lokasyon'] if v_bl else 'TK2', _duz_hat)
        pak = _paket_coz(c, data.get('paket_adedi'), ref,
                         v_bl['bolum'] if v_bl else 'kaynak',
                         v_bl['lokasyon'] if v_bl else 'TK2', _duz_hat)

        # TEL: kod eki KAYDIN hattından türer. Hat artık üretim kaydında seçildiği
        # için DÜZENLEMEDE de uygulanmalı — yoksa 'Kapama'dan 'Son Montaj'a alınan
        # kaydın kodu KAPAMA ekiyle kalır ve iş yanlış adımda toplanırdı.
        # tel_referans_kodu önce mevcut eki ayıklar → ek iki kez yazılmaz.
        yeni_ist = int(data.get('istasyon', 0) or 0)
        if v_bl and v_bl['bolum'] == 'tel' and ref:
            ref = tel_referans_kodu(ref, kayit_hatti(v_bl['robot_no'], yeni_ist))

        c.execute('''
            UPDATE uretim_kayitlari
            SET referans_kodu=?, ok_adet=?, nok_adet=?, tamir_adet=?, hedef_adet=?, cycle_time_sn=?, istasyon=?, launch_adet=?, aciklama=?, sayac_otomatik=?, bukum_operasyon=?, paket_adedi=?
            WHERE id=?
        ''', (
            ref,
            submitted_ok,
            int(data.get('nok_adet', 0) or 0),
            int(data.get('tamir_adet', 0) or 0),
            int(data.get('hedef_adet', 0) or 0),
            ct,
            yeni_ist,
            int(data.get('launch_adet', 0) or 0),
            (data.get('aciklama') or '').strip(),
            yeni_otomatik,
            bop,
            pak,
            uid
        ))
        HURDA.kaydet(c, uid, data.get('nok_adet'), HURDA.dogrula(data)[0])
        conn.commit()
        return jsonify({'basarili': True})
    except Exception as e:
        print(f"HATA (uretim_guncelle): {traceback.format_exc()}")
        return jsonify({'hata': f'Üretim güncellenemedi: {str(e)}'}), 500
    finally:
        if conn:
            conn.close()


@app.route('/api/uretim/ct_guncelle', methods=['POST'])
@yazma_yetkisi(admin=True)
def uretim_ct_toplu_guncelle():
    """Tum uretim kayitlarinda cycle_time_sn eksik olanlari referans listesinden toplu guncelle."""
    conn = get_db()
    # Referans eşleşmesi kaydın VARDİYASININ lokasyonuna kapalı — composite UNIQUE
    # sonrası aynı kod TK1+TK2'de olabilir; yanlış tesisin cycle'ı yazılmasın.
    cur = conn.execute("""
        UPDATE uretim_kayitlari
        SET cycle_time_sn = (
            SELECT r.hedef_cycle_time_sn
            FROM referans_listesi r
            WHERE UPPER(REPLACE(r.referans_kodu,' ','')) = UPPER(REPLACE(uretim_kayitlari.referans_kodu,' ',''))
              AND COALESCE(r.lokasyon,'TK2') = (
                    SELECT COALESCE(v.lokasyon,'TK2') FROM vardiyalar v WHERE v.id = uretim_kayitlari.vardiya_id)
              AND r.hedef_cycle_time_sn > 0
            LIMIT 1
        )
        WHERE (cycle_time_sn IS NULL OR cycle_time_sn = 0)
          AND EXISTS (
            SELECT 1 FROM referans_listesi r
            WHERE UPPER(REPLACE(r.referans_kodu,' ','')) = UPPER(REPLACE(uretim_kayitlari.referans_kodu,' ',''))
              AND COALESCE(r.lokasyon,'TK2') = (
                    SELECT COALESCE(v.lokasyon,'TK2') FROM vardiyalar v WHERE v.id = uretim_kayitlari.vardiya_id)
              AND r.hedef_cycle_time_sn > 0
          )
    """)
    conn.commit()
    conn.close()
    return jsonify({'basarili': True, 'guncellenen': cur.rowcount})


def _vardiya_satiri(conn, vardiya_id):
    """Damga türetmek için gereken vardiya alanları (yoksa None)."""
    return conn.execute(
        "SELECT id, tarih, baslangic_saati, bitis_saati, durum FROM vardiyalar WHERE id=?",
        (vardiya_id,)
    ).fetchone()


# ─────────────────────────────────────────────────────────────
# DURUŞ API
# ─────────────────────────────────────────────────────────────

@app.route('/api/uretim_kayit/<int:uid>/tamamlandi', methods=['PATCH'])
@operator_required
def uretim_tamamlandi_guncelle(uid):
    """Üretim kaydını tamamlandı / tamamlanmadı olarak işaretle."""
    vid = _uretim_vardiya_bul(uid)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    data = request.get_json() or {}
    deger = 1 if data.get('tamamlandi') else 0
    conn = get_db()
    # tamamlandi_ts = ERKEN TEYİT sayacının başlangıcı (2026-08-18). İşaret
    # kaldırılırsa NULL'a döner ki bekleyen erken teyit de İPTAL olsun.
    # NOT: conn.close() KALDIRILDI — get_db() request-paylaşımlı (flask.g cache);
    # burada kapatmak aynı istekte sonra kullanan kodu düşürür (bkz. daha önce
    # decorator'da yaşanan prod 500).
    # bitis_ts de burada kapanır (2026-08-21): "tamamlandı" işareti operatörün
    # o referansı bitirdiğini söylediği andır. İşaret GERİ ALINIRSA damga da
    # NULL'a döner — kayıt yeniden 'açık' sayılır ve çizelgede bar uzamaya devam
    # eder (tamamlandi_ts ile aynı ömür, aynı gerekçe).
    conn.execute(
        "UPDATE uretim_kayitlari SET tamamlandi=?, "
        "tamamlandi_ts = CASE WHEN ?=1 THEN datetime('now','localtime') ELSE NULL END, "
        "bitis_ts      = CASE WHEN ?=1 THEN datetime('now','localtime') ELSE NULL END "
        "WHERE id=?", (deger, deger, deger, uid))

    # ── İŞARET GERİ ALINDI → SAYAÇ KALDIĞI YERDEN DEVAM ETSİN ────────────
    # (kullanıcı 2026-08-24: "tamamlandı işaretleyip tekrar devam etmek için
    #  açınca sayaç saymaya devam etmiyor")
    # Operatör referansı bitirip başka referansa geçtiğinde bu kayıt DONMUŞ olur
    # (sayac_otomatik=0 — uretim_ekle'deki dondurma). Geri dönüp işareti
    # kaldırmak onu çözmüyordu. Artık çözülüyor:
    #   · devir   = o ana kadarki ok_adet (kaybolmasın)
    #   · pencere = ŞİMDİ (aradaki pulse'lar başka referansa aitti, sayılmamalı)
    #   · auto    = 1
    # SADECE sayaçla beslenebilen kayıtlarda: makinesi allowlist'te değilse ya da
    # test cihazı yoksa kayıt ELLE giriştir; otomatiğe çevirmek adedi bozardı.
    sonuc = {'basarili': True, 'sayac_surduruldu': False}
    if deger == 0:
        u = conn.execute(
            "SELECT u.id, u.istasyon, u.ok_adet, u.sayac_otomatik, u.sayac_baslangic_ts, "
            "       u.test_cihaz_id, COALESCE(v.bolum,'kaynak') AS bolum, v.robot_no, "
            "       COALESCE(v.durum,'acik') AS durum "
            "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id "
            "WHERE u.id=?", (uid,)).fetchone()
        if (u and u['durum'] != 'kapali' and not u['sayac_otomatik']
                and u['sayac_baslangic_ts']       # baştan sayaçlı açılmış bir kayıt
                and (u['test_cihaz_id']
                     or _sayac_destekli(u['bolum'], u['robot_no'], u['istasyon'] or 0))):
            simdi = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            conn.execute(
                "UPDATE uretim_kayitlari SET sayac_otomatik=1, sayac_baslangic_ts=?, "
                "sayac_devir_adet=? WHERE id=?",
                (simdi, max(0, int(u['ok_adet'] or 0)), uid))
            sonuc['sayac_surduruldu'] = True
    conn.commit()
    return jsonify(sonuc)

@app.route('/api/durus', methods=['POST'])
@operator_required
def durus_ekle():
    """Duruş kaydı ekle — HER GİRİŞ KENDİ SATIRI (kullanıcı 2026-08-21).

    ESKİDEN aynı vardiya + aynı sebep TEK SATIRDA toplanıyordu. Toplam süre
    doğruydu ama olayın NE ZAMAN olduğu kayboluyordu: sabah 09:10'daki 15dk'lık
    arıza ile öğleden sonraki 40dk'lık arıza tek satırda '55dk' oluyordu. Zaman
    çizelgesi tam olarak bu iki olayı ayrı barlar olarak göstermek için var —
    birleştirme sürdükçe çizelge YANILTICI olurdu (kod içinde de böyle not
    edilmişti: bkz. /api/sinyal_analiz 'duruslar tablosu ... TOPLAR' notu).

    Toplam süreye bakan yerler etkilenmez: hepsi SUM(sure_dk) ile okuyor.
    Duruş listesi artık aynı sebepten birden çok satır gösterebilir — istenen bu."""
    data = request.get_json() or {}

    if not data.get('vardiya_id') or not data.get('durus_sebebi'):
        return jsonify({'hata': 'vardiya_id ve durus_sebebi zorunludur'}), 400
    try:
        durus_vid_int = int(data['vardiya_id'])
    except (ValueError, TypeError):
        return jsonify({'hata': f"vardiya_id sayısal olmalı: {data.get('vardiya_id')!r}"}), 400

    # Operatör yetki kontrolü: vardiya sahibi mi?
    ok, hata = _vardiya_sahibi_kontrol(durus_vid_int)
    if not ok:
        return jsonify({'hata': hata}), 403

    # Birden fazla duruş gelebilir
    satirlar = data.get('satirlar', [data])
    for satir in satirlar:
        hata = _sayi_hatasi(satir, (('sure_dk', 'Duruş süresi'),), _DURUS_UST_DK, 'dk')
        if hata:
            return jsonify({'hata': hata}), 400

    conn = None
    try:
        conn = get_db()
        c = conn.cursor()
        eklenen = 0
        birlestirilen = 0          # geriye uyum: istemci bu alanı okuyor, artık hep 0
        # Damga türetmek için vardiyanın tarihi/başlangıç saati gerekir (gece vardiyası)
        vardiya_row = _vardiya_satiri(conn, durus_vid_int)
        for satir in satirlar:
            vid    = data['vardiya_id']
            sebep  = (satir.get('durus_sebebi') or data.get('durus_sebebi') or '').strip()
            if not sebep:
                continue
            sure   = int(satir.get('sure_dk', 0) or 0)
            saat   = satir.get('baslangic_saati', '') or ''
            acikl  = (satir.get('aciklama') or '').strip()
            tipi   = satir.get('durus_tipi', data.get('durus_tipi', 'plansiz'))

            # Zaman damgası: istemci açıkça gönderdiyse o, yoksa saat+süreden türet.
            # (Zaman çizelgesi sayfası düzenlerken tam damga gönderebilir.)
            bas_ts = _ts_metin(_ts_parse(satir.get('baslangic_ts', data.get('baslangic_ts'))))
            bit_ts = _ts_metin(_ts_parse(satir.get('bitis_ts', data.get('bitis_ts'))))
            if not bas_ts:
                bas_ts, _tur_bit = _durus_ts_hesapla(vardiya_row, saat, sure)
                if not bit_ts:
                    bit_ts = _tur_bit
            elif not bit_ts:
                _b = _ts_parse(bas_ts)
                bit_ts = _ts_metin(_b + timedelta(minutes=sure)) if _b else None

            c.execute('''
                INSERT INTO duruslar (vardiya_id, durus_sebebi, aciklama, sure_dk, baslangic_saati, durus_tipi, baslangic_ts, bitis_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (vid, sebep, acikl, sure, saat, tipi, bas_ts, bit_ts))
            eklenen += 1

        conn.commit()
        return jsonify({'basarili': True, 'eklenen': eklenen, 'birlestirilen': birlestirilen}), 201
    except Exception as e:
        print(f"HATA (durus_ekle): {traceback.format_exc()}")
        return jsonify({'hata': f'Duruş eklenemedi: {str(e)}'}), 500
    finally:
        if conn:
            conn.close()


@app.route('/api/durus/<int:did>', methods=['DELETE'])
@operator_required
def durus_sil(did):
    vid = _durus_vardiya_bul(did)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    conn = get_db()
    conn.execute('DELETE FROM duruslar WHERE id = ?', (did,))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/durus/<int:did>', methods=['PUT'])
@operator_required
def durus_guncelle(did):
    """Durus kaydini guncelle."""
    vid = _durus_vardiya_bul(did)
    if vid:
        ok, hata = _vardiya_sahibi_kontrol(vid)
        if not ok:
            return jsonify({'hata': hata}), 403
    data = request.get_json(silent=True) or {}
    # sure_dk güvenli parse (boş input '' → ValueError → HTML 500 olmasın; durus_ekle kalıbı)
    try:
        sure_dk_val = int(data.get('sure_dk', 0) or 0)
    except (ValueError, TypeError):
        return jsonify({'hata': f"Süre sayısal olmalı: {data.get('sure_dk')!r}"}), 400
    hata = _sayi_hatasi(data, (('sure_dk', 'Duruş süresi'),), _DURUS_UST_DK, 'dk')
    if hata:
        return jsonify({'hata': hata}), 400
    conn = get_db()
    c = conn.cursor()
    mevcut = c.execute(
        'SELECT id, vardiya_id, created_at, baslangic_ts FROM duruslar WHERE id = ?', (did,)
    ).fetchone()
    if not mevcut:
        conn.close()
        return jsonify({'hata': 'Kayit bulunamadi'}), 404

    saat_val = data.get('baslangic_saati', '')
    # Damga: istemci TAM damga gönderdiyse (zaman çizelgesi sayfası) o kullanılır;
    # yoksa saat+süreden yeniden türetilir. Süre veya saat değişince damganın da
    # değişmesi ŞART — yoksa çizelgedeki bar listedeki süreyle tutmaz.
    bas_ts = _ts_metin(_ts_parse(data.get('baslangic_ts')))
    bit_ts = _ts_metin(_ts_parse(data.get('bitis_ts')))
    if not bas_ts:
        v_row = _vardiya_satiri(conn, mevcut['vardiya_id'])
        # Saat boşsa eski davranışa düşmeden ÖNCE mevcut damgayı çapa al: kullanıcı
        # yalnız sebebi değiştirdiğinde duruş çizelgede yerinden OYNAMASIN.
        capa = mevcut['baslangic_ts'] or mevcut['created_at']
        if str(saat_val or '').strip()[:5] and len(str(saat_val).strip()) >= 4:
            bas_ts, _tb = _durus_ts_hesapla(v_row, saat_val, sure_dk_val)
        elif mevcut['baslangic_ts']:
            bas_ts, _tb = mevcut['baslangic_ts'], None
        else:
            bas_ts, _tb = _durus_ts_hesapla(v_row, '', sure_dk_val, anchor_ts=capa)
        if not bit_ts:
            _b = _ts_parse(bas_ts)
            bit_ts = _ts_metin(_b + timedelta(minutes=sure_dk_val)) if _b else _tb
    elif not bit_ts:
        _b = _ts_parse(bas_ts)
        bit_ts = _ts_metin(_b + timedelta(minutes=sure_dk_val)) if _b else None

    c.execute('''
        UPDATE duruslar
        SET durus_sebebi=?, aciklama=?, sure_dk=?, baslangic_saati=?, durus_tipi=?,
            baslangic_ts=?, bitis_ts=?
        WHERE id=?
    ''', (
        data.get('durus_sebebi'),
        data.get('aciklama', ''),
        sure_dk_val,
        saat_val,
        data.get('durus_tipi', 'plansiz'),
        bas_ts,
        bit_ts,
        did
    ))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True, 'baslangic_ts': bas_ts, 'bitis_ts': bit_ts})



# ─────────────────────────────────────────────────────────────
# ZAMAN ÇİZELGESİ (kullanıcı 2026-08-21)
# ─────────────────────────────────────────────────────────────
# "dashboardda ayrı sayfa oluşturup bir zaman çizelgesi üzerinde bar üzerinden
#  duruşları görebilelim. vardiya barı üzerinden 10 dk dan uzun duruş barları,
#  ve zaman aralıkları olsun. tıklayınca duruş zamanı bölünebilsin ve duruş
#  değiştirilip atanabilsin."
#
# Bu uç nokta çizelgenin TEK veri kaynağıdır: vardiya barı + üzerindeki duruş
# ve üretim-referansı dilimleri. Süreler DAMGADAN (baslangic_ts/bitis_ts) gelir,
# sure_dk'dan değil — bölme/yeniden atama sonrası ikisi ayrışırsa çizelge ile
# rapor birbirini tutmaz; damga tek doğru kabul edilir ve sure_dk ona göre
# yeniden yazılır (bkz. durus_bol).


@app.route('/api/zaman_cizelgesi', methods=['GET'])
def zaman_cizelgesi_api():
    """Bir günün vardiya/duruş/üretim penceresi — zaman çizelgesi sayfası için.

    ?tarih=YYYY-MM-DD (varsayılan bugün) &bolum= &lokasyon=TK2 &hat= &operator=
    Dönen: {'vardiyalar': [...], 'sebepler': [...], 'zamansiz': [...]}

    KISA duruşlar da döner ('uzun' bayrağıyla): eşik yalnız GÖRSEL bir ayrımdır.
    Filtrelenip atılsalardı 40dk'lık bir duruş 35+5 diye bölündüğünde 5dk'lık
    parça ekrandan kaybolur, kullanıcı da onu bir daha düzenleyemezdi.
    """
    tarih    = (request.args.get('tarih') or datetime.now().strftime('%Y-%m-%d')).strip()
    bolum    = (request.args.get('bolum') or '').strip()
    lokasyon = (request.args.get('lokasyon') or '').strip()
    hat      = (request.args.get('hat') or '').strip()
    operator = (request.args.get('operator') or '').strip()
    try:
        esik_dk = max(0, int(request.args.get('min_durus_dk', 10) or 10))
    except (TypeError, ValueError):
        esik_dk = 10

    if bolum and bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400

    conn = get_db()
    kosul = ["v.tarih = ?"]
    parm  = [tarih]
    if bolum:
        kosul.append("COALESCE(v.bolum,'kaynak') = ?"); parm.append(bolum)
    if lokasyon:
        kosul.append("COALESCE(v.lokasyon,'TK2') = ?"); parm.append(lokasyon)
    if hat:
        kosul.append("v.robot_no = ?"); parm.append(hat)
    if operator:
        kosul.append("v.operator_adi = ?"); parm.append(operator)

    vardiyalar = conn.execute(
        "SELECT * FROM vardiyalar v WHERE " + " AND ".join(kosul) +
        " ORDER BY v.baslangic_saati, v.robot_no, v.id", parm
    ).fetchall()

    # AÇIK vardiyaların otomatik molalarını da işle: çizelge açılır açılmaz
    # çay/yemek barları görünsün (vardiya kapanmayı beklemesin).
    for v in vardiyalar:
        try:
            _otomatik_mola_uygula(conn, v)
        except Exception as _e:
            print(f'[zaman_cizelgesi] mola uygula hata (vardiya {v["id"]}): {_e}')
    conn.commit()

    vids = [v['id'] for v in vardiyalar]
    duruslar_map, uretim_map = {}, {}
    zamansiz = []
    if vids:
        ph = ','.join('?' * len(vids))
        for d in conn.execute(
                f"SELECT * FROM duruslar WHERE vardiya_id IN ({ph}) "
                f"ORDER BY COALESCE(baslangic_ts,'9999'), id", vids).fetchall():
            _bas, _bit = d['baslangic_ts'], d['bitis_ts']
            kayit = {
                'id':        d['id'],
                'vardiya_id': d['vardiya_id'],
                'sebep':     d['durus_sebebi'] or '',
                'tip':       d['durus_tipi'] or 'plansiz',
                'aciklama':  d['aciklama'] or '',
                'sure_dk':   int(d['sure_dk'] or 0),
                'bas_ts':    _bas,
                'bit_ts':    _bit,
                'uzun':      int(d['sure_dk'] or 0) >= esik_dk,
            }
            if not _bas:
                # Damgası türetilememiş kayıt (bozuk vardiya saati). Ekranda ayrı
                # listede gösterilir ki kullanıcı zamanını elle atayabilsin.
                zamansiz.append(kayit)
            else:
                duruslar_map.setdefault(d['vardiya_id'], []).append(kayit)

        for u in conn.execute(
                f"SELECT * FROM uretim_kayitlari WHERE vardiya_id IN ({ph}) "
                f"ORDER BY COALESCE(baslangic_ts, created_at), id", vids).fetchall():
            uretim_map.setdefault(u['vardiya_id'], []).append(u)

    cikti = []
    for v in vardiyalar:
        bas, bit = _vardiya_pencere(v)
        v_bolum = (v['bolum'] if 'bolum' in v.keys() else 'kaynak') or 'kaynak'
        satirlar = []
        for u in uretim_map.get(v['id'], []):
            u_bas = u['baslangic_ts'] or u['sayac_baslangic_ts'] or u['created_at']
            satirlar.append({
                'id':            u['id'],
                'referans_kodu': u['referans_kodu'],
                'makine':        kayit_makine_ad(v['robot_no'], u['istasyon'] or 0),
                'ok_adet':       int(u['ok_adet'] or 0),
                'nok_adet':      int(u['nok_adet'] or 0),
                'bas_ts':        u_bas,
                'bit_ts':        u['bitis_ts'],
                'acik':          not u['bitis_ts'],
            })
        # TANIMSIZ DURUŞLAR (2026-08-27): sayaç susmuş ama duruş kaydı yok.
        _ist = sorted({int(u['istasyon'] or 0) for u in uretim_map.get(v['id'], [])}) or [0]
        _kayitli = [(_ts_parse(d['bas_ts']), _ts_parse(d['bit_ts']))
                    for d in duruslar_map.get(v['id'], [])]
        try:
            _tanimsiz, _t_durum = _tanimsiz_duruslar(
                v_bolum, v['robot_no'], _ist, (bas, bit), _kayitli, esik_dk)
        except Exception as _e:
            print(f'[zaman_cizelgesi] tanimsiz durus hata (vardiya {v["id"]}): {_e}')
            _tanimsiz, _t_durum = [], 'okunamadi'
        cikti.append({
            'tanimsiz_duruslar': _tanimsiz,
            # Boş liste NEDEN boş: 'ok' gerçekten yok, 'sayac_yok' bu makinede
            # tespit yapılamaz, 'okunamadi' pilot.db erişilemedi. Sessiz boşluk
            # "sorun yok" diye okunurdu.
            'tanimsiz_durum': _t_durum,
            'id':           v['id'],
            'operator_adi': v['operator_adi'],
            'hat':          v['robot_no'],
            'bolum':        v_bolum,
            'bolum_ad':     BOLUM_AD.get(v_bolum, v_bolum),
            'lokasyon':     (v['lokasyon'] if 'lokasyon' in v.keys() else 'TK2') or 'TK2',
            'vardiya_turu': v['vardiya_turu'],
            'durum':        v['durum'] or 'aktif',
            'bas_ts':       _ts_metin(bas),
            'bit_ts':       _ts_metin(bit),
            'sure_dk':      int((bit - bas).total_seconds() // 60) if (bas and bit) else 0,
            'duruslar':     duruslar_map.get(v['id'], []),
            'uretimler':    satirlar,
        })

    # Yeniden atama listesi: sayfada bölüm seçilmişse o bölümün sebepleri.
    # Bölüm seçilmemişse çizelgedeki vardiyaların bölümlerinden birleştirilir —
    # kullanıcı bölüm filtresi koymadan da sebep değiştirebilsin.
    sebepler, gorulen = [], set()
    for b, lk in ({(bolum, lokasyon or 'TK2')} if bolum
                  else {(c['bolum'], c['lokasyon']) for c in cikti}):
        try:
            liste = _durus_sebep_listesi(b, lk)   # panel tanımları da gelsin
        except Exception as _e:
            print(f'[zaman_cizelgesi] sebep listesi hata ({b}/{lk}): {_e}')
            continue
        for x in liste:
            ad = str(x.get('sebep', '')).strip()
            if ad and ad.upper() not in gorulen:
                gorulen.add(ad.upper())
                sebepler.append({'sebep': ad, 'tip': x.get('tip', 'plansiz')})

    return jsonify({
        'tarih':        tarih,
        'min_durus_dk': esik_dk,
        'vardiyalar':   cikti,
        'zamansiz':     zamansiz,
        'sebepler':     sebepler,
    })


@app.route('/api/durus/<int:did>/bol', methods=['POST'])
@operator_required
def durus_bol(did):
    """Bir duruşu verilen ANDA ikiye böler; ikinci parçaya istenirse başka sebep atar.

    Body: {'bolme_ts': 'YYYY-MM-DD HH:MM', 'yeni_sebep': ..., 'yeni_tip': ...,
           'yeni_aciklama': ...}

    NEDEN: operatör 40dk'lık tek bir "Arıza" giriyor ama gerçekte 10dk kalıp
    değişimi + 30dk elektrik arızasıydı. Çizelgede bara tıklanıp bölünür ve her
    parçaya doğru sebep atanır — OEE ve duruş Pareto'su gerçeği gösterir.

    SÜRE DAMGADAN yeniden hesaplanır (sure_dk'ya güvenilmez): bölme noktası
    kullanıcının çizelgede gördüğü BAR üzerinden geliyor, bar da damgadan
    çiziliyor. İkisi ayrışırsa ekranda gördüğüyle kaydedilen tutmazdı."""
    ok, hata = _vardiya_sahibi_kontrol(_durus_vardiya_bul(did) or 0)
    if not ok:
        return jsonify({'hata': hata}), 403

    data = request.get_json(silent=True) or {}
    conn = get_db()
    d = conn.execute('SELECT * FROM duruslar WHERE id=?', (did,)).fetchone()
    if not d:
        return jsonify({'hata': 'Duruş bulunamadı'}), 404

    bas = _ts_parse(d['baslangic_ts'])
    bit = _ts_parse(d['bitis_ts'])
    if bas and not bit:
        bit = bas + timedelta(minutes=int(d['sure_dk'] or 0))
    if not bas or not bit:
        return jsonify({'hata': 'Bu duruşun zamanı belirsiz — önce başlangıç/bitiş atayın'}), 400

    kesim = _ts_parse(data.get('bolme_ts'))
    if not kesim:
        return jsonify({'hata': "bolme_ts 'YYYY-MM-DD HH:MM' biçiminde olmalı"}), 400
    # Saniyeler atılır: çizelge dakika çözünürlüğünde, iki parçanın toplamı
    # orijinal süreyi TAM tutmalı (yuvarlama farkı dakika kaçırırdı).
    kesim = kesim.replace(second=0, microsecond=0)
    if not (bas < kesim < bit):
        return jsonify({'hata': 'Bölme noktası duruşun İÇİNDE olmalı'}), 400

    # TOPLAM SÜRE DEĞİŞMEZ. Bölme bir RAPORLAMA düzeltmesidir: aynı duruşun
    # sebebini ayrıştırır, süresini değil. p2 = toplam − p1 diye hesaplanır;
    # iki parçayı damgadan AYRI AYRI yuvarlamak toplamdan dakika kaçırıyordu
    # (10:53:51 başlayan 30dk'lık duruş 14+15=29 oluyordu) ve OEE her bölmede
    # sessizce iyileşirdi.
    toplam_dk = int(d['sure_dk'] or 0) or int(round((bit - bas).total_seconds() / 60))
    if toplam_dk < 2:
        return jsonify({'hata': f'{toplam_dk} dakikalık duruş bölünemez (en az 2 dk gerekir)'}), 400
    p1_dk = int(round((kesim - bas).total_seconds() / 60))
    p1_dk = max(1, min(toplam_dk - 1, p1_dk))
    p2_dk = toplam_dk - p1_dk

    yeni_sebep = (data.get('yeni_sebep') or d['durus_sebebi'] or '').strip()
    yeni_tip   = (data.get('yeni_tip') or d['durus_tipi'] or 'plansiz').strip()
    yeni_acikl = (data.get('yeni_aciklama') or '').strip()

    conn.execute(
        "UPDATE duruslar SET sure_dk=?, bitis_ts=? WHERE id=?",
        (p1_dk, _ts_metin(kesim), did)
    )
    cur = conn.execute(
        "INSERT INTO duruslar (vardiya_id, durus_sebebi, aciklama, sure_dk, "
        "                      baslangic_saati, durus_tipi, baslangic_ts, bitis_ts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (d['vardiya_id'], yeni_sebep, yeni_acikl, p2_dk, kesim.strftime('%H:%M'),
         yeni_tip, _ts_metin(kesim), _ts_metin(bit))
    )
    conn.commit()
    return jsonify({
        'basarili': True,
        'parca1': {'id': did, 'sure_dk': p1_dk,
                   'bas_ts': _ts_metin(bas), 'bit_ts': _ts_metin(kesim)},
        'parca2': {'id': cur.lastrowid, 'sure_dk': p2_dk, 'sebep': yeni_sebep,
                   'bas_ts': _ts_metin(kesim), 'bit_ts': _ts_metin(bit)},
    }), 201


# ─────────────────────────────────────────────────────────────
# OEE API
# ─────────────────────────────────────────────────────────────

@app.route('/api/oee/<int:vid>', methods=['GET'])
def oee_vardiya(vid):
    """Tek vardiya OEE hesapla."""
    # OEE'nin güncel sensör sayımını kullanması için auto kayıtları tazele.
    # NOT: get_db() g-paylaşımlı — BURADA KAPATMA (teardown kapatır); erken close
    # sonrası get_db kullanan kod eklenirse 'closed database' 500'e döner.
    try:
        _uretim_sayac_senkron(get_db(), vid)
    except Exception:
        pass
    sonuc = hesapla_oee(vid)
    if not sonuc:
        return jsonify({'hata': 'Vardiya bulunamadı'}), 404
    return jsonify(sonuc)


@app.route('/api/oee', methods=['GET'])
def oee_ozet():
    """Tarih aralığı, robot ve bölüm için OEE özeti."""
    tarih_bas = request.args.get('tarih_bas')
    tarih_bit = request.args.get('tarih_bit')
    robot = request.args.get('robot')
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')   # TK1/TK2 montaj OEE'si karışmasın

    # Varsayılan: bugün
    if not tarih_bas and not tarih_bit:
        bugun = date.today().isoformat()
        tarih_bas = bugun
        tarih_bit = bugun

    # Aralık bugünü kapsıyorsa auto sayaçları tazele — OEE özeti canlı adetlerle hesaplansın
    _bugun_o = date.today().isoformat()
    if (not tarih_bas or tarih_bas <= _bugun_o) and (not tarih_bit or tarih_bit >= _bugun_o):
        _acik_auto_vardiyalari_senkronla(get_db(), bolum or None, lokasyon or None)

    sonuc = hesapla_oee_ozet(tarih_bas, tarih_bit, robot, bolum, lokasyon)
    return jsonify(sonuc)
