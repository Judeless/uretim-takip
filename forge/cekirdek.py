# -*- coding: utf-8 -*-
"""Flask uygulaması, oturum/PIN yetkisi, veritabanı bağlantısı, kısa önbellek — herkes bunu kullanır."""
import json
import os
import secrets
import traceback
from datetime import date, timedelta
from functools import wraps

import kurulum as KUR
from database import get_db as db_connect
from flask import Flask, g, jsonify, request, session
from flask_cors import CORS


# Proje klasörü: veri, şablon ve ayar dosyalarının yolu hep buradan kurulur
KOK = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

app = Flask('app', root_path=KOK)

# ── Oturum (session) gizli anahtarı ──
# Panel girişi imzalı cookie ile tutulur. Anahtar RESTART'lar arasında SABİT
# olmalı (yoksa her restart tüm oturumları düşürür). Öncelik: COFLE_SECRET_KEY
# env; yoksa proje kökünde tek seferlik üretilip saklanan .flask_secret dosyası
# (gitignore'da). Dosya yazılamazsa (salt-okunur FS) süreç-ömürlü rastgele anahtar.
def _secret_key_yukle():
    env_key = os.environ.get('COFLE_SECRET_KEY')
    if env_key:
        return env_key
    yol = os.path.join(KOK, '.flask_secret')
    try:
        if os.path.exists(yol):
            with open(yol, 'r', encoding='utf-8') as f:
                k = f.read().strip()
                if k:
                    return k
        k = secrets.token_hex(32)
        with open(yol, 'w', encoding='utf-8') as f:
            f.write(k)
        return k
    except Exception:
        return secrets.token_hex(32)

app.secret_key = _secret_key_yukle()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

# ── Panel yetki modeli ──
# İzin verilebilen sayfa anahtarları (dashboard_v2 sidebar data-sayfa değerleri).
# 'kullanicilar' burada YOK — o admin'e özeldir (rol ile korunur, izinle değil).
# ── ÜST SİSTEM HATALARINDA HTTP KODU: 424, ASLA 502/504 (2026-09-08 saha) ──
# AS400 / bakım sistemi gibi ÜST sistem cevap vermeyince eskiden 502 dönüyorduk.
# coflemanage.online Cloudflare tüneli arkasında; Cloudflare, kaynaktan gelen
# 502 ve 504'ü KENDİ HTML hata sayfasıyla DEĞİŞTİRİR — JSON'daki gerekçe
# ("Bakım sistemi reddetti (HTTP 403 — …)") tarayıcıya hiç ulaşmıyordu, panel
# "Sunucu JSON döndürmedi (HTTP 502)" diyordu. 424 Failed Dependency anlamca
# aynı ("bağımlı olduğum sistem başarısız") ve Cloudflare'dan dokunulmadan geçer.
# Kural: tarayıcıya giden uçlarda 502/504 KULLANMA.

# ── VARSAYILAN ARAYÜZ DİLİ (2026-09-08) ────────────────────────────────
# Dil seçimi tarayıcıda (localStorage 'app_dil') tutulur; ilk açılışta hangi
# dilin geleceği eskiden şablonlarda 'tr' olarak sabitti. Demo/İtalya kurulumu
# gibi başka bir dille açılması gereken kopyalar için ortam değişkeni:
#   COFLE_VARSAYILAN_DIL=en   (tr | en | it — geçersiz/boş → tr)
# Üretimde tanımsız → davranış DEĞİŞMEZ. Kullanıcı seçim yaptıysa onun seçimi
# her zaman önde (localStorage bu değeri ezer).
VARSAYILAN_DIL = (os.environ.get('COFLE_VARSAYILAN_DIL') or 'tr').strip().lower()
if VARSAYILAN_DIL not in ('tr', 'en', 'it'):
    VARSAYILAN_DIL = 'tr'


@app.context_processor
def _varsayilan_dil_ctx():
    return {'varsayilan_dil': VARSAYILAN_DIL}


@app.context_processor
def _kurulum_ctx():
    """Şablonlara marka + modül bilgisi. Cofle'de (profil dosyası yok) değerler bugünkü
    sabit metinlerle aynıdır; şablonlar {{ marka.ad }}, {% if modul('as400') %} kullanır."""
    oz = KUR.istemci_ozeti()
    oz['kapali_sayfalar'] = [s for s in _TUM_PANEL_SAYFALARI if not _sayfa_acik(s)]
    return {'kurulum': oz, 'marka': KUR.marka(), 'modul': KUR.modul, 'bolum_var': KUR.bolum_var}


PANEL_SAYFALAR = [
    'ozet', 'bolum', 'kayitlar', 'is-yonetimi', 'fikstur', 'referanslar',
    'operatorler', 'saha-cihazlari', 'sinyal-analizi', 'andon-ayarlari', 'raporlar',
    'as400-teyit', 'kaynak-plan', 'montaj-plan',
    # 2026-10-01: metal enjeksiyon planı — yeni sayfa, mevcut kullanıcılarda yok
    'metal-plan',
    # 2026-12-08: TK1 tel üretimi eksik kontrolü — yeni sayfa, mevcut kullanıcılarda yok
    'tk1tel-plan',
    # 2026-08-21: operatör performansı KİŞİ SIRALAR — yeni sayfa olarak eklendi,
    # mevcut kullanıcıların izin listesinde YOK (yalnız admin görür, yönetici
    # tek tek yetki verir). 'analiz' de aynı gerekçeyle ayrı.
    'operator-performans', 'analiz',
    # 2026-09-04: arıza onay kuyruğu — üretim amiri operatör bildirimlerini
    # süzüp bakım sistemine gönderir. Yeni sayfa → mevcut kullanıcıların izin
    # listesinde YOK; yönetici amirlere tek tek verir.
    'ariza-onay',
    # 2026-08-21 zaman çizelgesi: duruş sebebini DEĞİŞTİRİP yeniden atayabiliyor
    # (rapor/OEE'yi doğrudan etkiler) → aynı gerekçeyle izin listesine kendisi
    # eklenmez; yönetici tek tek yetki verir.
    'zaman-cizelgesi',
    # 2026-09-16: duruş sebebi tanımlama (Excel'e dokunmadan) + duruş analizi.
    # Yeni sayfalar mevcut kullanıcıların izin listesinde YOK; yönetici tek tek verir.
    'durus-sebepleri', 'durus-analizi',
    # 2026-09-17: kapasite modülü (AS400 ürün havuzu + bölüm/süre ataması)
    'kapasite',
    # 2026-10-05: satış planı arşivi (AS400 10-05-03-06 / S650B9) — günlük kopya,
    # dünle karşılaştırma, Ana Veri'de olmayan kodlar. Yeni → yönetici tek tek verir.
    'satis-plani',
    # 2026-10-09: TK2 mekanizma telleri planı (fasondan tel talebi). Yeni → yönetici tek tek verir.
    'tel-plani',
    # 2026-10-09: aylık üretim raporu (ERP RPR+CFI, Forge bölümleri, performans). Yeni → yönetici tek tek verir.
    'aylik-uretim',
    # 2026-09-15 PROJE TAKİP: 'proje-takip' = sayfayı görür + KENDİNE atanan işin
    # üretim terminini/durumunu girer; 'proje-yonetim' = proje açar, parça/iş ekler,
    # kişi atar, talep termini girer (sayfa değil yetki; sayfayı da açar).
    # Yeni → mevcut kullanıcılarda yok, yönetici tek tek verir.
    'proje-takip', 'proje-yonetim',
    # 2026-10-26: Kod Sorgu (AS400 07-10-01 telefondan). Plan / teyit izni olan zaten
    # görür (_KOD_SORGU_IZIN); başkasına yönetici tek tek verir.
    'kod-sorgu',
    # 2026-11-16: Eksik Analizi (satış listesi → satın alma / üretim eksikleri). Plan/kod
    # sorgu izni olan zaten görür (_EKSIK_IZIN); başkasına yönetici tek tek verir.
    'eksik-analizi',
    # 2026-12-24: hurda analizi (sebep listesi de burada), kayıt geçmişi (kim neyi değiştirdi),
    # iş talimatı (operatör ekranındaki uyarı/dosya). Yeni → yönetici tek tek verir.
    'hurda-analizi', 'kayit-gecmisi', 'is-talimati',
]

# KURULUM PROFİLİ: kapalı modülün sayfası izin listesine (kullanıcı yönetimi
# kutucukları + yöneticinin izinleri) hiç girmez; panel menüsü de gizler.
_SAYFA_MODUL = {
    'as400-teyit': 'as400', 'kaynak-plan': 'planlar', 'montaj-plan': 'planlar',
    'metal-plan': 'planlar', 'tk1tel-plan': 'planlar', 'kapasite': 'kapasite', 'bolum-kapasite': 'kapasite', 'ariza-onay': 'bakim',
    'satis-plani': 'as400', 'tel-plani': 'planlar', 'aylik-uretim': 'as400',
    'proje-takip': 'proje', 'proje-yonetim': 'proje', 'saha-cihazlari': 'sayac',
    'sinyal-analizi': 'sayac', 'andon-ayarlari': 'andon', 'is-yonetimi': 'is_yonetimi',
    'kod-sorgu': 'as400', 'eksik-analizi': 'as400',
}


def _sayfa_acik(sayfa):
    if sayfa == 'fikstur':                     # robot fikstürü yalnız kaynak bölümünde
        return KUR.bolum_var('kaynak')
    return KUR.modul(_SAYFA_MODUL.get(sayfa, ''))


# Kendi izni olmayan alt sayfalar: as400-* → 'as400-teyit', bolum-kapasite → 'kapasite'
_TUM_PANEL_SAYFALARI = PANEL_SAYFALAR[:] + ['as400-transfer', 'as400-planlama', 'bolum-kapasite']
PANEL_SAYFALAR = [s for s in PANEL_SAYFALAR if _sayfa_acik(s)]

def panel_kullanici():
    """Aktif oturumdaki panel kullanıcısını DB'den taze çeker (izin/aktiflik anlık).
    Oturum yoksa veya kullanıcı pasif/silinmişse None."""
    kid = session.get('panel_uid')
    if not kid:
        return None
    try:
        conn = get_db()
        row = conn.execute(
            "SELECT id, kullanici_adi, ad_soyad, rol, izinler, aktif, sifre_gecici "
            "FROM panel_kullanicilari WHERE id=?", (kid,)
        ).fetchone()
    except Exception:
        return None
    if not row or not row['aktif']:
        return None
    try:
        izinler = json.loads(row['izinler'] or '[]')
        if not isinstance(izinler, list):
            izinler = []
    except Exception:
        izinler = []
    admin = (row['rol'] == 'admin')
    return {
        'id': row['id'],
        'kullanici_adi': row['kullanici_adi'],
        'ad_soyad': row['ad_soyad'] or '',
        'rol': row['rol'],
        'admin': admin,
        # admin tüm sayfaları görür; kullanıcı yalnız izin listesi
        'izinler': PANEL_SAYFALAR[:] if admin else [s for s in izinler if s in PANEL_SAYFALAR],
        'sifre_gecici': bool(row['sifre_gecici']),
    }

# ═══ PANEL ERİŞİM KAYDI (kullanıcı 2026-12-01) ═══
# "Sadece benim görebileceğim bir log sayfası; hangi kullanıcının ne zaman girip
# dashboard'da neye baktığını göreyim." Görüntüleyen ADMIN ROLÜNDEN BAĞIMSIZ, adıyla
# sabit: YALNIZ emre.dogutekin (kullanıcı 2026-12-01 "sadece emre doğutekin görsün").
# Ortam değişkeni / ayar dosyasıyla genişletilemez — bilerek koda gömülü.
_ERISIM_LOG_GORUR = frozenset({'emre.dogutekin'})
_ERISIM_SAKLA_GUN = 180
_ERISIM_OLAYLAR = ('giris', 'giris_hata', 'cikis', 'acilis', 'sayfa', 'gizli')
_erisim_son = {}            # (kullanici_id, sekme) → (olay, baslik, zaman): çift gönderimi yut
_erisim_temizlik = {'gun': ''}


def erisim_log_gorur(ku):
    return bool(ku) and (ku.get('kullanici_adi') or '').lower() in _ERISIM_LOG_GORUR


# ── VARLIK NOKTASI (kullanıcı 2026-12-09) ──────────────────────────────────────
# "Gün içinde işe gelip gelmediğimi diğer dashboard kullanıcılarına belirtmek için sağ
# üst köşeye bir şey koyalım; sabah gelince aktif edeyim, iş yerinde olduğum anlaşılsın.
# Ama bunu belirten bir şey YAZMASIN." → üst barın en sağında YAZISIZ nokta (title/etiket
# yok). Yalnız sahibi açar/kapatır; açıkken herkes yeşil nokta görür, kapalıyken diğerleri
# HİÇBİR ŞEY görmez (sahibi soluk noktayı görür ki açabilsin). Açıklık GÜNE bağlı:
# genel_ayarlar.varlik_isareti = '2026-12-09' → yalnız o gün açık; ertesi sabah kendiliğinden
# kapalı başlar. Sahip koda gömülü (Erişim Kaydı gibi).
_VARLIK_SAHIBI = frozenset({'emre.dogutekin'})


def varlik_sahibi_mi(ku):
    return bool(ku) and (ku.get('kullanici_adi') or '').lower() in _VARLIK_SAHIBI


def _varlik_aktif(conn):
    r = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar='varlik_isareti'").fetchone()
    return bool(r) and (r['deger'] or '') == date.today().isoformat()


def _cihaz_ozeti(ua):
    """User-Agent'tan kısa 'Android · Chrome' özeti (tam metin saklanmaz)."""
    ua = ua or ''
    os_ = ('Android' if 'Android' in ua else 'iPhone' if 'iPhone' in ua else 'iPad' if 'iPad' in ua
           else 'Windows' if 'Windows' in ua else 'Mac' if 'Mac OS' in ua else 'Linux' if 'Linux' in ua else '')
    tar = ('Edge' if 'Edg/' in ua else 'Opera' if 'OPR/' in ua else 'Chrome' if 'Chrome/' in ua
           else 'Firefox' if 'Firefox/' in ua else 'Safari' if 'Safari/' in ua else '')
    return ' · '.join(x for x in (os_, tar) if x) or ua[:40]


def erisim_yaz(olay, ku=None, kullanici_adi='', sayfa='', baslik='', sekme=''):
    """Erişim kaydı yazar. ASLA hata fırlatmaz (kayıt düşse de giriş/panel çalışmalı)."""
    try:
        conn = get_db()
        conn.execute(
            "INSERT INTO panel_erisim_log (kullanici_id, kullanici_adi, olay, sayfa, baslik, sekme, ip, cihaz) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ((ku or {}).get('id'), ((ku or {}).get('kullanici_adi') or kullanici_adi or '')[:60], olay,
             (sayfa or '')[:60], (baslik or '')[:200], (sekme or '')[:40],
             _istemci_ip()[:60], _cihaz_ozeti(request.headers.get('User-Agent'))[:60]))
        bugun = date.today().isoformat()
        if _erisim_temizlik['gun'] != bugun:        # günde bir: saklama süresini aşanları sil
            _erisim_temizlik['gun'] = bugun
            conn.execute("DELETE FROM panel_erisim_log WHERE ts < datetime('now','localtime',?)",
                         ('-%d days' % _ERISIM_SAKLA_GUN,))
        conn.commit()
    except Exception as e:
        print(f'[ERISIM] kayıt yazılamadı: {e}')


def panel_gerekli(izin=None, admin=False):
    """Endpoint koruma decorator'ı.
      panel_gerekli()                → sadece giriş yapılmış olmalı
      panel_gerekli(izin='referanslar') → o sayfa izni (admin daima geçer)
      panel_gerekli(admin=True)      → yalnız admin
    401 = giriş yok, 403 = yetki yok. Operatör mobil/andon uç noktalarına
    UYGULANMAZ (onlar oturumsuz çalışır)."""
    def dekorator(fn):
        @wraps(fn)
        def sarmal(*args, **kwargs):
            ku = panel_kullanici()
            if not ku:
                return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
            if admin and not ku['admin']:
                return jsonify({'hata': 'Bu işlem için yönetici yetkisi gerekli'}), 403
            if izin and not ku['admin'] and izin not in ku['izinler']:
                return jsonify({'hata': f'Bu sayfa için yetkiniz yok ({izin})'}), 403
            g.panel_ku = ku
            return fn(*args, **kwargs)
        return sarmal
    return dekorator

# Şablon hot-reload — debug'dan BAĞIMSIZ. debug=False (güvenlik) iken Flask normalde
# şablonları önbelleğe alır ve .html değişiklikleri ancak restart'ta yansır. Bunu açık
# tutarak HTML değişikliklerini RESTART OLMADAN canlıya alıyoruz (ufak mtime kontrolü,
# ihmal edilebilir maliyet) — güvenlik debug'ı kapalı kalır.
app.config['TEMPLATES_AUTO_RELOAD'] = True

@app.after_request
def _html_no_cache(resp):
    """HTML sayfaları her açılışta TAZE gelsin — PWA/ana ekran kısayolu bayat
    sürüm göstermesin (tarayıcı her seferinde sunucuyla doğrulasın)."""
    try:
        if resp.mimetype == 'text/html':
            resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            resp.headers['Pragma'] = 'no-cache'
        # ── Güvenlik başlıkları (2026-09-01) ──
        # nosniff: tarayıcı MIME tahminiyle içeriği script sanmasın.
        # SAMEORIGIN: paneli başka site iframe'e gömüp clickjacking yapamasın
        # (andon/panel hiçbir yerde iframe ile gömülmüyor — kırmaz).
        # Referrer: dış linke tıklanırsa iç URL yapısı dışarı sızmasın.
        # CSP YOK (bilinçli): şablonlar satır-içi script kullanıyor; aceleye
        # getirilmiş bir CSP her sayfayı kırar. HSTS de YOK: yerel erişim HTTP
        # (192.168.20.210:5000), TLS'i dış tarafta Cloudflare sağlıyor.
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
        resp.headers.setdefault('Referrer-Policy', 'same-origin')
    except Exception:
        pass
    return resp

# GUVENLIK: wildcard CORS YOK. Tum erisim same-origin oldugu icin varsayilan: cross-origin kapali.
# Frontend ayri domaine bolunurse: COFLE_CORS_ORIGINS=https://alan.adi (virgulle coklu) ile ac.
_cors_origins = [o.strip() for o in os.environ.get('COFLE_CORS_ORIGINS', '').split(',') if o.strip()]
if _cors_origins:
    CORS(app, origins=_cors_origins)

# ── Veritabanı Bağlantı Yönetimi ──
def get_db():
    if 'db' not in g:
        g.db = db_connect()
    return g.db

@app.teardown_appcontext
def teardown_db(exception):
    db = g.pop('db', None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


@app.errorhandler(Exception)
def api_hata_json(e):
    """/api/* yollarında yakalanmamış istisna HTML 500 yerine JSON döner.
    Mobil/dashboard r.json() bekler — HTML gelince operatör anlamsız 'Bağlantı hatası'
    görür ve gerçek sebep gizlenir (2026-07-06 'closed database' arızası dersi).
    Sayfa route'ları (HTML) etkilenmez. HTTPException'lar (404/400 vb.) aynen geçer."""
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        # /api/* yollarında 400/404/405 vb. de JSON — mobil r.json() her zaman parse edebilsin
        if request.path.startswith('/api/'):
            return jsonify({'hata': e.description or e.name, 'kod': e.code}), e.code
        return e
    if request.path.startswith('/api/'):
        print(f"HATA ({request.method} {request.path}): {traceback.format_exc()}")
        return jsonify({'hata': f'Sunucu hatası: {type(e).__name__}: {e}'}), 500
    raise e

# ─────────────────────────────────────────────────────────────
# OPERATÖR YETKİLENDİRME (PIN tabanlı)
# Operatör mobile'dan gelen istekler X-Operator + X-Operator-Pin
# header'larini icermeli. Dashboard/yonetici cagrilarinda bu
# header'lar yoktur; onlarda panel oturumu (ya da fabrika agi) aranir.
# ─────────────────────────────────────────────────────────────
# PIN KABA KUVVET FRENİ (2026-12-23): PIN 4 hane (10 bin ihtimal) ve sistem internete
# açık; panel girişinde olan fren burada yoktu. FARKLI yanlış PIN'ler sayılır: PIN'i
# değişmiş ama eskisi telefonda kayıtlı kalan operatör aynı PIN'i her istekte yeniden
# gönderir — o tek yanlış sayılır ve kendini kilitlemez.
_PIN_DENEME = {}                      # (ip, operatör) -> {'yanlis': set, 'kilit': ts}
_PIN_ESIK, _PIN_KILIT_SN = 5, 300


def _operator_pin_dogrula(op, pin, lokasyon=''):
    """(satır, None) ya da (None, (mesaj, http_kodu)). Aynı kişinin birden çok bölüm/tesis
    satırı olabilir; PIN'i tutan ilk satır döner. lokasyon verilirse o tesise kapalı.
    get_db() request-paylaşımlı → burada KAPATILMAZ (teardown_db kapatır)."""
    import time as _t
    anahtar = (_istemci_ip(), op)
    kayit = _PIN_DENEME.get(anahtar)
    if kayit and kayit['kilit'] > _t.time():
        kalan = int(kayit['kilit'] - _t.time()) // 60 + 1
        return None, (f'Çok fazla hatalı PIN denemesi — {kalan} dakika sonra tekrar deneyin', 429)
    sql = "SELECT pin, bolum, COALESCE(lokasyon,'TK2') AS lokasyon FROM operatorler WHERE ad=?"
    prm = [op]
    if lokasyon:
        sql += " AND COALESCE(lokasyon,'TK2')=?"
        prm.append(lokasyon)
    rows = get_db().execute(sql, prm).fetchall()
    if not rows:
        return None, (f'Operatör bulunamadı: {op}', 403)
    eslesen = next((r for r in rows if (r['pin'] or '0000') == pin), None)
    if eslesen is not None:
        _PIN_DENEME.pop(anahtar, None)
        return eslesen, None
    if len(_PIN_DENEME) > 2000:       # sözlük şişmesin (dağıtık deneme)
        for k in list(_PIN_DENEME)[:1000]:
            _PIN_DENEME.pop(k, None)
    kayit = _PIN_DENEME.setdefault(anahtar, {'yanlis': set(), 'kilit': 0})
    kayit['yanlis'].add(pin)
    if len(kayit['yanlis']) >= _PIN_ESIK:
        kayit['yanlis'] = set()
        kayit['kilit'] = _t.time() + _PIN_KILIT_SN
        print(f'[PIN] kilit: {op} @ {anahtar[0]} ({_PIN_KILIT_SN} sn)')
    return None, ('PIN yanlış', 403)


def _istek_operatoru():
    """X-Operator + X-Operator-Pin başlıklarını doğrular; tutarsa g.operator_adi /
    g.operator_lokasyon dolar. Hata varsa (yanıt, kod), yoksa None döner.

    X-Operator frontend'de encodeURIComponent ile gelir (HTTP başlıkları ISO-8859-1,
    Türkçe karakter bozulur)."""
    from urllib.parse import unquote
    op = unquote((request.headers.get('X-Operator', '') or '').strip())
    pin = (request.headers.get('X-Operator-Pin', '') or '').strip()
    g.operator_adi = None
    g.operator_lokasyon = None
    if not op and not pin:
        return None
    if not (op and pin):
        return jsonify({'hata': 'Operatör adı ve PIN birlikte gönderilmeli'}), 403
    satir, hata = _operator_pin_dogrula(op, pin, (request.args.get('lokasyon') or '').strip())
    if hata:
        return jsonify({'hata': hata[0]}), hata[1]
    g.operator_adi = op
    g.operator_lokasyon = satir['lokasyon'] or 'TK2'
    return None


def _oturum_gerekli_yaniti():
    return jsonify({'hata': 'Oturum gerekli — operatör PIN\'inizle ya da panelden giriş yapın',
                    'pin_gerekli': True, 'giris_gerekli': True}), 401


def operator_required(f):
    """Operatör mobilinin ve panelin ortak uçları.

    Başlıkta operatör + PIN varsa doğrulanır (g.operator_adi dolar). YOKSA istek ya
    panel oturumundan ya da fabrika içi ağdan gelmeli (g.operator_adi None = yönetici).
    2026-12-23'e kadar başlıksız HER istek yönetici sayılıyordu: tünel adresini bilen
    herkes giriş yapmadan vardiya/üretim/duruş ekleyip silebiliyordu."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        hata = _istek_operatoru()
        if hata:
            return hata
        if not g.operator_adi and not panel_kullanici() and not _yerel_ag_istegi():
            return _oturum_gerekli_yaniti()
        return f(*args, **kwargs)
    return wrapper


def yazma_yetkisi(izin=None, admin=False, operator=False, ic_ag=False):
    """panel_gerekli'nin PAYLAŞILAN ekranlara uygun hâli (2026-12-23).

    izin : panel sayfa izni; tek ad ya da liste (biri yeter), None = her oturum
    admin: yalnız yönetici
    operator=True → geçerli operatör PIN'i de yeter (mobil Fikstür / Robot Uyumu)
    ic_ag=True    → fabrika ağından oturumsuz da olur (andon TV'si, AS400 okuyucu)"""
    izinler = (izin,) if isinstance(izin, str) else tuple(izin or ())

    def dekorator(fn):
        @wraps(fn)
        def sarmal(*args, **kwargs):
            if operator:
                hata = _istek_operatoru()
                if hata:
                    return hata
                if g.operator_adi:
                    return fn(*args, **kwargs)
            ku = panel_kullanici()
            if ku and (ku['admin'] or (not admin and (
                    not izinler or any(i in ku['izinler'] for i in izinler)))):
                g.panel_ku = ku
                return fn(*args, **kwargs)
            if ic_ag and _yerel_ag_istegi():
                return fn(*args, **kwargs)
            if ku:
                return jsonify({'hata': 'Bu işlem için yetkiniz yok'}), 403
            return _oturum_gerekli_yaniti()
        return sarmal
    return dekorator


# ─────────────────────────────────────────────────────────────
# KISA ÖNBELLEK — aynı anda gelen AYNI okuma isteği bir kez hesaplanır (2026-12-23)
# ─────────────────────────────────────────────────────────────
# yavas_istek_log: tünel takılıp açılınca andon ekranlarının birikmiş istekleri aynı
# saniyede 10–47 tane birden geliyor; her biri DB'ye de yazdığı için birbirini kilitliyor
# ve 0,2 sn'lik yanıt 9–21 sn'ye çıkıyordu. Aynı adres birkaç saniye içinde yeniden
# sorulursa hazır yanıt verilir; bekleyenler ilk hesabın sonucunu paylaşır.
# Herhangi bir /api yazması önbelleği geçersiz kılar → kaydeden kişi eski veri görmez.
_KISA_ONBELLEK = {}
_KISA_SURUM = [0]


def kisa_onbellek(saniye):
    import threading
    import time as _t

    def dekorator(fn):
        @wraps(fn)
        def sarmal(*args, **kwargs):
            if len(_KISA_ONBELLEK) > 200:
                _KISA_ONBELLEK.clear()
            k = _KISA_ONBELLEK.setdefault(
                request.full_path, {'kilit': threading.Lock(), 'govde': None, 'ts': 0, 'surum': -1})
            with k['kilit']:
                surum = _KISA_SURUM[0]
                if k['govde'] is not None and k['surum'] == surum and _t.monotonic() - k['ts'] < saniye:
                    return app.response_class(k['govde'], mimetype='application/json')
                yanit = app.make_response(fn(*args, **kwargs))
                if yanit.status_code == 200:
                    k.update(govde=yanit.get_data(), ts=_t.monotonic(), surum=surum)
                return yanit
        return sarmal
    return dekorator


@app.after_request
def _kisa_onbellek_gecersiz(resp):
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and request.path.startswith('/api/'):
        _KISA_SURUM[0] += 1
    return resp


def _vardiya_sahibi_kontrol(vardiya_id):
    """g.operator_adi varsa vardiya o operatöre ait mi kontrol eder.
    g.operator_adi None ise (dashboard) izin verir.
    Returns: (ok: bool, hata_mesaji: str|None)
    """
    if not getattr(g, 'operator_adi', None):
        return True, None  # dashboard modu — operatör yetkisi gerekmez
    if g.operator_adi == ADMIN_ADI:
        return True, None  # yönetici — tüm vardiyalara erişir
    conn = get_db()
    row = conn.execute("SELECT operator_adi, COALESCE(lokasyon,'TK2') as lokasyon FROM vardiyalar WHERE id=?", (vardiya_id,)).fetchone()
    if not row:
        return False, f'Vardiya bulunamadı (id={vardiya_id})'
    if row['operator_adi'] != g.operator_adi:
        return False, f'Bu vardiya başka operatöre ait: {row["operator_adi"]}'
    # Tesis karşılaştırması: composite UNIQUE sonrası iki tesiste aynı ad olabilir —
    # TK1'deki 'X', TK2'deki aynı adlı 'X'in vardiyasına dokunamasın.
    op_lok = getattr(g, 'operator_lokasyon', None)
    if op_lok and row['lokasyon'] != op_lok:
        return False, f'Bu vardiya başka tesise ait ({row["lokasyon"]})'
    return True, None


def _uretim_vardiya_bul(uretim_id):
    """uretim_kayit id'den vardiya_id getirir (yoksa None)."""
    conn = get_db()
    row = conn.execute('SELECT vardiya_id FROM uretim_kayitlari WHERE id=?', (uretim_id,)).fetchone()
    return row['vardiya_id'] if row else None


def _durus_vardiya_bul(durus_id):
    """durus id'den vardiya_id getirir (yoksa None)."""
    conn = get_db()
    row = conn.execute('SELECT vardiya_id FROM duruslar WHERE id=?', (durus_id,)).fetchone()
    return row['vardiya_id'] if row else None

# Yönetici kullanıcı — operatorler tablosunda 'Admin' (PIN varsayılan 9999, panelden
# değiştirilebilir). Bu adla PIN girişi yapan TÜM vardiyalara erişir (sahiplik kontrolü
# bypass, mobilde kart kilidi yok) ve başka operatör adına vardiya açabilir.
ADMIN_ADI = 'Admin'


def _yerel_ag_istegi():
    """İstek DOĞRUDAN yerel ağdan mı geliyor? Cloudflare tünelinden gelen istek de
    remote_addr olarak yerel görünür, ama CF başlıkları taşır — onlar reddedilir."""
    if any(request.headers.get(b) for b in ('CF-Connecting-IP', 'Cf-Ray', 'X-Forwarded-For')):
        return False
    try:
        import ipaddress
        ip = ipaddress.ip_address(request.remote_addr or '')
        return ip.is_private or ip.is_loopback
    except ValueError:
        return False


def _istemci_ip():
    """Gerçek istemci IP'si. Cloudflare tüneli arkasında remote_addr yerel
    görünür — CF-Connecting-IP başlığı gerçek adresi taşır."""
    return (request.headers.get('CF-Connecting-IP')
            or request.remote_addr or '?')
