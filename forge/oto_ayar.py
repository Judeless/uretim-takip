# -*- coding: utf-8 -*-
"""oto_config.json okuma/yazma ve teknik uyarı maili."""
import json
import os
from datetime import datetime

from forge.cekirdek import KOK


# ─────────────────────────────────────────────────────────────
# OTOMATİK AKŞAM KOŞULARI (kullanıcı 2026-07-27):
#   16:45 — açık TA 02→01 transferlerinin TÜMÜ robotla iptal edilir (07>01,
#           satır başına 2 + Enter, Shift+F4). Kullanıcı kararı: hepsi.
#   17:10 — günün TÜM teyit kuyruğu: launch teyitleri (A / tamamlayana S) +
#           CFI girişleri + hurda COP. Bugün dahil (gün 17:00'da bitmiş sayılır).
# Emin olunamayan satırlar GÖNDERİLMEZ → as400_oto_kosu 'sabah_kontrol'
# listesine yazılır; dashboard teyit sayfasındaki "Sabah Kontrol" paneli gösterir.
# MAKİNE GUARD'I: yalnız teyit-agent'lı makinede koşar (server). Laptop'ta app
# açık kalsa bile çifte koşu OLMAZ (agent 127.0.0.1:5010 yalnız server'da).
# ─────────────────────────────────────────────────────────────
_OTO_CONFIG_YOL = os.path.join(KOK, 'as400', 'oto_config.json')
_OTO_VARSAYILAN = {
    # oturum (2026-12-03): robotun kullandığı PCOMM oturum harfi. Sunucuda A/B asılı
    # kalıp yeni pencereler C/D açılınca panelden değiştirilir (restart gerekmez).
    'transfer_iptal': {'etkin': True, 'saat': '16:45', 'gunler': 60, 'dryrun': False, 'oturum': 'B'},
    # Kod Sorgu › 📐 Teknik resim (2026-12-15): CAD paylaşımının kök(ler)i — dizin buradan kurulur
    'teknik_resim':   {'kokler': [r'\\192.168.1.17\pccad\CADAS400']},
    'oto_teyit':      {'etkin': True, 'saat': '17:10', 'gunler': 3},
    # ERKEN TEYİT (2026-08-18, kullanıcı isteği): operatör bir referansı
    # "tamamlandı" işaretleyince gecikme_dk sonra o referansın teyidi gün
    # İÇİNDE gönderilir; gün sonunu beklemez.
    # VARSAYILAN KAPALI — bu, ERP'ye gün içinde YAZAN yeni bir otomasyon.
    # Sahada bir kez izlenmeden kendiliğinden başlamamalı (oto_config.json'da
    # etkin:true ile açılır, restart gerekmez — her turda taze okunur).
    'erken_teyit':    {'etkin': False, 'gecikme_dk': 5, 'kontrol_dk': 2},
    # TEYİT-AGENT NÖBETİ (kullanıcı 2026-08-27): agent/PCOMM interaktif oturumda
    # yaşadığı için sunucu yeniden başlarsa kimse fark etmeden günlerce ölü
    # kalabiliyor (hafta sonu olayı). Nöbetçi bunu dakikalar içinde maille haber
    # verir. 'alicilar' boşsa mail SMTP gönderen adresine (şirket kutusu) gider.
    # LAUNCH TEYİDİNİ (rientro) EKRAN ROBOTU yerine IT'nin staging tablosuyla ver
    # (Simone Rota: COFLEFORGE.BPRCF0I; program ~2 sn'de işler, J0STAT/J0NOTE geri
    # yazar — 2026-09-22'de test ortamında uçtan uca doğrulandı).
    # VARSAYILAN KAPALI. canli_onay: program 28.09.2026 10:00 (İtalya saati)
    # tarihine kadar TEST veritabanına (COFLETKPR) bakıyordu; o saatten önce
    # açılırsa teyit canlı ERP'ye DÜŞMEZ ve satırlar '01E' ile reddedilir.
    'teyit_import':   {'etkin': False, 'canli_onay': False, 'bekleme_sn': 60},
    # İTALYA'DAKİ IMPORT PROGRAMININ ÇALIŞMA SAATİ (2026-11-13): BPRCF0I/BMMAF0I'yi
    # işleyen iş İtalya saatiyle ~06:00'da başlıyor. 25.10'daki saat değişiminden
    # beri bu TR 08:00 (önce 07:00) — 07:xx gönderimleri 60 sn bekleyip 'işlenmedi'
    # düşüyor, satır tabloda kalıp program açılınca SONRADAN işleniyordu. Bu saatten
    # önce tabloya yazılmaz. bitis boş = sınır yok (akşam sınırı henüz bilinmiyor).
    'import_program': {'baslangic': '06:00', 'bitis': '', 'saat_dilimi': 'Europe/Rome'},
    # KAYNAK PLANI (kullanıcı 2026-09-30): AS400'den kur + stokları yenile günde
    # iki kez OTOMATİK; üretilebilir adedi ARTAN ve emir açılması gereken
    # referanslar push (operatör adı) ve/veya mail ile duyurulur. Alıcılar
    # panelden girilir; saat değişikliği restart ister.
    'kaynak_plan':    {'etkin': True, 'saatler': ['07:00', '13:00'], 'ufuk_gun': 42,
                       'bildirim_push': [], 'bildirim_mail': []},
    # MONTAJ PLANI — TK2 (kullanıcı 2026-09-30): kaynak planının eşi. Depolar
    # burada BOŞ = KP_PROFILLER varsayılanı (mamul 01W+01D, alt parça
    # 01D+CF2+MK2+MT2); panelden girilirse onu ezer.
    'montaj_plan':    {'etkin': True, 'saatler': ['07:05', '13:05'], 'ufuk_gun': 42,
                       'bildirim_push': [], 'bildirim_mail': [],
                       'ref_depolar': [], 'alt_depolar': [], 'kisit_disi_parcalar': [],
                       'eksi_dusulen': []},
    # METAL ENJEKSİYON PLANI — TK2 (kullanıcı 2026-10-01): aynı motor. Boş liste =
    # KP_PROFILLER['metal'] varsayılanı; panelden girilirse onu ezer.
    'metal_plan':     {'etkin': True, 'saatler': ['07:10', '13:10'], 'ufuk_gun': 42,
                       'bildirim_push': [], 'bildirim_mail': [],
                       'ref_depolar': [], 'alt_depolar': [], 'kisit_disi_parcalar': [],
                       'eksi_dusulen': []},
    # TEL ÜRETİMİ — TK1 (kullanıcı 2026-12-08): aynı motor. Boş liste =
    # KP_PROFILLER['tk1tel'] varsayılanı (alt parça CF2 + MK + 01); panelden girilirse ezer.
    'tk1tel_plan':    {'etkin': True, 'saatler': ['07:20', '13:20'], 'ufuk_gun': 42,
                       'bildirim_push': [], 'bildirim_mail': [],
                       'ref_depolar': [], 'alt_depolar': [], 'kisit_disi_parcalar': [],
                       'eksi_dusulen': []},
    # GECE VERİTABANI YEDEĞİ (2026-12-24, db_yedek.py): klasor boş = uygulamanın yanındaki
    # yedek/db. ikinci_klasor panelden girilir (Sistem Durumu): başka disk / paylaşım.
    'db_yedek':       {'etkin': True, 'saat': '02:30', 'klasor': '', 'ikinci_klasor': '', 'gun': 14, 'ay': 12},
    'agent_nobeti':   {'etkin': True, 'kontrol_dk': 10, 'hatirlatma_saat': 6,
                       'alicilar': []},
    # CFI/COP'u EKRAN ROBOTU yerine IT'nin staging tablosuyla yaz (Simone Rota,
    # 2026-09-07: COFLEFORGE.BMMAF0I; program 10 sn'de bir işler, MGSTAT/MGNOTE
    # geri yazar). VARSAYILAN KAPALI: önce panelden deneme satırı, sonra
    # oto_config.json'da etkin:true. dogrulama_bmmaf0: test veritabanında
    # hareket üretim BMMAF0'da GÖRÜNMEZ → kapalı; canlıya geçince açılır.
    # canli_onay: IT programı ŞİMDİLİK TEST veritabanına (COFLETKPR) yazıyor.
    # etkin:true yapılırsa 17:10 koşusu CFI/COP'u test DB'ye yazar, üretim
    # ERP'de stok GİRİLMEZ — sessiz kayıp. canli_onay:true (IT canlıya aldı
    # teyidiyle) olmadan etkin DİKKATE ALINMAZ.
    # tarih_gonder: ekran robotu hareket tarihini BUGÜN olarak girer; üretim
    # tarihini göndermek hareketi geçmişe tarihler (dönem/mükerrer kontrolü
    # etkilenir) — IT ile netleşene kadar kapalı, program bugünü alır.
    # causals: programın kabul ettiği causal'lar (Simone 2026-09-08: "for the
    # moment import program accepts just CFI"). Listede olmayan causal (COP)
    # ekran robotuyla gitmeye devam eder. Simone 2026-10-07: "now bmmaf0i procedure
    # can receive COP movements" → panelden '♻ COP'u da import'a al' ile eklenir
    # (varsayılan bilerek CFI: önce tek satır deneme, sonra anahtar).
    'cfi_import':     {'etkin': False, 'canli_onay': False, 'kutuphane': 'COFLEFORGE',
                       'tablo': 'BMMAF0I', 'bekleme_sn': 60, 'dogrulama_bmmaf0': False,
                       'tarih_gonder': False, 'causals': ['CFI'],
                       # kullanici: import INSERT profili (İtalya IT 2026-09-09: COFLEFORGE).
                       # Şifresi kasada ayrı kayıt (kaydet_sifre.py COFLEFORGE); okuma/robot EMREDTK.
                       'kullanici': 'COFLEFORGE'},
}


# oto_config.json son okuma hatasi (bos = sorun yok). Sabah Kontrol paneli okur.
_OTO_CONFIG_HATA = {'mesaj': '', 'zaman': ''}


def _oto_config():
    """oto_config.json + varsayılanlar. utf-8-sig: BOM toleransı (mail_config dersi)."""
    cfg = json.loads(json.dumps(_OTO_VARSAYILAN))   # derin kopya
    try:
        with open(_OTO_CONFIG_YOL, encoding='utf-8-sig') as f:
            dosya = json.load(f) or {}
        for k, v in dosya.items():
            if isinstance(v, dict) and k in cfg:
                cfg[k].update(v)
    except FileNotFoundError:
        pass
    except Exception as e:
        # BOZUK CONFIG SESSIZ KALMASIN (2026-08-18): tek bir eksik virgül bile
        # TÜM dosyayı düşürür ve tüm ayarlar varsayılana döner — kullanıcı
        # "erken teyit'i açtım" sanırken hiçbir şey değişmemiş olur (yaşandı).
        # Hata modülde tutulur; Sabah Kontrol paneli bunu ekranda gösterir.
        _OTO_CONFIG_HATA['mesaj'] = str(e)
        _OTO_CONFIG_HATA['zaman'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(f'[OTO] oto_config.json okunamadı ({e}) — varsayılanlar kullanılıyor')
        return cfg
    _OTO_CONFIG_HATA['mesaj'] = ''      # basarili okuma -> hata temizlenir
    return cfg


def _oto_config_yaz(cfg):
    with open(_OTO_CONFIG_YOL, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _teknik_uyari_mail(konu, govde):
    """Teknik (bakım) uyarısı gönderir. Günlük rapor alıcılarına DEĞİL:
    'agent_nobeti.alicilar' listesine, o da boşsa SMTP gönderen adresine —
    yönetim raporu okuyanların kutusuna teknik alarm düşmesin."""
    try:
        import mail_raporu as _mr
        cfg = _mr.config_yukle()
        if not cfg or not cfg.get('etkin'):
            return False, 'mail yapılandırılmamış'
        if not _mr.host_uygun(cfg):
            return False, 'bu makine gönderim için yetkili değil (sadece_host)'
        alicilar = [a for a in ((_oto_config().get('agent_nobeti') or {}).get('alicilar') or []) if a]
        if not alicilar and cfg.get('gonderen'):
            alicilar = [cfg['gonderen']]
        if not alicilar:
            return False, 'alıcı yok'
        if _mr.yontem_al(cfg) == 'outlook':
            _mr._outlook_gonder(alicilar, konu, govde, None, None)
        else:
            _mr._smtp_gonder(cfg, alicilar, konu, govde, None, None)
        return True, ', '.join(alicilar)
    except Exception as e:
        return False, f'{type(e).__name__}: {e}'
