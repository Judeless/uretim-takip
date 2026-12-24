# -*- coding: utf-8 -*-
"""Hat, makine, masa ve cihaz tanımları (tek kaynak)."""
import re

from tel_proses import TEL_GIZLI_HATLAR, TEL_HATLARI


# ─────────────────────────────────────────────────────────────
# SAYAÇ ENTEGRASYONU — pilot sensör pulse'larını üretim kaydına bağlar
# ─────────────────────────────────────────────────────────────
# Sadece sahada kurulu + doğrulanmış cihazlarda OK adet sensörden otomatik beslenir.
# Yeni cihaz devreye alınıp test edildikçe robot_no buraya eklenir.
# Kaynak ABB1..ABB9: tüm robotlar devreye alındı (2026-06). NOT: 2 robotun fiziksel sayaç
#   montajı 2026-06-26'da tamamlanacak — o robotlarda cihaz sayana kadar operatör ADET'i ELLE
#   girmeli (auto mod sensörü 0 okur → boş bırakılırsa üretim 0 görünür).
# Montaj M1..M12: tüm hatlara sayaç modülü kuruldu (2026-06) — hepsi sensör destekli.
# Metal: 300T + 400T + 550T. 300T [PULSE] testinden geçti, sahada sayıyor (2026-07-16).
# NOT: andon "makine çalışıyor" + sayaç rozeti bu allowlist'ten BAĞIMSIZ (saha_cihazlari
# robot_calisiyor'u sinyalden türetir); allowlist SADECE operatör mobil otomatik sayacını açar.
SAYAC_AUTO_CIHAZLAR = (
    {f'ABB{i}' for i in range(1, 10)} | {'300T', '400T', '550T'} | {f'M{i}' for i in range(1, 13)}
    | {'YF1', 'LF-LFP'}
    # 2026-07-23 yeni sayaç modülleri: abkant (röle) + eksantrik pres → bölüm 'pres';
    # plastik enjeksiyon (320T/407T, metal mantığı) → bölüm 'plastik' (TK1).
    # 2026-07-27 saha rollout: yapıştırma (kısa röle pulse, plastik hattının makinesi)
    # → bölüm 'plastik' (TK1). robot_no ASCII 'Yapistirma' (firmware ile birebir).
    # 2026-07-31: pres bölümünün TÜM makineleri makinenin KENDİ SAYACINA takılan röleden
    # sinyal alır (eski iki-el buton modeli bırakıldı) — 5 eksantrik + 1 hidrolik + 1 broş.
    # robot_no ASCII 'Bros' (firmware/klasör adı ASCII olmalı — 'Yapistirma' kalıbı).
    | {'Abkant 1', 'Abkant 2', 'Abkant 3'} | {f'Pres {i}' for i in range(1, 6)}
    | {'Hidrolik Pres', 'Bros'}
    | {'320T', '407T', 'Yapistirma'}
    # 2026-07-31: TK1 montaj masaları (7 adet, buton+buzzer). TK2'deki M1..M12
    # modelinin aynısı — MASA = hat; operatör mobilde masasını seçer, sayaç
    # doğrudan eşleşir (ek hat→cihaz eşlemesi gerekmez). YF1 ayrı, LF-LFP'ye bağlı.
    | {f'TK1-M{i}' for i in range(1, 5)}   # 2026-08-19: buton olanlar (M5/M6/M7 değil)
    # 2026-08-07: TK1 kapama presleri (12 adet, röle). Presler ÜÇERLİ ORTAK
    # PANOLARDA → 4 ESP32 modülü 3'er presi okur, ama her kanal KENDİ makine adıyla
    # (robot_no='Kapama N', istasyon=1..3) sinyal gönderir. Yani sayaç eşleşmesi
    # tek makineli cihazlarla AYNI: operatör hattını seçer, doğrudan eşleşir.
    # DİKKAT: burası CİHAZ (firmware robot_no) adlarıdır — 2026-08-18'den beri
    # operatörün gördüğü HAT ADI saha kodudur ('Kapama 5' hattı → 'Kapama 1' cihazı).
    # Çeviri HAT_SAYAC_CIHAZI'nda yapılır; bu küme firmware tarafında kalır.
    | {f'Kapama {i}' for i in range(1, 13)}
    # 2026-08-19: TK1 otomatik hazırlık makinesi (tek röle, 5-15 sn/parça).
    # robot_no ASCII — hat adı Türkçe, çeviri HAT_SAYAC_CIHAZI'nda.
    | {'Otomatik Hazirlik'}
)
# YF1: TK1 (yan tesis) montaj deneme modülü — MONTAJ-YF1 cihazı robot_no='YF1' ile flash'lı
# (sahada zaten yüklü, yeniden flash YOK). pilot.db'de bolum=montaj/robot_no=YF1; saha_cihazlari
# BEKLENEN'inde lokasyon=TK1 olarak izlenir. robot_no global benzersiz → firmware'de lokasyon gerekmez.

# TK1 (yan tesis) cihazlarının robot_no'ları — pilot.db'de lokasyon kolonu olmadığı için
# saha_cihazlari/sinyal_kalitesi'ni lokasyona göre filtrelerken robot_no ile eşleriz.
# YF1 = sahadaki deneme modülü; diğerleri TK1 hatları (ileride cihaz takılırsa kapsanır).
#   Pull / Push-Pull: TEL ÜRÜNÜ adları, hat değil (kullanıcı 2026-08-04) — montaj
#   hat listesinden çıkarıldı, ama GEÇMİŞ vardiyaları bu isimlerle kayıtlı olduğu
#   için burada KALIR (yoksa eski kayıtlar TK1 filtrelerinden düşerdi).
TK1_ROBOT_NOLARI = ({'YF1', 'Pull', 'Push-Pull', 'Iveco', 'LF-LFP',
                     '320T', '407T', 'Yapistirma', 'Sizdirmazlik Test',  # 2026-07-27 plastik enj + yapıştırma (TK1)
                     'Plastik Enjeksiyon',   # 2026-08-18 plastik SABİT HAT (makine artık üretim kaydında)
                     'TK1 Montaj', 'Tel Üretimi'}   # 2026-08-18 TK1 montaj + tel SABİT HATLARI
                    | {f'TK1-M{i}' for i in range(1, 8)}   # 2026-07-31 TK1 montaj masaları
                    # (M5/M6/M7 2026-08-19'da buton listesinden çıktı ama GEÇMİŞ
                    #  kayıtları TK1 filtrelerinden düşmesin diye bu kümede KALIYOR)
                    # Tel üretimi proses hatları — TEL_HATLARI'ndan TÜRETİLİR (elle
                    # yazılmaz). Eskiden burada 13 hat elle sayılıydı; kapama 4'ten
                    # 12'ye çıkınca (2026-08-07) yeni presler bu kümeye eklenmeyi
                    # unutulsaydı TK1 filtrelerinden sessizce düşerlerdi.
                    | set(TEL_HATLARI))

# Hat → sayaç cihazının robot_no eşlemesi: operatör hattı seçer (vardiya.robot_no='LF-LFP')
# ama saha modülü pulse'ları robot_no='YF1' ile pilot.db'ye düşer. Sayım yapılırken hat
# adı cihazın robot_no'suna çevrilir. (Yeniden flash gerektirmeden eşleştirme.)
# ── KAPAMA PRESLERİ: SAHA KODU → FIRMWARE robot_no (kullanıcı 2026-08-18) ──
# Modüller 'Kapama 1..12' olarak flash'lı ama sahadaki preslerin kodları başka
# (sistemdeki 'Kapama 1' modülü saha kodu 5 olan prese bağlı). Operatör sahada
# gördüğü kodu seçmeli → HAT ADI saha kodu oldu, cihaz adı firmware'deki gibi
# KALDI. Yeniden flash GEREKMEZ; eşleme burada (LF-LFP→YF1 ile aynı kalıp).
# DİKKAT: 'Kapama 12' hem HAT adı (saha kodu 12 → cihaz 'Kapama 2') hem CİHAZ adı
# (modül 4 kanal 3 → hat 'Kapama 26'). Karışmaz çünkü arama tek yönlü ve tek adımdır:
# ileri yön hat adıyla (HAT_SAYAC_CIHAZI['Kapama 12'] = 'Kapama 2'), geri yön
# DEĞERLERDE arayarak (cihaz 'Kapama 12' → hat 'Kapama 26').
# SOL = OPERATÖRÜN GÖRDÜĞÜ HAT ADI (2026-08-26'dan beri 'Hidrolik Pres N'),
# SAĞ = FIRMWARE'DEKİ CİHAZ ADI ('Kapama N') — cihaz adları DEĞİŞMEDİ, yeniden
# flash gerekmez. Adlar artık birbirine benzemediği için eski "'Kapama 12' hem
# hat hem cihaz" karışıklığı da kalmadı.
# 2026-12-16: presler modül sırasıyla 1..12 diye yeniden etiketlendi → hat no =
# cihaz no ('Hidrolik Pres 3' → 'Kapama 3'). Eski saha kodları (5, 12, 4, 30 …)
# tel_proses.ESKI_HIDROLIK_PRES'te; pozisyon (istasyon 7..18) değişmedi.
_KAPAMA_SAHA_CIHAZ = {f'Hidrolik Pres {i}': f'Kapama {i}' for i in range(1, 13)}
# TK1 BUTON MODÜLLERİ: buton etiketi → firmware robot_no (kullanıcı 2026-08-19).
# Modüller 'TK1-M1..M7' / 'YF1' olarak flash'lı; sahadaki butonlar MONTAJ - 1..5
# diye etiketlendi. Yeniden flash GEREKMEZ, eşleme burada.
# 2026-08-20 SAHA DÜZENİ — 5 modül İKİ HATTA bölündü:
#     MONTAJ hattı      : buton 1 · 2 · 3   (TK1-M1 · TK1-M2 · TK1-M3)
#     TEL SON MONTAJ    : buton 4 · 5       (TK1-M4 · YF1)
# ⚠ Buton↔modül sırası VARSAYIM (kullanıcı numaraları verdi, modül seri no'sunu
# değil). Sahada her butona bir kez basıp sayacın doğru hatta arttığı
# DOĞRULANMALI; tutmuyorsa yalnız bu tablo düzeltilir.
_TK1_MONTAJ_BUTON_CIHAZ = {
    # MONTAJ bölümünün kullandığı 3 buton: 1 · 2 · 3 (kullanıcı 2026-08-20)
    'MONTAJ - 1': 'TK1-M1',
    'MONTAJ - 2': 'TK1-M2',
    'MONTAJ - 3': 'TK1-M3',
    # 4 ve 5 numaralı slotlar montaj listesinden ÇIKTI — bu iki modül artık tel
    # SON MONTAJ hattında. Eşlemeler burada KALIR: 2026-08-19'dan beri yazılmış
    # eski montaj kayıtlarının sayacı hâlâ bunlarla çözülüyor.
    'MONTAJ - 4': 'TK1-M4',
    'MONTAJ - 5': 'YF1',
    # TEL SON MONTAJ (kullanıcı 2026-08-20): "son montaj hattındaki cihazlar
    # MONTAJ - 4 ve MONTAJ - 5 olmalı … son montaj hattında 2 buton modülü olacak
    # (buton 4 - buton 5)". Modüller ETİKETLERİYLE BİRLİKTE taşındı → hat adı
    # sahadaki buton numarasını taşır, yeniden flash GEREKMEZ:
    #     buton 4 → MONTAJ-TK1-M4 modülü      buton 5 → MONTAJ-YF1 modülü (eski YF)
    # ⚠ Sahada BİR KEZ doğrula: butona bas, sayaç 'Son Montaj 4/5'te mi artıyor.
    #   Tutmuyorsa yalnız bu iki satır yer değiştirir (başka yer düzeltilmez).
    'Son Montaj 4': 'TK1-M4',
    'Son Montaj 5': 'YF1',
}

# Bu butonlar montaj bölümü listesinden ÇIKARILDI (tel son montajda kullanılıyor)
# ama TK1_MONTAJ_HATLARI'nda POZİSYONLARI DURUR — liste kısalsaydı istasyon
# numaraları kayar, 2026-08-19'dan beri yazılmış TK1 montaj kayıtları başka hattı
# gösterirdi. Operatör listesinde gizlenirler (bkz. /api/kayit_hatlari).
GIZLI_MONTAJ_HATLARI = frozenset({'MONTAJ - 4', 'MONTAJ - 5'})
# Operatör listesinde GÖRÜNMEYEN tüm hat adları (emekli buton + kodu bekleyen slot).
# İki yerde kullanılır: /api/kayit_hatlari (listeden düşür) ve /api/saha_cihazlari'nın
# CİHAZ→HAT ters aramasında (taşınmış modül eski adıyla değil, BUGÜN çalıştığı hatla
# etiketlenmeli — yoksa panelde 'MONTAJ - 5' yazar, cihaz aslında son montajdadır).
GIZLI_HATLAR = TEL_GIZLI_HATLAR | GIZLI_MONTAJ_HATLARI
# 'LF-LFP': 'YF1' GEÇMİŞ vardiyalar için kalıyor (hat listesinden çıktı ama eski
# kayıtların sayacı hâlâ bu eşlemeyle çözülüyor). Aynı cihaza iki ad işaret
# ediyor; ters arama listede BULUNAN adı seçtiği için karışmaz.
HAT_SAYAC_CIHAZI = {'LF-LFP': 'YF1',
                    # Hat adı Türkçe (operatör görür) ↔ cihaz robot_no ASCII
                    # (firmware/klasör adı kuralı) — 2026-08-19 otomatik hazırlık.
                    'Otomatik Hazırlık': 'Otomatik Hazirlik',
                    **_TK1_MONTAJ_BUTON_CIHAZ, **_KAPAMA_SAHA_CIHAZ}

# ── ROBOT KAYNAK MAKİNELERİ (kullanıcı 2026-08-21: Punta Kaynak eklendi) ──
# Kaynak bölümünde hat VARDİYADA seçilir (robot_no) — tel/pres'in aksine üretim
# kaydında değil. Liste eskiden /api/robotlar içinde satır-içi üretiliyordu
# (f'ABB{i}'); punta kaynak eklenince tek kaynak buraya alındı.
#
# İSTASYON SAYISI MAKİNENİN ÖZELLİĞİ: ABB robotlarında operatör bir istasyonda
# söktak yaparken robot diğerinde kaynak yapar (bkz. oee.pair_cycle_hesapla) —
# 2 istasyon. PUNTA KAYNAK TEK İSTASYONLU (kullanıcı): orada 'İst. 2' seçeneği
# operatöre gösterilmez, yoksa var olmayan bir istasyona kayıt açılır ve o kayıt
# raporda hiçbir yere oturmaz.
KAYNAK_ROBOTLARI = [f'ABB{i}' for i in range(1, 10)] + ['Punta Kaynak']
TEK_ISTASYONLU_KAYNAK = frozenset({'Punta Kaynak'})

# İŞLEME MAKİNELERİ (kullanıcı 2026-12-02): "işleme bölümü için TKMA12 TKMA13 TKMA14 ve
# TKMA03, TKMA04 hatlarını oluşturalım, bunları makineleri eşleyelim". Makine adı = BAKIM
# KODU → otonom bakım / arıza eşleşmesi kendiliğinden (bkz. _bakim_kodu). Eskiden işleme
# listesi operatörün "+ Yeni ekle" ile yazdığı serbest adlardı ('Tezgah 1'); o ad seçim
# listelerinden KALDIRILDI, eski kayıtları olduğu gibi durur (dashboard geçmiş filtreleri).
ISLEME_MAKINELERI = ['TKMA12', 'TKMA13', 'TKMA14', 'TKMA03', 'TKMA04']
ISLEME_ETIKET = {'TKMA12': 'Otomatik Matkap Tezgahı 1', 'TKMA13': 'Otomatik Matkap Tezgahı 2',
                 'TKMA14': 'Otomatik Matkap Tezgahı 3', 'TKMA03': 'Matkap', 'TKMA04': 'Matkap'}
# Seçim / eşleştirme listelerinden kaldırılan eski makine adları — (lokasyon, ad).
# Kayıtları silinmez; yalnız yeni vardiyada seçilemez ve eşleştirme panelinde görünmez.
# 2026-12-16 (kullanıcı): "iveco masasını kaldır. öyle bir hat yok." — TK1 mobilin
# 'Masa / Hat Değiştir' listesinde kalmıştı (5 vardiya, son 26.10); bayat bakım
# eşleşmesi (Iveco → TKMM01) açılışta silinir (database.init_db).
# 'Kapama 1' (TK1): makine değil SAYAÇ CİHAZI adı — tel 'Proses / Makine Değiştir'
# eski listesi 7 vardiyayı (son 11.11) bu adla açtırmıştı; o düğme de kapatıldı.
KALDIRILAN_MAKINELER = frozenset({('TK2', 'Tezgah 1'), ('TK1', 'Iveco'), ('TK1', 'Kapama 1')})
_BAKIM_KOD_RE = re.compile(r'TK[A-Z]{2}\d{2}')
# Kod içi VARSAYILAN eşleşme — sunucudaki bakim_config.json'da yoksa da geçerli olsun
# diye (EN DÜŞÜK öncelik: panel > ayar dosyası > bu). 9. robot (kullanıcı 2026-12-02:
# "kaynak hattında 9. robotu oluşturup onu da eşle").
BAKIM_VARSAYILAN_ESLESME = {'ABB9': 'TKRK09',
                            # TK1 hidrolik presler (kullanıcı 2026-12-16): sahadaki yeni
                            # etiket N = bakım kartı TKHPnn (Pres Hattı 1 = TKHP01-03 …
                            # Pres Hattı 4 = TKHP10-12). Panelde başka kod seçilirse o geçer.
                            **{f'Hidrolik Pres {i}': f'TKHP{i:02d}' for i in range(1, 13)},
                            # Halat Kesme 3 İPTAL (2026-12-16, tel_proses.TEL_GIZLI_HATLAR):
                            # Otomatik Spiral Kesme 3 ile aynı makine — eski/açık kayıtları
                            # yine TKCK01 özetine girsin (panel satırı silinse de).
                            'Halat Kesme 3': 'TKCK01'}


def kaynak_istasyon_sayisi(robot_no):
    """Kaynak makinesinin istasyon sayısı (varsayılan 2, punta 1).
    Kaynak dışı bölümlerde anlamsızdır — çağıran bölümü kontrol eder."""
    return 1 if str(robot_no or '').strip() in TEK_ISTASYONLU_KAYNAK else 2


# ── PRES (Pres Abkant) MAKİNE MODELİ (kullanıcı 2026-07-28) ──
# Operatör gün içinde makine değiştirerek çalışıyor → makine VARDİYADA DEĞİL, her
# ÜRETİM KAYDINDA seçilir (lazer modelinin aynısı). Vardiya hattı tek ve sabittir:
# PRES_SABIT_HAT; makine, uretim_kayitlari.istasyon kolonunda 1..10 olarak durur.
# Sıra ÖNEMLİ: istasyon no = bu listedeki sıra (1=Abkant 1 ... 10=Bros); makine
# adları pilot.db cihaz robot_no'larıyla (firmware) BİREBİR aynı olmalı.
# YENİ MAKİNE HEP SONA EKLENİR — araya girmek eski üretim kayıtlarının istasyon
# numaralarını başka makineye kaydırır (2026-07-31: 9=Hidrolik Pres, 10=Bros).
PRES_SABIT_HAT  = 'Pres Abkant'
PRES_MAKINELERI = ['Abkant 1', 'Abkant 2', 'Abkant 3',
                   'Pres 1', 'Pres 2', 'Pres 3', 'Pres 4', 'Pres 5',
                   'Hidrolik Pres', 'Bros']


# ── PLASTİK ENJEKSİYON MAKİNE MODELİ (kullanıcı 2026-08-18) ──
# Pres/abkant ile AYNI model: makine artık VARDİYADA değil her ÜRETİM KAYDINDA
# seçilir (operatör referansı seçtikten sonra makinesini işaretler). Vardiya hattı
# tek ve sabittir: PLASTIK_SABIT_HAT.
# SIRA ÖNEMLİ: istasyon no = bu listedeki sıra (1=320T ... 4=Sizdirmazlik Test).
# Adlar pilot.db cihaz robot_no'larıyla (firmware, generate.py DEVICES['plastik'])
# BİREBİR aynı — ASCII yazım zorunlu. YENİ MAKİNE HEP SONA EKLENİR; araya girmek
# eski üretim kayıtlarının istasyon numaralarını başka makineye kaydırır.
PLASTIK_SABIT_HAT  = 'Plastik Enjeksiyon'
PLASTIK_MAKINELERI = ['320T', '407T', 'Yapistirma', 'Sizdirmazlik Test']

# ── TK1: HAT DA ÜRETİM KAYDINDA (kullanıcı 2026-08-18) ──
# "TK1'de bütün üretim mantığında operatör referansı seçtikten SONRA hattı seçsin —
# bir operatör bir referansı yaparken birden fazla hatta çalışabilir." Somut vaka:
# aynı kişi bir ürünün halat kapamasını yapıp ardından son montajını da yapıyor;
# eskiden bunun için İKİ AYRI VARDİYA açmak gerekiyordu.
# TK2 montaj DEĞİŞMEDİ — orada hat vardiyada seçilmeye devam eder.
TK1_MONTAJ_SABIT_HAT = 'TK1 Montaj'
# HAT ADLARI = SAHADAKİ BUTON ETİKETLERİ (kullanıcı 2026-08-19): "5 adet buton
# kullanıyoruz, butonları MONTAJ - 1 … MONTAJ - 5 diye isimlendirdim." Operatör
# ekranda, masanın üstünde yazan adı görmeli — kapama preslerinde olduğu gibi.
# LF-LFP ve Iveco ÇIKARILDI (kullanıcı): artık montaj hattı değiller. Geçmiş
# vardiyaları bu adlarla kayıtlı olduğundan TK1_ROBOT_NOLARI'nda ve /api/robotlar
# geçmiş listesinde KALIRLAR — dashboard filtreleri bozulmaz.
# SIRA ÖNEMLİ (istasyon no = sıra); yeni hat HEP SONA eklenir.
TK1_MONTAJ_HATLARI = [f'MONTAJ - {i}' for i in range(1, 6)]
# RAPORA EK MASALAR (kullanıcı 2026-09-08): "TK1 montaj hattının üretim raporu
# paylaşılırken Son Montaj-4 ve Son Montaj-5 masalarını dahil ederim, SADECE
# raporlar için." Bu iki masa fiziken montaj alanında ama kayıtları TEL
# bölümünün 'Son Montaj' adımında (Tel Üretimi hattı). Günlük rapor (paylaşım
# sayfası + panel modali) TK1 montaj için bu masaların tel kayıtlarını da
# MONTAJ - 1..5'in ardına ekler. Başka hiçbir yerde (kayıtlar, OEE, teyit)
# bölüm sınırı değişmez.
TK1_MONTAJ_RAPOR_EK_MASALAR = ('Son Montaj 4', 'Son Montaj 5')
TEL_SABIT_HAT = 'Tel Üretimi'

# Hattı/makinesi ÜRETİM KAYDINDA (istasyon kolonunda) seçilen bölümler.
#   KAYITTA_HAT:    (lokasyon, bolum) → vardiyada seçilen TEK sabit hat adı
#   HAT_MAKINELERI: sabit hat adı → o hattın makine/alt-hat listesi
# Anahtar SABİT HAT ADI: adlar global benzersiz olduğundan çözümleme fonksiyonlarına
# lokasyon taşımak gerekmez (vardiyanın robot_no'su zaten sabit hattın kendisidir).
# Lazer BURADA DEĞİL: makinesi (Lazer 1..6) kayıtta seçilir ama sahada sayaç cihazı
# yok — istasyon yalnız rapor kırılımı, robot_no→cihaz eşlemesine girmez.
KAYITTA_HAT = {
    ('TK2', 'pres'):    PRES_SABIT_HAT,
    ('TK1', 'plastik'): PLASTIK_SABIT_HAT,
    ('TK1', 'montaj'):  TK1_MONTAJ_SABIT_HAT,
    ('TK1', 'tel'):     TEL_SABIT_HAT,
}
HAT_MAKINELERI = {
    PRES_SABIT_HAT:       PRES_MAKINELERI,
    PLASTIK_SABIT_HAT:    PLASTIK_MAKINELERI,
    TK1_MONTAJ_SABIT_HAT: TK1_MONTAJ_HATLARI,
    TEL_SABIT_HAT:        list(TEL_HATLARI),
}


# Kayıtlar sayfasında makine filtresinin ETİKETİ — operatörün ekranda gördüğü
# kavramın adı. Kullanıcı 2026-08-25: "operatör ekranındaki isim ile aynı olsun."
# TK1 montajda operatör bir MASA (buton) seçiyor, tel/plastik/preste bir MAKİNE.
KAYIT_MAKINE_ETIKETI = {
    TK1_MONTAJ_SABIT_HAT: 'Masa',
    TEL_SABIT_HAT:        'Makine',
    PLASTIK_SABIT_HAT:    'Makine',
    PRES_SABIT_HAT:       'Makine',
}


def kayit_makine_etiketi(lokasyon, bolum, hatlar=None):
    """Bölümün makine filtresi etiketi; hattı vardiyada seçilen bölümlerde ''.

    LOKASYON BOŞ GELEBİLİR: /api/ozet lokasyonsuz da çağrılabiliyor. O hâlde
    sabit_hat_adi TK2'ye düşer ve TK1'e özgü bölümler (tel, plastik, TK1 montaj)
    sessizce 'hat modu'na kayardı — panel yine eski hat adlarını gösterirdi.
    Lokasyonsuz istekte karar TAHMİNLE değil VERİYLE verilir: çağıran, dönen
    kayıtların vardiya hatlarını 'hatlar' ile geçirir; içlerinden biri sabit hat
    ise (KAYIT_MAKINE_ETIKETI'nde varsa) o bölüm makine modundadır. 'montaj' gibi
    iki tesiste de olan bir bölümde lokasyon tahmini yanlış tarafı seçebilirdi."""
    lok = (lokasyon or '').strip().upper()
    if lok:
        return KAYIT_MAKINE_ETIKETI.get(sabit_hat_adi(lok, bolum), '')
    for h in (hatlar or ()):
        e = KAYIT_MAKINE_ETIKETI.get(str(h or '').strip())
        if e:
            return e
    return ''


def sabit_hat_adi(lokasyon, bolum):
    """(lokasyon, bolum) → vardiyada seçilecek sabit hat adı; yoksa '' (hat vardiyada seçilir)."""
    return KAYITTA_HAT.get(((lokasyon or 'TK2').upper(), (bolum or '').strip()), '')


def kayit_makine_ad(robot_no, istasyon):
    """(vardiya hattı, istasyon no) → kaydın makine/alt-hat adı.
    Sabit hat değilse ya da istasyon 0/geçersizse '' (eski kayıt: hat vardiyadaydı)."""
    makineler = HAT_MAKINELERI.get(str(robot_no or '').strip())
    if not makineler:
        return ''
    try:
        i = int(istasyon or 0)
    except (TypeError, ValueError):
        return ''
    return makineler[i - 1] if 1 <= i <= len(makineler) else ''


def kayit_ist_no(robot_no, makine_ad):
    """(vardiya hattı, makine adı) → istasyon no. Listede yoksa 0."""
    makineler = HAT_MAKINELERI.get(str(robot_no or '').strip()) or []
    try:
        return makineler.index(str(makine_ad or '').strip()) + 1
    except ValueError:
        return 0


def kayit_hatti(robot_no, istasyon):
    """Kaydın GERÇEKTE çalışıldığı hat: sabit hatlı bölümlerde kaydın makinesi,
    diğerlerinde (ve eski kayıtlarda) vardiyanın hattı. Tel'de kod eki, sayaç
    eşlemesi ve rapor adımı BU değerden türer."""
    return kayit_makine_ad(robot_no, istasyon) or str(robot_no or '').strip()


# ── TEST CİHAZI (SVP) EŞLEMESİ (kullanıcı 2026-08-18) ────────────────────────
# "Test cihazı ile çalışıyorum" kutusu HER KAYITTA çıkmasın: yalnız gerçekten SVP
# test cihazından sayılan hat/makinelerde görünsün, orada da SADECE o hattın
# cihazları listelensin (operatör 40 cihazlık listeden doğru olanı aramasın).
#
# Anahtar: (lokasyon, bolum, hat) — hat None ise o bölümün TÜM hatları.
#   'hat' = vardiyanın robot_no'su; makinesi ÜRETİM KAYDINDA seçilen bölümlerde
#   (plastik/tel/TK1 montaj) KAYDIN hat adı (bkz. KAYITTA_HAT).
# Değer: SVP device_id listesi. TEK cihaz varsa mobil onu KENDİLİĞİNDEN seçer.
#
# GERİYE UYUM — BİLİNÇLİ: bir (lokasyon, bolum) için HİÇ kayıt yoksa eski davranış
# sürer (kutu görünür, TÜM cihazlar listelenir). TK2 montajda cihaz 31/35/53 hâlâ
# sahada kullanılıyor (M3/M7/M11, son kayıt 2026-07-23); kullanıcı TK2 eşlemesini
# vermeden burayı kapatmak canlı bir özelliği sessizce keserdi.
# Bölümün EN AZ BİR kaydı varsa eşlenmemiş hatlarda kutu GİZLENİR (TK1 plastikte
# yalnız Sizdirmazlik Test, tel'de yalnız iki yarı otomat hattı gibi).
#
# device_id'ler beta.coflesvp.com/device/<id>/test-logs adresindeki id'dir.
TEST_CIHAZ_ESLEME = {
    # TK1 montaj: hatlarda ayrıca buton/sayaç modülü de var (TK1-M1..M7) — operatör
    # test cihazını işaretlemezse ESP32 sayar, işaretlerse SVP sayar.
    ('TK1', 'montaj',  None):               [22, 65, 57],   # JKP · JKP YENI · JKW
    # TK1 plastik: sızdırmazlık testinin sayacı SVP 'Tank'. Yapistirma/320T/407T'nin
    # kendi ESP32 sayacı var → onlarda kutu HİÇ görünmez.
    ('TK1', 'plastik', 'Sizdirmazlik Test'): [12],          # Tank
    # TK1 tel — bu makinelere saha modülü TAKILMAYACAK (kullanıcı), adet doğrudan
    # SVP'den gelir. Yarı otomat ikilisi 2026-08-20'de sahada YER DEĞİŞTİRDİ
    # (kullanıcı) — hangi makinenin hangi SVP cihazına bağlı olduğu ancak sahada
    # görülüyor, bu yüzden eşleme kodda tek satırda tutuluyor.
    ('TK1', 'tel',     'Yarı Otomatik 1'):   [48],          # PP LINE 7 (Otomatik 1)
    ('TK1', 'tel',     'Yarı Otomatik 2'):   [43],          # PP LINE 8 (Otomatik 2)
    # HAT ADI 2026-08-21'de 'Tam Otomatik' → 'Otomatik Kesim Makinesi' oldu
    # (tel_proses.TEL_HATLARI). Bu sözlük ADIMLA değil HAT ADIYLA aranıyor
    # (test_cihaz_eslemesi → kayit_hatti sonucu) — anahtar güncellenmediği için
    # o makinede SVP cihazı otomatik seçili GELMİYORDU. Eski anahtar ulaşılamaz
    # hale geldi (kayit_makine_ad her zaman GÜNCEL listeden okur), o yüzden
    # bırakılmadı. HAT ADI DEĞİŞTİRİLİRSE BURASI DA DEĞİŞMELİ.
    ('TK1', 'tel',     'Otomatik Pres Makinesi'): [41],    # PP OTOMATIK SPIRAL PRESLEME
}


def test_cihaz_eslemesi(lokasyon, bolum, hat):
    """(lokasyon, bolum, hat) → (device_id listesi, bolum_eslenmis_mi).

    Dönen liste boş + bolum_eslenmis True  → bu hatta test cihazı YOK (kutu gizlenir).
    Dönen liste boş + bolum_eslenmis False → eşleme tanımlanmamış (eski davranış:
                                             tüm cihazlar listelenir).
    """
    lok = (lokasyon or 'TK2').upper()
    bol = (bolum or '').strip()
    hat_ad = (hat or '').strip()
    bolum_eslenmis = any(k[0] == lok and k[1] == bol for k in TEST_CIHAZ_ESLEME)
    if not bolum_eslenmis:
        return [], False
    return (list(TEST_CIHAZ_ESLEME.get((lok, bol, hat_ad))
                 or TEST_CIHAZ_ESLEME.get((lok, bol, None))
                 or []), True)


# CİHAZIN FIRMWARE'DE BİLDİRDİĞİ BÖLÜM (kullanıcı 2026-08-20).
# YF1 ve TK1-M4 modülleri montaj olarak flash'lı ve pilot.db'ye bolum='montaj'
# yazıyor; ama artık TEL'in son montaj hattında kullanılıyorlar (butonlar 4 ve 5).
# Sayım (bolum, robot_no) ikilisiyle yapıldığı için kaydın bölümü ('tel') ile
# sorgulanırsa HİÇ PULSE BULUNAMAZ ve sayaç sessizce 0 okurdu.
# Yeniden flash GEREKMESİN diye çeviri burada.
_CIHAZ_FW_BOLUM = {'YF1': 'montaj', 'TK1-M4': 'montaj'}


def _fw_bolum(bolum, cihaz):
    """Pilot DB'de bu cihazın sinyalleri hangi bölüm adıyla duruyor?"""
    return _CIHAZ_FW_BOLUM.get(cihaz, bolum)


def _sayac_cihazi(bolum, robot_no, istasyon=0):
    """Vardiya hattı + üretim kaydı istasyonundan pilot.db CIHAZ robot_no'sunu bulur.
    - pres / plastik: hat sabit, MAKİNE istasyondan gelir (pres 1=Abkant 1 ... 10=Bros;
      plastik 1=320T ... 4=Sizdirmazlik Test). istasyon 0 ise (eski kayıtlar: makine
      vardiyada seçiliyordu) hat adı aynen kullanılır → geriye dönük uyum korunur.
    - diğer bölümler: hat→cihaz eşlemesi (LF-LFP→YF1), yoksa hattın kendisi."""
    ad = kayit_makine_ad(robot_no, istasyon)
    if ad:
        # Hat→cihaz eşlemesi kayıt hattına da uygulanır (TK1 montajda LF-LFP→YF1)
        return HAT_SAYAC_CIHAZI.get(ad, ad)
    return HAT_SAYAC_CIHAZI.get(robot_no, robot_no)


def _sayac_destekli(bolum, robot_no, istasyon=0):
    """KAYIT düzeyi: bu üretim kaydı için otomatik sensör sayımı var mı (allowlist)?
    KATI — pres'te makine (istasyon) çözülemiyorsa False döner. Aksi halde makinesiz
    kayıt 'auto' işaretlenir, sayım hep 0 okur ve gerçek ok_adet'i EZERDİ."""
    return _sayac_cihazi(bolum, robot_no, istasyon) in SAYAC_AUTO_CIHAZLAR


def _sayac_destekli_bolum(bolum, robot_no):
    """VARDİYA düzeyi UI ipucu: bu vardiyada sensör sayımı mümkün mü? pres'te makine
    üretim kaydında seçildiğinden bölümdeki herhangi bir sayaçlı makine yeterlidir
    (mobil sensör rozeti/sıfırla butonu vardiya açılışında da görünsün)."""
    makineler = HAT_MAKINELERI.get(str(robot_no or '').strip())
    if makineler:
        return any(HAT_SAYAC_CIHAZI.get(m, m) in SAYAC_AUTO_CIHAZLAR for m in makineler)
    return _sayac_destekli(bolum, robot_no, 0)

# Geçerli bölüm anahtarları — TEK kaynak. isleme/lazer/pres (2026-07): TK2'ye eklenen
# yeni bölümler; sayaç/andon/iş takibi YOK, sadece vardiya + üretim girişi + rapor.
# Yeni bölüm eklerken: import_excel.BOLUM_SAYFA + mobil/dashboard/rapor template
# toggle'ları da güncellenmeli (anahtarlar ASCII slug — URL/CSS class/JS map'lerde kullanılır).
GECERLI_BOLUMLER = ('kaynak', 'montaj', 'metal', 'isleme', 'lazer', 'pres', 'plastik', 'tel',
                    'depo', 'kalite')   # son ikisi faaliyet bölümü (KUR.FAALIYET_BOLUMLERI)
BOLUM_AD = {
    'kaynak': 'Robot Kaynak',
    'montaj': 'Montaj',
    'metal':  'Metal Enjeksiyon',
    'isleme': 'İşleme',
    'lazer':  'Lazer Kesim',
    'pres':   'Pres Abkant',
    'plastik': 'Plastik Enjeksiyon',
    'tel':    'Tel Üretimi',
    'depo':   'Depo / Sevkiyat',
    'kalite': 'Kalite',
}

# ── TEL ÜRETİMİ PROSES ADIMLARI (TK1, 2026-08-04) ──────────────────────────
# Bir tel referansı birden çok HATTAN geçer; her adımı ayrı kaydedilir.
# 2026-08-19: adım artık vardiyanın değil ÜRETİM KAYDININ hattından gelir
# (bkz. KAYITTA_HAT) — aynı operatör aynı vardiyada birden çok adım kaydedebilir.
#
# HİÇBİR ADIM ZORUNLU DEĞİL (kullanıcı 2026-08-19: "her üründe otomatik hazırlık
# yapılmak zorunda değil"). Referans bazlı proses tanımı (referans_listesi.
# tel_adimlar) 2026-08-04'te TERK EDİLDİ: kapaması/son montajı dışarıda yapılacak
# ürünler sabit değil. Yapılmayan adımın kaydı hiç açılmaz, raporda '—' görünür.
#
# ⚠ ESKİ KURAL DEĞİL: "üretim yalnız SON adımda sayılır" kuralı KALDIRILDI. Çoklu
# sayım artık KOD EKİYLE çözülüyor (her adım '… KAPAMA' gibi ayrı kodda toplanır)
# ve rapor ürün bazlı adım kırılımı veriyor — adımlar tek toplamda birleştirilmez.
# Yarı/tam otomatik AYNI SIRADA iki alternatif hattır (ürün hangisine düşerse).
# Tanımlar tel_proses.py'de — mail_raporu.py ve oee.py de aynı kuralı kullanıyor,
# app.py'yi import edemedikleri için (Flask'ı ayağa kaldırır) ortak modüle taşındı.
# (import DOSYA BAŞINDA — TK1_ROBOT_NOLARI yukarıda TEL_HATLARI'nı kullanıyor.)

# Push bildirim alıcıları — bölüme yeni referans/launch eklendiğinde kimin
# telefonuna bildirim gitsin. İsimler operatorler tablosundaki adlarla
# (harf/Türkçe karakter duyarsız) eşleştirilir. Yeni alıcı: buraya ekle.
BILDIRIM_ALICILARI = {
    'kaynak': ['Cihan Zilci', 'Mevlüt Bora'],
    'montaj': ['Mustafa Kuş'],
}
