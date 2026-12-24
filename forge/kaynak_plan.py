# -*- coding: utf-8 -*-
"""Kaynak/montaj/metal/TK1 tel planı ve bildirimleri."""
import os
import re
from datetime import datetime
from functools import wraps

from database import get_db as db_connect
from flask import g, jsonify, request, send_file

from forge.bildirim import _push_gonder_async
from forge.cekirdek import KOK, app, get_db, panel_gerekli, panel_kullanici
from forge.hatlar import BILDIRIM_ALICILARI, BOLUM_AD
from forge.oto_ayar import _oto_config, _oto_config_yaz


# ══════════════════════════════════════════════════════════════════════
# KAYNAK PLANI (2026-07-31) — haftalık plan + ERP'den üretilebilirlik takibi
# Kullanıcı akışı: planlama haftalık .xlsb çıkarır → buraya alınır → ERP'den
# 1. seviye ağaç + 01D/CF2 stoku ile üretilebilir adet hesaplanır → hafta
# boyunca "Yenile" ile tazelenir; ÖNCEKİ ölçüm saklandığı için "stoğa bir şey
# geldi mi" farkı doğrudan görünür. Notlar yenilemede KORUNUR.
# ══════════════════════════════════════════════════════════════════════
def _kp_modul():
    """kaynak_plan_kontrol modülü (plan okuma + ERP sorguları orada)."""
    import sys as _sys
    _kok = KOK
    if _kok not in _sys.path:
        _sys.path.insert(0, _kok)
    import kaynak_plan_kontrol as _kp
    return _kp


# ── PLAN PROFİLLERİ (kullanıcı 2026-09-30) ──────────────────────────────
# Kaynak planının motoru artık BÖLÜMDEN BAĞIMSIZ: öncelik puanı, launch bilgisi,
# Excel, otomatik yenileme ve "emir açılacaklar" bildirimi iki plan için AYNI
# kod. Farklar yalnız burada:
#   ref_depolar   : ürünün KENDİ stoğu (GEREKEN = ihtiyaç − bu depolardaki stok)
#   alt_depolar   : alt parça stoğunda SAYILAN depolar (üretilebilir adet bundan)
#   hayali_seviye : hayali (fictitious, BARTF0.A0PROD='2') alt parçalar kaç seviye
#                   açılır — 0 = açma
# Depolar oto_config'te aynı adlı anahtarla EZİLEBİLİR (panelden değiştirilir).
#
# SAYILMAYAN DEPOLAR — kullanıcı 2026-09-30, bu kuralı bozmadan önce oku:
#   REP : "Bir ürüne launch aldığımızda (durum 40) alt parçaları REP stoğa çekilir."
#         Yani REP'teki stok BAŞKA bir emre REZERVE; onu 'malzeme var, launch
#         alınabilir' diye saymak aynı malzemeyi iki emre vermek olur.
#   01W : kayıp depo — içindeki bakiye (çoğu eksi) gerçek stok değil.
# Ölçümde 01W+CF+REP eklenince 'malzemesi tam' ürün 1'den 20'ye çıkıyordu; o
# artış gerçek değil, rezerve/kayıp stoğun sayılmasıydı.
KP_PROFILLER = {
    'kaynak': {
        'anahtar': 'kaynak', 'ad': 'Kaynak planı', 'kod_baslik': 'Kaynak kodu',
        'tablo': 'kaynak_plan', 'parca': 'kaynak_plan_parca', 'bildirim': 'kaynak_plan_bildirim',
        'bolum': 'kaynak', 'lokasyon': None, 'eski_kodlar': True,
        'config': 'kaynak_plan', 'izin': 'kaynak-plan',
        'ref_depolar': ('01D', 'MDT'),          # ERP ekranındaki G GI
        # MT2 (kullanıcı 2026-11-24): 10.300.1662A'nın 380 adedi MT2'de duruyordu,
        # 01D 0 → 1662W 'malzeme yok' görünüyordu. MT2 montaj/metalde de sayılır;
        # 01D eksisiyle netleşir (CF2 gibi ayrı sayılmaz — eldeki_stok kuralı).
        'alt_depolar': ('01D', 'CF2', 'MT2'),
        'gosterilen': ('01D', 'CF2', '01W', 'REP', '02', 'MDT', 'MK2', 'MT2'),
        # HAYALİ AÇILIM (kullanıcı 2026-11-24): kaynakta da fictitious ara kod olur —
        # 10.300.5146W'nin altındaki 10.300.1410B (Product.Explos. 2) stoksuzdu ve
        # ürünü 'malzeme yok' gösteriyordu; asıl parçalar onun altındaki 1410BA /
        # 1410BB (ikisi de stokta). Montaj/metal ile aynı kural: 3 seviyeye kadar aç.
        'hayali_seviye': 3, 'excel_yukleme': True, 'kontrol_disi_onek': (),
        'haric_onek': (), 'kisit_disi_parcalar': (),
        # Stoğu sayılmayan ama EKSİ bakiyesi serbest stoktan düşülen depolar.
        'eksi_dusulen': ('REP', '02'),
        # ÜST KOD → KAYNAKLI ALT KOD (kullanıcı 2026-09-30): planlamanın eski
        # Excel'inden kalan '10.300.4534' gibi kodlar kaynak işi değil — tek alt
        # parçası kaynaklı kod (10.300.4534W). Plana W'li kod girer, üst kod girmez.
        'ust_kod_indir': True,
        # OPR NET (kullanıcı 2026-10-01 onayı): açık emir ERP'de stok düşülerek
        # açılmış — 10.300.4534 emri 100, 4534W stoğu 72 → W emri 28. Eskiden
        # GEREKEN = emir − stok idi; stok iki kez düşülüyor, ürün 'gerek yok'
        # görünüyordu. Ayrıntı: metal profilindeki not.
        'opr_net': True,
        # MRP SONRASI CFI (kullanıcı 2026-10-13: "kaynak ve montaj planlarında da aç")
        'mrp_cfi': True,
    },
    'montaj': {
        'anahtar': 'montaj', 'ad': 'Montaj planı (TK2)', 'kod_baslik': 'Montaj kodu',
        'tablo': 'montaj_plan', 'parca': 'montaj_plan_parca', 'bildirim': 'montaj_plan_bildirim',
        'bolum': 'montaj', 'lokasyon': 'TK2', 'eski_kodlar': False,
        'config': 'montaj_plan', 'izin': 'montaj-plan',
        # Mamul stoğu kaynak planıyla AYNI kural: G GI = 01D + MDT. Montaj mamulünün
        # ERP bakiyesi ağırlıkla 01W'de görünüyor (643 referans / 35.494 adet) ama
        # 01W KAYIP DEPO — kullanıcı: "bunu dahil edemeyiz". İlk sürümde 01W+01D
        # sayılıyordu ve GEREKEN olduğundan düşük çıkıyordu.
        'ref_depolar': ('01D', 'MDT'),
        # Kullanıcı: "alt parçalar 01D, CF2, MK2, MT2 depolarından geliyor" +
        # "TK2'de kullandığımız bazı alt parçalar TK1'deki CF stoğunda olabilir,
        # CF depoyu da kontrol stoğuna ekleyelim" (2026-09-30).
        'alt_depolar': ('01D', 'CF2', 'MK2', 'MT2', 'CF'),
        # Kırılımda GÖSTERİLEN depolar sayılanlardan geniş: montaj parçalarının stoğu
        # ağırlıkla 01W / REP / CF'de duruyor (2026-09-30 ölçümü) — kural değişecekse
        # kullanıcı stoğun nerede olduğunu ekranda görebilmeli.
        'gosterilen': ('01D', 'CF2', 'MK2', 'MT2', '01W', 'REP', '02', 'CF', '01', 'MDT'),
        'eksi_dusulen': ('REP', '02'), 'ust_kod_indir': False,
        # Kullanıcı: "1. seviye fictitious ise 2. seviyeye, o da fictitious ise 3.'ye."
        'hayali_seviye': 3, 'excel_yukleme': False,
        # TEL (93.TK / 93.00 / 93.01 …) — kullanıcı 2026-09-30: "bu teller TK1'de ya
        # da fasonda üretiliyor; 93 ile başlayan referansların alt parçalarını kısıt
        # olarak kontrol etmemize gerek yok." İki yerde uygulanır:
        #   · plandaki 93.* ÜRÜN: alt parça/stok kontrolü yapılmaz (karar KONTROL DISI)
        #   · bir mekanizmanın 93.* ALT PARÇASI: kendi stoğuyla sayılır ama hayali
        #     olsa da alt parçalarına inilmez
        # Ölçüm: tel malzemeleri 20.950.008A / 20.000.123B yalnız 93.* ürünlerin
        # 1. seviyesinde geçiyordu ve 230 kadar ürünü 'malzeme yok' gösteriyordu.
        'kontrol_disi_onek': ('93.',),
        # PLANA HİÇ GİRMEYEN ürünler — kullanıcı 2026-09-30: "teller TK2'de
        # üretilmiyor, sadece alt parça olarak kullanıyoruz; başlı başına tel satışı
        # TK2'den olmuyor." Forge referans listesinde bölüm=montaj/TK2 görünen 485
        # tel (93.*) plan satırı OLMAZ; mekanizmanın alt parçası olarak stoğu sayılır.
        'haric_onek': ('93.',),
        # Stoğu kontrol edilmeyecek alt parçalar (etiket, sarf). Panelden değişir.
        'kisit_disi_parcalar': ('50.010.700',),
        # OPR NET (kullanıcı 2026-10-01 onayı) — bkz. kaynak / metal profili.
        'opr_net': True,
        'mrp_cfi': True,          # MRP sonrası CFI düşülür (2026-10-13, bkz. metal profili)
    },
    # METAL ENJEKSİYON — TK2 (kullanıcı 2026-10-01: "metal enjeksiyon referansları
    # için de bir plan modülü oluşturalım, referansları bizim Forge'dan alalım").
    # Kod kümesi = Forge referans listesi bölüm=metal, TK2 (74 kod; 46'sının açık
    # OPR'si var — 2026-10-01 keşfi). Ürün ağacı montajdan çok sade: 46 ürünün
    # 53 alt parça satırı, 12 farklı parça; 42 ürünün hammaddesi alüminyum
    # 21.AL.150 (birim KG — kapasite = stok kg / parça başı kg).
    'metal': {
        'anahtar': 'metal', 'ad': 'Metal enjeksiyon planı (TK2)', 'kod_baslik': 'Metal kodu',
        'tablo': 'metal_plan', 'parca': 'metal_plan_parca', 'bildirim': 'metal_plan_bildirim',
        'bolum': 'metal', 'lokasyon': 'TK2', 'eski_kodlar': False,
        'config': 'metal_plan', 'izin': 'metal-plan',
        # Mamul: kaynak/montajla aynı G GI kuralı (01D + MDT); 01W kayıp depo.
        'ref_depolar': ('01D', 'MDT'),
        # Montajın depo kümesi + MDT (kullanıcı 2026-10-01: "alt parça MDT deposu
        # sayılsın"). Alüminyum 01D'de; REP rezerve (sayılmaz), 01W kayıp depo
        # (sayılmaz, düşülmez). Panelden (Bildirim ayarı → depolar) değişir.
        'alt_depolar': ('01D', 'CF2', 'MK2', 'MT2', 'CF', 'MDT'),
        'gosterilen': ('01D', 'CF2', 'MK2', 'MT2', 'CF', 'MDT', '01W', 'REP', '02', '01'),
        'eksi_dusulen': ('REP', '02'), 'ust_kod_indir': False,
        # DÖKÜM KODUNA İN (kullanıcı 2026-10-01): plana Forge referansının kendisi
        # değil, hammaddenin (21.*) bir üst kademesi — enjeksiyonda BASILAN kod —
        # girer. Forge'daki 10.300.1369 / 1370 / 1374 / 3201 / 4708 / 5719 /
        # 10.DTC.796A işleme (fason) kodları; onların ihtiyacı işleme planının işi.
        # '21.' = alüminyum 21.AL.150 / 21.AL.036 + zamak 21.Z005 (3 kod).
        'hammadde_onek': ('21.',),
        # OPR NET (2026-10-01 ölçümü): döküm kodunun emri ERP'de stoğu DÜŞEREK açılmış —
        # 10.300.1369 emri 463, 1369W emri 189: aradaki 274 = 1369W'nin 01D −30 + MDT
        # 304 (fasondaki döküm). 3201: 288 − 166 = 122, 1370: 283 − 0 = 283 birebir.
        # Stoğu bir daha düşmek ihtiyacı iki kez azaltır → GEREKEN = açık emir.
        # SINIR: MRP koşusundan SONRA gelen stok emre yansımaz (2609W: 01D 460
        # duruyor, emir 1.017) — panel stok sütununu yine gösterir.
        'opr_net': True,
        # MRP SONRASI CFI (kullanıcı 2026-10-13): OPR'ler salı akşamı MRP'siyle yenilenir;
        # sonrasında CFI ile girilen üretim durum-10 OPR'den düşülür (kp.opr_cfi_dus).
        'mrp_cfi': True,
        # 10.130.3778'in altındaki 10.130.3778W HAYALİ — alüminyum onun altında;
        # açılmazsa en büyük ihtiyaçlı ürün (8.470 adet) hammaddesiz görünür.
        'hayali_seviye': 3, 'excel_yukleme': False,
        'kontrol_disi_onek': (), 'haric_onek': (), 'kisit_disi_parcalar': (),
        # Makine atama panosu + plan çıktısı (kullanıcı 2026-10-01)
        'makineler': ('300T', '400T', '550T'),
    },
    # TEL ÜRETİMİ — TK1 (kullanıcı 2026-12-08: "TK1 tel üretimi için de eksik kontrolü
    # modülü oluşturalım. Kontrol edeceğim alt parça depoları CF2, MK ve 01 olsun;
    # modül ekranında depoları ekleyip çıkarabilelim; gün içi kontrol maillerini
    # istenen kişilere gönderip ekleyip çıkarabilelim"). AYNI motor.
    # Kod kümesi Forge referans listesi bölüm=tel, TK1 — ama oradaki adlar PROSES
    # ADIMLI ('93.TK.1643 KAPAMA', '93.tk.1421 SON MONTAJ', '1068 SON MONTAJ'):
    # kod_normalize ilk kelimeyi büyük harfe çevirip ERP kodu biçimine uyanları alır
    # (2026-12-08 laptop kopyası: 4.272 kayıt → 1.624 kod; 93.TK 997, 93.00 471, 93.01 78).
    'tk1tel': {
        'anahtar': 'tk1tel', 'ad': 'Tel üretim planı (TK1)', 'kod_baslik': 'Tel kodu',
        'tablo': 'tk1tel_plan', 'parca': 'tk1tel_plan_parca', 'bildirim': 'tk1tel_plan_bildirim',
        'bolum': 'tel', 'lokasyon': 'TK1', 'eski_kodlar': False,
        'config': 'tk1tel_plan', 'izin': 'tk1tel-plan',
        'kod_normalize': True,
        # Mamul stoğu: TK1'in CF deposu + 01. opr_net açık olduğundan GEREKEN'i
        # etkilemez, yalnız stok sütununda görünür. Panelden değişir.
        'ref_depolar': ('CF', '01'),
        # Kullanıcı: "kontrol edeceğim alt parça depoları CF2, MK ve 01". Sayım kuralı
        # diğer planlarla aynı (kp.eldeki_stok): CF2 ayrı sayılır; MK + 01 birlikte
        # netleşir, REP/02 eksisi düşülür — 02→01 TA transferinin 01'deki hayali
        # stoğu 02 eksisiyle sıfırlanır.
        'alt_depolar': ('CF2', 'MK', '01'),
        'gosterilen': ('CF2', 'MK', '01', 'CF', '01D', 'REP', '02', '01W', 'MK2', 'MT2', 'MDT'),
        'eksi_dusulen': ('REP', '02'), 'ust_kod_indir': False,
        'hayali_seviye': 3, 'excel_yukleme': False,
        'kontrol_disi_onek': (), 'haric_onek': (), 'kisit_disi_parcalar': (),
        'opr_net': True, 'mrp_cfi': True,
        # İş Yönetimi TK1 tel'de yok (IS_TAKIBI_BOLUMLERI) → 'iş emrine ekle' düğmesi yok
        'is_emri': False,
        # FASON W KODU (kullanıcı 2026-12-08): tel X'in ağacında X+'W' varsa ana kod W'lu kod
        # (bkz. _kp_fason_w_ana) — X tip F / rota 'T' = fason, X+'W' rota NROPE = TK1 üretimi.
        'fason_w_ana': True,
        # W'LU HÂLİN STOĞU (kullanıcı 2026-12-08: "1. kademe alt parçası W'lu hâliyse ve o da
        # stokta varsa zaten üretilmiş oluyor, tekrar listeye getirmenin anlamı yok"). X'in
        # alt parçası X+'W' ise onun stoğu BU depolardan sayılır: alt parça depoları + CF
        # (TK1 mamul) + MDT (fasona gönderilmiş — üretilmiş, fasoncuda bekliyor). 01W KAYIP
        # DEPO (kullanıcı 2026-09-30) → yok. 08.12 verisi: W emri olmayan 23 X'in 19'unda W'lu
        # kod MDT/01'de ihtiyacı karşılıyordu (ERP bu yüzden W emri açmamış). Panelden değişir.
        'w_depolar': ('CF2', 'MK', '01', 'CF', 'MDT'),
    },
}

# TK1 tel referans adı → ERP kodu ('93.tk.1421 SON MONTAJ' → '93.TK.1421'; '93..01.1308/2'
# yazım hatası tek noktaya iner). Biçime uymayan ('1068 SON MONTAJ', '029 HAZIRLIK') atlanır.
_KP_KOD_BICIM = re.compile(r'^\d{2}\.[A-Z0-9]+\.[A-Z0-9][A-Z0-9./\-]*$')


def _kp_kod_normalize(ad):
    ilk = (str(ad or '').strip().split() or [''])[0].upper()
    ilk = re.sub(r'\.{2,}', '.', ilk)
    return ilk if _KP_KOD_BICIM.match(ilk) and len(ilk) <= 21 else ''


def _kp_profil(plan=None):
    """Plan adı → profil. Bilinmeyen ad kaynak planına düşer (eski çağrılar)."""
    return KP_PROFILLER.get(str(plan or 'kaynak')) or KP_PROFILLER['kaynak']


def _kp_depolar(pf):
    """(ref_depolar, alt_depolar, gosterilen) — oto_config'teki değer profili ezer."""
    cfg = _oto_config().get(pf['config']) or {}

    def liste(anahtar):
        v = [str(x).strip().upper() for x in (cfg.get(anahtar) or []) if str(x).strip()]
        return tuple(v) or tuple(pf[anahtar])

    ref, alt = liste('ref_depolar'), liste('alt_depolar')
    return ref, alt, tuple(dict.fromkeys(alt + tuple(pf['gosterilen'])))


def _kp_eksi_depolar(pf):
    """Eksi bakiyesi serbest stoktan düşülecek depolar — oto_config profili ezer."""
    cfg = _oto_config().get(pf['config']) or {}
    v = [str(x).strip().upper() for x in (cfg.get('eksi_dusulen') or []) if str(x).strip()]
    return tuple(v) or tuple(pf.get('eksi_dusulen') or ())


def _kp_w_depolar(pf):
    """W'lu hâlin (X+'W') stoğunun sayıldığı depolar — yalnız fason_w_ana profilinde (TK1 tel);
    oto_config profili ezer. Diğer planlarda () → hesapla eski kuralla çalışır."""
    if not pf.get('fason_w_ana'):
        return ()
    cfg = _oto_config().get(pf['config']) or {}
    v = [str(x).strip().upper() for x in (cfg.get('w_depolar') or []) if str(x).strip()]
    return tuple(v) or tuple(pf.get('w_depolar') or ())


_KAYNAKLI_KOD = re.compile(r'W(/\d+)?$', re.I)      # 10.300.4534W · 10.300.4179W/20


def _kp_kisit_disi(pf):
    """Stoğu kontrol edilmeyecek parça kodları — oto_config'teki liste profili ezer."""
    cfg = _oto_config().get(pf['config']) or {}
    v = [str(x).strip() for x in (cfg.get('kisit_disi_parcalar') or []) if str(x).strip()]
    return tuple(v) or tuple(pf.get('kisit_disi_parcalar') or ())


def _kp_yetki(fn):
    """Plan uçlarının izin kontrolü: izin PROFİLDEN gelir (kaynak-plan / montaj-plan / metal-plan).
    panel_gerekli sabit izin aldığı için iki planı tek görünümle sunan uçlarda
    kullanılamıyor; davranış onunla aynı (401 giriş yok, 403 yetki yok)."""
    @wraps(fn)
    def sarmal(*args, **kwargs):
        pf = _kp_profil(kwargs.get('plan'))
        ku = panel_kullanici()
        if not ku:
            return jsonify({'hata': 'Oturum gerekli', 'giris_gerekli': True}), 401
        if not ku['admin'] and pf['izin'] not in ku['izinler']:
            return jsonify({'hata': f'Bu sayfa için yetkiniz yok ({pf["izin"]})'}), 403
        g.panel_ku = ku
        return fn(*args, **kwargs)
    return sarmal


def _kp_satirlar(conn, pf=None):
    """Aktif plan satırları + türetilmiş alanlar. Liste, Excel ve bildirim maili
    AYNI kaynaktan beslenir — üçünün birbirinden sapmaması için tek yer."""
    pf = pf or KP_PROFILLER['kaynak']
    satirlar = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['tablo']} WHERE aktif=1 ORDER BY sira").fetchall()]
    _muaf = tuple(pf.get('kontrol_disi_onek') or ())
    acik = {}
    try:
        for r in conn.execute(
                f"SELECT * FROM {pf['bildirim']} WHERE durum='acik' ORDER BY id"):
            acik[r['kaynak_kod']] = dict(r)
    except Exception:
        pass          # tablo henüz yoksa (eski kurulum) bildirimsiz devam
    for s in satirlar:
        onceki, simdi = s.get('onceki_uretilebilir'), s.get('uretilebilir')
        s['degisim'] = (simdi - onceki) if (onceki is not None and simdi is not None) else None
        s['agac_farki'] = [x for x in (s.get('agac_farki') or '').split('|') if x]
        # "Bu ürünü kaynatmam gerekiyor mu?" — panelde ayrı sütun (2026-07-31)
        s['kaynatilmali'] = (s.get('gereken') or 0) > 0
        b = acik.get(s['kaynak_kod'])
        s['bildirim_id'] = b['id'] if b else None
        s['bildirim_artis'] = b['artis'] if b else None
        # Tel mi (93.*)? KODDAN belirlenir, karardan değil: launch'ı alınmış ya da
        # ihtiyacı kalmamış tel de teldir; 'mekanizmalar' görünümüne karışmasın.
        s['kontrol_disi'] = bool(_muaf and s['kaynak_kod'].startswith(_muaf))
    return satirlar


def _kp_filtrele(satirlar, filtre='hepsi', ara=''):
    """Paneldeki 'Göster' seçimi ve çiplerle AYNI kurallar (Excel indirme ekranda
    görünen listeyi vermeli)."""
    ara = re.sub(r'\s', '', str(ara or '')).upper()
    f = str(filtre or 'hepsi')

    def uyar(s):
        if ara and ara not in re.sub(r'\s', '', f"{s['kaynak_kod']} {s.get('urun') or ''}").upper():
            return False
        dg = s.get('degisim')
        if f == 'hepsi':
            return True
        if f == 'aksiyon':
            return (s.get('gereken') or 0) > 0
        if f == 'mekanizma':          # üretilmesi gerekenler, tel (93.*) hariç
            return (s.get('gereken') or 0) > 0 and not s.get('kontrol_disi')
        if f == 'tel':                # 93.* — TK1/fason üretimi, alt parça kontrolü yok
            return bool(s.get('kontrol_disi'))
        if f == 'gecikmis':
            return (s.get('gecikmis') or 0) > 0
        if f == 'degisen':
            return dg not in (None, 0)
        if f == 'artan':
            return (dg or 0) > 0
        if f == 'azalan':
            return (dg or 0) < 0
        if f == 'notlu':
            return bool((s.get('aciklama') or '').strip())
        if f == 'launchli':
            return (s.get('launch_adet') or 0) > 0
        if f == 'emir':
            return bool(s.get('bildirim_id'))
        return (s.get('karar') or '') == f

    return [s for s in satirlar if uyar(s)]


KP_SIRALAMA_ALANLARI = ('sira', 'oncelik_puan', 'en_eski_opr', 'kaynak_kod', 'iht_6h', 'stok_ggi',
                        'gereken', 'uretilebilir', 'degisim', 'launch_adet', 'emir_gereken')


def _kp_sirala(satirlar, alan='sira', yon=1):
    """alan'a göre sıralar; boş değerler yön ne olursa olsun SONDA kalır."""
    if alan not in KP_SIRALAMA_ALANLARI:
        alan = 'sira'
    dolu = [s for s in satirlar if s.get(alan) not in (None, '')]
    bos = [s for s in satirlar if s.get(alan) in (None, '')]
    dolu.sort(key=lambda s: (s[alan], s.get('sira') or 0), reverse=(yon < 0))
    return dolu + bos


@app.route('/api/kaynak_plan', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_liste(plan):
    """Plan satırları + son ölçüm + önceki ölçüme göre değişim."""
    pf = _kp_profil(plan)
    conn = get_db()
    try:
        satirlar = _kp_satirlar(conn, pf)
    except Exception as e:
        return jsonify({'hata': f'Tablo yok ya da okunamadı: {e}'}), 500
    ozet = {'toplam': len(satirlar)}
    for s in satirlar:
        ozet[s['karar'] or 'YOK'] = ozet.get(s['karar'] or 'YOK', 0) + 1
    ozet['kaynatilmali'] = sum(1 for s in satirlar if (s.get('gereken') or 0) > 0)
    ozet['gecikmis_adet'] = sum(1 for s in satirlar if (s.get('gecikmis') or 0) > 0)
    ozet['artan'] = sum(1 for s in satirlar if (s['degisim'] or 0) > 0)
    ozet['azalan'] = sum(1 for s in satirlar if (s['degisim'] or 0) < 0)
    ozet['launchli'] = sum(1 for s in satirlar if (s.get('launch_adet') or 0) > 0)
    ozet['mekanizma'] = sum(1 for s in satirlar if (s.get('gereken') or 0) > 0
                            and not s.get('kontrol_disi'))
    ozet['tel'] = sum(1 for s in satirlar if s.get('kontrol_disi'))
    ozet['emir_acilacak'] = sum(1 for s in satirlar if s.get('bildirim_id'))
    son = max((s.get('olculdu') or '' for s in satirlar), default='')
    dosya = next((s.get('plan_dosya') for s in satirlar if s.get('plan_dosya')), '')
    kcfg = _oto_config().get(pf['config']) or {}
    _rd, _ad, _gd = _kp_depolar(pf)
    return jsonify({'satirlar': satirlar, 'ozet': ozet, 'son_olcum': son,
                    'plan_dosya': dosya,
                    'plan_yuklendi': next((s.get('plan_yuklendi') for s in satirlar
                                           if s.get('plan_yuklendi')), ''),
                    'oto': {'etkin': bool(kcfg.get('etkin', True)),
                            'saatler': kcfg.get('saatler') or [],
                            'bildirim_push': kcfg.get('bildirim_push') or [],
                            'bildirim_mail': kcfg.get('bildirim_mail') or []},
                    # Panel bu bilgiyle başlığı, depo açıklamasını ve kaynağa özel
                    # Excel yükleme düğmelerini ayarlar.
                    'plan': {'anahtar': pf['anahtar'], 'ad': pf['ad'],
                             'kod_baslik': pf['kod_baslik'],
                             'ref_depolar': list(_rd), 'alt_depolar': list(_ad),
                             'hayali_seviye': pf['hayali_seviye'],
                             'eksi_dusulen': list(_kp_eksi_depolar(pf)),
                             'opr_net': bool(pf.get('opr_net')),
                             'excel_yukleme': pf['excel_yukleme']}})


@app.route('/api/kaynak_plan/parcalar', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/parcalar', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/parcalar', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/parcalar', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_parcalar(plan):
    """Tek kodun alt parça kırılımı (satır genişletildiğinde)."""
    pf = _kp_profil(plan)
    kod = (request.args.get('kod') or '').strip()
    if not kod:
        return jsonify({'hata': 'kod zorunlu'}), 400
    conn = get_db()
    p = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['parca']} WHERE kaynak_kod=? ORDER BY alt_kod", (kod,)).fetchall()]
    for x in p:
        o = x.get('onceki_stok')
        x['degisim'] = (x['stok_sayilan'] - o) if o is not None else None
    return jsonify({'parcalar': p})


@app.route('/api/kaynak_plan/<int:pid>/not', methods=['PATCH'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/<int:pid>/not', methods=['PATCH'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/<int:pid>/not', methods=['PATCH'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/<int:pid>/not', methods=['PATCH'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_not(pid, plan):
    """Referans notu — hafta boyunca takip için. Yenilemede KORUNUR."""
    pf = _kp_profil(plan)
    data = request.get_json(silent=True) or {}
    metin = (data.get('aciklama') or '').strip()[:500]
    conn = get_db()
    cur = conn.execute(
        f"UPDATE {pf['tablo']} SET aciklama=?, not_guncelleyen=?, "
        "not_guncellendi=datetime('now','localtime') WHERE id=?",
        (metin, g.panel_ku['kullanici_adi'], pid))
    conn.commit()
    if not cur.rowcount:
        return jsonify({'hata': 'Satır bulunamadı'}), 404
    return jsonify({'ok': True, 'aciklama': metin})


def _kaynak_plan_olc(conn, kodlar=None, ufuk=None, pf=None):
    """ERP'den ağaç + stok çekip ölçümü günceller. Notlara DOKUNMAZ.
    Önceki ölçüm onceki_* alanlarına taşınır → değişim görünür."""
    pf = pf or KP_PROFILLER['kaynak']
    kp = _kp_modul()
    _ref_depo, _alt_depo, _gosterilen = _kp_depolar(pf)
    satirlar = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['tablo']} WHERE aktif=1" +
        (" AND kaynak_kod IN (%s)" % ','.join('?' * len(kodlar)) if kodlar else ""),
        kodlar or []).fetchall()]
    if not satirlar:
        return {'olculen': 0}
    for s in satirlar:
        s['plan_parcalar'] = []          # ağaç farkı yalnız yüklemede hesaplanır
    cn = kp.erp_baglan()
    try:
        # HAYALİ (fictitious) alt parçalar profilde istenen derinliğe kadar açılır
        # (üç planda da 3 seviye — kaynak 2026-11-24'e kadar açmıyordu).
        _muaf = tuple(pf.get('kontrol_disi_onek') or ())
        _kodlar = [s['kaynak_kod'] for s in satirlar
                   if not (_muaf and s['kaynak_kod'].startswith(_muaf))]
        if pf['hayali_seviye']:
            agac, agac_iz = kp.urun_agaci_hayali(cn, _kodlar, pf['hayali_seviye'], _muaf)
        else:
            agac, agac_iz = kp.urun_agaci(cn, _kodlar), {}
        alt = sorted({a for lst in agac.values() for a, _, _ in lst})
        stok = kp.stoklar(cn, alt)
        # Referansın KENDİ stoğu da ERP'den (kullanıcı 2026-07-31) — plan
        # dosyasındaki stok sütunu dosyanın çekildiği günün fotoğrafı.
        ref_stok = kp.stoklar(cn, [s['kaynak_kod'] for s in satirlar])
        # İhtiyaç da ERP'den tazelenir (OPR'ler gün içinde değişir)
        _ufuk = _kp_ufuk(ufuk, pf)
        opr = kp.opr_ihtiyaclari(cn, [s['kaynak_kod'] for s in satirlar], _ufuk,
                                 mrp_cfi=bool(pf.get('mrp_cfi')))
    finally:
        try:
            cn.close()
        except Exception:
            pass
    for s in satirlar:
        d = opr.get(s['kaynak_kod'])
        if d is not None:
            s['iht_6h'] = d['ihtiyac']
            s['mrp_cfi'] = d.get('cfi_dusulen') or 0
            s['en_eski_opr'] = d['en_eski'] or ''
            s['opr_sayisi'] = d['opr_sayisi']
            s['gecikmis'] = d['gecikmis']
            # Launch alınmış mı (durum 40/45/50) — kodun yanında rozet
            s['launch_adet'] = d['launch_adet']
            s['launch_sayisi'] = d['launch_sayisi']
            s['launch_ozet'] = d['launch_ozet']
            s['_opr_satirlar'] = d['satirlar']
            s['_opr_kaynakli'] = True
        else:
            s['iht_6h'] = s.get('iht_6h') or 0
            s['en_eski_opr'] = s.get('en_eski_opr') or ''
            s['opr_sayisi'] = s.get('opr_sayisi') or 0
            s['gecikmis'] = s.get('gecikmis') or 0
            s['launch_adet'], s['launch_sayisi'], s['launch_ozet'] = 0, 0, ''
            s['_opr_satirlar'] = []
    _w_depo = _kp_w_depolar(pf)
    kp.hesapla(satirlar, agac, stok, ref_stok, sayilan=_alt_depo,
               gosterilen=tuple(dict.fromkeys(_gosterilen + _w_depo)), iz=agac_iz,
               kisit_disi=_kp_kisit_disi(pf), eksi_dusulen=_kp_eksi_depolar(pf),
               w_sayilan=_w_depo)
    # Ürünün KENDİ stoğu profilin ref_depolar'ından: kaynakta G GI = 01D + MDT
    # (ERP ekranındaki stok), montajda 01W + 01D. GEREKEN bunun üzerinden.
    for s in satirlar:
        d = ref_stok.get(s['kaynak_kod'], {})
        s['stok_ggi'] = sum(d.get(x, 0) for x in _ref_depo)
        s['toplam_stok'] = s['stok_ggi']
        # opr_net: ERP emri stoğu düşerek açmış — stok ikinci kez düşülmez. Yalnız
        # ihtiyaç bu ölçümde OPR'den geldiyse: planlamanın Excel'inden gelen ihtiyaç
        # (kaynak, Excel modu) brüt olabilir — onda stok eskisi gibi düşülür.
        _dus = 0.0 if (pf.get('opr_net') and s.get('_opr_kaynakli')) else s['stok_ggi']
        s['gereken'] = max(0.0, (s.get('iht_6h') or 0) - _dus)
        # W'LU HÂLİ STOKTA = ÜRETİLMİŞ (TK1 tel, kullanıcı 2026-12-08). Ağacında YALNIZ
        # X+'W' olan fason X'te TK1'in tek işi W'lu kodu üretmek: W stoğu (MDT dahil)
        # ihtiyaçtan düşülür; kalan varsa W üretilmeli → üretilebilir 0, kısıtlayan W.
        _p = s.get('parcalar') or []
        if _w_depo and len(_p) == 1 and _p[0].get('w_kodu') and _p[0].get('kapasite') is not None:
            _w_adet = max(0, int(_p[0]['kapasite']))
            _kullanilan = min(_w_adet, s['gereken'])
            s['gereken'] = max(0.0, s['gereken'] - _w_adet)
            s['uretilebilir'] = int(_w_adet - _kullanilan)
            _dus += _kullanilan                    # öncelik puanı da kalan adet üzerinden
        s['kaynatilmali'] = s['gereken'] > 0
        # ÖNCELİK PUANI (2026-09-30): tarih × adet, stokla kapanmayan emirler üzerinden
        s['oncelik_puan'], _acik, s['gecikme_gun'] = kp.oncelik_puani(
            s.get('_opr_satirlar'), _dus, _ufuk)
        # AÇILACAK EMİR: gerekenin launch'la karşılanmayan kısmı — bildirimin ölçütü
        s['emir_gereken'] = max(0.0, s['gereken'] - (s.get('launch_adet') or 0))
        # MALZEME KARARI yalnız YENİ EMİR için (kullanıcı 2026-09-30): launch alınan
        # adedin alt parçaları zaten REP'e çekilmiş — serbest stokta (01D/CF2/…)
        # aranmaz. Eskiden üretilebilir adet GEREKEN'in tamamıyla kıyaslanıyordu;
        # launch'ı alınmış bir ürün, malzemesi REP'te durduğu hâlde 'malzeme yok'
        # görünüyordu. Artık ölçüt emir_gereken = gereken − launch alınan.
        u = s.get('uretilebilir')
        if not s['kaynatilmali']:
            s['karar'] = 'GEREK YOK'
        elif s['emir_gereken'] <= 0:
            s['karar'] = 'LAUNCH VAR'      # ihtiyacın tamamı launch'ta — yeni emir gerekmez
        elif _muaf and s['kaynak_kod'].startswith(_muaf):
            # Tel (93.*): TK1/fason üretimi — alt parçası TK2'nin kısıtı değil.
            s['karar'] = 'KONTROL DISI'
        elif u is None:
            s['karar'] = 'ELLE BAK'
        elif u >= s['emir_gereken']:
            s['karar'] = 'TALIMAT VER'
        elif u > 0:
            s['karar'] = 'KISMI'
        else:
            s['karar'] = 'MALZEME YOK'
    simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
    for s in satirlar:
        eski = conn.execute(f"SELECT uretilebilir, olculdu FROM {pf['tablo']} WHERE kaynak_kod=?",
                            (s['kaynak_kod'],)).fetchone()
        # İlk ölçümde "önceki" yok; sonrakilerde bir öncekini taşı.
        onc_u = eski['uretilebilir'] if eski else None
        onc_t = eski['olculdu'] if eski else ''
        s['_onceki_u'] = onc_u          # bildirim: üretilebilir ARTTI mı?
        s['_onceki_t'] = onc_t          # bayat ölçümle kıyas yapılmaz
        conn.execute(
            f"UPDATE {pf['tablo']} SET uretilebilir=?, kisitlayan=?, kisit_stok=?, parca_sayisi=?, "
            "durum=?, karar=?, eksi_var=?, olculdu=?, onceki_uretilebilir=?, onceki_olculdu=?, "
            "toplam_stok=?, gereken=?, ref_depolar=?, iht_6h=?, en_eski_opr=?, "
            "opr_sayisi=?, gecikmis=?, stok_ggi=?, oncelik_puan=?, gecikme_gun=?, "
            "launch_adet=?, launch_sayisi=?, launch_ozet=?, emir_gereken=?, mrp_cfi=? "
            "WHERE kaynak_kod=?",
            (s.get('uretilebilir'), s.get('kisitlayan', ''),
             next((p['stok_sayilan'] for p in s.get('parcalar', [])
                   if p['kod'] == s.get('kisitlayan')), 0),
             len(s.get('parcalar', [])), s.get('durum', ''), s.get('karar', ''),
             1 if s.get('eksi_var') else 0, simdi, onc_u, onc_t,
             s.get('toplam_stok') or 0, s.get('gereken') or 0,
             ' '.join(f'{d}:{v:g}' for d, v in (s.get('ref_depolar') or {}).items()),
             s.get('iht_6h') or 0, s.get('en_eski_opr') or '', s.get('opr_sayisi') or 0,
             s.get('gecikmis') or 0, s.get('stok_ggi') or 0,
             s.get('oncelik_puan') or 0, s.get('gecikme_gun'),
             s.get('launch_adet') or 0, s.get('launch_sayisi') or 0,
             s.get('launch_ozet') or '', s.get('emir_gereken') or 0, s.get('mrp_cfi') or 0,
             s['kaynak_kod']))
        # parça kırılımı: önceki stoğu koru, satırları tazele
        onceki_stoklar = {r['alt_kod']: r['stok_sayilan'] for r in conn.execute(
            f"SELECT alt_kod, stok_sayilan FROM {pf['parca']} WHERE kaynak_kod=?",
            (s['kaynak_kod'],)).fetchall()}
        conn.execute(f"DELETE FROM {pf['parca']} WHERE kaynak_kod=?", (s['kaynak_kod'],))
        for p in s.get('parcalar', []):
            conn.execute(
                f"INSERT INTO {pf['parca']} (kaynak_kod, alt_kod, birim, um, stok_01d, stok_cf2, "
                "stok_sayilan, kapasite, eksi_bakiye, diger_depolar, onceki_stok, olculdu, "
                "seviye, yol, hayali, muaf) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (s['kaynak_kod'], p['kod'], p['birim'], p['um'],
                 p['depolar'].get('01D', 0), p['depolar'].get('CF2', 0), p['stok_sayilan'],
                 p['kapasite'], 1 if p['eksi_bakiye'] else 0,
                 ' '.join(f'{d}:{v:g}' for d, v in p['depolar'].items()
                          if d not in kp.SAYILAN_DEPOLAR),
                 onceki_stoklar.get(p['kod']), simdi,
                 p.get('seviye') or 1, p.get('yol') or '', 1 if p.get('hayali') else 0,
                 1 if p.get('muaf') else 0))
    # Stok artık bilindiği için sıra ÖNCELİK PUANINA göre yeniden verilir
    # (yalnız liste AS400'den kurulduysa; Excel planında planlamanın sırası kalır).
    _kp_siralari_yenile(conn, pf)
    bildirim = _kp_bildirim_guncelle(conn, satirlar, simdi, pf)
    conn.commit()
    return {'olculen': len(satirlar), 'olculdu': simdi, 'bildirim': bildirim}


@app.route('/api/kaynak_plan/yukle', methods=['POST'])
@panel_gerekli(izin='kaynak-plan')
def kaynak_plan_yukle():
    """Haftalık plan dosyasını içe alır. Body: {yol} (sunucudan okunur) ya da
    multipart 'dosya'. Notlar KORUNUR — aynı kod tekrar gelirse not silinmez.
    Planda olmayan eski kodlar aktif=0 yapılır (geçmiş notlar kaybolmasın)."""
    kp = _kp_modul()
    gecici = None
    try:
        if 'dosya' in request.files:
            f = request.files['dosya']
            if not (f.filename or '').lower().endswith(('.xlsb', '.xlsx')):
                return jsonify({'hata': 'Yalnız .xlsb / .xlsx dosyası'}), 400
            import tempfile
            # Uzantı KORUNMALI: okuyucu buna bakarak seçiliyor (.xlsb→pyxlsb,
            # .xlsx→openpyxl). Sabit .xlsb yazmak yüklenen .xlsx'i yanlış
            # okuyucuya gönderiyordu (2026-07-31).
            _uz = os.path.splitext(f.filename or '')[1].lower() or '.xlsb'
            gecici = os.path.join(tempfile.gettempdir(), f'kaynak_plan_{os.getpid()}{_uz}')
            f.save(gecici)
            yol, gosterim = gecici, f.filename
        else:
            data = request.get_json(silent=True) or {}
            yol = (data.get('yol') or kp.VARSAYILAN_PLAN).strip()
            gosterim = os.path.basename(yol)
            if not os.path.exists(yol):
                return jsonify({'hata': f'Dosya bulunamadı: {yol} — sunucu bu yolu '
                                        f'göremiyorsa dosyayı yükleyin'}), 404
        try:
            satirlar = kp.plan_oku(yol)
        except Exception as e:
            return jsonify({'hata': f'Plan dosyası okunamadı: {e}'}), 400
        if not satirlar:
            return jsonify({'hata': "Dosyada 'Kaynak kodu' sütunu bulunamadı"}), 400

        conn = get_db()
        simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
        gelen = {s['kaynak_kod'] for s in satirlar}
        conn.execute("UPDATE kaynak_plan SET aktif=0")
        for s in satirlar:
            conn.execute(
                "INSERT INTO kaynak_plan (kaynak_kod, sira, urun, acik_launch, gereken, "
                "kontrol6, gun_stok, bakiye, toplam_stok, plan_stok, iht_2h, iht_6h, "
                "plan_dosya, plan_yuklendi, agac_farki, aktif) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'',1) "
                "ON CONFLICT(kaynak_kod) DO UPDATE SET sira=excluded.sira, urun=excluded.urun, "
                "acik_launch=excluded.acik_launch, "
                "gereken=excluded.gereken, kontrol6=excluded.kontrol6, gun_stok=excluded.gun_stok, "
                "bakiye=excluded.bakiye, toplam_stok=excluded.toplam_stok, plan_stok=excluded.plan_stok, "
                "iht_2h=excluded.iht_2h, iht_6h=excluded.iht_6h, plan_dosya=excluded.plan_dosya, "
                "plan_yuklendi=excluded.plan_yuklendi, aktif=1",
                (s['kaynak_kod'], s['sira'], s['urun'], s['acik_launch'],
                 s['gereken'], (None if s.get('kontrol6') is None else int(s['kontrol6'])),
                 s['gun_stok'], s['bakiye'], s['toplam_stok'], s['toplam_stok'],
                 s['iht_2h'], s['iht_6h'],
                 gosterim, simdi))
            # planlamanın elle yazdığı parçalar — ölçümde ağaç farkı için saklanır
            conn.execute("UPDATE kaynak_plan SET agac_farki=? WHERE kaynak_kod=?",
                         ('|'.join(s.get('plan_parcalar') or []), s['kaynak_kod']))
        conn.commit()
        pasif = conn.execute("SELECT COUNT(*) c FROM kaynak_plan WHERE aktif=0").fetchone()['c']
        return jsonify({'ok': True, 'satir': len(satirlar), 'dosya': gosterim,
                        'pasiflenen': pasif,
                        'mesaj': f'{len(satirlar)} kaynak kodu alındı. '
                                 f'Şimdi "Stokları Yenile" ile ERP hesabını çalıştırın.'})
    finally:
        if gecici and os.path.exists(gecici):
            try:
                os.remove(gecici)
            except Exception:
                pass


def _kp_ufuk(deger=None, pf=None):
    """Ufuk günü: istekte verilmişse o, yoksa config, yoksa 42 (6 hafta)."""
    try:
        cfg = _oto_config().get((pf or KP_PROFILLER['kaynak'])['config']) or {}
        return max(1, min(365, int(deger or cfg.get('ufuk_gun') or 42)))
    except (TypeError, ValueError):
        return 42


def _kp_siralari_yenile(conn, pf=None):
    """Sırayı ÖNCELİK PUANINA göre yeniden verir (kullanıcı 2026-09-30).

    Yalnız liste AS400'den kurulmuşsa: planlamanın Excel'i yüklendiyse sıra
    PLANLAMANIN sırasıdır, ona dokunulmaz (panelde sütun başlığına tıklayarak
    yine puana göre dizilebilir). Eşit puanda en eski OPR öne gelir."""
    pf = pf or KP_PROFILLER['kaynak']
    excel = conn.execute(
        f"SELECT COUNT(*) c FROM {pf['tablo']} WHERE aktif=1 "
        "AND COALESCE(plan_dosya,'') NOT LIKE 'AS400%'").fetchone()['c']
    if excel:
        return False
    rows = conn.execute(
        f"SELECT id FROM {pf['tablo']} WHERE aktif=1 ORDER BY COALESCE(oncelik_puan,0) DESC, "
        "CASE WHEN COALESCE(en_eski_opr,'')='' THEN '9999-12-31' ELSE en_eski_opr END, "
        "kaynak_kod").fetchall()
    conn.executemany(f"UPDATE {pf['tablo']} SET sira=? WHERE id=?",
                     [(i, r['id']) for i, r in enumerate(rows, start=1)])
    return True


def _kp_fason_w_ana(kp, cn, opr, ufuk, pf, indirilen, ust_izi, w_stokta=None):
    """TK1 TEL — FASON W KODU ANA KOD OLUR (kullanıcı 2026-12-08).

    "Bazı tellerin altında fason kodu olarak W'lu kod bulunuyor, sadece eksik olarak onu
    gösteriyor … W'lu kod varsa ana kod olarak onu baz alıp ona göre kontrol etmeliyiz."
    ERP'de tel X (ör. 93.00.2770) tip F, rotası 'T' (0 sn) = FASON; TK1'in ürettiği
    X+'W' (93.00.2770W, rota NROPE). X'in tek alt parçası W'lu kod olduğundan liste
    yalnız 'X+W stok yok' diyordu. Kural (opr yerinde değişir):
      · X'in ağacında X+'W' varsa ve W'lu kodun AÇIK EMRİ varsa → W'lu kod plana girer
        (kendi OPR'si + kendi ağacı; ust_kod = X).
      · X'in ağacında YALNIZ W'lu kod varsa X plandan çıkar (TK1'de işi yok).
        Ağaçta başka parça da varsa X kalır (TK1'de montajı var, ör. 93.00.3129).
      · W'lu kodun açık emri yoksa X eskisi gibi kalır — ihtiyaç sessizce kaybolmasın
        (2026-12-08 verisinde 12 kod; 11'inde W stoğu ihtiyacı zaten karşılıyordu).
    Yalnız kodun KENDİSİ + 'W' sayılır: 20.TUB.448W/30 gibi başka W'lu parçalar dokunulmaz.

    W'LU HÂLİ STOKTA → LİSTEYE GİRMEZ (kullanıcı 2026-12-08: "1. kademe alt parçası W'lu
    hâliyse ve o da stokta varsa zaten üretilmiş oluyor, tekrar listeye getirmenin anlamı
    yok"). W'lu kodun emri yoksa ve ağaçta yalnız o varsa, W stoğu (_kp_w_depolar: alt
    depolar + CF + MDT; 01W kayıp depo hariç) X'in ihtiyacını karşılıyorsa X plana alınmaz
    → w_stokta[X] = W stoğu. Karşılamıyorsa X kalır; ölçümde W stoğu ihtiyacından düşülür.
    W'lu kodun KENDİ emri varsa o emir ERP'de stok düşülerek açılmış (opr_net) — dokunulmaz."""
    agac = kp.urun_agaci(cn, sorted(opr))
    adaylar = {}                                   # X → (X+W, ağaçta yalnız o mu, birim)
    for k in sorted(opr):
        alt = agac.get(k) or []
        wk = k.upper() + 'W'
        for a in alt:
            if str(a[0]).strip().upper() == wk:
                adaylar[k] = (wk, len(alt) == 1, float(a[1] or 0))
                break
    if not adaylar:
        return
    yeni = sorted({v[0] for v in adaylar.values()} - set(opr))
    if yeni:
        opr.update(kp.opr_ihtiyaclari(cn, yeni, ufuk, mrp_cfi=bool(pf.get('mrp_cfi'))))
    # Emri olmayan tek-W'lu X'ler için W stoğu
    _w_depo, _eksi = _kp_w_depolar(pf), _kp_eksi_depolar(pf)
    _bak = sorted({wk for k, (wk, yalniz, _b) in adaylar.items() if yalniz and wk not in opr})
    w_stok = kp.stoklar(cn, _bak) if (_bak and _w_depo and w_stokta is not None) else {}
    for k, (wk, yalniz, birim) in adaylar.items():
        if wk not in opr:
            # W'nun emri yok → X eskisi gibi; ama W stoğu ihtiyacı karşılıyorsa listeye girmez
            if yalniz and _w_depo and w_stokta is not None and birim > 0:
                adet = kp.eldeki_stok(w_stok.get(wk) or {}, _w_depo, _eksi)
                if adet > 0 and adet / birim >= (opr[k].get('ihtiyac') or 0):
                    w_stokta[k] = adet
                    opr.pop(k, None)
            continue
        ust_izi.setdefault(wk, []).append(k)
        if yalniz:
            indirilen[k] = wk
            opr.pop(k, None)


def _kaynak_plan_erpden_kur(conn, ufuk=None, pf=None):
    """Listeyi TAMAMEN ERP'den kurar; (sonuc, hata, http_kodu) döner.

    Panel düğmesi VE 07:00/13:00 otomatik koşusu aynı çekirdeği kullanır.
    conn: çağıranın bağlantısı (istekte get_db, thread'de db_connect)."""
    pf = pf or KP_PROFILLER['kaynak']
    ufuk = _kp_ufuk(ufuk, pf)
    kp = _kp_modul()
    _ref_depo, _alt_depo, _gosterilen = _kp_depolar(pf)
    # KOD KÜMESİ profilden: o bölümün (ve varsa tesisin) Forge'daki referansları.
    _sql = ("SELECT referans_kodu FROM referans_listesi "
            "WHERE COALESCE(bolum,'kaynak')=? AND COALESCE(referans_kodu,'')<>''")
    _par = [pf['bolum']]
    if pf['lokasyon']:
        _sql += " AND COALESCE(lokasyon,'TK2')=?"
        _par.append(pf['lokasyon'])
    kodlar = {r['referans_kodu'].strip() for r in conn.execute(_sql, _par).fetchall()}
    if pf.get('kod_normalize'):
        # TK1 tel: Forge adı proses adımlı — ERP koduna indir (bkz. KP_PROFILLER['tk1tel'])
        kodlar = {_kp_kod_normalize(k) for k in kodlar} - {''}
    _ref_kodlar = set(kodlar)
    if pf['eski_kodlar']:
        # Kaynakta planlamanın Excel'inden gelmiş kodlar listede kalır.
        kodlar |= {r['kaynak_kod'] for r in conn.execute(
            f"SELECT kaynak_kod FROM {pf['tablo']}").fetchall()}
    _haric = tuple(pf.get('haric_onek') or ())
    kodlar = sorted(k for k in kodlar if k and not (_haric and k.startswith(_haric)))
    if not kodlar:
        return None, (f"Sistemde {pf['bolum']} referansı yok — önce referans "
                      f"listesini kurun"), 400
    try:
        cn = kp.erp_baglan()
    except Exception as e:
        return None, f'AS400 bağlantısı kurulamadı: {e}', 424
    indirilen, ust_izi, w_stokta = {}, {}, {}
    try:
        if pf.get('ust_kod_indir'):
            # Referans listesinde OLMAYAN (eski plandan kalmış) kodların ağacına bak:
            # tek alt parçası kaynaklı kodsa (…W) plana o girer. Böyle bir üst kod
            # kaynakta üretilmez; aynı işi iki satır olarak gösteriyor ve W'li kodun
            # yerine görünüyordu.
            _ref_disi = [k for k in kodlar if k not in _ref_kodlar]
            _agac = kp.urun_agaci(cn, _ref_disi) if _ref_disi else {}
            _kume = set(kodlar)
            for k in _ref_disi:
                alt = _agac.get(k) or []
                if len(alt) == 1 and _KAYNAKLI_KOD.search(alt[0][0]) and not _KAYNAKLI_KOD.search(k):
                    _kume.discard(k)
                    _kume.add(alt[0][0])
                    indirilen[k] = alt[0][0]
                    ust_izi.setdefault(alt[0][0], []).append(k)
            kodlar = sorted(_kume)
        if pf.get('hammadde_onek'):
            # DÖKÜM KODUNA İN (metal): Forge referansı → enjeksiyonda basılan kod.
            # ERP kodları büyük harf; Forge'da '10.130.3914w' gibi küçük harfle
            # girilmiş referans ERP'de bulunmuyordu.
            _esle = kp.dokum_kodlari(cn, [k.upper() for k in kodlar], pf['hammadde_onek'])
            _kume = set()
            for k in kodlar:
                dk = _esle.get(k.upper()) or []
                if not dk:
                    _kume.add(k)          # hammaddeye inilemedi — olduğu gibi kalır (ağaç yok → ELLE BAK)
                    continue
                _kume.update(dk)
                if dk != [k.upper()]:
                    indirilen[k] = ', '.join(dk)
                    for x in dk:
                        ust_izi.setdefault(x, []).append(k)
            kodlar = sorted(_kume)
        opr = kp.opr_ihtiyaclari(cn, kodlar, ufuk, mrp_cfi=bool(pf.get('mrp_cfi')))
        if pf.get('fason_w_ana') and opr:
            _kp_fason_w_ana(kp, cn, opr, ufuk, pf, indirilen, ust_izi, w_stokta)
        # Stok burada da okunur: öncelik puanı "stokla kapanmayan adet" üzerinden
        # hesaplanıyor, stoksuz puanla kurulan sıra ilk yenilemeye kadar yanlış olurdu.
        ref_stok = kp.stoklar(cn, sorted(opr)) if opr else {}
        # TÜM KODLAR (metal panosu, 2026-10-01): OPR'si olmayan kod da stok üretimi
        # için seçilebilsin — kod kümesi ve stoğu saklanır.
        tum_stok = kp.stoklar(cn, kodlar) if pf.get('makineler') else {}
    finally:
        try:
            cn.close()
        except Exception:
            pass
    simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
    for kod, d in opr.items():
        st = ref_stok.get(kod, {})
        d['_ggi'] = sum(st.get(x, 0) for x in _ref_depo)
        # opr_net: emir stoğu düşerek açılmış — stok ikinci kez düşülmez (bkz. metal profili)
        _dus = 0.0 if pf.get('opr_net') else d['_ggi']
        d['_puan'], _acik, d['_gun'] = kp.oncelik_puani(d['satirlar'], _dus, ufuk)
        d['_gereken'] = max(0.0, d['ihtiyac'] - _dus)
        d['_emir'] = max(0.0, d['_gereken'] - d['launch_adet'])
    # ÖNCELİK: puan (tarih × adet) yüksek olan önce; eşitlikte en eski OPR.
    sirali = sorted(opr.items(), key=lambda kv: (-kv[1]['_puan'],
                                                 kv[1]['en_eski'] or '9999-12-31', kv[0]))
    conn.execute(f"UPDATE {pf['tablo']} SET aktif=0")
    for i, (kod, d) in enumerate(sirali, start=1):
        conn.execute(
            f"INSERT INTO {pf['tablo']} (kaynak_kod, sira, urun, iht_6h, acik_launch, gereken, "
            "en_eski_opr, opr_sayisi, gecikmis, plan_dosya, plan_yuklendi, agac_farki, aktif, "
            "stok_ggi, oncelik_puan, gecikme_gun, launch_adet, launch_sayisi, launch_ozet, "
            "emir_gereken, ust_kod, mrp_cfi) "
            "VALUES (?,?,'',?,0,?,?,?,?,'AS400 (OPR)',?,'',1,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(kaynak_kod) DO UPDATE SET sira=excluded.sira, "
            "iht_6h=excluded.iht_6h, gereken=excluded.gereken, "
            "en_eski_opr=excluded.en_eski_opr, opr_sayisi=excluded.opr_sayisi, "
            "gecikmis=excluded.gecikmis, plan_dosya=excluded.plan_dosya, "
            "plan_yuklendi=excluded.plan_yuklendi, aktif=1, stok_ggi=excluded.stok_ggi, "
            "oncelik_puan=excluded.oncelik_puan, gecikme_gun=excluded.gecikme_gun, "
            "launch_adet=excluded.launch_adet, launch_sayisi=excluded.launch_sayisi, "
            "launch_ozet=excluded.launch_ozet, emir_gereken=excluded.emir_gereken, "
            "ust_kod=excluded.ust_kod, mrp_cfi=excluded.mrp_cfi",
            (kod, i, d['ihtiyac'], d['_gereken'], d['en_eski'] or '',
             d['opr_sayisi'], d['gecikmis'], simdi,
             d['_ggi'], d['_puan'], d['_gun'], d['launch_adet'], d['launch_sayisi'],
             d['launch_ozet'], d['_emir'], ', '.join(sorted(set(ust_izi.get(kod, [])))),
             d.get('cfi_dusulen') or 0))
    if pf.get('makineler'):
        conn.execute("DELETE FROM kp_kod_kumesi WHERE plan=?", (pf['anahtar'],))
        conn.executemany(
            "INSERT INTO kp_kod_kumesi (plan, kod, ust_kod, stok_ggi, depolar, guncellendi) "
            "VALUES (?,?,?,?,?,?)",
            [(pf['anahtar'], k, ', '.join(sorted(set(ust_izi.get(k, [])))),
              sum((tum_stok.get(k) or {}).get(x, 0) for x in _ref_depo),
              ' '.join(f'{dp}:{v:g}' for dp, v in (tum_stok.get(k) or {}).items() if v), simdi)
             for k in kodlar])
    # PLANDAN ÇIKAN KODUN AÇIK OLAYI KAPANIR (kullanıcı 2026-10-21, 10.300.1845): Ana
    # Veri'de bölümü kaldırılan kod listeden düşüp aktif=0 oluyor, ama 'emir açılacaklar'
    # olayı açık kalıp panelde görünmeye devam ediyordu — _kp_bildirim_guncelle yalnız
    # AKTİF satırları dolaşır. Liste boş kurulduysa (ERP'den hiç OPR gelmediyse) dokunma:
    # geçici bir okuma sorunu bütün olayları kapatmasın.
    if sirali:
        conn.execute(
            f"UPDATE {pf['bildirim']} SET durum='kapandi', kapanma_ts=?, kapatan='sistem', "
            "kapanma_sebebi='plandan_cikti' WHERE durum='acik' AND kaynak_kod NOT IN "
            f"(SELECT kaynak_kod FROM {pf['tablo']} WHERE aktif=1)", (simdi,))
    conn.commit()
    if indirilen:
        print(f"[{pf['anahtar'].upper()}-PLAN] üst kod → plana giren alt kod: "
              + ', '.join(f'{u}→{a}' for u, a in sorted(indirilen.items())))
    if w_stokta:
        print(f"[{pf['anahtar'].upper()}-PLAN] W'lu hâli stokta, listeye alınmadı: "
              + ', '.join(f'{u} ({a:g})' for u, a in sorted(w_stokta.items())))
    return {'satir': len(sirali), 'ufuk_gun': ufuk, 'taranan_kod': len(kodlar),
            'indirilen': indirilen, 'w_stokta': w_stokta,
            'launchli': sum(1 for _, d in sirali if d['launch_adet'] > 0)}, None, 200


@app.route('/api/kaynak_plan/erpden_kur', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/erpden_kur', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/erpden_kur', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/erpden_kur', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_erpden_kur(plan):
    """Listeyi TAMAMEN ERP'den kurar — plan dosyasına gerek yok (2026-07-31).

    Kullanıcı: "plan için bu exceli planlama biriminden hiç beklemeyelim."
    Kod kümesi : sistemdeki kaynak referansları (referans_listesi bolum='kaynak')
                 + daha önce listeye girmiş kodlar (Excel'den gelmiş olabilir)
    İhtiyaç    : XPRO90 açık OPR'lerin ufuk içindeki KALAN toplamı
    Öncelik    : ÖNCELİK PUANI = stokla kapanmayan adet × gün ağırlığı (2026-09-30;
                 eskiden yalnız en eski OPR tarihiydi — 2 adetlik eski kalıntı,
                 300 adetlik güncel işin önüne geçiyordu)
    Stok       : G GI = 01D + MDT
    Notlar KORUNUR; ihtiyacı kalmayan kodlar aktif=0 olur (not kaybolmasın).
    Body: {ufuk_gun: 42}"""
    pf = _kp_profil(plan)
    data = request.get_json(silent=True) or {}
    sonuc, hata, kod = _kaynak_plan_erpden_kur(get_db(), data.get('ufuk_gun'), pf)
    if hata:
        return jsonify({'hata': hata}), kod
    return jsonify({'ok': True, **sonuc,
                    'mesaj': f'{sonuc["satir"]} referansın açık üretim emri var '
                             f'({sonuc["ufuk_gun"]} günlük ufuk), {sonuc["launchli"]} tanesinde '
                             f'launch alınmış. Sıralama öncelik puanına göre (tarih × adet). '
                             + (f'{len(sonuc["w_stokta"])} tel W\'lu hâli stokta (üretilmiş) '
                                f'olduğu için listeye alınmadı. ' if sonuc.get('w_stokta') else '')
                             + 'Şimdi "Stokları Yenile" ile malzeme kontrolünü çalıştırın.'})


@app.route('/api/kaynak_plan/oprler', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/oprler', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/oprler', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/oprler', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_oprler(plan):
    """Tek kodun açık üretim emirleri (satır genişletildiğinde gösterilir)."""
    pf = _kp_profil(plan)
    kod = (request.args.get('kod') or '').strip()
    if not kod:
        return jsonify({'hata': 'kod zorunlu'}), 400
    kp = _kp_modul()
    try:
        cn = kp.erp_baglan()
    except Exception as e:
        return jsonify({'hata': f'AS400 bağlantısı kurulamadı: {e}'}), 424
    try:
        d = kp.opr_ihtiyaclari(cn, [kod], mrp_cfi=bool(pf.get('mrp_cfi'))).get(kod) or {'satirlar': [], 'ihtiyac': 0}
    finally:
        try:
            cn.close()
        except Exception:
            pass
    return jsonify({'kod': kod, **d})


@app.route('/api/kaynak_plan/yenile', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/yenile', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/yenile', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/yenile', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_yenile(plan):
    """ERP'den ağaç + stokları tazeler. Notlar ve plan satırları korunur."""
    pf = _kp_profil(plan)
    data = request.get_json(silent=True) or {}
    kodlar = data.get('kodlar') or None
    try:
        sonuc = _kaynak_plan_olc(get_db(), kodlar, None, pf)
    except Exception as e:
        return jsonify({'hata': f'ERP ölçümü başarısız: {e}'}), 424
    return jsonify({'ok': True, **sonuc})


KP_MALZEME_ETIKET = {'TALIMAT VER': 'Tam', 'KISMI': 'Kısmi', 'MALZEME YOK': 'Yok',
                     'LAUNCH VAR': "Launch'ta (rezerve)",
                     'KONTROL DISI': 'Kontrol dışı (tel — TK1/fason)',
                     'ELLE BAK': 'Bilinmiyor', 'GEREK YOK': '—'}


def _kp_excel(satirlar, sayfa_adi='Kaynak Planı', kod_baslik='Kaynak kodu'):
    """Verilen satırları VERİLDİĞİ SIRAYLA xlsx'e yazar; BytesIO döner.
    Panel indirmesi ve bildirim maili aynı biçimi kullanır."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    from openpyxl.utils import get_column_letter
    import io
    wb = Workbook()
    ws = wb.active
    ws.title = str(sayfa_adi)[:31]
    basliklar = ['#', 'Öncelik puanı', 'En eski OPR', 'Gecikme (gün)', kod_baslik,
                 'İhtiyaç (OPR)', 'Stok (G GI)', 'Gereken', 'Launch alınan', 'Launch durumu',
                 'Emir açılacak', 'Üretilebilir', 'Değişim', 'Malzeme', 'Kısıtlayan parça',
                 'Kısıt stoğu', 'Teslimi geçmiş adet', 'Not', 'Son ölçüm']
    ws.append(basliklar)
    _bf, _bd = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='6D28D9')
    for h in ws[1]:
        h.font, h.fill = _bf, _bd
        h.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
    zemin = {'TALIMAT VER': 'DCFCE7', 'KISMI': 'FEF9C3', 'MALZEME YOK': 'FEE2E2'}
    for i, s in enumerate(satirlar, start=1):
        ws.append([i, round(s.get('oncelik_puan') or 0), s.get('en_eski_opr') or '',
                   s.get('gecikme_gun'), s.get('kaynak_kod'),
                   s.get('iht_6h') or 0, s.get('stok_ggi') or 0, s.get('gereken') or 0,
                   s.get('launch_adet') or 0, s.get('launch_ozet') or '',
                   s.get('emir_gereken') or 0, s.get('uretilebilir'), s.get('degisim'),
                   KP_MALZEME_ETIKET.get(s.get('karar') or '', s.get('karar') or ''),
                   s.get('kisitlayan') or '', s.get('kisit_stok') or 0,
                   s.get('gecikmis') or 0, s.get('aciklama') or '', s.get('olculdu') or ''])
        renk = zemin.get(s.get('karar')) if (s.get('gereken') or 0) > 0 else None
        if renk:
            for c in ws[ws.max_row]:
                c.fill = PatternFill('solid', fgColor=renk)
    for i, b in enumerate(basliklar, start=1):
        harf = get_column_letter(i)
        en = max([len(str(b))] + [len(str(c.value or '')) for c in ws[harf]][:400])
        ws.column_dimensions[harf].width = min(max(en + 3, 9), 44)
    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


@app.route('/api/kaynak_plan/excel', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/excel', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/excel', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/excel', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_excel(plan):
    """Ekrandaki listeyi (aynı süzgeç + aynı sıra) Excel olarak indirir.
    ?filtre=aksiyon&ara=&sirala=oncelik_puan&yon=-1"""
    pf = _kp_profil(plan)
    satirlar = _kp_filtrele(_kp_satirlar(get_db(), pf),
                            request.args.get('filtre') or 'hepsi', request.args.get('ara') or '')
    try:
        yon = -1 if int(request.args.get('yon') or 1) < 0 else 1
    except (TypeError, ValueError):
        yon = 1
    # 'Öne çıkanlar'dan gelen ürün süzgeci: ekranda ne görünüyorsa o insin
    _kodlar = {k.strip() for k in (request.args.get('kodlar') or '').split(',') if k.strip()}
    if _kodlar:
        satirlar = [s for s in satirlar if s['kaynak_kod'] in _kodlar]
    satirlar = _kp_sirala(satirlar, request.args.get('sirala') or 'sira', yon)
    ad = f"{pf['anahtar']}_plani_{datetime.now():%Y%m%d_%H%M}.xlsx"
    return send_file(_kp_excel(satirlar, pf['ad'], pf['kod_baslik']),
                     as_attachment=True, download_name=ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ── KAYNAK PLANI BİLDİRİMLERİ (kullanıcı 2026-09-30) ────────────────────
# "Değişim kısmında artış olan referanslar için bildirim alıp üretim için emir
#  oluşturmam gerekiyor." OLAY = malzemesi gelen (üretilebilir ARTMIŞ) ve hâlâ
# emir açılması gereken (gereken − launch alınan > 0) referans.
#   · Olay panelde "Emir açılacaklar" listesinde BEKLER — push/mail kaçsa da kaybolmaz.
#   · ERP'de launch görülünce (durum 40) ya da ihtiyaç/malzeme kalmayınca KENDİ kapanır.
#   · "Emir açtım" ile elle de kapatılır.
KP_KIYAS_SAAT = 96        # önceki ölçüm bundan eskiyse 'artış' kıyası yapılmaz


def _kp_olcum_taze(onceki_ts, simdi_ts):
    """Önceki ölçüm kıyas için yeterince yeni mi?

    Günde iki koşuda aralık en çok ~18 saat. Sunucu günlerce kapalı kaldıysa
    ya da özellik ilk kez devreye giriyorsa 'önceki' değer BAYATTIR: aradaki
    fark bir günün değil haftaların birikimidir ve onlarca sahte 'malzeme geldi'
    bildirimi üretir (ilk denemede 22 olay açıldı). O koşu yalnızca yeni baz
    ölçüm olur; bildirim bir sonrakinden itibaren başlar."""
    try:
        a = datetime.strptime(str(onceki_ts)[:16], '%Y-%m-%d %H:%M')
        b = datetime.strptime(str(simdi_ts)[:16], '%Y-%m-%d %H:%M')
    except (TypeError, ValueError):
        return True          # damga yok/okunamadı: kıyası engelleme
    return (b - a).total_seconds() <= KP_KIYAS_SAAT * 3600


def _kp_bildirim_guncelle(conn, satirlar, simdi, pf=None):
    """Ölçüm sonrası olayları açar/günceller/kapatır. {'acilan','guncellenen','kapanan'}."""
    pf = pf or KP_PROFILLER['kaynak']
    sayac = {'acilan': 0, 'guncellenen': 0, 'kapanan': 0, 'tazelenen': 0}
    for s in satirlar:
        kod = s['kaynak_kod']
        u, onc = s.get('uretilebilir'), s.get('_onceki_u')
        emir = s.get('emir_gereken') or 0
        launch = s.get('launch_adet') or 0
        acik = conn.execute(
            f"SELECT * FROM {pf['bildirim']} WHERE kaynak_kod=? AND durum='acik' "
            "ORDER BY id DESC LIMIT 1", (kod,)).fetchone()
        if acik:
            sebep = None
            if emir <= 0:
                sebep = ('launch_alindi' if launch > (acik['launch_adet'] or 0)
                         else 'ihtiyac_kalmadi')
            elif not u:
                sebep = 'malzeme_kalmadi'
            if sebep:
                conn.execute(
                    f"UPDATE {pf['bildirim']} SET durum='kapandi', kapanma_ts=?, "
                    "kapatan='sistem', kapanma_sebebi=? WHERE id=?", (simdi, sebep, acik['id']))
                sayac['kapanan'] += 1
                acik = None
        taze = _kp_olcum_taze(s.get('_onceki_t'), simdi)
        artis = (u - onc) if (taze and u is not None and onc is not None) else 0
        if acik and not (emir > 0 and (u or 0) > 0 and artis > 0):
            # AÇIK KAYIT TAZELENİR (kullanıcı 2026-10-13, 94.LTK.50: kart 10.08'deki '0 → 63'ü
            # gösteriyordu; malzeme 7'ye düşmüş, launch bitmiş, en eski OPR değişmişti). Kayıt
            # yalnız emir/launch açılınca ya da malzeme SIFIRA inince kapanıyor — arada her
            # ölçümün güncel değeri yazılır. Yeniden DUYURULMAZ (bildirildi_ts'e dokunulmaz);
            # 'onceki_uretilebilir' malzeme gelmeden önceki değer olarak kalır.
            conn.execute(
                f"UPDATE {pf['bildirim']} SET guncelleme_ts=?, uretilebilir=?, artis=?, gereken=?, "
                "emir_gereken=?, launch_adet=?, oncelik_puan=?, en_eski_opr=? WHERE id=?",
                (simdi, u, (u or 0) - (acik['onceki_uretilebilir'] or 0), s.get('gereken') or 0, emir,
                 launch, s.get('oncelik_puan') or 0, s.get('en_eski_opr') or '', acik['id']))
            sayac['tazelenen'] += 1
        if emir > 0 and (u or 0) > 0 and artis > 0:
            if acik:
                # Aynı referans yeniden arttı: satırı tazele ve YENİDEN duyur.
                conn.execute(
                    f"UPDATE {pf['bildirim']} SET guncelleme_ts=?, onceki_uretilebilir=?, "
                    "uretilebilir=?, artis=?, gereken=?, emir_gereken=?, launch_adet=?, "
                    "oncelik_puan=?, en_eski_opr=?, bildirildi_ts=NULL WHERE id=?",
                    (simdi, onc, u, artis, s.get('gereken') or 0, emir, launch,
                     s.get('oncelik_puan') or 0, s.get('en_eski_opr') or '', acik['id']))
                sayac['guncellenen'] += 1
            else:
                conn.execute(
                    f"INSERT INTO {pf['bildirim']} (olusturma_ts, kaynak_kod, tur, "
                    "onceki_uretilebilir, uretilebilir, artis, gereken, emir_gereken, launch_adet, "
                    "oncelik_puan, en_eski_opr, durum) VALUES (?,?,'malzeme_geldi',?,?,?,?,?,?,?,?,'acik')",
                    (simdi, kod, onc, u, artis, s.get('gereken') or 0, emir, launch,
                     s.get('oncelik_puan') or 0, s.get('en_eski_opr') or ''))
                sayac['acilan'] += 1
    return sayac


def _kp_bildirim_mail(conn, olaylar, alicilar, pf=None):
    """Olay listesini mail atar (Excel ekli). (basarili, aciklama) döner."""
    pf = pf or KP_PROFILLER['kaynak']
    try:
        import tempfile
        import mail_raporu as _mr
        cfg = _mr.config_yukle()
        if not cfg or not cfg.get('etkin'):
            return False, 'mail yapılandırılmamış'
        if not _mr.host_uygun(cfg):
            return False, 'bu makine gönderim için yetkili değil (sadece_host)'
        konu = f"Cofle Forge — {pf['ad']}: {len(olaylar)} referans için emir açılabilir"
        satir_txt = '\n'.join(
            f"  {o['kaynak_kod']:<22} üretilebilir {o['onceki_uretilebilir']} → {o['uretilebilir']} "
            f"(+{o['artis']}) · emir açılacak {o['emir_gereken']:g} · en eski OPR {o['en_eski_opr'] or '—'}"
            for o in olaylar)
        govde = ('Malzemesi gelen ve üretim emri açılması gereken referanslar:\n\n' + satir_txt +
                 '\n\nListe öncelik puanına göre sıralıdır. Emir açıldığında (launch) satır '
                 'kendiliğinden kapanır.\nPanel: https://coflemanage.online/dashboard')
        html = ('<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px">'
                '<p><b>Malzemesi gelen ve üretim emri açılması gereken referanslar</b></p>'
                '<table cellpadding="6" cellspacing="0" style="border-collapse:collapse;font-size:13px">'
                '<tr style="background:#6D28D9;color:#fff"><th align="left">Kod</th>'
                '<th>Üretilebilir</th><th>Artış</th><th>Emir açılacak</th><th>Launch alınan</th>'
                '<th>En eski OPR</th></tr>' +
                ''.join(
                    f'<tr style="border-bottom:1px solid #e5e7eb"><td><b>{o["kaynak_kod"]}</b></td>'
                    f'<td align="right">{o["onceki_uretilebilir"]} → {o["uretilebilir"]}</td>'
                    f'<td align="right" style="color:#15803d"><b>+{o["artis"]}</b></td>'
                    f'<td align="right">{o["emir_gereken"]:g}</td>'
                    f'<td align="right">{(o["launch_adet"] or 0):g}</td>'
                    f'<td>{o["en_eski_opr"] or "—"}</td></tr>' for o in olaylar) +
                '</table><p style="color:#6b7280;font-size:12px">Liste öncelik puanına göre '
                'sıralıdır. Emir açıldığında (launch) satır kendiliğinden kapanır.</p></div>')
        kodlar = {o['kaynak_kod'] for o in olaylar}
        ek = _kp_sirala([s for s in _kp_satirlar(conn, pf) if s['kaynak_kod'] in kodlar],
                        'oncelik_puan', -1)
        yol = os.path.join(tempfile.gettempdir(),
                           f"{pf['anahtar']}_plani_emir_{datetime.now():%Y%m%d_%H%M}.xlsx")
        with open(yol, 'wb') as f:
            f.write(_kp_excel(ek, pf['ad'], pf['kod_baslik']).getvalue())
        try:
            if _mr.yontem_al(cfg) == 'outlook':
                _mr._outlook_gonder(alicilar, konu, govde, yol, html)
            else:
                _mr._smtp_gonder(cfg, alicilar, konu, govde, yol, html)
        finally:
            try:
                os.remove(yol)
            except OSError:
                pass
        return True, ', '.join(alicilar)
    except Exception as e:
        return False, f'{type(e).__name__}: {e}'


def _kp_bildirim_gonder(conn, cfg=None, pf=None):
    """Henüz DUYURULMAMIŞ açık olayları push + mail ile duyurur.

    Hiçbir kanal tanımlı değilse olaylar 'duyurulmadı' kalır ve panelde bekler —
    alıcı sonradan eklenince ilk koşuda gider."""
    pf = pf or KP_PROFILLER['kaynak']
    cfg = cfg if cfg is not None else (_oto_config().get(pf['config']) or {})
    olaylar = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['bildirim']} WHERE durum='acik' AND bildirildi_ts IS NULL "
        "ORDER BY COALESCE(oncelik_puan,0) DESC, id").fetchall()]
    sonuc = {'olay': len(olaylar), 'push': 0, 'mail': ''}
    if not olaylar:
        return sonuc
    push_adlar = [str(a).strip() for a in (cfg.get('bildirim_push') or []) if str(a).strip()]
    mail_adres = [str(a).strip() for a in (cfg.get('bildirim_mail') or []) if '@' in str(a)]
    gitti = False
    if push_adlar:
        ilk = ', '.join(f"{o['kaynak_kod']} (+{o['artis']})" for o in olaylar[:5])
        try:
            _push_gonder_async(
                push_adlar, f"🔥 {pf['ad']}: {len(olaylar)} referans için emir açılabilir",
                ilk + (f' … +{len(olaylar) - 5} referans' if len(olaylar) > 5 else ''),
                '/dashboard')
            sonuc['push'] = len(push_adlar)
            gitti = True
        except Exception as e:
            print(f"[{pf['anahtar'].upper()}-PLAN] push atlandı: {e}")
    if mail_adres:
        ok, aciklama = _kp_bildirim_mail(conn, olaylar, mail_adres, pf)
        sonuc['mail'] = aciklama
        gitti = gitti or ok
        if not ok:
            print(f"[{pf['anahtar'].upper()}-PLAN] mail gönderilemedi: {aciklama}")
    if gitti:
        simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
        conn.executemany(f"UPDATE {pf['bildirim']} SET bildirildi_ts=? WHERE id=?",
                         [(simdi, o['id']) for o in olaylar])
        conn.commit()
    return sonuc


def _kaynak_plan_oto_calistir(conn, bildir=True, pf=None):
    """Tam tur: AS400'den kur → stok/malzeme ölç → olayları güncelle → duyur."""
    pf = pf or KP_PROFILLER['kaynak']
    cfg = _oto_config().get(pf['config']) or {}
    ufuk = _kp_ufuk(cfg.get('ufuk_gun'), pf)
    kur, hata, _http = _kaynak_plan_erpden_kur(conn, ufuk, pf)
    if hata:
        raise RuntimeError(hata)
    olc = _kaynak_plan_olc(conn, None, ufuk, pf)
    gonderim = (_kp_bildirim_gonder(conn, cfg, pf) if bildir
                else {'olay': 0, 'push': 0, 'mail': ''})
    return {'satir': kur['satir'], 'olculen': olc.get('olculen', 0),
            'olculdu': olc.get('olculdu', ''), 'bildirim': olc.get('bildirim', {}),
            'gonderim': gonderim}


def _kp_oto_job(plan):
    """Zamanlanmış tam tur (kur + ölç + duyur). Saatler oto_config.<plan>.saatler;
    değişiklik restart ister (zamanlayıcı saatleri açılışta okur), etkin/alıcılar
    her koşuda taze okunur."""
    pf = _kp_profil(plan)
    etiket = f"[{pf['anahtar'].upper()}-PLAN]"
    cfg = _oto_config().get(pf['config']) or {}
    if not cfg.get('etkin', True):
        print(f'{etiket} otomatik yenileme kapalı (oto_config) — atlandı')
        return
    conn = db_connect()
    try:
        o = _kaynak_plan_oto_calistir(conn, True, pf)
        bl = o.get('bildirim') or {}
        print(f"{etiket} oto yenileme: {o['satir']} referans, {o['olculen']} ölçüldü · "
              f"olay +{bl.get('acilan', 0)} ~{bl.get('guncellenen', 0)} -{bl.get('kapanan', 0)} · "
              f"duyurulan {o['gonderim'].get('olay', 0)}")
    except Exception as e:
        print(f'{etiket} oto yenileme HATASI: {e}')
    finally:
        conn.close()


def kaynak_plan_oto_job():
    """07:00 ve 13:00 — kaynak planını AS400'den yeniler, artışları duyurur."""
    _kp_oto_job('kaynak')


def montaj_plan_oto_job():
    """07:05 ve 13:05 — TK2 montaj planı (kaynak turundan 5 dk sonra: iki tur
    aynı anda AS400'e yüklenmesin; montaj turu ~1 dakika sürer)."""
    _kp_oto_job('montaj')


def metal_plan_oto_job():
    """07:10 ve 13:10 — TK2 metal enjeksiyon planı (montaj turundan 5 dk sonra)."""
    _kp_oto_job('metal')


def tk1tel_plan_oto_job():
    """07:20 ve 13:20 — TK1 tel üretimi eksik kontrolü (TK2 tel planından 5 dk sonra)."""
    _kp_oto_job('tk1tel')


# ── SATIŞ PLANI ARŞİVİ (kullanıcı 2026-10-05) — ayrıntı: satis_plani.py ──────────
# XWPVF0 yalnız biri 10-05-03-06'yı F6'layınca tazelenir; saat bilinmediği için gün
# içinde 30 dk'da bir bakılır, içerik değişmediyse hiçbir şey yazılmaz (tek SELECT).
SATIS_PLANI_SAAT = (6, 20)      # bu saatler arasında bakılır


def satis_plani_job():
    if not (SATIS_PLANI_SAAT[0] <= datetime.now().hour < SATIS_PLANI_SAAT[1]):
        return
    import satis_plani as SP
    SP.cek_kayitli(db_connect, kullanici='otomatik')      # sonuç/hata panelde 'Son deneme'


# ── ÖNE ÇIKANLAR: darboğaz parçalar + otomatik notlar (kullanıcı 2026-09-30) ──
# "Hangi referansın kaç adet ürünü kilitlediğini görmek çok mantıklı; bu ürünün
#  tedariğini tamamlayıp önemli bir şey yapılmış olur. Bu gibi önemli notları
#  dashboardda plan sayfasında görebilmeliyim."
# Satır satır bakınca görünmeyen soru: TEK bir parçayı getirmek kaç ürünü açar?
def _kp_sayi(x):
    """Not metni için sayı: 3148.3 → '3.148,3' · 1200 → '1.200' (TR biçimi)."""
    s = f'{x:,.1f}'.rstrip('0').rstrip('.')
    return s.replace(',', '#').replace('.', ',').replace('#', '.')


def _kp_notlar(conn, pf):
    """Yeni emir AÇILAMAYAN ürünleri (karar MALZEME YOK / KISMI) alt parçaya göre toplar.

    YETERSİZ parça = o parçadan üretilebilecek adet, açılacak emri karşılamıyor
    (kapasite < emir_gereken). Hayali ve kısıt dışı parçalar sayılmaz.
      urun_sayisi : bu parçayı bekleyen ürün sayısı
      tek_basina  : YALNIZ bu parçayı bekleyen ürün sayısı — parça gelince başka
                    hiçbir şey beklemeden açılır (tedarikte en hızlı kazanım)
      eksik_adet  : bekleyen ürünlerin toplam talebi − eldeki sayılan stok"""
    satirlar = _kp_satirlar(conn, pf)
    aktif = {s['kaynak_kod'] for s in satirlar}
    hedef = {s['kaynak_kod']: s for s in satirlar
             if (s.get('karar') or '') in ('MALZEME YOK', 'KISMI')}
    tel_onek = tuple(pf.get('kontrol_disi_onek') or ())
    yetersiz, bilgi, eksi_parca = {}, {}, set()
    # ORTAK PARÇA (2026-10-01, metal planı): kapasite her ürün için AYRI hesaplanır —
    # aynı alüminyum 32 ürünün her birine ayrı ayrı 'yeter' der. Yeni emir bekleyen
    # ürünlerin hepsi birlikte açılırsa ortak parça yetmeyebilir; not bunu gösterir
    # (içlerinde 'malzemesi tam' görünen varsa — yoksa kilitleyen notu zaten söyler).
    hazir_kod = {s['kaynak_kod']: s for s in satirlar
                 if (s.get('karar') or '') in ('TALIMAT VER', 'KISMI', 'MALZEME YOK')
                 and (s.get('emir_gereken') or 0) > 0}
    ortak = {}
    for p in conn.execute(
            f"SELECT kaynak_kod, alt_kod, birim, um, stok_sayilan, kapasite, hayali, muaf, "
            f"diger_depolar, eksi_bakiye FROM {pf['parca']}"):
        kod, alt = p['kaynak_kod'], p['alt_kod']
        if kod not in aktif:
            continue                      # plandan çıkmış ürünün eski kırılımı
        if p['eksi_bakiye']:
            eksi_parca.add(alt)
        if kod in hazir_kod and not p['hayali'] and not p['muaf'] and (p['birim'] or 0) > 0:
            o = ortak.setdefault(alt, {'alt_kod': alt, 'um': p['um'] or '', 'urunler': [],
                                       'talep': 0.0, 'stok': p['stok_sayilan'] or 0})
            o['urunler'].append(kod)
            o['talep'] += (hazir_kod[kod].get('emir_gereken') or 0) * p['birim']
        s = hedef.get(kod)
        if not s or p['hayali'] or p['muaf'] or p['kapasite'] is None:
            continue
        emir = s.get('emir_gereken') or 0
        if p['kapasite'] >= emir:
            continue
        yetersiz.setdefault(kod, []).append(alt)
        b = bilgi.setdefault(alt, {
            'alt_kod': alt, 'urunler': [], 'tek_basina': 0, 'talep': 0.0,
            'stok_sayilan': p['stok_sayilan'] or 0, 'diger_depolar': p['diger_depolar'] or '',
            'tel': bool(tel_onek and alt.startswith(tel_onek))})
        b['urunler'].append(kod)
        b['talep'] += emir * (p['birim'] or 0)
    tek_eksik = sorted(u for u, alts in yetersiz.items() if len(alts) == 1)
    for u in tek_eksik:
        bilgi[yetersiz[u][0]]['tek_basina'] += 1
    for b in bilgi.values():
        b['urun_sayisi'] = len(b['urunler'])
        b['eksik_adet'] = round(max(0.0, b['talep'] - max(0.0, b['stok_sayilan'])), 2)
        b['talep'] = round(b['talep'], 2)
    kilit = sorted(bilgi.values(), key=lambda b: (-b['urun_sayisi'], -b['tek_basina'], b['alt_kod']))

    notlar = []
    hazir = [s for s in satirlar if (s.get('karar') or '') == 'TALIMAT VER']
    if hazir:
        notlar.append({
            'tur': 'hazir', 'kodlar': sorted(s['kaynak_kod'] for s in hazir), 'etiket': 'malzemesi tam ürünler',
            'metin': f"{len(hazir)} ürünün malzemesi tam — toplam "
                     f"{sum(s.get('emir_gereken') or 0 for s in hazir):g} adetlik yeni emir hemen açılabilir."})
    if tek_eksik:
        notlar.append({
            'tur': 'firsat', 'kodlar': tek_eksik, 'etiket': 'tek parçası eksik ürünler',
            'metin': f"{len(tek_eksik)} ürünün yalnız TEK parçası eksik — o parça gelince yeni emir açılabilir."})
    if kilit:
        k = kilit[0]
        notlar.append({
            'tur': 'darbogaz', 'kodlar': sorted(k['urunler']), 'etiket': f"{k['alt_kod']} bekleyen ürünler",
            'metin': f"En çok ürünü kilitleyen parça {k['alt_kod']}: {k['urun_sayisi']} ürün bekliyor"
                     + (f", {k['tek_basina']} tanesi yalnız bunu bekliyor" if k['tek_basina'] else '')
                     + f". Eksik miktar {k['eksik_adet']:g}."})
        e = max(kilit, key=lambda b: (b['tek_basina'], b['urun_sayisi']))
        if e['tek_basina'] and e['alt_kod'] != k['alt_kod']:
            notlar.append({
                'tur': 'firsat', 'kodlar': sorted(e['urunler']), 'etiket': f"{e['alt_kod']} bekleyen ürünler",
                'metin': f"En hızlı kazanım {e['alt_kod']}: tedarik edilirse {e['tek_basina']} ürün "
                         f"başka hiçbir parça beklemeden açılır."})
        ilk5 = set()
        for b in kilit[:5]:
            ilk5 |= set(b['urunler'])
        if len(kilit) > 5 and hedef:
            notlar.append({
                'tur': 'darbogaz', 'kodlar': sorted(ilk5), 'etiket': 'ilk 5 parçayı bekleyen ürünler',
                'metin': f"İlk 5 parça birlikte {len(ilk5)} ürünü etkiliyor (yeni emir açılamayan "
                         f"{len(hedef)} ürün içinde %{round(100 * len(ilk5) / len(hedef))})."})
    for o in sorted(ortak.values(), key=lambda o: -(o['talep'] - o['stok'])):
        tam = sum(1 for u in o['urunler'] if (hazir_kod[u].get('karar') or '') == 'TALIMAT VER')
        if len(o['urunler']) < 2 or not tam or o['talep'] <= max(0.0, o['stok']) + 1e-9:
            continue
        notlar.append({
            'tur': 'darbogaz', 'kodlar': sorted(o['urunler']),
            'etiket': f"{o['alt_kod']} kullanan ürünler",
            'metin': f"Ortak parça {o['alt_kod']}: yeni emir bekleyen {len(o['urunler'])} ürün birlikte "
                     f"{_kp_sayi(o['talep'])} {o['um']} istiyor, sayılan stok {_kp_sayi(o['stok'])} {o['um']} "
                     f"— 'malzemesi tam' görünen {tam} ürün dahil HEPSİNE yetmez. "
                     f"Emirleri öncelik sırasıyla açın."})
    if tel_onek:
        tel_urun = sorted(u for u, alts in yetersiz.items() if any(a.startswith(tel_onek) for a in alts))
        yalniz_tel = [u for u in tel_urun if all(a.startswith(tel_onek) for a in yetersiz[u])]
        if tel_urun:
            notlar.append({
                'tur': 'darbogaz', 'kodlar': tel_urun, 'etiket': 'tel bekleyen ürünler',
                'metin': f"{len(tel_urun)} mekanizma tel bekliyor; {len(yalniz_tel)} tanesinin tek eksiği tel "
                         f"— bu ürünleri TK1 / fason tel terminleri belirliyor."})
    if eksi_parca:
        notlar.append({
            'tur': 'veri', 'kodlar': [], 'etiket': '',
            'metin': f"{len(eksi_parca)} alt parçanın sayılan depolarında eksi bakiye var — ERP'de aktarım "
                     f"bekliyor olabilir; bu parçalarda 'stok yok' sonucu olduğundan kötü görünebilir."})
    return {'notlar': notlar, 'kilitleyen': kilit[:25],
            'ozet': {'acilamayan': len(hedef), 'tek_eksik': len(tek_eksik),
                     'kilitleyen_parca': len(kilit)}}


@app.route('/api/kaynak_plan/notlar', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/notlar', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/notlar', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/notlar', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_notlar(plan):
    """Plan sayfasının 'Öne çıkanlar' kartı: kilitleyen parçalar + otomatik notlar."""
    pf = _kp_profil(plan)
    try:
        return jsonify(_kp_notlar(get_db(), pf))
    except Exception as e:
        return jsonify({'hata': f'Notlar hesaplanamadı: {e}'}), 500


# ── METAL PLANI: MAKİNE ATAMA PANOSU + PLAN ÇIKTISI (kullanıcı 2026-10-01) ──
# "Plan çıktısı yazdır gibi buton olsun; 300, 400 ve 550 ton makineye göre ihtiyaç
#  olan parçaları tutup sürükleyip makine atamalarını yapıp plan çıktısı
#  yazdırabileyim." Atama metal_plan satırında (makine / makine_sira / plan_adet).
# Öneri: kodun (ya da Forge'daki üst kodunun) en çok basıldığı makine — sahadaki
# üretim kayıtlarından; çıktı panelde (tarayıcı) üretilir.
def _kp_kod_norm(k):
    return re.sub(r'\s', '', str(k or '')).upper()


def _metal_pano(conn, pf):
    makineler = list(pf.get('makineler') or ())
    # Panoda: ihtiyacı olanlar + makineye atanmış olanlar + stok üretimi kartları.
    # Atanmış ama artık listede olmayan (emri kapanmış) satır 'artık gerek yok' görünür.
    satirlar = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['tablo']} WHERE (aktif=1 AND COALESCE(gereken,0)>0) "
        "OR COALESCE(makine,'')<>'' OR COALESCE(stok_uretim,0)=1 ORDER BY aktif DESC, sira").fetchall()]
    # Geçmiş: hangi makinede kaç kayıt (kod normalize — Forge'da boşluk/küçük harf olabiliyor)
    gecmis = {}
    if makineler:
        for r in conn.execute(
                "SELECT u.referans_kodu k, v.robot_no m, COUNT(*) n, MAX(v.tarih) son "
                "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id=u.vardiya_id "
                f"WHERE v.bolum=? AND v.robot_no IN ({','.join('?' * len(makineler))}) "
                "GROUP BY u.referans_kodu, v.robot_no", [pf['bolum']] + makineler):
            g = gecmis.setdefault(_kp_kod_norm(r['k']), {}).setdefault(r['m'], [0, ''])
            g[0] += r['n']
            g[1] = max(g[1], r['son'] or '')
    ct, eoq = {}, {}
    for r in conn.execute(
            "SELECT referans_kodu, hedef_cycle_time_sn, eoq FROM referans_listesi "
            "WHERE COALESCE(bolum,'kaynak')=?", (pf['bolum'],)):
        n = _kp_kod_norm(r['referans_kodu'])
        if (r['hedef_cycle_time_sn'] or 0) > 0:
            ct.setdefault(n, r['hedef_cycle_time_sn'])
        if (r['eoq'] or 0) > 0:
            eoq.setdefault(n, r['eoq'])

    def bilgi(kod, ust):
        """Kod + Forge üst kodları üzerinden geçmiş makineler, öneri, CT, EOQ."""
        kodlar = [kod] + [x.strip() for x in (ust or '').split(',') if x.strip()]
        birlesik = {}
        for k in kodlar:
            for m, (n, son) in (gecmis.get(_kp_kod_norm(k)) or {}).items():
                b = birlesik.setdefault(m, [0, ''])
                b[0] += n
                b[1] = max(b[1], son)
        # en çok basıldığı makine önce; eşitlikte en son basılan
        gl = sorted(([m, n, son] for m, (n, son) in birlesik.items()),
                    key=lambda x: (x[1], x[2]), reverse=True)
        bul = lambda tablo: next((tablo[_kp_kod_norm(k)] for k in kodlar if _kp_kod_norm(k) in tablo), None)
        return {'gecmis': gl, 'oneri': gl[0][0] if gl else '', 'ct': bul(ct), 'eoq': bul(eoq)}

    kartlar = []
    for s in satirlar:
        aktif = bool(s.get('aktif'))
        gereken = (s.get('gereken') or 0) if aktif else 0     # pasif satırın gerekeni bayat
        su = bool(s.get('stok_uretim'))
        kartlar.append({
            'kod': s['kaynak_kod'], 'ust_kod': s.get('ust_kod') or '',
            'gereken': gereken, 'emir_gereken': (s.get('emir_gereken') or 0) if aktif else 0,
            'launch_adet': (s.get('launch_adet') or 0) if aktif else 0,
            'launch_ozet': s.get('launch_ozet') or '' if aktif else '',
            'karar': (s.get('karar') or '') if aktif else '', 'uretilebilir': s.get('uretilebilir'),
            'kisitlayan': s.get('kisitlayan') or '', 'en_eski_opr': (s.get('en_eski_opr') or '') if aktif else '',
            'gecikmis': (s.get('gecikmis') or 0) if aktif else 0, 'sira': s.get('sira'),
            'stok': s.get('stok_ggi') or 0, 'stok_uretim': su,
            'makine': s.get('makine') or '', 'makine_sira': s.get('makine_sira'),
            'plan_adet': s.get('plan_adet'),
            'gereksiz': gereken <= 0 and not su,
            **bilgi(s['kaynak_kod'], s.get('ust_kod')),
        })
    # TÜM KODLAR bölmesi (kullanıcı 2026-10-01: "ayrı bir bölmede bütün kodları da
    # görebileyim, stok üretimi yapmak için gerekirse oradan da kod seçebileyim")
    plan_satir = {r['kaynak_kod']: dict(r) for r in conn.execute(
        f"SELECT kaynak_kod, gereken, karar FROM {pf['tablo']} WHERE aktif=1")}
    tum = []
    guncel = ''
    for r in conn.execute("SELECT * FROM kp_kod_kumesi WHERE plan=? ORDER BY kod", (pf['anahtar'],)):
        p = plan_satir.get(r['kod']) or {}
        guncel = max(guncel, r['guncellendi'] or '')
        tum.append({'kod': r['kod'], 'ust_kod': r['ust_kod'] or '', 'stok': r['stok_ggi'] or 0,
                    'depolar': r['depolar'] or '', 'gereken': p.get('gereken') or 0,
                    'karar': p.get('karar') or '', **bilgi(r['kod'], r['ust_kod'])})
    son = max((s.get('olculdu') or '' for s in satirlar if s.get('aktif')), default='')
    return {'makineler': makineler, 'kartlar': kartlar, 'olculdu': son,
            'tum_kodlar': tum, 'tum_kodlar_tarih': guncel}


@app.route('/api/metal_plan/pano', methods=['GET', 'POST'], defaults={'plan': 'metal'})
@_kp_yetki
def kaynak_plan_pano(plan):
    """GET: pano verisi. POST {atamalar: [{kod, makine ('' = havuz), sira, plan_adet,
    stok_uretim?, kaldir?}]} — stok_uretim: 'Tüm kodlar'dan eklenen kod (satırı yoksa açılır);
    kaldir: stok üretimi kartını panodan çıkarır."""
    pf = _kp_profil(plan)
    if not pf.get('makineler'):
        return jsonify({'hata': 'Bu planda makine ataması yok'}), 404
    conn = get_db()
    if request.method == 'GET':
        return jsonify(_metal_pano(conn, pf))
    data = request.get_json(silent=True) or {}
    atamalar = data.get('atamalar')
    if not isinstance(atamalar, list) or len(atamalar) > 2000:
        return jsonify({'hata': 'atamalar listesi gerekli'}), 400
    simdi = datetime.now().strftime('%Y-%m-%d %H:%M')
    kim = g.panel_ku['kullanici_adi']
    n = 0
    for x in atamalar:
        if not isinstance(x, dict):
            continue
        kod = str(x.get('kod') or '').strip()
        makine = str(x.get('makine') or '').strip()
        if not kod or (makine and makine not in pf['makineler']):
            return jsonify({'hata': f'Geçersiz atama: {kod} → {makine}'}), 400
        var = conn.execute(f"SELECT id FROM {pf['tablo']} WHERE kaynak_kod=?", (kod,)).fetchone()
        if x.get('kaldir'):
            if var:
                n += conn.execute(
                    f"UPDATE {pf['tablo']} SET stok_uretim=0, makine='', makine_sira=NULL, plan_adet=NULL, "
                    "atama_guncelleyen=?, atama_guncellendi=? WHERE kaynak_kod=?", (kim, simdi, kod)).rowcount
            continue
        if x.get('stok_uretim'):
            if not var:
                kk = conn.execute("SELECT ust_kod, stok_ggi FROM kp_kod_kumesi WHERE plan=? AND kod=?",
                                  (pf['anahtar'], kod)).fetchone()
                if not kk:
                    return jsonify({'hata': f'{kod} plan kod listesinde yok'}), 400
                # aktif=0: plan listesine/ölçüme girmez, yalnız panoda (stok_uretim=1)
                conn.execute(
                    f"INSERT INTO {pf['tablo']} (kaynak_kod, aktif, stok_uretim, ust_kod, stok_ggi, "
                    "plan_dosya, plan_yuklendi) VALUES (?,0,1,?,?,'STOK ÜRETİMİ',?)",
                    (kod, kk['ust_kod'] or '', kk['stok_ggi'] or 0, simdi))
            else:
                conn.execute(f"UPDATE {pf['tablo']} SET stok_uretim=1 WHERE kaynak_kod=?", (kod,))
        try:
            sira = int(x['sira']) if (makine and x.get('sira') is not None) else None
            pa = x.get('plan_adet')
            pa = None if pa in (None, '') else float(pa)
            if pa is not None and not (0 <= pa <= 10_000_000):
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({'hata': f'Geçersiz sıra/adet: {kod}'}), 400
        n += conn.execute(
            f"UPDATE {pf['tablo']} SET makine=?, makine_sira=?, plan_adet=?, atama_guncelleyen=?, "
            "atama_guncellendi=? WHERE kaynak_kod=?", (makine, sira, pa, kim, simdi, kod)).rowcount
    conn.commit()
    return jsonify({'ok': True, 'guncellenen': n, 'zaman': simdi})


@app.route('/api/kaynak_plan/oto_calistir', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/oto_calistir', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/oto_calistir', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/oto_calistir', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_oto_calistir(plan):
    """Otomatik turu ŞİMDİ çalıştırır (kur + ölç + olaylar). Body: {bildir: true}
    bildir=false ise push/mail atılmaz — yalnız liste ve olaylar tazelenir."""
    pf = _kp_profil(plan)
    data = request.get_json(silent=True) or {}
    try:
        o = _kaynak_plan_oto_calistir(get_db(), bool(data.get('bildir', True)), pf)
    except Exception as e:
        return jsonify({'hata': f'Yenileme başarısız: {e}'}), 424
    return jsonify({'ok': True, **o})


@app.route('/api/kaynak_plan/bildirimler', methods=['GET'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/bildirimler', methods=['GET'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/bildirimler', methods=['GET'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/bildirimler', methods=['GET'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_bildirimler(plan):
    """Emir açılacaklar (açık olaylar) + son kapananlar + bildirim ayarı."""
    pf = _kp_profil(plan)
    conn = get_db()
    acik = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['bildirim']} WHERE durum='acik' "
        "ORDER BY COALESCE(oncelik_puan,0) DESC, id").fetchall()]
    kapanan = [dict(r) for r in conn.execute(
        f"SELECT * FROM {pf['bildirim']} WHERE durum='kapandi' "
        "ORDER BY kapanma_ts DESC, id DESC LIMIT 15").fetchall()]
    cfg = _oto_config().get(pf['config']) or {}
    _rd, _ad, _gd = _kp_depolar(pf)
    # İş Yönetimi'ndeki karşılığı (kullanıcı 2026-10-06): satırda "📌 iş emrinde" görünsün
    _ie = _kp_is_emirleri(conn, pf, [o['kaynak_kod'] for o in acik])
    for o in acik:
        o['is_emri'] = _ie.get(o['kaynak_kod'])
    return jsonify({'acik': acik, 'kapanan': kapanan,
                    'ayar': {'etkin': bool(cfg.get('etkin', True)),
                             'saatler': cfg.get('saatler') or [],
                             'bildirim_push': cfg.get('bildirim_push') or [],
                             'bildirim_mail': cfg.get('bildirim_mail') or [],
                             'ref_depolar': list(_rd), 'alt_depolar': list(_ad),
                             'kisit_disi_parcalar': list(_kp_kisit_disi(pf)),
                             'eksi_dusulen': list(_kp_eksi_depolar(pf)),
                             # İş Yönetimi'ne atama düğmesi bu planda var mı (TK1 tel'de yok)
                             'is_emri': bool(pf.get('is_emri', True)),
                             # W'lu hâlin stoğu (yalnız TK1 tel; diğer planlarda None → kutu yok)
                             'w_depolar': list(_kp_w_depolar(pf)) if pf.get('fason_w_ana') else None,
                             # Liste boşaltılırsa dönülecek profil değerleri (panel ipucu)
                             'varsayilan': {'ref_depolar': list(pf['ref_depolar']),
                                            'alt_depolar': list(pf['alt_depolar']),
                                            'eksi_dusulen': list(pf.get('eksi_dusulen') or ()),
                                            'w_depolar': list(pf.get('w_depolar') or ())}}})


@app.route('/api/kaynak_plan/bildirim/<int:bid>/kapat', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/bildirim/<int:bid>/kapat', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/bildirim/<int:bid>/kapat', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/bildirim/<int:bid>/kapat', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_bildirim_kapat(bid, plan):
    """'Emir açtım' — olayı elle kapatır."""
    pf = _kp_profil(plan)
    conn = get_db()
    cur = conn.execute(
        f"UPDATE {pf['bildirim']} SET durum='kapandi', kapanma_ts=datetime('now','localtime'), "
        "kapatan=?, kapanma_sebebi='elle' WHERE id=? AND durum='acik'",
        (g.panel_ku['kullanici_adi'], bid))
    conn.commit()
    if not cur.rowcount:
        return jsonify({'hata': 'Bildirim bulunamadı ya da zaten kapalı'}), 404
    return jsonify({'ok': True})


# ── EMİR AÇILACAK → İŞ YÖNETİMİ (kullanıcı 2026-10-06) ──
# "Bu kısma, ilgili kodu direkt iş emri kısmına belirlenen adet ile launch alınacak
#  olarak ataması için buton ekleyelim; adedi değiştirebilelim."
# Aynı kod/bölüm/tesis İş Yönetimi'nde zaten varsa YENİ kayıt açılmaz: 'launch alınacak'
# ise adedi güncellenir, launch alınmış/hazırsa reddedilir (çift iş emri olmasın).
_RT_DURUM_AD = {'launch_alinacak': 'Launch Alınacak', 'launch_alindi': 'Launch Alındı',
                'launch_hazir': 'Launch Hazır'}


def _kp_tesis(pf):
    return pf.get('lokasyon') or 'TK2'


def _kp_is_emirleri(conn, pf, kodlar):
    """{kod: {id, durum, durum_ad, hedef_adet}} — planın bölümü/tesisinde en yeni iş emri."""
    kodlar = sorted({k for k in kodlar if k})
    if not kodlar:
        return {}
    out = {}
    for i in range(0, len(kodlar), 400):
        grup = kodlar[i:i + 400]
        for r in conn.execute(
                "SELECT id, referans_kodu, durum, hedef_adet FROM referans_takip "
                f"WHERE referans_kodu IN ({','.join('?' * len(grup))}) "
                "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? ORDER BY id",
                grup + [pf['bolum'], _kp_tesis(pf)]):
            out[r['referans_kodu']] = {'id': r['id'], 'durum': r['durum'],
                                       'durum_ad': _RT_DURUM_AD.get(r['durum'], r['durum']),
                                       'hedef_adet': r['hedef_adet']}
    return out


@app.route('/api/kaynak_plan/bildirim/<int:bid>/is_emri', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/bildirim/<int:bid>/is_emri', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/bildirim/<int:bid>/is_emri', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/bildirim/<int:bid>/is_emri', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_bildirim_is_emri(bid, plan):
    """Bildirimdeki kodu İş Yönetimi'ne 'launch alınacak' olarak atar. Body {adet}.
    İş emri açmak İş Yönetimi yetkisi ister (plan sayfası yetkisi yetmez)."""
    pf = _kp_profil(plan)
    if not pf.get('is_emri', True):
        return jsonify({'hata': f"{pf['ad']} için İş Yönetimi ataması yok"}), 400
    ku = g.panel_ku
    if not ku['admin'] and 'is-yonetimi' not in ku['izinler']:
        return jsonify({'hata': 'İş emri eklemek için İş Yönetimi yetkisi gerekli'}), 403
    try:
        adet = int(round(float((request.get_json(silent=True) or {}).get('adet'))))
    except (TypeError, ValueError):
        adet = 0
    if not (1 <= adet <= 10_000_000):
        return jsonify({'hata': 'Geçerli bir adet girin'}), 400
    conn = get_db()
    b = conn.execute(f"SELECT kaynak_kod FROM {pf['bildirim']} WHERE id=?", (bid,)).fetchone()
    if not b:
        return jsonify({'hata': 'Bildirim bulunamadı'}), 404
    kod, bolum, lok = b['kaynak_kod'], pf['bolum'], _kp_tesis(pf)
    mevcut = _kp_is_emirleri(conn, pf, [kod]).get(kod)
    if mevcut and mevcut['durum'] == 'launch_alinacak':
        conn.execute("UPDATE referans_takip SET hedef_adet=?, guncelleme_tarihi=datetime('now','localtime') "
                     "WHERE id=?", (adet, mevcut['id']))
        conn.commit()
        return jsonify({'ok': True, 'guncellendi': True, 'kod': kod, 'adet': adet,
                        'onceki_adet': mevcut['hedef_adet']})
    if mevcut:
        return jsonify({'hata': f"{kod} İş Yönetimi'nde zaten '{mevcut['durum_ad']}' durumunda "
                                f"({mevcut['hedef_adet']} adet) — oradan yönetin"}), 409
    olusturan = ku.get('ad_soyad') or ku['kullanici_adi']
    conn.execute(
        "INSERT INTO referans_takip (referans_kodu, hedef_adet, aciklama, durum, olusturan, robot_no, "
        "istasyon, bolum, oncelik, lokasyon) VALUES (?, ?, ?, 'launch_alinacak', ?, '', 0, ?, NULL, ?)",
        (kod, adet, f"{pf['ad']} — emir açılacak", olusturan, bolum, lok))
    conn.commit()
    # Push: İş Yönetimi'nden elle eklemeyle aynı alıcılar (bölüm sorumluları, yalnız TK2)
    alicilar = (BILDIRIM_ALICILARI.get(bolum) or []) if lok == 'TK2' else []
    if alicilar:
        _push_gonder_async(alicilar, f'🚀 Yeni Launch — {BOLUM_AD.get(bolum, bolum)}',
                           f'{kod} · {adet} adet · Ekleyen: {olusturan} (plan)')
    return jsonify({'ok': True, 'eklendi': True, 'kod': kod, 'adet': adet}), 201


@app.route('/api/kaynak_plan/bildirim_ayar', methods=['POST'], defaults={'plan': 'kaynak'})
@app.route('/api/montaj_plan/bildirim_ayar', methods=['POST'], defaults={'plan': 'montaj'})
@app.route('/api/metal_plan/bildirim_ayar', methods=['POST'], defaults={'plan': 'metal'})
@app.route('/api/tk1tel_plan/bildirim_ayar', methods=['POST'], defaults={'plan': 'tk1tel'})
@_kp_yetki
def kaynak_plan_bildirim_ayar(plan):
    """Otomatik yenileme + alıcılar. Body: {etkin?, bildirim_push?: [ad], bildirim_mail?: [adres]}
    Saatler dosyadan değişir (restart ister); etkin ve alıcılar her koşuda taze okunur."""
    pf = _kp_profil(plan)
    data = request.get_json(silent=True) or {}
    cfg = _oto_config()
    k = cfg.setdefault(pf['config'], {})
    if 'etkin' in data:
        k['etkin'] = bool(data.get('etkin'))
    # DEPO KURALI panelden değişir (2026-09-30): hangi depoların sayılacağı bir
    # iş kuralı, kod değişikliği gerektirmesin. Boş liste = profil varsayılanı.
    for alan in ('ref_depolar', 'alt_depolar', 'eksi_dusulen', 'w_depolar'):
        if alan == 'w_depolar' and not pf.get('fason_w_ana'):
            continue                               # W kuralı yalnız TK1 tel planında
        if alan in data:
            ham = data.get(alan) or []
            if isinstance(ham, str):
                ham = re.split(r'[;,\s]+', ham)
            depolar = [str(x).strip().upper() for x in ham if str(x).strip()][:12]
            kotu = [x for x in depolar if not re.match(r'^[A-Z0-9]{1,4}$', x)]
            if kotu:
                return jsonify({'hata': f'Geçersiz depo kodu: {", ".join(kotu)}'}), 400
            k[alan] = depolar
    # Stoğu kontrol edilmeyecek parçalar (etiket, sarf…) — boş liste = profil varsayılanı
    if 'kisit_disi_parcalar' in data:
        ham = data.get('kisit_disi_parcalar') or []
        if isinstance(ham, str):
            ham = re.split(r'[;,\n]+', ham)
        kodlar = [str(x).strip() for x in ham if str(x).strip()][:100]
        kotu = [x for x in kodlar if not re.match(r'^[A-Za-z0-9./\-_ ]{3,21}\*?$', x)]
        if kotu:
            return jsonify({'hata': f'Geçersiz parça kodu: {", ".join(kotu)}'}), 400
        k['kisit_disi_parcalar'] = kodlar
    for alan in ('bildirim_push', 'bildirim_mail'):
        if alan in data:
            ham = data.get(alan) or []
            if isinstance(ham, str):
                ham = re.split(r'[;,\n]', ham)
            liste = [str(x).strip() for x in ham if str(x).strip()][:20]
            if alan == 'bildirim_mail':
                kotu = [x for x in liste if not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', x)]
                if kotu:
                    return jsonify({'hata': f'Geçersiz e-posta: {", ".join(kotu)}'}), 400
            k[alan] = liste
    try:
        _oto_config_yaz(cfg)
    except Exception as e:
        return jsonify({'hata': f'config yazılamadı: {e}'}), 500
    return jsonify({'ok': True, 'ayar': k})
