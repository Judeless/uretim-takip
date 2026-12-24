# -*- coding: utf-8 -*-
"""Bakım programı bağlantısı: ayar, katalog, eşleşme."""
import json
import os
import re

from database import get_db as db_connect

from forge.cekirdek import KOK, get_db
from forge.hatlar import BAKIM_VARSAYILAN_ESLESME, _BAKIM_KOD_RE


# ─────────────────────────────────────────────────────────────
# BAKIM SİSTEMİ HANDOFF (Halil Bilgin kılavuzu v0.9.6 — 2026-09-04)
# ─────────────────────────────────────────────────────────────
# Operatör "🔧 Arıza Bildir"e basar → BU SUNUCU bakım API'sinden tek
# kullanımlık bilet alır (X-Api-Key yalnız burada; tarayıcıya asla inmez) →
# operatörün tarayıcısı dönen url'e gider; bakım tarafında makine + bildiren
# dolu form açılır. Ayrıntı: belgeler/Forge_MES_Handoff kılavuzu.

_BAKIM_CONFIG_YOL = os.path.join(KOK,
                                 'bakim_config.json')


# Bakım sistemi v0.9.8 uçları (Halil Bilgin, 2026-09-07). Config'te
# work_order_yolu / makine_listesi_yolu boşsa bunlar kullanılır.
BAKIM_WORK_ORDER_YOLU = '/api/integrations/forge/work-order'
BAKIM_MAKINE_YOLU = '/api/integrations/forge/machines'
BAKIM_PING_YOLU = '/api/integrations/forge/ping'


def _bakim_config():
    """bakim_config.json — yoksa/bozuksa {} (entegrasyon kapalı sayılır).

    API ANAHTARI ORTAM DEĞİŞKENİNDEN (Halil Bilgin v2 cevabı): anahtar e-posta
    dışı kanaldan gelir ve "Forge sunucusunda ortam değişkeni olarak saklanır".
    COFLE_BAKIM_API_KEY tanımlıysa DAİMA o kazanır — anahtar yenilenince tek
    yer değişir, dosyaya hiç yazılmaz. Dosyadaki api_anahtari geriye uyum için
    okunmaya devam eder. Servis NSSM altında LocalSystem ile koştuğu için
    değişken NSSM'e verilir: nssm set cofle-app AppEnvironmentExtra
    COFLE_BAKIM_API_KEY=... (bkz. sunucu notu)."""
    try:
        with open(_BAKIM_CONFIG_YOL, encoding='utf-8-sig') as f:
            cfg = json.load(f) or {}
    except FileNotFoundError:
        cfg = {}
    except Exception as e:
        print(f'[BAKIM] bakim_config.json okunamadı: {e}')
        cfg = {}
    anahtar = (os.environ.get('COFLE_BAKIM_API_KEY') or '').strip()
    if anahtar:
        cfg['api_anahtari'] = anahtar
        cfg['anahtar_kaynagi'] = 'env'
    elif cfg.get('api_anahtari'):
        cfg['anahtar_kaynagi'] = 'dosya'
    return cfg


def _bakim_get(cfg, yol, timeout=(3, 15)):
    """Bakım API'sine GET. (status_code, json|{}) döner; ağ hatasında (0, {})."""
    import requests
    try:
        r = requests.get(cfg['api_url'].rstrip('/') + yol, timeout=timeout,
                         headers={'X-Api-Key': cfg['api_anahtari'], 'Accept': 'application/json'})
    except Exception as e:
        print(f'[BAKIM] GET {yol} ulaşılamadı: {e}')
        return 0, {}
    try:
        return r.status_code, (r.json() or {})
    except Exception:
        return r.status_code, {}


# Bakım tarafındaki talep durumları (v0.9.8 durum sözlüğü) → MES'te gösterim.
BAKIM_DURUM_ETIKET = {
    'onay_bekliyor': 'Bakıma iletildi',
    'atandi': 'Bakımcı atandı',
    'devam_ediyor': 'Çalışılıyor',
    'beklemede': 'Beklemede',
    'kapatma_onayi': 'Tamamlandı (onay bekliyor)',
    'kapatildi': 'Tamamlandı',
    'reddedildi': 'Reddedildi (bakım)',
    'iptal': 'İptal',
}
BAKIM_DURUM_BITMIS = ('kapatildi', 'reddedildi', 'iptal')


def _bakim_durum_etiketi(durum, sebep=''):
    d = str(durum or '').strip().lower()
    if not d:
        return ''
    et = BAKIM_DURUM_ETIKET.get(d, d)
    if d == 'beklemede' and sebep:
        et += f' ({sebep})'
    return et


def _bakim_durum_sorgula(cfg, external_id):
    """GET /api/integrations/forge/work-order/<external_id> → dict | None.
    404 = bakım tarafında böyle bir talep yok (None döner, kayda dokunulmaz)."""
    kod, d = _bakim_get(cfg, f'{BAKIM_WORK_ORDER_YOLU}/{external_id}')
    if kod != 200 or not d.get('ok', True):
        if kod not in (0, 404):
            print(f'[BAKIM] durum {external_id}: HTTP {kod} {d}')
        return None
    return d


def _bakim_durum_isle(conn, aid, d):
    """Durum yanıtını kayda yazar. Değişiklik olduysa True."""
    yeni = str(d.get('status') or '').strip().lower()
    sebep = str(d.get('wait_reason') or '').strip() or None
    talep = str(d.get('work_order_no') or d.get('code') or '').strip() or None
    r = conn.execute("SELECT bakim_durum, bakim_bekleme_sebebi, bakim_talep_no "
                     "FROM ariza_bildirimleri WHERE id=?", (aid,)).fetchone()
    if not r:
        return False
    if (r['bakim_durum'] or '') == yeni and (r['bakim_bekleme_sebebi'] or None) == sebep \
            and (talep is None or r['bakim_talep_no'] == talep):
        return False
    conn.execute(
        "UPDATE ariza_bildirimleri SET bakim_durum=?, bakim_bekleme_sebebi=?, "
        "  bakim_talep_no=COALESCE(?, bakim_talep_no), "
        "  bakim_durum_ts=datetime('now','localtime') WHERE id=?",
        (yeni or None, sebep, talep, aid))
    conn.commit()
    return True


def ariza_durum_job():
    """5 dk'da bir: bakıma iletilmiş ve bitmemiş bildirimlerin durumunu çeker.

    Halil Bey'in önerisi ("5 dakikada bir toplu"); webhook ikinci fazda.
    Yalnız son 30 günün bitmemiş kayıtları sorgulanır — sorgu sayısı küçük kalır."""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return
    conn = db_connect()
    try:
        yer = ','.join('?' * len(BAKIM_DURUM_BITMIS))
        rows = conn.execute(
            f"SELECT id FROM ariza_bildirimleri WHERE durum='gonderildi' "
            f"  AND COALESCE(bakim_durum,'') NOT IN ({yer}) "
            f"  AND olusturma_ts >= datetime('now','localtime','-30 day') ORDER BY id",
            BAKIM_DURUM_BITMIS).fetchall()
        n = 0
        for r in rows:
            d = _bakim_durum_sorgula(cfg, f"ariza-{r['id']}")
            if d and _bakim_durum_isle(conn, r['id'], d):
                n += 1
        if n:
            print(f'[BAKIM] {n} bildirimin bakım durumu güncellendi')
    except Exception as e:
        print(f'[BAKIM] durum yoklama hatası: {e}')
    finally:
        conn.close()


def _bakim_hazir(cfg):
    return bool(cfg.get('etkin') and cfg.get('api_url') and cfg.get('api_anahtari'))


# ── BAKIM MAKİNE KATALOĞU (kullanıcı 2026-09-07) ──────────────────────────
# Bakım uygulamasındaki makinelerin YEREL kopyası (kod/ad/birim/yol). Hem
# operatörün "hangi pres?" listesini hem amirin atama listesini bu besler.
# Tohum dosyası repoda: sır içermez, sunucuya git ile gider. API anahtarı
# gelince /api/bakim/makine_tazele ile bakım sisteminden yenilenir.
_BAKIM_KATALOG_TOHUM = os.path.join(KOK,
                                    'bakim_makine_katalogu.json')
_BAKIM_TOHUMLANDI = False


def _bakim_lokasyon(yol, birim=''):
    """'Cofle TK › Cofle TK 1 › TK 1 Kesim Hattı' → 'TK1'. Bilinmiyorsa ''."""
    y = str(yol or '').upper() + ' ' + str(birim or '').upper()
    y = y.replace('İ', 'I')
    if 'COFLE TK 1' in y or 'TK 1 ' in y:
        return 'TK1'
    if 'COFLE TK 2' in y or 'TK 2 ' in y:
        return 'TK2'
    return ''


def _bakim_katalog_yaz(conn, liste):
    """Katalog satırlarını yazar (bakım API'si ya da tohum dosyası). Sayı döner."""
    n = 0
    for m in liste or []:
        kod = str(m.get('kod') or m.get('code') or '').strip().upper()
        ad = str(m.get('ad') or m.get('name') or '').strip()
        if not kod or not ad:
            continue
        yol = str(m.get('yol') or m.get('unit_path') or '').strip()
        birim = str(m.get('birim') or m.get('unit_name') or '').strip()
        durum = str(m.get('durum') or m.get('status') or 'aktif').strip().lower()
        conn.execute(
            "INSERT OR REPLACE INTO bakim_makineleri "
            "  (kod, ad, birim, yol, durum, lokasyon, guncelleme_ts) "
            "VALUES (?,?,?,?,?,?,datetime('now','localtime'))",
            (kod, ad, birim, yol, durum, _bakim_lokasyon(yol, birim)))
        n += 1
    conn.commit()
    return n


def _bakim_katalog_tohumla(conn):
    """AKTİF kayıt yoksa tohum dosyasından doldurur (süreç başına bir kez).

    Ölçüt 'tablo boş' DEĞİL 'aktif kayıt yok': 2026-09-08'de bakım API'si tek
    makinelik bir liste döndürdü ve tazeleme kalan 347 makineyi silindi
    işaretledi — katalog dolu görünüyordu ama operatörün/amirin listeleri
    bomboştu. Bu hâlde bilinen anlık görüntüye geri dönmek, boş ekrandan iyidir.

    Neden tembel: katalog yalnız arıza ekranlarında gerekiyor; başlangıç
    sırasına yeni bir dosya okuması eklemek istemedik."""
    global _BAKIM_TOHUMLANDI
    if _BAKIM_TOHUMLANDI:
        return
    _BAKIM_TOHUMLANDI = True
    try:
        sayi = conn.execute(
            "SELECT COUNT(*) toplam, SUM(CASE WHEN durum='aktif' THEN 1 ELSE 0 END) aktif "
            "FROM bakim_makineleri").fetchone()
        if sayi['aktif']:
            return
        with open(_BAKIM_KATALOG_TOHUM, encoding='utf-8-sig') as f:
            liste = json.load(f)
        n = _bakim_katalog_yaz(conn, liste)
        uyari = (' — aktif kayıt kalmamıştı, tazeleme eksik liste döndürmüş olabilir'
                 if sayi['toplam'] else '')
        print(f'[BAKIM] makine kataloğu tohumlandı: {n} makine{uyari}')
    except FileNotFoundError:
        print('[BAKIM] katalog tohum dosyası yok — makine listeleri boş kalacak')
    except Exception as e:
        print(f'[BAKIM] katalog tohumlanamadı: {e}')


def _bakim_katalog(conn, lokasyon=None, onekler=None):
    """Aktif bakım makineleri. onekler verilirse kod ön ekine göre süzer."""
    _bakim_katalog_tohumla(conn)
    sql = "SELECT kod, ad, birim, yol, lokasyon FROM bakim_makineleri WHERE durum='aktif'"
    par = []
    if lokasyon:
        sql += " AND lokasyon=?"
        par.append(lokasyon)
    rows = [dict(r) for r in conn.execute(sql + " ORDER BY yol, ad, kod", par)]
    if onekler:
        ok = tuple(onekler)
        rows = [r for r in rows if r['kod'].startswith(ok)]
    return rows


# ── OPERATÖRÜN KENDİ SEÇTİĞİ MAKİNE GRUPLARI (kullanıcı 2026-09-07) ───────
# "halat/spiral kesme makinesinde talep açarken operatör makine kodunu kendi
#  seçsin, hidrolik pres hattında da operatör presi listeden seçsin."
# NEDEN: bu iki alanda adlarımız bakım sistemiyle 1:1 örtüşmüyor —
#   · bizde 'Halat Kesme 1-3' / 'Otomatik Spiral Kesme 1-3', bakımda
#     TKHK01 KAYNAKLI · TKHK02 PİSTONLU · TKCK01-02 ÇİFTLİ · TKSK01-02 SPİRAL
#   · bizde 'Hidrolik Pres 12' (saha etiketi), bakımda TKHP01..TKHP47 hepsi
#     aynı adla, yalnız birim yolu ('TK 1 Pres Hattı 2') ayırıyor
#     (2026-12-16: etiketler 1..12 oldu, 'Hidrolik Pres N' = TKHPnn varsayılan
#     eşleşmesiyle çözülür — eşleşme gruptan ÖNCE bakıldığı için soru çıkmaz)
# Merkezi bir eşleşme uydurmak yanlış makineye iş emri açardı; makinenin
# başındaki kişi hangisi olduğunu bilir. Tek makinelik alanlar (Tüp Kesme →
# TKTK01, Manuel Kesim → TKMK01, Soyma → TKHS01) BURAYA GİRMEZ: eşleşmeleri
# kesin, sorulmaz. Sıra: kalıcı eşleşme > config > bu gruplar.
ARIZA_SECIM_GRUPLARI = (
    {'ad': 'kesim', 'baslik': 'Hangi kesme makinesi?',
     'forge': r'^(halat kesme|otomatik spiral kesme|manuel spiral kesme)\s*\d*$',
     'onek': ('TKHK', 'TKCK', 'TKSK', 'TKTK')},
    {'ad': 'pres', 'baslik': 'Hangi pres?',
     'forge': r'^(hidrolik pres\s*\d+|otomatik pres makinesi)$',
     'onek': ('TKHP', 'TKOP')},
)


def _ariza_secim_grubu(makine):
    """Makine operatörün seçmesi gereken bir gruba mı ait? Grup ya da None."""
    m = str(makine or '').strip().lower()
    for grup in ARIZA_SECIM_GRUPLARI:
        if m and re.match(grup['forge'], m):
            return grup
    return None


def _bakim_eslesme_db(conn, makine, lokasyon):
    """Amirin KALICI olarak tanımladığı eşleşme (kullanıcı: 'sonrasında kalıcı
    olarak o atama tanımlanır'). Config'ten ÖNCE gelir: saha bilgisi taze."""
    m = str(makine or '').strip()
    if not m:
        return ''
    try:
        r = conn.execute(
            "SELECT bakim_kodu FROM bakim_makine_eslesme "
            "WHERE lower(forge_makine)=lower(?) AND lokasyon=?",
            (m, (lokasyon or 'TK2').upper())).fetchone()
        return (r['bakim_kodu'] or '').strip() if r else ''
    except Exception as e:
        print(f'[BAKIM] eşleşme okunamadı: {e}')
        return ''


def _bakim_eslesme_yaz(conn, makine, lokasyon, kod, tanimlayan):
    """Amirin atamasını kalıcılaştırır. Seçim gruplarında YAZILMAZ: orada
    makine her talepte değişiyor (operatör seçiyor), sabitlemek yanlış olur.

    EŞLEŞMESİ OLAN MAKİNEDE DE YAZILMAZ (kullanıcı 2026-12-02): eşleşmeler artık
    Arıza Onay › Makine eşleştirme ekranında sahaya bakılarak yapılıyor. Arızada
    seçilen kod yalnız O ARIZANIN makinesidir (ör. M2 masasındaki test cihazı) —
    02.12'de M2'nin perçin eşleşmesi (TKPM02) bir arıza onayıyla TKFT16'ya döndü.
    Yalnız hiç eşleşmesi olmayan makinede ilk atama kalıcı olur."""
    makine = str(makine or '').strip()
    kod = str(kod or '').strip().upper()
    if not makine or not kod or _ariza_secim_grubu(makine):
        return False
    try:
        mevcut = _bakim_kodu(_bakim_config(), makine, lokasyon, conn)
    except Exception:
        mevcut = ''
    if mevcut:
        if mevcut.upper() != kod:
            print(f'[BAKIM] eşleşme korunuyor: {makine} ({lokasyon}) = {mevcut}; arızada seçilen {kod} yalnız o kayda yazıldı')
        return False
    try:
        conn.execute(
            "INSERT OR REPLACE INTO bakim_makine_eslesme "
            "  (forge_makine, lokasyon, bakim_kodu, tanimlayan, tanim_ts) "
            "VALUES (?,?,?,?,datetime('now','localtime'))",
            (makine, (lokasyon or 'TK2').upper(), kod, tanimlayan or ''))
        conn.commit()
        print(f'[BAKIM] eşleşme tanımlandı: {makine} ({lokasyon}) → {kod} · {tanimlayan}')
        return True
    except Exception as e:
        print(f'[BAKIM] eşleşme yazılamadı: {e}')
        return False


def _bakim_kodu(cfg, makine, lokasyon=None, conn=None):
    """Forge makine adı → bakım sistemindeki TKxxNN kodu (büyük/küçük duyarsız).

    SIRA (2026-09-07): amirin tanımladığı KALICI eşleşme → bakim_config.json.
    Kalıcı eşleşme öndedir çünkü sahadan gelir ve config elle güncelleniyor."""
    m = str(makine or '').strip().lower()
    if not m:
        return ''
    if conn is None:
        try:
            conn = get_db()
        except Exception:
            conn = None
    if conn is not None:
        kod = _bakim_eslesme_db(conn, makine, lokasyon)
        if kod:
            return kod
    for k, v in (cfg.get('makine_eslesme') or {}).items():
        if str(k).strip().lower() == m and str(v or '').strip():
            return str(v).strip()          # boş değer = eşleşme yok → aşağıdakilere bakılır
    for k, v in BAKIM_VARSAYILAN_ESLESME.items():
        if k.lower() == m:
            return v
    # Adı BAKIM KODUNUN KENDİSİ olan makine (işleme TKMA12…, 2026-12-02): eşleşme odur —
    # yalnız katalogda AKTİF kart varsa (pasif karta bakım formu 409 ile reddeder).
    kod = m.upper()
    if conn is not None and _BAKIM_KOD_RE.fullmatch(kod):
        try:
            if conn.execute("SELECT 1 FROM bakim_makineleri WHERE kod=? AND durum='aktif'",
                            (kod,)).fetchone():
                return kod
        except Exception:
            pass
    return ''


def _bakim_makine_adi(conn, kod):
    """TKxxNN → 'HİDROLİK PRES · TK 1 Pres Hattı 2' (ekranda gösterilecek ad)."""
    kod = str(kod or '').strip().upper()
    if not kod:
        return ''
    try:
        _bakim_katalog_tohumla(conn)
        r = conn.execute("SELECT ad, yol FROM bakim_makineleri WHERE kod=?", (kod,)).fetchone()
    except Exception:
        return kod
    if not r:
        return kod
    yer = (r['yol'] or '').split('›')[-1].strip()
    return r['ad'] + (f' · {yer}' if yer else '')


_SICIL_TR = str.maketrans('ÇĞİÖŞÜçğıöşü', 'CGIOSUcgiosu')


def _bakim_kullanici(conn, ad, lokasyon):
    """Bakım tarafındaki hesap anahtarı: sicil_no varsa O, yoksa ad-slug'ı.

    Slug deterministiktir ('Ahmet Yılmaz' → 'ahmet.yilmaz'): aynı kişi her
    basışta aynı hesaba düşer. Sicil doldurulduğunda kalıcı kimliğe geçilir
    (kılavuz 10. bölümdeki önerimiz)."""
    sicil = ''
    try:
        row = conn.execute(
            "SELECT COALESCE(sicil_no,'') s FROM operatorler "
            "WHERE ad=? AND COALESCE(lokasyon,'TK2')=? AND COALESCE(sicil_no,'')!='' "
            "LIMIT 1", (ad, lokasyon or 'TK2')).fetchone()
        sicil = (row['s'] if row else '').strip()
    except Exception:
        pass
    if sicil:
        return sicil
    slug = ad.translate(_SICIL_TR).lower()
    slug = re.sub(r'[^a-z0-9]+', '.', slug).strip('.')
    return slug or 'operator'


def _bakim_post(url, anahtar, govde):
    """Bakım API çağrısı — testlerde taklit edilir diye ayrı fonksiyon."""
    import requests
    return requests.post(url, json=govde, timeout=(3, 10),
                         headers={'Content-Type': 'application/json',
                                  'X-Api-Key': anahtar})


# ── AMİR ONAYLI ARIZA AKIŞI (Gökhan Küçük önerisi, 2026-09-04) ──────────────
# Operatör MES'te arıza bildirir → talep ÜRETİM AMİRİNE düşer → amir süzgeçten
# geçirip bakım sistemine gönderir ya da gerekçesiyle reddeder.
# NEDEN: bakım ekibine yalnız süzülmüş, gerçek talep ulaşsın; önceliği anlık
# üretim durumunu bilen kişi belirlesin (bakım ekibi bilemez). Reddedilenler
# sistemde KALIR — operatör eğitim ihtiyacını gösteren veridir.

ARIZA_ONCELIK = ('acil', 'yuksek', 'normal', 'dusuk')


def _ariza_ara_norm(metin):
    """Arama için Türkçe-duyarsız normalleştirme: 'Büküm' → 'BUKUM'."""
    m = str(metin or '')
    for a, b in (('İ', 'I'), ('ı', 'i'), ('Ğ', 'G'), ('ğ', 'g'), ('Ü', 'U'), ('ü', 'u'),
                 ('Ş', 'S'), ('ş', 's'), ('Ö', 'O'), ('ö', 'o'), ('Ç', 'C'), ('ç', 'c')):
        m = m.replace(a, b)
    return m.upper()
