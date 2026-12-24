# -*- coding: utf-8 -*-
"""AS400 ortak: kilit, agent, ekran robotu, import modülü, hata sınıflama."""
import threading as _threading
import os
from datetime import datetime, timedelta

from forge.cekirdek import KOK
from forge.oto_ayar import _oto_config


# ── AS400 teyit GÖNDERİMİ (yazma) ──
# Session B'yi tek seferde tek istek sürebilir (fiziksel tek ekran) → global kilit.
_AS400_KILIT = _threading.Lock()
# Nazik durdurma bayrağı: kullanıcı "Durdur"a basınca set edilir. Döngü HER satır
# başında kontrol eder → set ise kalan satırlar 'atlandi'. Çalışan cscript ASLA
# kill edilmez (record-lock riski); mevcut launch biter, SONRAKİLERE geçilmez.
_AS400_DURDUR = _threading.Event()

# ── TEYIT-AGENT KÖPRÜSÜ (2026-07-24) ──
# Server'da app NSSM SERVİSİ olarak Session 0'da koşar; PCOMM (pcsws.exe) ise RDP
# kullanıcı oturumundadır. Session 0'dan başlatılan cscript PCOMM oturumlarını GÖREMEZ
# (Windows oturum izolasyonu) → robot, RDP oturumunda koşan as400/teyit_agent.py'ye
# HTTP ile devredilir (127.0.0.1:5010). Agent yoksa (laptop/interaktif) yerel subprocess
# — config dosyası YOK, tespit otomatik (localhost probe; agent kapalıysa anında reddedilir).
_TEYIT_AGENT_URL = 'http://127.0.0.1:5010'


def _teyit_agent_var():
    try:
        import requests
        r = requests.get(_TEYIT_AGENT_URL + '/durum', timeout=1.5)
        return r.status_code == 200 and (r.json() or {}).get('agent') == 'cofle-teyit'
    except Exception:
        return False


def _teyit_agent_durum():
    """Agent + oturum gözcüsü sağlığı — panel rozetinin ayrıntılı hâli.

    NEDEN (kullanıcı 2026-08-27: "hafta sonu AS400 hataya geçtiğinde bu sabah
    geldiğimde otomatik bağlanmamıştı"): gözcünün açık olup olmadığı, en son ne
    zaman kontrol ettiği ve NEDEN başarısız olduğu yalnızca sunucudaki agent
    konsolunda görünüyordu — RDP'ye girmeden bilinemiyordu. Agent /durum bunu
    zaten veriyor, panele taşımak teşhisi uzaktan yapılabilir kılar."""
    try:
        import requests
        r = requests.get(_TEYIT_AGENT_URL + '/durum', timeout=1.5)
        j = r.json() or {}
        if r.status_code == 200 and j.get('agent') == 'cofle-teyit':
            return {'agent': True, 'gozcu': j.get('gozcu') or {}}
    except Exception:
        pass
    return {'agent': False, 'gozcu': {}}


def _import_canli(ad, causal=None):
    """oto_config'teki import yolu (cfi_import / teyit_import) CANLI mı? etkin +
    canli_onay ikisi birden; causal verilirse o causal'ı da kabul etmeli."""
    c = _oto_config().get(ad) or {}
    if not (c.get('etkin') and c.get('canli_onay')):
        return False
    return causal is None or causal in (c.get('causals') or ['CFI'])


def _italya_saati(saat_dilimi='Europe/Rome'):
    """İtalya'nın şu anki duvar saati (naive). tzdata yoksa AB yaz saati kuralı elle:
    Mart'ın son pazarı 01:00 UTC → Ekim'in son pazarı 01:00 UTC arası UTC+2, dışı UTC+1."""
    from datetime import timezone
    utc = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return utc.astimezone(ZoneInfo(saat_dilimi)).replace(tzinfo=None)
    except Exception:
        def son_pazar(ay):
            d = datetime(utc.year, ay, 31, 1, 0, tzinfo=timezone.utc)
            return d - timedelta(days=(d.weekday() + 1) % 7)
        yaz = son_pazar(3) <= utc < son_pazar(10)
        return (utc + timedelta(hours=2 if yaz else 1)).replace(tzinfo=None)


def _import_program_kapali():
    """'' = İtalya'daki import programı çalışma saatinde; değilse gösterilecek gerekçe.

    Program BPRCF0I/BMMAF0I'yi İtalya saatiyle ~06:00'dan itibaren işliyor. Saatten önce
    yazılan satır 60 sn bekleyip 'işlenmedi' düşüyor, tabloda kalıp program açılınca
    SONRADAN işleniyordu (13.11 07:21–07:28: 2621GW, 4682W, 2521W). Log 'hata' kaldığı
    için panel aynı adedi yeniden öneriyor → ikinci gönderim ERP'ye mükerrer girerdi."""
    c = _oto_config().get('import_program') or {}

    def dk(s):
        try:
            h, m = (int(x) for x in str(s).split(':'))
            return h * 60 + m
        except (TypeError, ValueError):
            return None
    bas, bit = dk(c.get('baslangic')), dk(c.get('bitis'))
    if bas is None and bit is None:
        return ''
    try:
        it = _italya_saati(c.get('saat_dilimi') or 'Europe/Rome')
    except Exception:
        return ''
    simdi = it.hour * 60 + it.minute
    if (bas is None or simdi >= bas) and (bit is None or simdi < bit):
        return ''
    fark = int(round((datetime.now() - it).total_seconds() / 3600))      # TR − İtalya

    def tr(v):
        v = (v + fark * 60) % 1440
        return f'{v // 60:02d}:{v % 60:02d}'
    aralik_it = (c.get('baslangic') or '00:00') + (f"–{c['bitis']}" if bit is not None else '')
    aralik_tr = tr(bas or 0) + (f'–{tr(bit)}' if bit is not None else '')
    return (f"İtalya'daki import programı şu an çalışmıyor (çalışma saati {aralik_tr} TR = "
            f"{aralik_it} İtalya; İtalya'da saat {it:%H:%M}). Satır tabloya YAZILMADI — "
            f"program açılınca tekrar gönderin.")


def _ekran_robotu_gerekli():
    """Teyit akışları (RPR launch teyidi + CFI + COP) hâlâ 5250 EKRAN ROBOTUNA mı muhtaç?

    Kullanıcı 2026-10-12: RPR/CFI/COP artık IT'nin import tablolarından gidiyor
    (BPRCF0I + BMMAF0I) — "uzak erişim bilgisayarındaki AS400'ün açık olması
    kontrolüne ve giriş denemesine gerek yok; bağlantı kurulamadı mailleri de
    gelmesin." Üçü de import ile CANLIYSA teyit için PCOMM/teyit-agent gerekmez:
    oto koşular agent'ı BEKLEMEZ (eskiden agent yoksa sessizce atlıyordu), oturum
    ön kontrolü (sign-on) yapılmaz, nöbet maili atılmaz. Biri robota dönerse (import
    kapatılırsa) eski davranış kendiliğinden geri gelir.
    Transfer iptali (16:45) HÂLÂ ekran robotudur — bu karara dahil değil."""
    return not (_import_canli('teyit_import')
                and _import_canli('cfi_import', 'CFI')
                and _import_canli('cfi_import', 'COP'))


def _oturum_0_mi():
    """App bir Windows SERVİSİ olarak mı koşuyor (Session 0)? Sunucuda cofle-app
    NSSM servisi Session 0'dadır; PCOMM pencereleri promanage'ın RDP oturumunda.
    Oturum izolasyonu yüzünden servisin başlattığı cscript PCOMM'u GÖREMEZ —
    bu yüzden teyit-agent var (bkz. as400/SERVER_AS400_KURULUM.md).
    Belirlenemezse False (laptop davranışı) döner."""
    try:
        import ctypes
        sid = ctypes.c_ulong()
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return sid.value == 0
    except Exception:
        pass
    return False


def _robot_log_kuyrugu(saniye=240, satir=4):
    """Robotun KENDİ log dosyasının son satırları (2026-08-17).

    teyit_gir.js/cfi_gir.js daha PCOMM'a dokunmadan ÖNCE
    as400/teyit_loglari/<zaman>_<launch>.txt dosyasını açar ve her adımı oraya da
    yazar. Robot stdout üretmeden öldüğünde tek kanıt bu dosyadır; app buraya hiç
    bakmıyordu. Dosya YOKSA script daha log satırına gelmeden düşmüş demektir
    (bunu da söylüyoruz — 'sessiz' hatanın en ayırt edici işareti)."""
    try:
        import time
        d = os.path.join(KOK, 'as400', 'teyit_loglari')
        if not os.path.isdir(d):
            return ''
        simdi = time.time()
        yeni = [(os.path.getmtime(os.path.join(d, f)), f) for f in os.listdir(d)
                if f.lower().endswith('.txt')]
        yeni = [(m, f) for m, f in yeni if (simdi - m) <= saniye]
        if not yeni:
            # SEBEP İDDİA ETME: dosya yokluğu tek başına cscript/WSH sorunu demek
            # değil (ör. ECL37110'da script log satırına gelemeden de düşebilir).
            return ('  · Robot log dosyası oluşmadı (as400\\teyit_loglari) — script log '
                    'satırına gelmeden düşmüş.')
        m, f = max(yeni)
        with open(os.path.join(d, f), 'r', encoding='cp1254', errors='replace') as fh:
            satirlar = [l.strip() for l in fh if l.strip()]
        if not satirlar:
            return (f'  · Robot logu ({f}) BOŞ — script log dosyasını açtı ama tek satır '
                    f'yazamadan düştü (PCOMM.autECLSession / Session B bağlanamadı).')
        son = ' | '.join(satirlar[-satir:])[:400]
        return f'  · Robot logu ({f}) son satırlar: {son}'
    except Exception as e:
        return f'  · Robot logu okunamadı: {e}'


def _robot_sessiz_mesaj(yol, rc, hata_cikti):
    """Robot HİÇ stdout üretmedi → sebebi anlaşılır yaz (2026-08-17).

    NEDEN: cscript'in stderr'i yakalanıyordu ama HİÇ KULLANILMIYORDU; stdout boş
    olunca satır "Robot iptal:" diye BOMBOŞ bir mesajla loglanıyordu. 14 satırın
    14'ü aynı boş mesajla düşüp operatöre tek bir ipucu vermiyordu.
    En sık sebep: teyit_gir.js'in 2. satırındaki
        new ActiveXObject("PCOMM.autECLSession") / SetConnectionByName("B")
    PCOMM kapalı/oturum açılmamışsa FIRLATIR → JScript hatası stderr'e gider,
    stdout boş kalır (SONUC= satırı hiç basılmaz)."""
    st = ' '.join((hata_cikti or '').split())[:300]
    # ECL37110 = "emulasyon arayuzu kullanilamiyor" (2026-08-17 sahada gorulen hata,
    # PCOMM Italyanca: 'Interfaccia di emulazione non disponibile'). COM nesnesi
    # OLUSUYOR (yani PCOMM KURULU) ama o Windows oturumunda ACIK EMULATOR YOK.
    # En sik sebebi: PCOMM ile teyit-agent FARKLI RDP oturumlarinda (ya da PCOMM
    # hic acik degil). cscript bu hatada bile 0 ile cikar — rc'ye guvenme.
    if 'ECL37110' in st or 'emulazione' in st.lower() or 'emulation interface' in st.lower():
        return (f'PCOMM emülasyon arayüzü YOK (ECL37110) — PCOMM kurulu ama robotun '
                f'çalıştığı Windows oturumunda AÇIK bir emülatör oturumu bulunamadı. '
                f'Genelde PCOMM ile teyit-agent FARKLI RDP oturumlarındadır: sunucuda '
                f'`query session` ile promanage\'ın KAÇ oturumu olduğuna bakın, fazlasını '
                f'logoff edin; A+B pencerelerini agent\'ın koştuğu oturumda açıp sign-on '
                f'yapın (as400\\Robot_Tani.bat bunu yerinde gösterir).' + _robot_log_kuyrugu())
    pcomm_kokusu = (not st) or any(k in st for k in (
        'PCOMM', 'autECL', 'ActiveX', '80040154', '800401F3', 'SetConnectionByName',
        'Automation', 'sunucu'))
    # NOT: mesajda cp1254 DIŞI karakter kullanma (ok/emoji). Bu metin sunucu
    # konsoluna da düşebiliyor; '➜' orada UnicodeEncodeError veriyordu.
    ipucu = (' >> PCOMM Session B AÇIK ve OTURUM AÇILMIŞ olmalı. Sunucuya RDP ile girip '
             'A+B pencerelerini açın, sign-on yapın, teyit-agent penceresinin ayakta '
             'olduğunu görün, sonra RDP\'yi LOGOFF değil DISCONNECT edin '
             '(bkz. as400/SERVER_AS400_KURULUM.md · madde 7).') if pcomm_kokusu else ''
    # "AS400'e hiçbir şey yazılmadı" DEME: burada bunu bilemeyiz (çıkış kodu 0 ise
    # script kendini başarılı sanmış olabilir). Yazılıp yazılmadığını çağıran,
    # BPROF0 teyitli değerini önce/sonra okuyarak söyler.
    return (f'Robot hiç çıktı üretmedi ({yol}, çıkış kodu {rc}).'
            + (f' Robot hatası: {st}' if st else '')
            + ipucu + _robot_log_kuyrugu())


def _as400_robot_calistir(script_dosya, args, timeout_sn):
    """Robot cscript'ini çalıştır (agent varsa onda, yoksa yerel).
    Döner: (cikti:str, hata:str|None) — hata doluysa satır 'hata' olarak loglanmalı.
    KRİTİK: agent'a istek GİTTİKTEN sonra bağlantı koparsa yerel TEKRAR DENENMEZ
    (robot agent'ta hâlâ koşuyor olabilir → çift giriş riski)."""
    args = [str(a) for a in args]
    if _teyit_agent_var():
        try:
            import requests
            r = requests.post(_TEYIT_AGENT_URL + '/calistir',
                              json={'script': script_dosya, 'args': args, 'timeout': timeout_sn},
                              timeout=(3, timeout_sn + 15))
            if r.status_code == 200:
                j = r.json() or {}
                cikti = j.get('cikti') or ''
                if not cikti.strip():
                    # Agent cscript'i çalıştırdı ama stdout BOŞ → script başlarken
                    # fırlamış (çoğunlukla PCOMM/Session B yok). rc + stderr ile anlat.
                    return '', _robot_sessiz_mesaj('teyit-agent', j.get('rc'), j.get('hata_cikti'))
                return cikti, None
            if r.status_code == 504:
                return '', f'Robot zaman aşımı ({timeout_sn} sn) — sıradakine geçildi'
            return '', f'Teyit-agent hatası (HTTP {r.status_code}): {(r.json() or {}).get("hata", "")}'
        except Exception as e:
            return '', f'Teyit-agent bağlantısı koptu ({e}) — robot durumu belirsiz, Session B\'yi kontrol edin'
    # Agent YOK. Servis olarak koşuyorsak yerel cscript PCOMM'u göremez — denemek
    # yerine sebebi söyle (eskiden denenip boş çıktıyla "Robot iptal:" yazılıyordu).
    if _oturum_0_mi():
        return '', ('Teyit-agent çalışmıyor ve uygulama Windows SERVİSİ olarak (Session 0) '
                    'koşuyor — servisin başlattığı robot PCOMM pencerelerini GÖREMEZ, teyit '
                    'verilemez. Sunucuya RDP ile girip PCOMM A+B\'yi açın, sign-on yapın ve '
                    'as400\\Teyit_Agent_Baslat.bat\'ı çalıştırın (bkz. SERVER_AS400_KURULUM.md).')
    import subprocess
    script = os.path.join(KOK, 'as400', script_dosya)
    try:
        pr = subprocess.run([r'C:\Windows\SysWOW64\cscript.exe', '//nologo', script] + args,
                            capture_output=True, timeout=timeout_sn)
        cikti = (pr.stdout or b'').decode('cp1254', errors='replace')
        if not cikti.strip():
            return '', _robot_sessiz_mesaj('yerel cscript', pr.returncode,
                                           (pr.stderr or b'').decode('cp1254', errors='replace'))
        return cikti, None
    except subprocess.TimeoutExpired:
        # Timeout → cscript KILL edilir → yarım transaction + record-lock riski;
        # sonraki satıra devam edilir (sonraki robot G0'da record-lock'u kurtarır).
        return '', f'Robot zaman aşımı ({timeout_sn} sn) — sıradakine geçildi'
    except FileNotFoundError:
        return '', (r'cscript.exe bulunamadı (C:\Windows\SysWOW64\cscript.exe) — '
                    '32-bit cscript şart (PCOMM COM 32-bit).')


# ── SESSION B ÖN KONTROLÜ (kullanıcı 2026-08-25) ────────────────────────────
# "AS400 bazen uzun süre işlem yapılmadığında düşebiliyor. Az önce teyit vermek
#  istedim bundan dolayı veremedim."
# Oturum düştüğünde BAĞLANTI AÇIK KALABİLİYOR ('Fine del lavoro' ekranı), yani
# robot bağlanır ama menüye giremez ve satır satır hata verir. Gözcü bunu 5
# dakikada bir düzeltiyor — kullanıcı o 5 dakikayı beklemesin diye TOPLU GÖNDERİM
# BAŞLARKEN bir kez kontrol edilir. oturum_ac.js sağlıklıysa 'ZATEN' deyip hemen
# döner; ölü oturumda Disconnetti + Connetti + sign-on yapar.
#
# ⚠ ASLA GÖNDERİMİ ENGELLEMEZ: agent kapalıysa / şifre kasada yoksa bu kontrol
# başarısız olur, ama satırlar yine denenir ve kendi hata mesajlarını üretir.
# Engelleseydi, çalışan bir kurulumda tek bir yan koşul tüm teyidi durdururdu.
def _as400_oturum_hazirla():
    """Session B'yi doğrula/kurtar. Döner: (durum, mesaj) — durum: OK|ZATEN|None."""
    try:
        import requests
        r = requests.get(_TEYIT_AGENT_URL + '/durum', timeout=2)
        kullanici = ((r.json() or {}).get('gozcu') or {}).get('kullanici') or ''
    except Exception as e:
        return None, f'agent durumu okunamadı ({e}) — oturum ön kontrolü atlandı'
    if not kullanici:
        return None, 'oturum_config.json içinde kullanıcı tanımlı değil — ön kontrol atlandı'
    cikti, hata = _as400_robot_calistir('oturum_ac.js', [kullanici], 180)
    if hata:
        return None, f'oturum kontrolü çalıştırılamadı: {hata}'
    if 'SONUC=OK' in cikti:
        return 'OK', 'Session B düşmüştü — yeniden bağlanıp giriş yapıldı.'
    if 'SONUC=ZATEN' in cikti:
        return 'ZATEN', 'Session B sağlıklı.'
    son = ' | '.join(l.strip() for l in cikti.splitlines() if l.strip())[-300:]
    return None, f'oturum kurtarılamadı: {son}'


def _as400_launch_durum(yil, no):
    """BPROF0'dan launch'ın (teyitli Q0QTRI, durum Q0AVAN) — bağımsız doğrulama.
    Döner: (teyitli:float|None, durum:int|None)."""
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import keyring, pyodbc
    import as400_config as _cfg
    cn = _cfg.baglan(timeout=15)   # kilit + şifresiz deneme yok (2026-09-15)
    try:
        r = cn.cursor().execute(
            "SELECT Q0QTRI, Q0AVAN FROM tkc0301F.BPROF0 WHERE Q0RED2=? AND Q0RENU=?",
            (int(yil), int(no))).fetchone()
        if not r:
            return None, None
        try:
            durum = int(str(r[1]).strip())
        except (TypeError, ValueError):
            durum = None
        return float(r[0]), durum
    finally:
        cn.close()


def _article_gecersiz_mi(article):
    """ERP article master kontrolü — robot ekrana yazmadan ÖNCE (2026-07-30).
    Döner: None (kod geçerli / doğrulanamadı) | reddetme mesajı (str).

    Master OKUNAMAZSA None döner: bilinmiyorken meşru teyidi bloklamak yanlış
    yön. Bu bir "bozuk kodu erken yakala" katmanı, tek fren değil."""
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _la
        var = _la.article_tanimli([article])
        if var is None:          # sorgu/bağlantı hatası — karar verme
            return None
        if _la.kanonik(article) in var:
            # KOD VAR AMA İPTAL Mİ? (2026-09-23): 10.300.5292C-S master'da
            # duruyordu ama A0ARAN='A' (Annullo) idi; import programı satırı
            # '[01-Item code error]' ile reddetti. Varlık kontrolü bunu görmüyor.
            try:
                iptal = _la.article_iptalleri([article])
            except Exception:
                iptal = None
            if iptal and _la.kanonik(article) in iptal:
                try:
                    aile = _la.article_canli_aile(article)
                except Exception:
                    aile = []
                return (f'ERP\'de bu kod İPTAL EDİLMİŞ (Annullo): "{article}" — '
                        f'teyit/CFI gönderimi "01-Item code error" ile reddedilir. '
                        + (f'Aynı ailede geçerli kodlar: {", ".join(aile)}. '
                           if aile else '')
                        + 'Üretimin hangi kodla teyit edileceğini planlamaya sorun; '
                          'kayıttaki referans kodunu düzeltip tekrar gönderin.')
            return None
        return (f'ERP\'de böyle bir article YOK: "{article}" — operatör kodu yanlış '
                f'yazmış olabilir (örn. kod alanına operasyon bilgisi karışmış). '
                f'Robota gönderilmedi; üretim kaydındaki referans kodunu düzeltin. '
                f'Kodun DOĞRU olduğundan eminseniz "⚠ yine de gönder" ile bu kontrolü '
                f'atlayabilirsiniz (kod gerçekten tanımsızsa robot ekrana yazamaz, '
                f'yalnız bu satır hata verir — kuyruk durmaz).')
    except Exception as e:
        print(f'[article] kontrol yapılamadı ({article}): {e}')
    return None


def _kapasite_reddi(conn, referans, uretim_tarihi, adet):
    """SON SAVUNMA (2026-07-30) — robot çalıştırmadan hemen önce, DB'den BAĞIMSIZ
    kapasite kontrolü. Döner: None (sorun yok) | reddetme mesajı (str).

    NEDEN AYRI HESAP: frontend listesi bayat olabilir, kuyruk elle POST edilebilir,
    /api/as400/teyit_gonder doğrudan çağrılabilir. Hayali stok girişini ENGELLEYEN
    asıl yer burasıdır; UI'daki Dikkat kovası yalnızca erken uyarıdır.

    Cycle time tanımsız (0/NULL) → None döner, kontrol YOK (kullanıcı kararı).
    'teyit_ver' işareti kullanıcının açık onayı → kontrol atlanır.
    Hesap hata verirse None döner: belirsizken meşru teyidi bloklamak yanlış yön
    (asıl fren zaten operatör kaydının kendisi, bu ek bir emniyet katmanı)."""
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _lk
        kanon = _lk.isaret_anahtari(referans)    # günlük işaret anahtarı (ekli yazım kendi ekiyle)
        # Kullanıcı bu satırı açıkça onayladıysa geç
        onay = conn.execute(
            "SELECT 1 FROM as400_teyit_isaret WHERE kapsam='gun' AND uretim_tarihi=? "
            "AND referans=? AND durum='teyit_ver' LIMIT 1", (uretim_tarihi, kanon)).fetchone()
        if onay:
            return None
        # O gün o referansı üreten vardiyalar + cycle time (bölüm/lokasyon eşleşmeli)
        # ct SKALAR alt-sorgu (LEFT JOIN DEĞİL): normalize aynı koda düşen birden
        # fazla referans satırı varsa JOIN satır çoğaltır (bkz. launch_esle
        # gun_uretimi'ndeki 94.LTK.340 vakası). Burada adet toplanmadığı için
        # zararı sınırlıydı ama aynı tuzağı bırakmıyoruz.
        rows = conn.execute("""
            SELECT (SELECT MAX(rl.hedef_cycle_time_sn) FROM referans_listesi rl
                     WHERE UPPER(REPLACE(rl.referans_kodu,' ','')) = UPPER(REPLACE(u.referans_kodu,' ',''))
                       AND COALESCE(rl.bolum,'kaynak') = COALESCE(v.bolum,'kaynak')
                       AND COALESCE(rl.lokasyon,'TK2') = COALESCE(v.lokasyon,'TK2')) ct,
                   v.id vid,
                   COALESCE(v.toplam_sure_dk,0) sure_dk,
                   COALESCE(v.baslangic_saati,'') b, COALESCE(v.bitis_saati,'') e
            FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id
            WHERE v.tarih = ?
              AND UPPER(REPLACE(u.referans_kodu,' ','')) = UPPER(REPLACE(?,' ',''))
        """, (uretim_tarihi, referans)).fetchall()
        if not rows:
            return None
        ct = 0.0
        sureler = {}
        for r in rows:
            try:
                c = float(r['ct'] or 0)
            except (TypeError, ValueError):
                c = 0.0
            if c > 0 and ct <= 0:
                ct = c
            sureler[r['vid']] = _lk._vardiya_suresi_dk(r['sure_dk'], r['b'], r['e'])
        if ct <= 0:
            return None                       # referans tanımsız → kontrol yok
        sure_dk = sum(v for v in sureler.values() if v and v > 0) or _lk.KAPASITE_VARSAYILAN_DK
        teorik = (sure_dk * 60.0) / ct
        azami = teorik * _lk.KAPASITE_TOLERANS
        if adet > azami:
            gerek = (adet * ct) / 3600.0
            return (f'KAPASİTE AŞIMI — {adet} adet × {ct:g} sn = {gerek:.1f} saat gerekir, '
                    f'vardiya {sure_dk / 60.0:.1f} saat (makul üst sınır ~{int(azami)} adet). '
                    f'Operatör kaydı hatalı olabilir; doğruysa panelden "➕ teyit ver" ile onaylayın.')
    except Exception as e:
        print(f'[kapasite] kontrol yapılamadı ({referans} {uretim_tarihi}): {e}')
    return None


def _operator_eki_engeli(referans, article=''):
    """Bu satır ERP'ye yazılmamalı mı? Gerekçe metni | '' (yazılabilir).

    SON SAVUNMA HATTI (kullanıcı 2026-08-27): kuyruk motoru bu satırları zaten
    HARİÇ'e ayırıyor, ama panel açık kalmış eski bir listeyi ya da elle
    işaretlenmiş bir satırı gönderebilir. ERP'ye yazan üç çekirdek de burada
    durur — kurallar tek yerde (launch_esle) tanımlı.

    İKİ KURAL: (1) tamir/punta/rework eki, (2) kullanıcının teyit dışı tuttuğu
    referans listesi. İkisi de yalnız REFERANS METNİNE bakar; tesis/bölüm
    gerekmez, dolayısıyla bu kontrol satırda bölüm bilgisi olmasa da çalışır."""
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
        if _le.teyit_disi_kod(referans):
            return ('Bu referans teyit dışı tutuluyor '
                    '(kullanıcı listesi 2026-09-08)')
        ek = _le.operator_eki(referans, article) or (
            'rework' if _le.rework_mi(referans, article) else '')
    except Exception as e:
        print(f'[TEYIT] teyit-disi kontrolu yapilamadi: {e}')
        return ''
    if not ek:
        return ''
    return (f'"{ek}" ekli referans — tamir/punta/rework üretimi ERP'
            "'" f'ye teyit edilmez (kullanıcı kuralı 2026-08-27)')


def _hata_kontrole_ayir(conn, satirlar, sonuclar, bas, kullanici):
    """GÖNDERİMDE HATA ALAN SATIR TEKRAR DENENMEZ (kullanıcı 2026-10-14: "erken turda ya da
    sonrasında hata alan bir referansı tekrar deneme. Kontrol kısmına ayır").

    10.300.6680b'de (küçük harf) AS400 reddi her erken turda yeniden gönderildi (13.10: 275
    kez, IT tablosunda her seferinde hatalı satır); 'ERP'de article YOK' kodları da aynı.
    sonuclar[bas:] içinde sonuc='hata' olan her satır o üretim günü + referans için 'hata'
    işareti alır (as400_teyit_isaret, kapsam='gun'). Kuyruklar (erken / 17:10 / mutabakat)
    bunu 'kontrol' gibi ATLAR; panel Dikkat bölümünde mesajıyla gösterir. Kullanıcı
    '↻ tekrar dene' (işareti kaldırır) ya da '➕ teyit ver' der. Kullanıcının koyduğu
    'kontrol' / 'gerek_yok' işaretinin üstüne yazılmaz. 'atlandi' hata sayılmaz."""
    try:
        import launch_esle as _le
        bolum = {}
        for s in satirlar or []:
            bolum.setdefault(_le.isaret_anahtari(s.get('referans') or ''), s.get('bolum') or '')
        for x in (sonuclar or [])[bas:]:
            if x.get('sonuc') != 'hata':
                continue
            ref, t = (x.get('referans') or '').strip(), (x.get('uretim_tarihi') or '').strip()
            if not ref or not t:
                continue
            kn = _le.isaret_anahtari(ref)    # günlük işaret anahtarı (ekli yazım kendi ekiyle)
            var = conn.execute("SELECT bolum, durum FROM as400_teyit_isaret WHERE kapsam='gun' "
                               "AND uretim_tarihi=? AND referans=?", (t, kn)).fetchall()
            if any(r['durum'] in ('kontrol', 'gerek_yok') for r in var):
                continue
            aciklama = (f"{x.get('faz') or ''} {x.get('mesaj') or ''}").strip()[:400]
            if var:
                conn.execute("UPDATE as400_teyit_isaret SET durum='hata', aciklama=?, olusturan=? "
                             "WHERE kapsam='gun' AND uretim_tarihi=? AND referans=?",
                             (aciklama, f'sistem ({kullanici})', t, kn))
            else:
                conn.execute("INSERT INTO as400_teyit_isaret (kapsam, uretim_tarihi, bolum, referans, durum, "
                             "aciklama, olusturan) VALUES ('gun',?,?,?,'hata',?,?)",
                             (t, bolum.get(kn, ''), kn, aciklama, f'sistem ({kullanici})'))
        conn.commit()
    except Exception as e:
        print(f'[AS400] hata işareti yazılamadı: {e}')


def _as400_import_modulu():
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import as400_import as _ai
    return _ai


def _as400_teyit_import_modulu():
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import as400_teyit_import as _ti
    return _ti
