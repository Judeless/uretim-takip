# -*- coding: utf-8 -*-
"""Cofle Forge başlatıcısı: python app.py

Uçlar forge/ klasöründe — hangi konunun hangi dosyada olduğu forge/__init__.py'de."""
import threading as _threading
import os

import hurda as HURDA
import kurulum as KUR
import is_talimati
import kayit_gecmisi
from database import init_db
from import_excel import export_referans_cycle_times

from forge.ariza import ariza_hatirlatma_job, bakim_katalog_job
from forge.as400_oto import (
    _oto_telafi_gerek_mi, agent_nobet_job, erken_teyit_job, oto_teyit_job,
    oto_transfer_iptal_job)
from forge.bakim import ariza_durum_job
from forge.cekirdek import (
    _istemci_ip, app, get_db, operator_required, panel_gerekli, panel_kullanici)
from forge.hatlar import GECERLI_BOLUMLER, kayit_hatti
from forge.kapasite import bolum_kapasite_talep_job
from forge.kapilar import _gelistirme_kopyasi
from forge.kaynak_plan import (
    kaynak_plan_oto_job, metal_plan_oto_job, montaj_plan_oto_job, satis_plani_job,
    tk1tel_plan_oto_job)
from forge.kod_sorgu import _tr_kokler
from forge.oto_ayar import _oto_config
from forge.otonom import otonom_bakim_job
from forge.sistem import _db_yedek_kacirildi, db_yedek_job
from forge.tel_plani import tel_plani_oto_job
from forge.vardiya import VARDIYA_OTO_KAPAT_SAAT, vardiya_oto_kapat_job

# Uçları kaydetmek için yüklenir (içlerindeki @app.route satırları)
from forge import (  # noqa: F401
    kaynakhane, cekirdek, hatlar, sayac, zaman, bildirim, sayfalar, kapilar, okuma, sistem, panel,
    vardiya, referans, saha, operatorler, raporlar, durus, kapasite, satis_plani, tel_plani,
    aylik_uretim, talep, ayarlar, takip, andon, as400_teyit, as400_ortak, as400_import, is_emri,
    kaynak_plan, kod_sorgu, as400_oto, oto_ayar, bakim, ariza, otonom, proje)


# ─────────────────────────────────────────────────────────────

# BAŞLATMA
# ─────────────────────────────────────────────────────────────

# Modul yüklenirken DB migration'larını çalıştır (debug auto-reload sonrası da
# eksik kolonların eklendiğinden emin olmak için).
init_db()


def _ana_veri_acilis_onarimi():
    """AnaVeri.xlsx bozulduysa (2026-10-23: eşzamanlı yazma, 'Bad CRC-32') sağlam
    kopyasından onarılır; kopyadan sonraki süre/teyit değişiklikleri veritabanından
    dosyaya geri yazılır."""
    try:
        import import_excel as _ie
        m = _ie.ana_veri_onar()
        if m:
            print(f'[ana_veri] {m}')
            if m.startswith('AnaVeri.xlsx bozuktu'):
                print(f'[ana_veri] dışa aktarım: {export_referans_cycle_times()}')
    except Exception as e:
        print(f'[ana_veri] açılış onarımı başarısız: {e}')


_threading.Thread(target=_ana_veri_acilis_onarimi, daemon=True).start()


# ── FAALİYET BÖLÜMLERİ: başlangıç türleri (kullanıcı 2026-10-27, Aspanda) ──────────
# Profilde depo / kalite açıksa ve o bölümün HİÇ türü / duruş sebebi yoksa varsayılanlar
# yazılır (bir kez; sonra panelden düzenlenir — silinen tür geri gelmez çünkü bölüm boş
# kalmadıkça dokunulmaz). Tür = referans_listesi satırı, süresi 0.
FAALIYET_TURLERI = {
    'depo': [('Mal Kabul', 'Gelen malzeme kabulü — adet: irsaliye / kalem'),
             ('Sevkiyat Hazırlığı', 'Sipariş toplama, sevke hazırlama — adet: kalem / koli'),
             ('Araç Yükleme', 'Sevkiyat aracı yükleme — adet: palet'),
             ('Hatta Malzeme Besleme', 'Üretim hattına malzeme taşıma — adet: sefer'),
             ('Paketleme', 'Ürün paketleme — adet: koli'),
             ('Depo Yerleştirme', 'Adresleme / rafa yerleştirme — adet: palet'),
             ('Sayım', 'Stok sayımı — adet: kalem'),
             ('İade İşlemi', 'Müşteri / tedarikçi iadesi — adet: kalem')],
    'kalite': [('Giriş Kontrol', 'Gelen malzeme ölçümü — adet: ölçülen parça'),
               ('İlk Parça Onayı', 'Proses başı ilk parça ölçümü — adet: ölçülen parça'),
               ('Proses Kontrol', 'Hat içi periyodik ölçüm — adet: ölçülen parça'),
               ('Final Kontrol', 'Sevk öncesi son kontrol — adet: ölçülen parça'),
               ('CMM Ölçümü', '3 boyutlu ölçüm — adet: ölçülen parça'),
               ('Müşteri İadesi Kontrolü', 'İade gelen parçanın incelenmesi — adet: parça')],
}
FAALIYET_DURUS = {
    'depo': [('Toplantı / Eğitim', 'planli'), ('Başka Bölüme Destek', 'planli'),
             ('İş Bekleme', 'plansiz'), ('Forklift / Ekipman Arızası', 'plansiz'),
             ('Malzeme / Evrak Bekleme', 'plansiz'), ('Sistem Arızası', 'plansiz')],
    'kalite': [('Toplantı / Eğitim', 'planli'), ('Kalibrasyon', 'planli'),
               ('Başka Bölüme Destek', 'planli'), ('Numune Bekleme', 'plansiz'),
               ('Ölçüm Cihazı Arızası', 'plansiz'), ('Sistem Arızası', 'plansiz')],
}


def _faaliyet_tohumla():
    bl = KUR.bolumler() or []
    hedef = [b for b in KUR.FAALIYET_BOLUMLERI if b in bl]
    if not hedef:
        return
    loklar = [str(l.get('kod') or 'TK2') for l in (KUR.yukle().get('lokasyonlar') or [{'kod': 'TK2'}])]
    from database import get_db as _db_ac
    cn = _db_ac()
    try:
        for lok in loklar:
            for b in hedef:
                n = 0
                if not cn.execute("SELECT 1 FROM referans_listesi WHERE bolum=? AND COALESCE(lokasyon,'TK2')=? "
                                  "LIMIT 1", (b, lok)).fetchone():
                    for kod, acik in FAALIYET_TURLERI[b]:
                        n += cn.execute("INSERT OR IGNORE INTO referans_listesi (referans_kodu, aciklama, "
                                        "hedef_cycle_time_sn, bolum, lokasyon) VALUES (?,?,0,?,?)",
                                        (kod, acik, b, lok)).rowcount
                d = 0
                if not cn.execute("SELECT 1 FROM durus_sebebi WHERE bolum=? AND COALESCE(lokasyon,'TK2')=? "
                                  "LIMIT 1", (b, lok)).fetchone():
                    for i, (sebep, tip) in enumerate(FAALIYET_DURUS[b], start=1):
                        d += cn.execute("INSERT OR IGNORE INTO durus_sebebi (lokasyon, bolum, sebep, tip, "
                                        "aktif, sira, olusturan) VALUES (?,?,?,?,1,?,'kurulum')",
                                        (lok, b, sebep, tip, i)).rowcount
                if n or d:
                    print(f'[faaliyet] {lok}/{b}: {n} tür, {d} duruş sebebi eklendi')
        cn.commit()
    except Exception as e:
        print(f'[faaliyet] başlangıç türleri yazılamadı: {e}')
    finally:
        cn.close()


_faaliyet_tohumla()


# ── Ayrı dosyalardaki modüller ──
def _talimat_resimleri(conn, ref):
    """İş talimatındaki teknik resimler: yalnız kodun KENDİSİ, tarayıcıda açılan ve arşivde olmayanlar."""
    import teknik_resim as TR
    if not KUR.modul('as400'):
        return []
    tam = TR.ara(conn, ref, _tr_kokler(), butce=8).get('tam') or []
    acilan = [x for x in tam if x['tarayicida']]
    return [{k: x[k] for k in ('id', 'ad', 'tarih', 'uzanti')} for x in ([x for x in acilan if not x['eski']] or acilan)[:5]]


def _talimat_resim_dosya(conn, rid):
    import teknik_resim as TR
    d = TR.dosya(conn, rid, _tr_kokler())
    if d and not os.path.isfile(d[0]):
        TR.erisim_sagla(os.path.dirname(d[0]))
    return (d[0], d[1], TR.MIME.get(d[2], 'application/octet-stream')) if d else None


kayit_gecmisi.kur(app, panel_kullanici, _istemci_ip, panel_gerekli)
HURDA.kur(app, get_db, panel_gerekli, GECERLI_BOLUMLER, KUR.FAALIYET_BOLUMLERI, kayit_hatti)
is_talimati.kur(app, get_db, panel_gerekli, operator_required, _talimat_resimleri, _talimat_resim_dosya,
                fikstur_goster=KUR.bolum_var('kaynak'))


if __name__ == '__main__':
    # Windows konsolu (cp1254) Unicode sembolleri (→ • ✓ emoji) encode EDEMEZ →
    # print() UnicodeEncodeError fırlatır; bu bir yanıt yolunda olursa (örn. mail
    # başarı logu) BAŞARI, HATA gibi görünür. errors='replace' → print ASLA çökmesin.
    try:
        import sys as _sysio
        _sysio.stdout.reconfigure(errors='replace')
        _sysio.stderr.reconfigure(errors='replace')
    except Exception:
        pass

    # Flask debug modundayken (reloader) çift çalışmayı önlemek için kontrol
    if os.environ.get('WERKZEUG_RUN_MAIN') != 'true':
        init_db()

    # Scheduler — sadece bir kez başlat (reloader child process'inde başlat,
    # debug modda da main process'te çift olmasın)
    # GELİŞTİRME KOPYASINDA zamanlanmış işler BAŞLAMAZ (2026-09-30): 16:45 transfer
    # iptali, 17:10 oto teyit, mail, plan yenileme… hepsi canlı sunucunun işi. Laptop
    # sunucudan çekilmiş veritabanıyla açık kalırsa aynı işleri ikinci kez yapardı.
    _gk = _gelistirme_kopyasi()
    if _gk:
        print('[SCHED] GELİŞTİRME KOPYASI — zamanlanmış işler başlatılmadı '
              '(canlı yapmak için data\\GELISTIRME_KOPYASI.json silinir)')
    if (not _gk) and (not os.environ.get('FLASK_DEBUG')
                      or os.environ.get('WERKZEUG_RUN_MAIN') == 'true'):
        try:
            from scheduler import start_scheduler
            # AS400 oto koşuları (2026-07-27): saatler oto_config.json'dan.
            # Jobs kendi içinde etkin/agent kontrolü yapar (kapatmak restart istemez;
            # saat DEĞİŞİKLİĞİ restart ister — thread saati burada okur).
            _ek = []
            _ocfg = _oto_config()
            # kosu_turu: as400_oto_kosu.tur — telafi kontrolü bu kayda bakar
            for _tur, _fn, _et, _vs, _kt in (
                    ('transfer_iptal', oto_transfer_iptal_job, 'AS400 Transfer İptali (02→01)', (16, 45), 'transfer'),
                    ('oto_teyit', oto_teyit_job, 'AS400 Oto Teyit Kuyruğu', (17, 10), 'teyit')):
                try:
                    _h, _m = (int(x) for x in str(_ocfg[_tur].get('saat') or '').split(':'))
                except (TypeError, ValueError):
                    _h, _m = _vs
                # TELAFİ: uygulama planlı saatte ayakta değilse (restart/çökme) o gün
                # sessizce kaybolurdu. Açılışta "bugün hiç koşmadıysa bir kez çalıştır".
                # Güvenli: her iki iş de kendi içinde mükerrer korumalı (as400_teyit_log
                # 'ok' kaydı olan launch tekrar gönderilmez), ayrıca kapalıysa zaten atlar.
                _ek.append((_h, _m, _fn, _et, _oto_telafi_gerek_mi(_kt)))
            # ERKEN TEYİT: günde bir kez değil, gün içinde PERİYODİK.
            # İş kendi içinde etkin/agent/kilit kontrolü yapar; kapalıyken bedeli
            # birkaç saniyelik bir sorgudur. Aralık config'ten (varsayılan 2 dk).
            try:
                _ekd = max(1, int((_ocfg.get('erken_teyit') or {}).get('kontrol_dk') or 2))
            except (TypeError, ValueError):
                _ekd = 2
            # 16:30 (profilde 'vardiya_oto_kapat' varsa o saat) — açık kalan vardiyaları kapat (kullanıcı 2026-08-26).
            # AS400 transfer iptalinden (16:45) ÖNCE: teyit kuyruğu kapanmış
            # vardiyaların adetleriyle çalışsın, açık kayıtla değil.
            _ek.append((VARDIYA_OTO_KAPAT_SAAT[0], VARDIYA_OTO_KAPAT_SAAT[1],
                        vardiya_oto_kapat_job, 'Açık Vardiyaları Kapat'))
            # Bakım makine kataloğu günde bir (Halil Bey: günde bir yeterli);
            # anahtar yoksa iş sessizce döner.
            _ek.append((6, 30, bakim_katalog_job, 'Bakım Makine Kataloğu'))
            # Gece veritabanı yedeği (2026-12-24); sunucu o saatte kapalıysa açılışta alınır
            try:
                _yh, _ym = (int(x) for x in str((_ocfg.get('db_yedek') or {}).get('saat')).split(':'))
            except (TypeError, ValueError):
                _yh, _ym = 2, 30
            _ek.append((_yh, _ym, db_yedek_job, 'Veritabanı Yedeği', _db_yedek_kacirildi))
            # Bölüm kapasitesi: AS400 açık iş emirleri her sabah (plan koşularından önce)
            _ek.append((6, 40, bolum_kapasite_talep_job, 'Kapasite İş Emirleri'))
            # Kaynak planı: AS400'den kur + stok ölç + artışları duyur (07:00, 13:00).
            for _ks in ((_ocfg.get('kaynak_plan') or {}).get('saatler') or ['07:00', '13:00']):
                try:
                    _kh, _km = (int(x) for x in str(_ks).split(':'))
                    _ek.append((_kh, _km, kaynak_plan_oto_job, f'Kaynak Planı Yenile ({_ks})'))
                except (TypeError, ValueError):
                    print(f'[SCHED] kaynak_plan saati okunamadı: {_ks!r}')
            for _ks in ((_ocfg.get('montaj_plan') or {}).get('saatler') or ['07:05', '13:05']):
                try:
                    _kh, _km = (int(x) for x in str(_ks).split(':'))
                    _ek.append((_kh, _km, montaj_plan_oto_job, f'Montaj Planı Yenile ({_ks})'))
                except (TypeError, ValueError):
                    print(f'[SCHED] montaj_plan saati okunamadı: {_ks!r}')
            for _ks in ((_ocfg.get('metal_plan') or {}).get('saatler') or ['07:10', '13:10']):
                try:
                    _kh, _km = (int(x) for x in str(_ks).split(':'))
                    _ek.append((_kh, _km, metal_plan_oto_job, f'Metal Planı Yenile ({_ks})'))
                except (TypeError, ValueError):
                    print(f'[SCHED] metal_plan saati okunamadı: {_ks!r}')
            for _ks in ((_ocfg.get('tel_plani') or {}).get('saatler') or ['07:15', '13:15']):
                try:
                    _kh, _km = (int(x) for x in str(_ks).split(':'))
                    _ek.append((_kh, _km, tel_plani_oto_job, f'Tel Planı Yenile ({_ks})'))
                except (TypeError, ValueError):
                    print(f'[SCHED] tel_plani saati okunamadı: {_ks!r}')
            # TK1 tel üretimi eksik kontrolü (2026-12-08) — TK2 tel planından 5 dk sonra
            for _ks in ((_ocfg.get('tk1tel_plan') or {}).get('saatler') or ['07:20', '13:20']):
                try:
                    _kh, _km = (int(x) for x in str(_ks).split(':'))
                    _ek.append((_kh, _km, tk1tel_plan_oto_job, f'TK1 Tel Planı Yenile ({_ks})'))
                except (TypeError, ValueError):
                    print(f'[SCHED] tk1tel_plan saati okunamadı: {_ks!r}')
            # AGENT NÖBETİ: agent/gözcü düşerse mail (bkz. agent_nobet_job).
            try:
                _nbd = max(1, int((_ocfg.get('agent_nobeti') or {}).get('kontrol_dk') or 10))
            except (TypeError, ValueError):
                _nbd = 10
            _periyodik = [(_ekd, erken_teyit_job, 'AS400 Erken Teyit'),
                          (_nbd, agent_nobet_job, 'Teyit-Agent Nöbeti'),
                          # Amir onayı gecikmiş arıza bildirimleri
                          (5, ariza_hatirlatma_job, 'Arıza Hatırlatma'),
                          # Bakıma iletilmiş talebin durumu (v0.9.8 ucu)
                          (5, ariza_durum_job, 'Arıza Bakım Durumu'),
                          # Otonom bakım: özet tekrarı + vardiya sonu formu push'u
                          (15, otonom_bakim_job, 'Otonom Bakım'),
                          # Satış planı (S650B9) — değiştiyse günün kopyası
                          (30, satis_plani_job, 'Satış Planı Arşivi')]
            # KURULUM PROFİLİ: kapalı modülün işi hiç kurulmaz (AS400'süz bir
            # kurulumda 16:45/17:10 koşuları ve açılış telafisi denemesin).
            _GOREV_MODUL = {oto_transfer_iptal_job: 'as400', oto_teyit_job: 'as400',
                            erken_teyit_job: 'as400', agent_nobet_job: 'as400',
                            satis_plani_job: 'as400',
                            bakim_katalog_job: 'bakim', ariza_hatirlatma_job: 'bakim',
                            ariza_durum_job: 'bakim', otonom_bakim_job: 'bakim',
                            kaynak_plan_oto_job: 'planlar',
                            montaj_plan_oto_job: 'planlar', metal_plan_oto_job: 'planlar',
                            tel_plani_oto_job: 'planlar',
                            bolum_kapasite_talep_job: 'kapasite'}
            _ek = [j for j in _ek if KUR.modul(_GOREV_MODUL.get(j[2], ''))]
            _periyodik = [j for j in _periyodik if KUR.modul(_GOREV_MODUL.get(j[1], ''))]
            start_scheduler(ek_gorevler=_ek, periyodik_gorevler=_periyodik)
        except Exception as _e:
            print(f'[SCHED] başlatılamadı: {_e}')

    print("\n" + "="*55)
    _adres = (KUR.marka().get('alan_adi') or '').rstrip('/')
    print(f"  {KUR.marka()['ad'].upper()} - URETIM TAKIP SISTEMI CALISIYOR")
    print("="*55)
    print(f"  Operator Formu : {_adres}")
    print(f"  Yonetici Panel : {_adres}/dashboard")
    print(f"  Andon Ekrani   : {_adres}/andon")
    print("="*55)
    print("  Sistem artik bu adresten yayinlanmaktadir.")
    print("  Otomatik arsiv : Her gun 18:00 (data/arsiv/)")
    print("="*55 + "\n")
    # GUVENLIK: internete acik sistemde debug=True = uzaktan kod calistirma (RCE).
    # Varsayilan KAPALI; yerel gelistirmede ortam degiskeni ile ac: COFLE_DEBUG=1
    # threaded=True ŞART: teyit gönderimi bir robot çağrısında 15-150sn bloklar;
    # tek-thread'de bu sürede TÜM app donar (Durdur yoklaması, operatör mobil, andon
    # cevap alamaz — "sistem durdu" belirtisi). Çok-thread'de web responsive kalır,
    # robot yine _AS400_KILIT ile tek tek çalışır. (get_db flask.g request-scoped →
    # her thread kendi bağlantısını açar, SQLite thread-güvenli; yazımlar busy-timeout.)
    # BULUT KURULUMU (2026-10-02): adres/port ortam değişkeninden (Cofle'de tanımsız →
    # 0.0.0.0:5000, davranış aynı). COFLE_WSGI=waitress → üretim sunucusu (Linux VPS'te
    # ters vekil arkasında). Zamanlayıcı yukarıda başladı; ikisi de bu süreçte koşar.
    _host = os.environ.get('COFLE_HOST', '0.0.0.0')
    _port = int(os.environ.get('COFLE_PORT', '5000'))
    if os.environ.get('COFLE_WSGI') == 'waitress':
        from waitress import serve
        serve(app, host=_host, port=_port, threads=int(os.environ.get('COFLE_THREADS', '16')))
    else:
        app.run(host=_host, port=_port, threaded=True, debug=(os.environ.get('COFLE_DEBUG') == '1'))
