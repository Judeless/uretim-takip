# -*- coding: utf-8 -*-
"""HTML sayfaları: operatör, panel, andon, manifest, logo; eski adreslerin yönlendirmesi."""
import json
import os

import kurulum as KUR
from flask import jsonify, make_response, redirect, render_template, request, send_file

from forge.cekirdek import (
    KOK, _varlik_aktif, app, erisim_log_gorur, get_db, panel_kullanici, varlik_sahibi_mi)


# ─────────────────────────────────────────────────────────────
# SAYFA ROUTES
# ─────────────────────────────────────────────────────────────

# ── ESKİ EKRANLAR KALDIRILDI (kullanıcı 2026-12-24) ─────────────────────────
# Eski tasarım/önizleme adresleri güncel ekrana yönlenir: TV'de ya da telefonda kayıtlı
# kalmış eski kısayol 'bulunamadı' yerine doğru ekranı açar.
_ESKI_EKRANLAR = {
    '/mobile_v2': '/', '/mobile_legacy': '/', '/onizleme': '/',
    '/dashboard_legacy': '/dashboard', '/dashboard_eski': '/dashboard', '/dashboard_v3': '/dashboard',
    '/dashboard/onizleme': '/dashboard', '/dashboard/tezgah': '/dashboard',
    '/andon_legacy': '/andon', '/andon_v2': '/andon', '/andon_v4': '/andon', '/andon_v5': '/andon',
    '/andon_montaj_legacy': '/andon_montaj', '/andon_metal_legacy': '/andon_metal',
}


def _eski_ekran():
    return redirect(_ESKI_EKRANLAR[request.path])


for _eski in _ESKI_EKRANLAR:
    app.add_url_rule(_eski, 'eski_ekran' + _eski.replace('/', '_'), _eski_ekran)


# ── CİHAZ TESİS SABİTLEME (kullanıcı 2026-08-18) ────────────────────────────
# Sorun: TK1 operatörü tarayıcıda /tk1'i açıp "ana ekrana/masaüstüne ekle" dediğinde
# kısayol sadece "coflemanage.online" olarak kaydediliyor (yol düşüyor) → uygulama
# '/' açılıyor, lokasyon TK2'ye dönüyor ve operatör TK2 ekranını görüyor.
# manifest.json'daki start_url='/tk1' bunu ÇÖZMÜYOR: iOS "Ana Ekrana Ekle" ve
# masaüstü "kısayol oluştur" akışları manifest'i dikkate almıyor, o anki adresi
# (bazen yalnız kök adresi) kaydediyor.
# Çözüm kısayoldan BAĞIMSIZ: /tk1 bir kez açıldığında cihaza uzun ömürlü bir çerez
# yazılır; '/' bu çerezi görürse /tk1'e yönlendirir. Böylece kısayol nasıl kaydedilmiş
# olursa olsun TK1 telefonu/bilgisayarı hep TK1 ekranını açar.
# ÇIKIŞ KAPISI: /tk2 (ya da /?tesis=TK2) çerezi siler — aynı cihaz TK2'ye dönebilir.
LOKASYON_COOKIE = 'cofle_lokasyon'
LOKASYON_COOKIE_OMUR = 60 * 60 * 24 * 365 * 2   # 2 yıl (fabrika cihazı kalıcı sayılır)


def _lokasyon_cerezi_yaz(resp, lokasyon):
    """Cihazı bir tesise sabitler. lokasyon=None → sabitlemeyi kaldırır.
    secure=False BİLİNÇLİ: sistem fabrika içinden düz http (192.168.x) ile de
    açılıyor; secure çerez orada hiç yazılmaz ve düzeltme çalışmazdı."""
    if lokasyon:
        resp.set_cookie(LOKASYON_COOKIE, lokasyon, max_age=LOKASYON_COOKIE_OMUR,
                        path='/', samesite='Lax')
    else:
        resp.set_cookie(LOKASYON_COOKIE, '', max_age=0, path='/', samesite='Lax')
    return resp


@app.route('/')
def operator_sayfasi():
    """Operatör mobil giriş sayfası (v2). Varsayılan lokasyon: TK2 (mevcut fabrika).

    Cihaz TK1'e sabitlenmişse (bkz. LOKASYON_COOKIE) /tk1'e yönlendirilir —
    kısayolun yolu düşse bile TK1 operatörü TK2 ekranını görmez.
    ?tesis=TK2 sabitlemeyi kaldırır (ortak/deneme cihazları için çıkış kapısı).
    """
    if (request.args.get('tesis') or '').upper() == 'TK2':
        return _lokasyon_cerezi_yaz(
            make_response(render_template('mobile_v2.html', lokasyon='TK2')), None)
    if request.cookies.get(LOKASYON_COOKIE) == 'TK1':
        return redirect('/tk1')
    return render_template('mobile_v2.html', lokasyon='TK2')


@app.route('/tk2')
def operator_tk2_sayfasi():
    """TK2 operatör sayfası — AÇIK adres. '/' ile aynı ekran, ek olarak cihazın
    TK1 sabitlemesini KALDIRIR: TK1'de denenmiş bir cihaz buradan TK2'ye döner."""
    return _lokasyon_cerezi_yaz(
        make_response(render_template('mobile_v2.html', lokasyon='TK2')), None)


@app.route('/tk1')
def operator_tk1_sayfasi():
    """TK1 (yan tesis) operatör mobil veri giriş sayfası. Lokasyon URL'den SABİT (TK1);
    operatör ekranda TK1/TK2 seçmez — bu adres TK1 operatörlerinin telefonu içindir.

    Bu sayfayı bir kez açan cihaz TK1'e SABİTLENİR (çerez): kısayol kök adrese
    kaydedilmiş olsa bile '/' buradan devam eder. Geri alma: /tk2
    """
    return _lokasyon_cerezi_yaz(
        make_response(render_template('mobile_v2.html', lokasyon='TK1')), 'TK1')


@app.route('/dashboard')
def dashboard_sayfasi():
    """Yönetici dashboard — YENİ tasarım (v2: önce genel bakış, gruplu menü, i18n).
    Oturum yoksa giriş ekranı sunulur. Kullanıcının rol/izin bilgisi şablona
    enjekte edilir (ekran titremeden yetkisiz sayfalar gizlenir)."""
    ku = panel_kullanici()
    if not ku:
        return render_template('panel_giris.html')
    return render_template('dashboard_v2.html', panel_ku=json.dumps({
        'id': ku['id'],          # proje takip: "bana atanan" işlerin düzenlenebilirliği
        'kullanici_adi': ku['kullanici_adi'],
        'ad_soyad': ku['ad_soyad'],
        'rol': ku['rol'],
        'admin': ku['admin'],
        'izinler': ku['izinler'],
        'sifre_gecici': ku['sifre_gecici'],
        'erisim_log': erisim_log_gorur(ku),    # Erişim Kaydı sayfası yalnız buna açık
    }, ensure_ascii=False),
        # Diğer kullanıcılarda menü / sayfa / sayfa kodu HTML'e HİÇ yazılmaz (kullanıcı 2026-12-01)
        erisim_log_gorur=erisim_log_gorur(ku),
        # Varlık noktası: sahibi tıklar; ilk boyamada titreme olmasın diye durum da gelir
        varlik_sahibi=varlik_sahibi_mi(ku), varlik_aktif=_varlik_aktif(get_db()))


def _kurulum_logo():
    """Markalı kurulumun logosu: profildeki dosya; yoksa firma adından yazı-logo (SVG).
    Cofle logosu bu kurulumda HİÇBİR koşulda servis edilmez."""
    from xml.sax.saxutils import escape as _x
    m = KUR.marka()
    tip = (request.args.get('tip') or '').strip()
    koyu = (request.args.get('tema') or '').strip() == 'koyu'
    alan = 'ikon' if tip == 'mark' else ('logo_koyu' if koyu else 'logo')
    yol = (m.get(alan) or (m.get('logo') if alan == 'logo_koyu' else '') or '').strip()
    if yol:
        tam = yol if os.path.isabs(yol) else os.path.join(KUR.KOK, yol)
        if os.path.exists(tam):
            return send_file(tam)
    ad = m.get('kisa') or m.get('ad') or ''
    renk = '#FFFFFF' if koyu else (m.get('renk') or '#1F2A44')
    if tip == 'mark':
        harf = _x((ad[:1] or '?').upper())
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
               f'<rect width="512" height="512" rx="96" fill="{m.get("renk") or "#1F2A44"}"/>'
               f'<text x="256" y="340" font-family="Segoe UI,Arial,sans-serif" font-size="300" '
               f'font-weight="800" text-anchor="middle" fill="#FFFFFF">{harf}</text></svg>')
    else:
        genislik = max(320, 34 * len(ad) + 40)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {genislik} 120">'
               f'<text x="{genislik // 2}" y="78" font-family="Segoe UI,Arial,sans-serif" font-size="60" '
               f'font-weight="800" letter-spacing="2" text-anchor="middle" fill="{renk}">{_x(ad.upper())}</text>'
               f'</svg>')
    return app.response_class(svg, mimetype='image/svg+xml')


@app.route('/logo')
def logo_serve():
    """Marka logosu (COFLE FORGE — 2026-07-29 kimlik yenilemesi).

    ?tema=koyu → static/logo_koyu.png   (wordmark BEYAZ; koyu zeminli ekranlar:
                                         andon panoları, giriş ekranı)
    ?tip=mark  → static/logo_mark.png   (SEMBOL tek başına, 512×512 kare)
                 Sekme ikonu/PWA için: 1600×480 lockup 16×16'ya sıkışınca
                 okunamayan bir çizgiye dönüşüyordu.
    varsayılan → static/logo.png        (açık tema lockup)

    Tercih sırası: istenen varyant → static/logo.png → masaüstü override →
    static/logo.svg. static/logo.png BAŞTA: masaüstündeki eski 'LOGO_COFLE ONLY.png'
    varsa bile repodaki resmi logo kazanır (handoff README'si tersini söylüyor,
    o bilgi static/logo.svg'deki bayat yoruma dayanıyor — kod hep böyleydi)."""
    proje_dir = KOK
    if not KUR.cofle_mi():
        return _kurulum_logo()
    if (request.args.get('tip') or '').strip() == 'mark':
        mark = os.path.join(proje_dir, 'static', 'logo_mark.png')
        if os.path.exists(mark):
            return send_file(mark, mimetype='image/png')
        mark_svg = os.path.join(proje_dir, 'static', 'logo_mark.svg')
        if os.path.exists(mark_svg):
            return send_file(mark_svg, mimetype='image/svg+xml')
    # LOCKUP'TA SVG ÖNCELİKLİ (2026-07-30): logo.png / logo_koyu.png dosyalarının
    # SAĞ KENARI KIRPIK — wordmark'ın son harfi ("FORGE"un E'si) kesiliyor. Ölçüm:
    # 1600×480 dosyada solda 109px boşluk var, sağda 0px ve son 14 sütun boyunca
    # dolu piksel sayısı sabit (35) — yani harf kenarda kesilmiş, boşluk bitmemiş.
    # Kullanıcı bunu iki kez bildirdi; CSS ile düzelmez, kaynak dosya kırpık.
    # SVG vektörel ve metni viewBox'a sığıyor → her ölçekte tam görünür.
    if (request.args.get('tema') or '').strip() == 'koyu':
        for ad, mime in (('logo_koyu.svg', 'image/svg+xml'), ('logo_koyu.png', 'image/png')):
            yol = os.path.join(proje_dir, 'static', ad)
            if os.path.exists(yol):
                return send_file(yol, mimetype=mime)
    logo_yollar = [
        (os.path.join(proje_dir, 'static', 'logo.svg'), 'image/svg+xml'),
        (os.path.join(proje_dir, 'static', 'logo.png'), 'image/png'),
        (os.path.join(os.path.expanduser('~'), 'OneDrive', 'Masaüstü', 'LOGO_COFLE ONLY.png'), 'image/png'),
        (os.path.join(os.path.expanduser('~'), 'Desktop', 'LOGO_COFLE ONLY.png'), 'image/png'),
    ]
    for yol, mime in logo_yollar:
        if os.path.exists(yol):
            return send_file(yol, mimetype=mime)
    return '', 404


# ───── Favicon / iOS / Android home-screen ikonları ─────
# Telefonda "Ana ekrana ekle" denildiğinde Cofle logosu görünür.
@app.route('/favicon.ico')
@app.route('/favicon.png')
@app.route('/apple-touch-icon.png')
@app.route('/apple-touch-icon-precomposed.png')
def favicon_serve():
    """Tüm tarayıcı/iOS/Android ikon istekleri SEMBOLE yönlendirilir.

    Eskiden lockup (1600×480) dönülüyordu: 16×16 sekme ikonuna küçülünce
    okunamayan bir çizgi oluyordu. logo_mark.png kare (512×512) ve tek başına
    okunur. Kaynak: handoff README, madde 5."""
    proje_dir = KOK
    mark = os.path.join(proje_dir, 'static', 'logo_mark.png')
    if os.path.exists(mark):
        return send_file(mark, mimetype='image/png')
    return logo_serve()


@app.route('/manifest.json')
def web_manifest():
    """Android/iOS PWA manifesti — ana ekrana eklendiğinde Cofle logosu + neon tema.

    ?lokasyon=TK1 → start_url '/tk1' (TK1 operatör telefonu ana ekran kısayolu TK1'den
    açılır; yoksa PWA '/' açıp localStorage lokasyonu TK2'ye ezerdi ve TK2 operatörleri
    listelenirdi). id alanı lokasyona göre farklı → iki tesis kısayolu aynı telefonda
    ayrı uygulama olarak yaşayabilir.
    """
    # PANEL VARYANTI (kullanıcı 2026-08-27): dashboard ana ekrana eklendiğinde
    # KENDİ manifesti olmalı. Yoksa kısayol operatör PWA'sının kapsamına
    # ("scope": "/") düşüyor ve /dashboard operatör uygulamasının penceresinde,
    # onun ayarlarıyla açılıyordu — "ölçeklendirme bozuk" şikâyetinin kaynağı.
    # id/scope '/dashboard' → panel, telefonda AYRI uygulama olarak yaşar.
    if not KUR.cofle_mi():
        m = KUR.marka()
        panel = (request.args.get('sayfa') or '') == 'panel'
        return jsonify({
            "id": "/dashboard" if panel else "/",
            "name": m['ad'] + (' Panel' if panel else ''),
            "short_name": (m.get('kisa') or m['ad']) + (' Panel' if panel else ''),
            "description": m['ad'] + ' — ' + (m.get('alt_baslik') or ''),
            "start_url": "/dashboard" if panel else "/",
            "scope": "/dashboard" if panel else "/",
            "display": "standalone", "orientation": "any",
            "background_color": "#ECECF1", "theme_color": "#ECECF1", "lang": "tr",
            "icons": [{"src": "/logo?tip=mark", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}]})
    if (request.args.get('sayfa') or '') == 'panel':
        return jsonify({
            "id": "/dashboard",
            "name": "Cofle Forge Panel",
            "short_name": "Cofle Panel",
            "description": "Cofle Forge Yönetici Paneli",
            "start_url": "/dashboard",
            "scope": "/dashboard",
            "display": "standalone",
            "orientation": "any",
            "background_color": "#ECECF1",
            "theme_color": "#ECECF1",
            "lang": "tr",
            "icons": [
                {"src": "/static/pwa_icon.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/static/pwa_icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/static/pwa_icon.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}
            ],
            # Simgeye basılı tutunca (Android) doğrudan Kod Sorgu — panel #sayfa adresini açar
            "shortcuts": [
                {"name": "Kod Sorgu", "short_name": "Kod Sorgu", "description": "AS400 stok ve alt parça kısıtı",
                 "url": "/dashboard#kod-sorgu",
                 "icons": [{"src": "/static/pwa_icon.png", "sizes": "192x192", "type": "image/png"}]}
            ]
        })
    lokasyon = (request.args.get('lokasyon') or 'TK2').upper()
    tk1 = (lokasyon == 'TK1')
    return jsonify({
        "id": "/tk1" if tk1 else "/",
        "name": "Cofle Forge TK1" if tk1 else "Cofle Forge",
        "short_name": "Cofle TK1" if tk1 else "Cofle",
        "description": "Cofle Forge Üretim Takip Sistemi" + (" — TK1" if tk1 else ""),
        "start_url": "/tk1" if tk1 else "/",
        "scope": "/",
        "display": "standalone",
        "orientation": "any",
        # Açılış (splash) renkleri UYGULAMANIN GERÇEK zeminiyle eşleşmeli: eskiden
        # koyu mor (#060414/#1c1f3a) idi, operatör ekranı tezgah paletine geçince
        # koyu bir splash'tan açık bir uygulamaya düşüyordu (göz alıyordu).
        "background_color": "#ECECF1",
        "theme_color": "#ECECF1",
        "lang": "tr",
        # PWA ikonu ayrı asset: /logo lockup'ı (1600×480) kare ikon yuvasına
        # sıkıştırılıyordu. pwa_icon.png 512×512 kare (handoff README, madde 6).
        "icons": [
            {"src": "/static/pwa_icon.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/pwa_icon.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/pwa_icon.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"}
        ]
    })

@app.route('/andon')
def andon_sayfasi():
    """Andon TV pano sayfasi — Robot Kaynak (v5)."""
    return render_template('andon_v5.html',
                           bolum='kaynak',
                           bolum_ad='Robot Kaynak',
                           bolum_ikon='🔧',
                           panel_baslik='Robot Durum Paneli')


@app.route('/rapor')
def rapor_sayfasi():
    """Operatörler için günlük üretim raporu paylaşım sayfası."""
    return render_template('rapor.html')


@app.route('/andon_montaj')
def andon_montaj_sayfasi():
    """Montaj Andon ekranı (v5 tasarım)."""
    return render_template('andon_v5.html',
                           bolum='montaj',
                           bolum_ad='Montaj',
                           bolum_ikon='🔩',
                           panel_baslik='Hat Durum Paneli')


@app.route('/andon_metal')
def andon_metal_sayfasi():
    """Metal Enjeksiyon Andon ekranı (v5 tasarım)."""
    return render_template('andon_v5.html',
                           bolum='metal',
                           bolum_ad='Metal Enjeksiyon',
                           bolum_ikon='🏭',
                           panel_baslik='Makine Durum Paneli')


@app.route('/andon_tv')
def andon_tv_sayfasi():
    """Andon TV KABUĞU (2026-08-04) — tam ekranı kalıcı tutar.

    Andon sayfası bellek birikimini önlemek için ~30 dk'da bir kendini yeniliyor;
    Fullscreen API sayfa yenilenince çıktığı ve kullanıcı jesti olmadan geri
    alınamadığı için TV yarım saatte bir tam ekrandan düşüyordu. Kullanıcı TV'ye
    uzaktan bağlanamıyor (yalnız fare) → kiosk modu kurulamıyor.

    Bu kabuk ASLA yenilenmez: tam ekranı o tutar, andon içeriği iframe'de durur ve
    periyodik olarak yalnız iframe tazelenir (bellek temizliği korunur, tam ekran
    bozulmaz). TV'de bir kez açılıp fareyle "Tam Ekran"a basılması yeterlidir.

    Kullanım: /andon_tv?bolum=metal   (kaynak | montaj | metal | tk1)
    Hedef sunucuda BEYAZ LİSTEDEN seçilir — dışarıdan gelen serbest URL iframe'e
    verilmez (açık yönlendirme / yabancı içerik gömme riski).
    """
    HEDEFLER = {'kaynak': '/andon', 'montaj': '/andon_montaj',
                'metal': '/andon_metal', 'tk1': '/andon_tk1'}
    # Tarayıcı sekmesinin adı ekranı söylesin — eskiden hepsi 'Andon TV' idi
    BASLIKLAR = {'kaynak': 'Robot Kaynak', 'montaj': 'Montaj',
                 'metal': 'Metal Enjeksiyon', 'tk1': ANDON_TK1_AD}
    bolum = (request.args.get('bolum') or 'kaynak').strip().lower()
    if bolum not in HEDEFLER:
        bolum = 'kaynak'
    return render_template('andon_tv.html', hedef=HEDEFLER[bolum], baslik=BASLIKLAR[bolum])


# TK1 andonunun adı — panel menüsü, sekme başlığı ve TV kabuğu aynı adı kullanır
ANDON_TK1_AD = 'TK1 Montaj + Son Montaj'


@app.route('/andon_tk1')
def andon_tk1_sayfasi():
    """TK1 Andon ekranı — MONTAJ masaları + tel SON MONTAJ masaları (kullanıcı 2026-10-08:
    "TK1 son montaj ve montaj bölümlerini içeren bir andon ekranı"). TK1'de masa/makine
    vardiyada değil ÜRETİM KAYDINDA seçildiği için kartlar MASA bazlıdır (ekran='tk1',
    bkz. _andon_tk1_kartlar). Adres değişmedi: TV'ler /andon_tv?bolum=tk1 ile açık kalır."""
    return render_template('andon_v5.html',
                           bolum='montaj',
                           lokasyon='TK1',
                           ekran='tk1',
                           bolum_ad=ANDON_TK1_AD,
                           bolum_ikon='🏢',
                           panel_baslik='TK1 Masa Durum Paneli')
