# -*- coding: utf-8 -*-
"""Referans Takip ve haftalık pano."""
import json
import re
import traceback
from datetime import date, datetime, timedelta

from flask import g, jsonify, request

from forge.bildirim import _push_gonder_async
from forge.cekirdek import app, get_db, panel_gerekli, panel_kullanici
from forge.hatlar import BILDIRIM_ALICILARI, BOLUM_AD, GECERLI_BOLUMLER


# ─────────────────────────────────────────────────────────────
# REFERANS TAKİP (LAUNCH / İŞ EMRİ) API
# ─────────────────────────────────────────────────────────────

DURUM_SIRASI = ['launch_alinacak', 'launch_alindi', 'launch_hazir', 'uretimde', 'uretim_tamamlandi']

@app.route('/api/referans_takip', methods=['GET'])
def referans_takip_listesi():
    bolum = request.args.get('bolum')
    lokasyon = request.args.get('lokasyon')
    conn = get_db()
    # Tüm bölümlerde öncelik ASC, NULL olanlar en sonda → oluşturma tarihine göre
    # Kaynak/Söktak süreleri de JOIN ile eklendi (pair_cycle hesabı için)
    # GROUP BY rt.id — FAN-OUT KORUMASI: referans_listesi'nde aynı normalize koda sahip
    # birden çok satır olabilir (örn. '94.LTK.341/10' vs '94. LTK. 341/10' — operatörün
    # boşluklu yazımı auto-create ile ayrı satır açmıştı). JOIN ikisiyle de eşleşince
    # TEK iş emri listede İKİ kez görünüyordu. MAX(): dolu cycle değeri tercih edilir.
    sql = '''
        SELECT rt.*,
               MAX(rl.hedef_cycle_time_sn) as hedef_cycle_time_sn,
               MAX(rl.kaynak_suresi_sn)    as kaynak_suresi_sn,
               MAX(rl.soktak_suresi_sn)    as soktak_suresi_sn
        FROM referans_takip rt
        LEFT JOIN referans_listesi rl ON REPLACE(rt.referans_kodu, ' ', '') = REPLACE(rl.referans_kodu, ' ', '')
            AND COALESCE(rl.lokasyon,'TK2') = COALESCE(rt.lokasyon,'TK2')
        WHERE 1=1'''
    params = []
    if bolum:
        sql += " AND COALESCE(rt.bolum, 'kaynak') = ?"
        params.append(bolum)
    if lokasyon:
        sql += " AND COALESCE(rt.lokasyon, 'TK2') = ?"
        params.append(lokasyon)
    sql += " GROUP BY rt.id ORDER BY (rt.oncelik IS NULL), rt.oncelik ASC, rt.olusturma_tarihi DESC"
    rows = conn.execute(sql, params).fetchall()
    # conn.close() YOK: get_db istek boyunca paylaşılır, teardown kapatır
    # (bkz. 'get_db request-paylaşımlı' — kapatmak aynı istekte sonraki erişimi kırar).
    return jsonify([dict(r) for r in rows])

def _oncelik_clamp(c, bolum, yeni_oncelik, eski_oncelik=None, exclude_id=None, lokasyon=None):
    """Yeni öncelik değerini, o bölüm(+lokasyon)daki mevcut öncelikli kayıt sayısına göre clamp eder.

    INSERT (eski_oncelik=None): max = mevcut_sayi + 1 (yeni eklenecek)
    UPDATE (eski var, yeni var): max = mevcut_sayi (toplam değişmiyor)
    UPDATE (eski None, yeni var): max = mevcut_sayi + 1 (öncelik atıyor, +1 olur)

    lokasyon verilirse sayım o tesise kapanır (TK1/TK2 launch sıraları karışmasın).
    None döndürürse clamp gerekmedi (zaten geçerli) veya yeni_oncelik None.
    """
    if yeni_oncelik is None:
        return None
    where_excl = ' AND id != ?' if exclude_id is not None else ''
    excl_args = (exclude_id,) if exclude_id is not None else ()
    lok_sql = " AND COALESCE(lokasyon,'TK2') = ?" if lokasyon else ''
    lok_args = (lokasyon,) if lokasyon else ()
    row = c.execute(f'''
        SELECT COUNT(*) as cnt FROM referans_takip
        WHERE COALESCE(bolum, 'kaynak') = ? AND oncelik IS NOT NULL
        {lok_sql}{where_excl}
    ''', (bolum,) + lok_args + excl_args).fetchone()
    mevcut_sayi = row['cnt'] if row else 0
    # Bu kayıt da öncelikli olacak: max = mevcut_sayi + 1 (kendisi de dahil)
    max_izinli = mevcut_sayi + 1
    if yeni_oncelik > max_izinli:
        return max_izinli
    if yeni_oncelik < 1:
        return 1
    return yeni_oncelik


def _oncelik_kaydir(c, bolum, eski_oncelik, yeni_oncelik, exclude_id=None, lokasyon=None):
    """Bir bölüm kaydının öncelik geçişinde diğer satırları doğru yönde kaydırır.
    Tüm bölümler için çalışır (kaynak/montaj/metal).

    eski_oncelik: kaydın önceki değeri (None = öncesinde öncelik yoktu / yeni kayıt)
    yeni_oncelik: kaydın yeni değeri (None = öncelik kaldırılıyor)
    exclude_id:   bu id'li satıra dokunma (PATCH için kendisini hariç tut)
    lokasyon:     verilirse kaydırma o tesise kapanır (TK1/TK2 launch sıraları karışmasın)
    """
    # Değişiklik yok
    if eski_oncelik == yeni_oncelik:
        return

    where_excl = ' AND id != ?' if exclude_id is not None else ''
    excl_args = (exclude_id,) if exclude_id is not None else ()
    lok_sql = " AND COALESCE(lokasyon,'TK2') = ?" if lokasyon else ''
    lok_args = (lokasyon,) if lokasyon else ()

    # 1) Yeni öncelik atanıyor (önceden yoktu): >= yeni olanları +1 kaydır
    if eski_oncelik is None and yeni_oncelik is not None:
        c.execute(f'''
            UPDATE referans_takip
            SET oncelik = oncelik + 1
            WHERE COALESCE(bolum, 'kaynak') = ?
              AND oncelik IS NOT NULL AND oncelik >= ?
              {lok_sql}{where_excl}
        ''', (bolum, yeni_oncelik) + lok_args + excl_args)

    # 2) Öncelik kaldırılıyor: > eski olanları -1 yukarı çek (boşluğu kapat)
    elif eski_oncelik is not None and yeni_oncelik is None:
        c.execute(f'''
            UPDATE referans_takip
            SET oncelik = oncelik - 1
            WHERE COALESCE(bolum, 'kaynak') = ?
              AND oncelik IS NOT NULL AND oncelik > ?
              {lok_sql}{where_excl}
        ''', (bolum, eski_oncelik) + lok_args + excl_args)

    # 3) Yukarı taşıma (önem artıyor: eski > yeni, ör. 4 -> 2)
    elif yeni_oncelik < eski_oncelik:
        c.execute(f'''
            UPDATE referans_takip
            SET oncelik = oncelik + 1
            WHERE COALESCE(bolum, 'kaynak') = ?
              AND oncelik IS NOT NULL AND oncelik >= ? AND oncelik < ?
              {lok_sql}{where_excl}
        ''', (bolum, yeni_oncelik, eski_oncelik) + lok_args + excl_args)

    # 4) Aşağı taşıma (önem azalıyor: eski < yeni, ör. 1 -> 3)
    else:  # yeni_oncelik > eski_oncelik
        c.execute(f'''
            UPDATE referans_takip
            SET oncelik = oncelik - 1
            WHERE COALESCE(bolum, 'kaynak') = ?
              AND oncelik IS NOT NULL AND oncelik > ? AND oncelik <= ?
              {lok_sql}{where_excl}
        ''', (bolum, eski_oncelik, yeni_oncelik) + lok_args + excl_args)


@app.route('/api/referans_takip', methods=['POST'])
@panel_gerekli(izin='is-yonetimi')
def referans_takip_ekle():
    try:
        data = request.get_json() or {}
        ref = data.get('referans_kodu', '').strip()
        if not ref:
            return jsonify({'error': 'referans_kodu zorunludur'}), 400

        bolum = (data.get('bolum') or 'kaynak').strip()
        if bolum not in GECERLI_BOLUMLER:
            bolum = 'kaynak'
        lokasyon = (data.get('lokasyon') or request.args.get('lokasyon') or 'TK2').strip() or 'TK2'

        # Öncelik (yalnızca montaj için anlamlı). Boş/None: belirtilmemiş.
        oncelik_raw = data.get('oncelik')
        oncelik = None
        if oncelik_raw not in (None, '', 0, '0'):
            try:
                oncelik = int(oncelik_raw)
                if oncelik < 1: oncelik = None
            except (TypeError, ValueError):
                oncelik = None

        conn = get_db()
        c = conn.cursor()
        # Öncelik clamp: kullanıcı çok yüksek bir sayı girdiyse mevcut listedeki
        # ref sayısına göre maksimum izinliye düşür (örn. 3 ref var, 5 girilmişse → 4)
        oncelik = _oncelik_clamp(c, bolum, oncelik, lokasyon=lokasyon)
        # Yeni kayıt: eski_oncelik=None, yeni_oncelik girildiyse mevcut >=N olanları +1
        _oncelik_kaydir(c, bolum, None, oncelik, lokasyon=lokasyon)
        durum_init = data.get('durum', 'launch_alinacak')
        # Eger referans dogrudan 'uretimde' durumda ekleniyorsa, pilot sayac sifirlama
        # zamanini su an olarak isaretle (yeni referans secimi = sayac sifir)
        uretime_baslama_init = "datetime('now','localtime')" if durum_init == 'uretimde' else None
        if uretime_baslama_init:
            c.execute(f'''
                INSERT INTO referans_takip (referans_kodu, hedef_adet, aciklama, durum, olusturan, robot_no, istasyon, bolum, oncelik, lokasyon, uretime_baslama_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, {uretime_baslama_init})
            ''', (ref, int(data.get('hedef_adet', 0)), data.get('aciklama', ''),
                  durum_init, data.get('olusturan', ''),
                  data.get('robot_no', ''), int(data.get('istasyon', 0)), bolum, oncelik, lokasyon))
        else:
            c.execute('''
                INSERT INTO referans_takip (referans_kodu, hedef_adet, aciklama, durum, olusturan, robot_no, istasyon, bolum, oncelik, lokasyon)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (ref, int(data.get('hedef_adet', 0)), data.get('aciklama', ''),
                  durum_init, data.get('olusturan', ''),
                  data.get('robot_no', ''), int(data.get('istasyon', 0)), bolum, oncelik, lokasyon))
        conn.commit()

        # PUSH bildirim — bölümün sorumlu operatörlerinin telefonuna (arka planda).
        # LOKASYON: BILDIRIM_ALICILARI TK2 (ana fabrika) sorumluları — TK1 launch'ı
        # TK2 montaj sorumlusuna GITMESIN (ayrı fabrika). TK1 için alıcı tanımlanınca
        # burada (bolum, lokasyon) anahtarlı yapıya geçilir.
        alicilar = (BILDIRIM_ALICILARI.get(bolum) or []) if lokasyon == 'TK2' else []
        if alicilar:
            parcalar = [ref]
            if data.get('robot_no'):
                parcalar.append(str(data.get('robot_no')))
            if data.get('istasyon'):
                parcalar.append(f"İst.{data.get('istasyon')}")
            if data.get('hedef_adet'):
                parcalar.append(f"{data.get('hedef_adet')} adet")
            if data.get('olusturan'):
                parcalar.append(f"Ekleyen: {data.get('olusturan')}")
            bolum_ad = BOLUM_AD.get(bolum, bolum)
            _push_gonder_async(alicilar, f'🚀 Yeni Launch — {bolum_ad}', ' · '.join(parcalar))

        return jsonify({'basarili': True}), 201
    except Exception as e:
        print(f"HATA (referans_takip_ekle): {traceback.format_exc()}")
        return jsonify({'error': str(e)}), 500

# ── HAFTALIK ÖNEMLİ REFERANSLAR (TK2 montaj, kullanıcı 2026-10-08) ──────────
# İş Yönetimi'nde gün gün pano: hangi mekanizma hangi gün üretilecek, eksiği gelecek
# parça notu, bitince üstü çizili (durum 'tamam'). Kart, o gün GERÇEKTEN üretilen
# adedi (üretim kayıtları) ve montaj planındaki malzeme durumunu da gösterir.
# tarih='' = henüz güne atanmamış (panelde yan bölmede bekler, güne sürüklenir).
_HP_TARIH = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _hp_norm(k):
    return re.sub(r'\s', '', str(k or '')).upper()


def _hp_kullanici():
    ku = getattr(g, 'panel_ku', None) or {}
    return ku.get('ad_soyad') or ku.get('kullanici_adi') or ''


def _hp_alanlar(data, kismi):
    """İstek gövdesinden doğrulanmış alanlar. kismi=True → yalnız gelenler."""
    out = {}
    if 'tarih' in data or not kismi:
        t = str(data.get('tarih') or '').strip()
        if t:
            try:
                if not _HP_TARIH.match(t):
                    raise ValueError
                date.fromisoformat(t)
            except ValueError:
                raise ValueError('Geçerli bir gün seçin')
        out['tarih'] = t                   # '' = atanmamış
    if 'referans_kodu' in data or not kismi:
        r = str(data.get('referans_kodu') or '').strip()
        if not r or len(r) > 60:
            raise ValueError('Referans kodu gerekli')
        out['referans_kodu'] = r
    if 'adet' in data:
        v = data.get('adet')
        if v in (None, ''):
            out['adet'] = None
        else:
            try:
                v = int(round(float(v)))
            except (TypeError, ValueError):
                raise ValueError('Adet sayı olmalı')
            if not (0 <= v <= 1_000_000):
                raise ValueError('Adet geçersiz')
            out['adet'] = v
    for alan, uz in (('eksik_parca', 200), ('notu', 500)):
        if alan in data:
            out[alan] = str(data.get(alan) or '').strip()[:uz]
    if 'durum' in data:
        dv = str(data.get('durum') or '')
        if dv not in ('bekliyor', 'tamam'):
            raise ValueError('Geçersiz durum')
        out['durum'] = dv
    if 'kolon' in data or not kismi:
        kv = str(data.get('kolon') or '').strip()
        if kv not in _HP_KOLONLAR:
            raise ValueError('Geçersiz sütun')
        out['kolon'] = kv
    return out


_HP_KOLONLAR = ('', 'italya')


def _hp_yer_duzelt(f, mevcut=None):
    """Kartın yeri (tarih + kolon) tutarlı kalsın: atanmamış kartın sütunu olmaz;
    İtalya kartının tarihi o haftanın PAZARTESİSİ (düzenleme formunda haftanın
    herhangi bir günü seçilebilir)."""
    kolon = f.get('kolon', (mevcut['kolon'] or '') if mevcut else '')
    tarih = f.get('tarih', mevcut['tarih'] if mevcut else '')
    if not tarih and kolon:
        f['kolon'] = kolon = ''
    if kolon == 'italya' and tarih:
        d = date.fromisoformat(tarih)
        pzt = (d - timedelta(days=d.weekday())).isoformat()
        if pzt != tarih:
            f['tarih'] = pzt
    return f


@app.route('/api/haftalik_plan', methods=['GET'])
@panel_gerekli(izin='is-yonetimi')
def haftalik_plan_liste():
    """?bas=YYYY-MM-DD (pazartesi; yoksa bu hafta) &gun=14 &bolum=montaj &lokasyon=TK2
    → {bas, bit, bugun, satirlar, havuz}. havuz = güne henüz atanmamışlar (tarih='').
    kolon='italya' satırları o haftanın İtalya sütunudur (tarih = pazartesi); 'uretilen'
    onlarda haftanın toplamıdır. 'Önceki günlerden kalan' listesi kaldırıldı
    (kullanıcı 2026-12-01: "öyle bir şeye gerek yok")."""
    bolum = (request.args.get('bolum') or 'montaj').strip()
    lok = (request.args.get('lokasyon') or 'TK2').strip() or 'TK2'
    bugun = date.today()
    try:
        bas = date.fromisoformat(request.args.get('bas') or '')
    except ValueError:
        bas = bugun - timedelta(days=bugun.weekday())
    try:
        gun = max(7, min(28, int(request.args.get('gun') or 14)))
    except ValueError:
        gun = 14
    bit = bas + timedelta(days=gun - 1)
    conn = get_db()
    satirlar = [dict(r) for r in conn.execute(
        "SELECT * FROM haftalik_plan WHERE bolum=? AND lokasyon=? AND tarih BETWEEN ? AND ? "
        "ORDER BY tarih, sira, id", (bolum, lok, bas.isoformat(), bit.isoformat()))]
    havuz = [dict(r) for r in conn.execute(
        "SELECT * FROM haftalik_plan WHERE bolum=? AND lokasyon=? AND tarih='' ORDER BY sira, id",
        (bolum, lok))]
    hepsi = satirlar + havuz
    for s in hepsi:
        s['kolon'] = s.get('kolon') or ''
    if hepsi:
        # O gün GERÇEKTEN üretilen (kod normalize: operatörün boşluklu/küçük yazımı)
        tarihli = [s['tarih'] for s in hepsi if s['tarih']]
        uretim = {}
        if tarihli:
            # İtalya kartı haftanın toplamını okur (pazartesi + 6 gün) → pencere 6 gün uzar
            son = bit + timedelta(days=6)
            for r in conn.execute(
                    "SELECT v.tarih t, u.referans_kodu k, SUM(COALESCE(u.ok_adet,0)) n "
                    "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id=u.vardiya_id "
                    "WHERE v.tarih BETWEEN ? AND ? AND COALESCE(v.bolum,'kaynak')=? "
                    "AND COALESCE(v.lokasyon,'TK2')=? GROUP BY v.tarih, u.referans_kodu",
                    (min(tarihli), son.isoformat(), bolum, lok)):
                anahtar = (r['t'], _hp_norm(r['k']))
                uretim[anahtar] = uretim.get(anahtar, 0) + (r['n'] or 0)
        tanimli = {}
        for r in conn.execute("SELECT referans_kodu FROM referans_listesi WHERE COALESCE(bolum,'kaynak')=? "
                              "AND COALESCE(lokasyon,'TK2')=?", (bolum, lok)):
            tanimli.setdefault(_hp_norm(r['referans_kodu']), str(r['referans_kodu']).strip())
        # Kağıttaki gibi KISA yazılan kod (LTK.685 → 94.LTK.685): listede '.'+kod ile
        # biten TEK referans varsa ona çözülür (üretilen + plan onun üstünden okunur).
        cozum = {}
        for n in {_hp_norm(s['referans_kodu']) for s in hepsi}:
            if n in tanimli:
                cozum[n] = n
            elif n:
                aday = [k for k in tanimli if k.endswith('.' + n)]
                if len(aday) == 1:
                    cozum[n] = aday[0]
        kodlar = set(cozum.values()) | {_hp_norm(s['referans_kodu']) for s in hepsi}
        plan = {}
        if bolum == 'montaj' and lok == 'TK2':
            try:
                for r in conn.execute("SELECT kaynak_kod, karar, uretilebilir, emir_gereken, kisitlayan "
                                      "FROM montaj_plan WHERE aktif=1"):
                    if _hp_norm(r['kaynak_kod']) in kodlar:
                        plan[_hp_norm(r['kaynak_kod'])] = dict(r)
            except Exception:
                pass                       # plan tablosu yoksa (markalı kurulum) bilgi yok
        for s in hepsi:
            n = _hp_norm(s['referans_kodu'])
            c = cozum.get(n, n)
            if not s['tarih']:
                s['uretilen'] = 0
            elif s['kolon'] == 'italya':      # haftanın toplamı (pazartesi–pazar)
                d0 = date.fromisoformat(s['tarih'])
                s['uretilen'] = sum(uretim.get(((d0 + timedelta(days=i)).isoformat(), c), 0)
                                    for i in range(7))
            else:
                s['uretilen'] = uretim.get((s['tarih'], c), 0)
            s['plan'] = plan.get(c)
            s['tanimli'] = n in cozum
            s['cozulen'] = tanimli[c] if (n in cozum and c != n) else ''
    return jsonify({'bas': bas.isoformat(), 'bit': bit.isoformat(), 'bugun': bugun.isoformat(),
                    'satirlar': satirlar, 'havuz': havuz})


@app.route('/api/haftalik_plan', methods=['POST'])
@panel_gerekli(izin='is-yonetimi')
def haftalik_plan_ekle():
    data = request.get_json(silent=True) or {}
    try:
        f = _hp_yer_duzelt(_hp_alanlar(data, kismi=False))
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    bolum = (data.get('bolum') or 'montaj').strip()
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': 'Geçersiz bölüm'}), 400
    lok = (data.get('lokasyon') or 'TK2').strip() or 'TK2'
    conn = get_db()
    sira = conn.execute("SELECT COALESCE(MAX(sira),0)+1 FROM haftalik_plan WHERE bolum=? AND lokasyon=? "
                        "AND tarih=? AND COALESCE(kolon,'')=?", (bolum, lok, f['tarih'], f['kolon'])).fetchone()[0]
    cur = conn.execute(
        "INSERT INTO haftalik_plan (tarih, kolon, referans_kodu, adet, eksik_parca, notu, sira, bolum, lokasyon, "
        "olusturan, guncelleyen) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (f['tarih'], f['kolon'], f['referans_kodu'], f.get('adet'), f.get('eksik_parca', ''), f.get('notu', ''),
         sira, bolum, lok, _hp_kullanici(), _hp_kullanici()))
    conn.commit()
    return jsonify({'ok': True, 'id': cur.lastrowid}), 201


@app.route('/api/haftalik_plan/<int:hid>', methods=['PATCH'])
@panel_gerekli(izin='is-yonetimi')
def haftalik_plan_guncelle(hid):
    data = request.get_json(silent=True) or {}
    try:
        f = _hp_alanlar(data, kismi=True)
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    # sira_idler: sürükle-bırakta hedef günün (ya da atanmamışların) YENİ sırası
    sira_idler = data.get('sira_idler')
    if sira_idler is not None:
        try:
            if not isinstance(sira_idler, list) or len(sira_idler) > 300:
                raise ValueError
            sira_idler = [int(x) for x in sira_idler]
        except (ValueError, TypeError):
            return jsonify({'hata': 'Geçersiz sıra'}), 400
    conn = get_db()
    mevcut = conn.execute("SELECT * FROM haftalik_plan WHERE id=?", (hid,)).fetchone()
    if not mevcut:
        return jsonify({'hata': 'Kayıt bulunamadı'}), 404
    try:
        _hp_yer_duzelt(f, mevcut)
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    hedef_t = f.get('tarih', mevcut['tarih'])
    hedef_k = f.get('kolon', mevcut['kolon'] or '')
    if hedef_t != mevcut['tarih'] or hedef_k != (mevcut['kolon'] or ''):
        # Başka güne/sütuna taşınan kart oranın SONUNA eklenir (sira_idler gelirse o geçerli)
        f['sira'] = conn.execute("SELECT COALESCE(MAX(sira),0)+1 FROM haftalik_plan WHERE bolum=? "
                                 "AND lokasyon=? AND tarih=? AND COALESCE(kolon,'')=?",
                                 (mevcut['bolum'], mevcut['lokasyon'], hedef_t, hedef_k)).fetchone()[0]
    if not f and not sira_idler:
        return jsonify({'ok': True, 'degisen': 0})
    if f:
        f['guncelleyen'] = _hp_kullanici()
        kolonlar = ', '.join(f'{k}=?' for k in f)
        conn.execute(f"UPDATE haftalik_plan SET {kolonlar}, updated_at=datetime('now','localtime') WHERE id=?",
                     list(f.values()) + [hid])
    if sira_idler:
        for i, x in enumerate(sira_idler, 1):     # yalnız aynı bölüm/tesis/gün/sütundakiler
            conn.execute("UPDATE haftalik_plan SET sira=? WHERE id=? AND bolum=? AND lokasyon=? AND tarih=? "
                         "AND COALESCE(kolon,'')=?",
                         (i, x, mevcut['bolum'], mevcut['lokasyon'], hedef_t, hedef_k))
    conn.commit()
    return jsonify({'ok': True})


@app.route('/api/haftalik_plan/<int:hid>', methods=['DELETE'])
@panel_gerekli(izin='is-yonetimi')
def haftalik_plan_sil(hid):
    conn = get_db()
    n = conn.execute("DELETE FROM haftalik_plan WHERE id=?", (hid,)).rowcount
    conn.commit()
    if not n:
        return jsonify({'hata': 'Kayıt bulunamadı'}), 404
    return jsonify({'ok': True})


@app.route('/api/referans_takip/<int:id>', methods=['PATCH'])
@panel_gerekli(izin='is-yonetimi')
def referans_takip_guncelle(id):
    data = request.get_json() or {}
    conn = get_db()
    c = conn.cursor()

    # Öncelik değişiyorsa shift mantığı çalıştır (tüm bölümler için)
    if 'oncelik' in data:
        mevcut = c.execute("SELECT bolum, oncelik, COALESCE(lokasyon,'TK2') as lokasyon FROM referans_takip WHERE id=?", (id,)).fetchone()
        if mevcut:
            bolum_kayit = (mevcut['bolum'] or 'kaynak')
            lok_kayit = mevcut['lokasyon'] or 'TK2'
            eski_onc = mevcut['oncelik']  # None olabilir
            yeni_raw = data.get('oncelik')
            yeni_onc = None
            if yeni_raw not in (None, '', 0, '0'):
                try:
                    yeni_onc = int(yeni_raw)
                    if yeni_onc < 1: yeni_onc = None
                except (TypeError, ValueError):
                    yeni_onc = None
            # Clamp: girilen sayı listedeki ref sayısını aşıyorsa düşür (o tesise kapalı)
            yeni_onc = _oncelik_clamp(c, bolum_kayit, yeni_onc, eski_oncelik=eski_onc, exclude_id=id, lokasyon=lok_kayit)
            _oncelik_kaydir(c, bolum_kayit, eski_onc, yeni_onc, exclude_id=id, lokasyon=lok_kayit)
            data['oncelik'] = yeni_onc  # normalize edildi

    fields, vals = [], []
    if 'durum' in data:
        fields.append('durum=?'); vals.append(data['durum'])
        # Durum 'uretimde'ye geciliyorsa pilot sayac sifirlama referansi olarak
        # uretime_baslama_ts'yi simdiye set et. (Duraklatip tekrar baslatirsa
        # sayac yeniden sifirlanir — su anki uretim hizini gosterir.)
        if data['durum'] == 'uretimde':
            fields.append("uretime_baslama_ts=datetime('now','localtime')")
    if 'aciklama' in data:
        fields.append('aciklama=?'); vals.append(data['aciklama'])
    if 'depo_notu' in data:
        fields.append('depo_notu=?'); vals.append((data.get('depo_notu') or '').strip())
    if 'hedef_adet' in data:
        try:
            fields.append('hedef_adet=?'); vals.append(int(data.get('hedef_adet') or 0))
        except (ValueError, TypeError):
            conn.close()
            return jsonify({'error': f"hedef_adet sayısal olmalı: {data.get('hedef_adet')!r}"}), 400
    if 'referans_kodu' in data:
        fields.append('referans_kodu=?'); vals.append(data['referans_kodu'])
    if 'robot_no' in data:
        fields.append('robot_no=?'); vals.append(data['robot_no'])
    if 'istasyon' in data:
        try:
            fields.append('istasyon=?'); vals.append(int(data.get('istasyon') or 0))
        except (ValueError, TypeError):
            conn.close()
            return jsonify({'error': f"istasyon sayısal olmalı: {data.get('istasyon')!r}"}), 400
    if 'oncelik' in data:
        fields.append('oncelik=?'); vals.append(data['oncelik'])  # None olabilir
    if not fields:
        conn.close()
        return jsonify({'error': 'Güncellenecek alan yok'}), 400
    fields.append("guncelleme_tarihi=datetime('now','localtime')")
    vals.append(id)
    c.execute(f"UPDATE referans_takip SET {','.join(fields)} WHERE id=?", vals)
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})

@app.route('/api/robot/<robot_no>/atamalar', methods=['GET'])
def robot_atama_listesi(robot_no):
    """Belirli bir robota atanmış aktif işleri getir."""
    conn = get_db()
    rows = conn.execute('''
        SELECT * FROM referans_takip 
        WHERE robot_no = ? AND durum != 'uretim_tamamlandi'
        ORDER BY guncelleme_tarihi DESC
    ''', (robot_no,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ── SİLİNEN İŞ EMRİNİ GERİ ALMA (kullanıcı 2026-11-02: "yanlış silinen hareketi geri
# alabilmeliyim") ──────────────────────────────────────────────────────────────────
# Silme artık satırı ÇÖPE taşır: referans_takip_silinen'de satırın TAMAMI (JSON, depo notu
# dahil) + kim / ne zaman / neden ('elle' ya da AS400 teyidi sonrası otomatik 'teyit').
# Geri alma AYNI id ile geri yazar (AUTOINCREMENT → id başka kayda verilmez); öncelik doluysa
# o sıraya yerleşir, diğerleri kayar (eklemedeki _oncelik_kaydir kuralı).
def _rt_cop_kur(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS referans_takip_silinen (
        id INTEGER PRIMARY KEY AUTOINCREMENT, takip_id INTEGER, referans_kodu TEXT, bolum TEXT,
        lokasyon TEXT, veri TEXT, silen TEXT DEFAULT '', sebep TEXT DEFAULT '',
        silinme_ts TEXT DEFAULT (datetime('now','localtime')), geri_alan TEXT, geri_alma_ts TEXT)''')


def _rt_cope_tasi(conn, takip_id, sebep, silen=''):
    """referans_takip satırını çöpe taşır (commit ETMEZ). Döner: çöp kaydının id'si | None."""
    _rt_cop_kur(conn)
    row = conn.execute('SELECT * FROM referans_takip WHERE id=?', (takip_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    cur = conn.execute(
        'INSERT INTO referans_takip_silinen (takip_id, referans_kodu, bolum, lokasyon, veri, silen, sebep) '
        'VALUES (?,?,?,?,?,?,?)',
        (takip_id, d.get('referans_kodu'), d.get('bolum') or 'kaynak', d.get('lokasyon') or 'TK2',
         json.dumps(d, ensure_ascii=False), silen, sebep))
    conn.execute('DELETE FROM referans_takip WHERE id=?', (takip_id,))
    return cur.lastrowid


def _panel_ad():
    ku = panel_kullanici() or {}
    return ku.get('ad_soyad') or ku.get('kullanici_adi') or ''


@app.route('/api/referans_takip/<int:id>', methods=['DELETE'])
@panel_gerekli(izin='is-yonetimi')
def referans_takip_sil(id):
    conn = get_db()
    cop_id = _rt_cope_tasi(conn, id, 'elle', _panel_ad())
    conn.commit()
    return jsonify({'basarili': True, 'cop_id': cop_id})


@app.route('/api/referans_takip/silinenler', methods=['GET'])
@panel_gerekli(izin='is-yonetimi')
def referans_takip_silinenler():
    """?bolum=&lokasyon= — son 30 günde silinen, geri alınmamış iş emirleri (yeniden eskiye)."""
    conn = get_db()
    _rt_cop_kur(conn)
    sql = ("SELECT id, takip_id, referans_kodu, bolum, lokasyon, veri, silen, sebep, silinme_ts "
           "FROM referans_takip_silinen WHERE geri_alma_ts IS NULL "
           "AND silinme_ts >= datetime('now','localtime','-30 days')")
    params = []
    if request.args.get('bolum'):
        sql += ' AND bolum = ?'
        params.append(request.args.get('bolum'))
    if request.args.get('lokasyon'):
        sql += ' AND lokasyon = ?'
        params.append(request.args.get('lokasyon'))
    out = []
    for r in conn.execute(sql + ' ORDER BY id DESC LIMIT 200', params).fetchall():
        try:
            v = json.loads(r['veri'] or '{}')
        except ValueError:
            v = {}
        out.append({'id': r['id'], 'takip_id': r['takip_id'], 'referans_kodu': r['referans_kodu'],
                    'silen': r['silen'], 'sebep': r['sebep'], 'silinme_ts': r['silinme_ts'],
                    **{k: v.get(k) for k in ('hedef_adet', 'durum', 'aciklama', 'depo_notu', 'oncelik',
                                             'robot_no', 'istasyon', 'olusturma_tarihi')}})
    return jsonify(out)


@app.route('/api/referans_takip/geri_al/<int:cop_id>', methods=['POST'])
@panel_gerekli(izin='is-yonetimi')
def referans_takip_geri_al(cop_id):
    conn = get_db()
    _rt_cop_kur(conn)
    r = conn.execute('SELECT * FROM referans_takip_silinen WHERE id=?', (cop_id,)).fetchone()
    if not r:
        return jsonify({'hata': 'Silinen kayıt bulunamadı'}), 404
    if r['geri_alma_ts']:
        return jsonify({'hata': f"Bu kayıt {r['geri_alma_ts']} tarihinde zaten geri alındı"}), 409
    try:
        d = json.loads(r['veri'] or '{}')
    except ValueError:
        return jsonify({'hata': 'Silinen kaydın verisi okunamadı'}), 500
    kolonlar = {x[1] for x in conn.execute('PRAGMA table_info(referans_takip)')}
    d = {k: v for k, v in d.items() if k in kolonlar}
    if d.get('id') is not None and conn.execute('SELECT 1 FROM referans_takip WHERE id=?', (d['id'],)).fetchone():
        d.pop('id')                       # (olmamalı) aynı id doluysa yeni id ile geri yaz
    c = conn.cursor()
    bolum, lok = d.get('bolum') or 'kaynak', d.get('lokasyon') or 'TK2'
    if d.get('oncelik'):
        d['oncelik'] = _oncelik_clamp(c, bolum, int(d['oncelik']), lokasyon=lok)
        _oncelik_kaydir(c, bolum, None, d['oncelik'], lokasyon=lok)
    d['guncelleme_tarihi'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    kol = list(d)
    c.execute(f"INSERT INTO referans_takip ({','.join(kol)}) VALUES ({','.join('?' * len(kol))})",
              [d[k] for k in kol])
    c.execute("UPDATE referans_takip_silinen SET geri_alan=?, geri_alma_ts=datetime('now','localtime') WHERE id=?",
              (_panel_ad(), cop_id))
    conn.commit()
    return jsonify({'basarili': True, 'id': d.get('id') or c.lastrowid, 'referans_kodu': d.get('referans_kodu'),
                    'bolum': bolum, 'lokasyon': lok})
