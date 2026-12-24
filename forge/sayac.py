# -*- coding: utf-8 -*-
"""Sayaç: sinyalden adet, büküm/paket/kalıp göz çarpanı, otomatik mola."""
import os
import re
from datetime import date, datetime, timedelta

import kurulum as KUR
from import_excel import export_referans_cycle_times
from tel_proses import tel_ek_ayikla, tel_hat_adimi

from forge.cekirdek import KOK
from forge.hatlar import _fw_bolum, _sayac_cihazi, _sayac_destekli, kayit_makine_ad
from forge.zaman import _durus_ts_hesapla, _mola_norm, _saat_to_time, _ts_metin, _ts_parse


# Metal "makine calisiyor" durumu — her sinyal aslinda makine-calisiyor rolesi
# darbesidir (400T firmware o ~22sn aktif roleyi izler). Yesil SADECE role aktifken
# yansin diye esik role-aktif penceresine yakin tutulur: sinyal gelince yesil, ~20sn
# sonra (role birakinca / sinyal kesilince) soner. Boylece andon makinenin nabzini
# gosterir. NOT: andon bu durumu 3sn'de bir hizli poll eder (ana 30sn refresh'i
# beklemeden) — yoksa 20sn'lik pencere 30sn poll arasinda kacardi.
METAL_CALISIYOR_ESIK_SN = 20


def _cop_key(uretim_tarihi, kod):
    """COP dedup anahtari: 'uretim_tarihi|NORMALIZE(kod)'.

    NORMALIZE = tum bosluklar silinir + BUYUK harf — kod tabaninin her yerinde
    kullanilan kanonik karsilastirmanin aynisi. NEDEN (2026-08-17): panel
    "COP verildi"yi bu anahtarla ariyor, log satirini ise robota GONDERILEN kod
    yaziyor. Yalniz upper() yapmak yetmedi; kod ERP'den bosluk dolgulu ('92.10.4312
    B') ya da operatorun yazdigi gibi gelebiliyor. Anahtarin iki tarafi ayni
    normalizasyondan gecmezse gonderim "zaten girilmis" derken panel satiri
    "bekliyor" gostermeye devam ediyor ve satir KISIR DONGUYE giriyor:
    listede duruyor ama gonderilince atlaniyor. Frontend de ayni normalizasyonu
    uygular (bosluk sil + upper).
    """
    return f"{uretim_tarihi}|" + re.sub(r'\s+', '', str(kod or '')).upper()


def _pilot_db_yolu():
    return os.path.join(KOK, 'pilot', 'pilot.db')


def _pilot_pulse_say(bolum, robot_no, istasyon, basla_ts, biti_ts=None):
    """Pilot DB'de (bolum, robot_no) için basla_ts ile biti_ts arasındaki pulse sayısı.
    istasyon > 0 ise o istasyona filtrele; 0/None ise tüm istasyonlar (montaj/metal
    tek istasyon, firmware istasyon=1 gönderir → filtre yok hepsini sayar)."""
    # Hat → cihaz robot_no eşlemesi (LF-LFP→YF1; pres'te istasyon→makine)
    cihaz = _sayac_cihazi(bolum, robot_no, istasyon)
    # PRES/PLASTİK: istasyon MAKİNE seçimidir, cihaz-içi istasyon değil — makineye
    # çevrildiyse istasyon filtresi KALKAR (abkant/pres/plastik firmware'i montaj gibi
    # istasyon=1 gönderir; filtre bırakılırsa istasyon=3 aranır ve hiç pulse bulunamazdı).
    if kayit_makine_ad(robot_no, istasyon):
        istasyon = 0
    bolum = _fw_bolum(bolum, cihaz)   # cihaz başka bölüm adıyla yazıyor olabilir
    robot_no = cihaz
    pilot_db = _pilot_db_yolu()
    if not basla_ts:
        return 0
    if not os.path.exists(pilot_db):
        return None   # pilot.db yok = OKUNAMADI (hata); gercek 0 ile karistirma
    import sqlite3
    try:
        pc = sqlite3.connect(pilot_db, timeout=5.0)
        try:
            pc.execute('PRAGMA busy_timeout=5000')   # kilitliyse 5sn bekle, hemen hata atma
            q = 'SELECT COUNT(*) FROM sayac_olaylari WHERE bolum=? AND robot_no=? AND ts >= ?'
            params = [bolum, robot_no, basla_ts]
            if biti_ts:
                q += ' AND ts < ?'
                params.append(biti_ts)
            if istasyon and istasyon > 0:
                q += ' AND istasyon=?'
                params.append(istasyon)
            row = pc.execute(q, params).fetchone()
            return row[0] if row else 0
        finally:
            pc.close()
    except Exception:
        return None   # KILIT/HATA: 0 DONDURME — caller ok_adet'i sifirlamasin


# ─────────────────────────────────────────────────────────────
# SAYAÇ PAYLAŞIMI — bir makinede birden fazla operatör (kullanıcı 2026-08-20)
# ─────────────────────────────────────────────────────────────
# "Bir tel referansını iki operatör birden seçebilsin, ikisi de aynı presi
#  seçsin, tek presten sayı alınsın. Üretim sonunda adedi ikiye bölmeye
#  çalışmasınlar; sinyal üretildiğinde her operatör için yarım yarım saysın —
#  fazla üretilmiş gibi yanılgıya düşülmesin."
#
# Eski davranış: iki kayıt da presin TÜM sinyallerini sayardı → aynı 100 parça
# panelde 200 görünürdü. Yeni davranış: bir sinyal üretildiği ANDA o referansta
# kaç kayıt canlıysa sinyal onlara eşit bölünür.
#
# ZAMAN DİLİMİ ÖNEMLİ: ikinci operatör işe sonradan katılabilir. Kaydın kendi
# penceresini körü körüne 2'ye bölmek, ilk operatörün YALNIZ çalıştığı süreyi de
# yarıya indirirdi (üretim kaybolurdu). Bu yüzden pencere, paylaşanların
# başlangıçlarıyla DİLİMLERE ayrılır ve her dilim o dilimde canlı olan kayıt
# sayısına bölünür.
#
# TAM SAYI'ya çevirirken KALAN DAĞITILIR (en büyük kesir yöntemi): 7 sinyal / 2
# kişi → 4 + 3 = 7. Herkes aşağı yuvarlansaydı 3 + 3 = 6 olur, her tur bir parça
# buharlaşırdı; yukarı yuvarlansaydı 8 olur, kullanıcının kaçınmak istediği
# "fazla üretim" yanılgısı geri gelirdi.


def _ref_normal(ref):
    """Referans karşılaştırma anahtarı — SQL'deki UPPER(REPLACE(kod,' ','')) ile aynı."""
    return str(ref or '').replace(' ', '').upper()


def _sayac_anahtari(bolum, robot_no, istasyon):
    """Kaydın beslendiği SİNYAL AKIŞININ kimliği: (pilot_bolum, cihaz, istasyon_filtresi).

    _pilot_pulse_say'in sorgu filtresiyle BİREBİR aynı üçlü — aynı anahtara sahip
    iki kayıt fiziksel olarak AYNI sensörden sayar. Buradaki çözüm sırası
    değişirse _pilot_pulse_say de değişmeli, yoksa paylaşım yanlış kayıtları
    eşleştirir."""
    cihaz = _sayac_cihazi(bolum, robot_no, istasyon)
    ist = 0 if kayit_makine_ad(robot_no, istasyon) else int(istasyon or 0)
    return (_fw_bolum(bolum, cihaz), cihaz, ist)


def _canli_auto_kayitlar(conn, vardiya_id):
    """Bu vardiyanın GÜNÜNDEKİ tüm ESP32 sayaç kayıtları — DONMUŞ OLANLAR DAHİL.

    DONMUŞ KAYITLAR DA ALINIR (kullanıcı 2026-08-26 hata bildirimi): eskiden
    yalnız sayac_otomatik=1 olanlar alınıyordu. İki operatör aynı makinede aynı
    referansı paylaşırken BİRİ DURUNCA (vardiyası kapandı / başka referansa geçti)
    o kayıt donuyor ve paylaşım kümesinden düşüyordu; kalan kaydın penceresi kendi
    başlangıcından itibaren TEK BAŞINA sayılmaya başlıyordu, yani birlikte
    çalıştıkları dönem İKİNCİ KEZ ona yazılıyordu. Sonuç: bir kayıt gerçeğin iki
    katına fırlıyor, ikisinin toplamı makinenin ürettiğini aşıyordu.
    Artık pencere bitişi (bitis_ts) de taşınır; paylaşım o ana kadar geçerli
    sayılır — donmuş kayıt payını korur, canlı olan fazlasını almaz.

    Test cihazı kayıtları hariç: onların sayacı pilot.db değil test_sonuclari.
    canli=1 ise kayıt hâlâ sayıyor (bitişi YOK sayılır)."""
    try:
        return conn.execute(
            "SELECT u.id, u.istasyon, u.sayac_baslangic_ts, u.bitis_ts, "
            "       u.referans_kodu, COALESCE(u.sayac_otomatik,0) AS canli, "
            "       COALESCE(v.bolum,'kaynak') AS bolum, v.robot_no "
            "FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id "
            "WHERE v.tarih = (SELECT tarih FROM vardiyalar WHERE id=?) "
            "  AND u.sayac_baslangic_ts IS NOT NULL "
            "  AND u.test_cihaz_id IS NULL",
            (vardiya_id,)).fetchall()
    except Exception as e:
        print(f'[_canli_auto_kayitlar] hata: {e}')
        return []


def _paylasanlar(canli, bolum, robot_no, istasyon, ref):
    """Aynı sensörü + aynı referansı paylaşan canlı kayıtlar: [(bas_ts, id), ...] artan.

    Referans şartı bilinçli: paylaşım YALNIZ 'iki kişi aynı işi yapıyor' halinde
    açılmalı. Aynı makinede farklı referansta bir kayıt varsa (unutulmuş açık
    vardiya gibi) bu kaydın adedi yarıya inmemeli.

    DÖNÜŞ: [(bas_ts, bitis_ts|None, id), ...] — 'bitis_ts' None ise kayıt hâlâ
    sayıyor. Bitişi taşımak ŞART: yoksa duran ortağın payı kalan kayda ikinci kez
    yazılır (bkz. _canli_auto_kayitlar)."""
    anahtar = _sayac_anahtari(bolum, robot_no, istasyon)
    rn = _ref_normal(ref)
    if not rn:
        return []
    grup = []
    for r in canli:
        if _ref_normal(r['referans_kodu']) != rn:
            continue
        if _sayac_anahtari(r['bolum'], r['robot_no'], r['istasyon'] or 0) != anahtar:
            continue
        _k = r.keys()
        _canli = r['canli'] if 'canli' in _k else 1
        _bit = (r['bitis_ts'] if 'bitis_ts' in _k else None)
        # Hâlâ sayan kaydın bitişi YOK sayılır: 'tamamlandı'dan geri alınmış bir
        # kayıtta eski damga kalmış olabilir, pencereyi erken kapatmasın.
        grup.append((r['sayac_baslangic_ts'], (None if _canli else _bit), r['id']))
    grup.sort(key=lambda g: (g[0], g[2]))
    return grup


def _paylasimli_pulse(bolum, robot_no, istasyon, kayit_id, grup, biti_ts=None):
    """Paylaşımlı sinyal sayımı — bu kaydın TAM SAYI payı.

    grup: _paylasanlar() çıktısı (en az 2 üye). Tek üye varsa çağıran zaten
    _pilot_pulse_say'i doğrudan kullanır (ek sorgu yok, eski davranış aynen).
    pilot.db okunamazsa None döner → çağıran ok_adet'i EZMEZ."""
    # DİLİM SINIRLARI: başlangıçlar + BİTİŞLER (2026-08-26). Bitişler olmadan,
    # duran ortağın ayrıldığı an bir sınır oluşturmuyordu; o âna kadarki dönem
    # kalan kayda bütün olarak yeniden yazılıyordu ("adet 2 katı" şikâyeti).
    sinirlar = sorted({g[0] for g in grup} | {g[1] for g in grup if g[1]})
    paylar = {g[2]: 0.0 for g in grup}
    toplam = 0
    for i, bas in enumerate(sinirlar):
        son = sinirlar[i + 1] if i + 1 < len(sinirlar) else biti_ts
        adet = _pilot_pulse_say(bolum, robot_no, istasyon, bas, son)
        if adet is None:
            return None                      # okunamadı — hiçbir payı yazma
        # Bu dilimde AKTİF olanlar: başlamış VE henüz bitmemiş kayıtlar.
        aktif = [kid for bts, bit, kid in grup if bts <= bas and (not bit or bit > bas)]
        if not aktif:
            continue
        toplam += adet
        for kid in aktif:
            paylar[kid] += adet / len(aktif)
    # Kalan dağıtımı: tam sayıya inerken toplam KORUNUR (4+3=7, 3+3=6 değil).
    # Sıralama (kesir, id) — deterministik: aynı veriyle her senkronda aynı sonuç.
    tam = {kid: int(p) for kid, p in paylar.items()}
    kalan = toplam - sum(tam.values())
    if kalan > 0:
        for kid in sorted(paylar, key=lambda k: (-(paylar[k] - int(paylar[k])), k))[:kalan]:
            tam[kid] += 1
    return tam.get(kayit_id, 0)


def _devir_ekle(cnt, devir):
    """Sayaçtan gelen adede DEVİR ADEDİNİ ekler (kaldığı yerden devam).

    Devir, kayıt 'tamamlandı'dan geri alınıp yeniden sayılmaya başlandığında
    o ana kadar birikmiş adettir (bkz. uretim_tamamlandi_guncelle). PARÇA
    cinsindendir → bölen/çarpan uygulandıktan SONRA eklenir.
    cnt None ise (pilot.db okunamadı) None döner: çağıran ok_adet'i EZMEZ."""
    if cnt is None:
        return None
    try:
        return cnt + max(0, int(devir or 0))
    except (TypeError, ValueError):
        return cnt


def _sayac_oku(conn, vardiya_id, kayit_id, bolum, robot_no, istasyon, basla_ts, ref,
               biti_ts=None, canli=None):
    """Bir üretim kaydının sensör adedi — paylaşım varsa payı, yoksa tam sayım.

    canli: _canli_auto_kayitlar() önceden çekilmişse (toplu senkron) geçilir;
    yoksa burada çekilir. Paylaşan yoksa TEK sorgu yapılır — yaygın durumda
    (herkes kendi makinesinde) ek maliyet yok."""
    try:
        if canli is None:
            canli = _canli_auto_kayitlar(conn, vardiya_id)
        grup = _paylasanlar(canli, bolum, robot_no, istasyon, ref)
    except Exception as e:
        print(f'[_sayac_oku] paylasim hatasi: {e}')
        grup = []
    # Kaydın kendisi grupta değilse (beklenmez; canlı küme ile kayıt arasında bir
    # tutarsızlık olursa) paylaşıma GİRME — _paylasimli_pulse tanımadığı id için 0
    # döner ve gerçek üretimi sıfırlardı.
    if len(grup) < 2 or kayit_id not in {g[2] for g in grup}:
        return _pilot_pulse_say(bolum, robot_no, istasyon, basla_ts, biti_ts)
    return _paylasimli_pulse(bolum, robot_no, istasyon, kayit_id, grup, biti_ts)


def _pilot_pulse_zamanlari(bolum, robot_no, istasyon, basla_ts, biti_ts):
    """Bu sensörün [basla_ts, biti_ts) arasındaki pulse ZAMANLARI (artan).

    _pilot_pulse_say sayıyı verir; boşluk analizi için zamanların kendisi
    gerekiyor. Filtre üçlüsü _pilot_pulse_say ile BİREBİR aynı olmalı, yoksa
    'sinyal var' diyen sayım ile 'boşluk var' diyen liste çelişir.
    pilot.db okunamazsa None (çağıran 'tespit yapılamadı' der, boş liste DEMEZ)."""
    cihaz = _sayac_cihazi(bolum, robot_no, istasyon)
    if kayit_makine_ad(robot_no, istasyon):
        istasyon = 0
    bolum = _fw_bolum(bolum, cihaz)
    pilot_db = _pilot_db_yolu()
    if not basla_ts or not os.path.exists(pilot_db):
        return None
    import sqlite3
    try:
        pc = sqlite3.connect(pilot_db, timeout=5.0)
        try:
            pc.execute('PRAGMA busy_timeout=5000')
            q = ('SELECT ts FROM sayac_olaylari WHERE bolum=? AND robot_no=? '
                 'AND ts >= ?')
            par = [bolum, cihaz, basla_ts]
            if biti_ts:
                q += ' AND ts < ?'
                par.append(biti_ts)
            if istasyon and istasyon > 0:
                q += ' AND istasyon=?'
                par.append(istasyon)
            return [r[0] for r in pc.execute(q + ' ORDER BY ts', par).fetchall()]
        finally:
            pc.close()
    except Exception:
        return None


def _araliklari_cikar(parcalar, cikarilacaklar):
    """[(bas, bit)] listesinden verilen aralıkları düşer. datetime ile çalışır."""
    out = list(parcalar)
    for c_bas, c_bit in cikarilacaklar:
        if not c_bas or not c_bit or c_bit <= c_bas:
            continue
        yeni = []
        for p_bas, p_bit in out:
            if c_bit <= p_bas or c_bas >= p_bit:
                yeni.append((p_bas, p_bit))          # kesişmiyor
                continue
            if c_bas > p_bas:
                yeni.append((p_bas, c_bas))          # sol artık
            if c_bit < p_bit:
                yeni.append((c_bit, p_bit))          # sağ artık
        out = yeni
    return out


def _tanimsiz_duruslar(vardiya_bolum, robot_no, istasyonlar, pencere, kayitli, esik_dk):
    """Sayaç SUSMUŞ ama duruş KAYDI OLMAYAN aralıklar. (liste, durum) döner.

    Kullanıcı 2026-08-27: "eşik dakikasından fazla yaşanan tanımsız duruşları
    göster ki tıklayıp tanımlama yapılabilsin."

    NEDEN GEREKLİ: kaydedilmeyen duruş, OEE'de ÇALIŞMA süresi sayılır — yani
    kayıp görünmez olur ve kullanılabilirlik olduğundan yüksek çıkar. Analiz
    sayfası bunu gün/hat toplamı olarak bildiriyordu; burada ARALIĞIN KENDİSİ
    veriliyor ki üzerine tıklanıp sebep atanabilsin.

    YALNIZ İKİ SİNYAL ARASI: vardiya başındaki/sonundaki sessizlik masum
    olabilir (hazırlık, temizlik, makineye geç geçilmesi) — analiz.py'deki
    _bulgu_sinyal ile AYNI kural, iki ekran çelişmesin.

    ÇOK MAKİNE: operatör gün içinde tezgâh değiştirebiliyor. Boşluk, kullandığı
    TÜM makinelerin sinyalleri BİRLEŞTİRİLEREK aranır; yoksa B'de çalışırken
    A'nın sessizliği 'tanımsız duruş' diye raporlanırdı.

    durum: 'ok' | 'sayac_yok' (bu makinede sayaç yok) | 'okunamadi' (pilot.db).
    """
    bas, bit = pencere
    if not bas or not bit:
        return [], 'okunamadi'
    destekli = [i for i in (istasyonlar or [0])
                if _sayac_destekli(vardiya_bolum, robot_no, i)]
    if not destekli:
        return [], 'sayac_yok'
    zamanlar, okunamadi = [], False
    for ist in destekli:
        z = _pilot_pulse_zamanlari(vardiya_bolum, robot_no, ist,
                                   _ts_metin(bas), _ts_metin(bit))
        if z is None:
            okunamadi = True
            continue
        zamanlar.extend(z)
    if okunamadi and not zamanlar:
        return [], 'okunamadi'
    noktalar = sorted({_ts_parse(t) for t in zamanlar if _ts_parse(t)})
    if len(noktalar) < 2:
        # Tek/hiç sinyal → boşluk 'iki sinyal arası' tanımına girmez.
        return [], 'ok'
    adaylar = []
    for i in range(1, len(noktalar)):
        fark = (noktalar[i] - noktalar[i - 1]).total_seconds() / 60.0
        if fark >= esik_dk:
            adaylar.append((noktalar[i - 1], noktalar[i]))
    if not adaylar:
        return [], 'ok'
    # Kayıtlı duruşları DÜŞ: zaten girilmiş olan boşluk tanımsız değildir.
    kalan = _araliklari_cikar(adaylar, kayitli)
    out = []
    for k_bas, k_bit in sorted(kalan):
        dk = int((k_bit - k_bas).total_seconds() // 60)
        if dk >= esik_dk:
            out.append({'bas_ts': _ts_metin(k_bas), 'bit_ts': _ts_metin(k_bit),
                        'sure_dk': dk})
    return out, 'ok'


def _pilot_son_pulse_dk(bolum, robot_no, gun=None, istasyon=0):
    """Bu cihazdan en son pulse'tan bu yana geçen dakika. Hiç pulse yoksa None.
    10 dk duruş uyarısı için kullanılır. pres'te istasyon = operatörün o an
    çalıştığı makine (üretim kaydından gelir)."""
    robot_no = _sayac_cihazi(bolum, robot_no, istasyon)   # LF-LFP→YF1; pres: istasyon→makine
    bolum = _fw_bolum(bolum, robot_no)   # cihaz başka bölüm adıyla yazıyor olabilir
    pilot_db = _pilot_db_yolu()
    if not os.path.exists(pilot_db):
        return None
    import sqlite3
    from datetime import datetime as _dt
    gun = gun or date.today().isoformat()
    try:
        pc = sqlite3.connect(pilot_db)
        try:
            row = pc.execute(
                "SELECT MAX(ts) FROM sayac_olaylari WHERE bolum=? AND robot_no=? AND date(ts)=?",
                (bolum, robot_no, gun)
            ).fetchone()
            if not row or not row[0]:
                return None
            try:
                son = _dt.fromisoformat(row[0])
            except Exception:
                return None
            return max(0, int((_dt.now() - son).total_seconds() // 60))
        finally:
            pc.close()
    except Exception:
        return None


def _test_ref_norm(referans_kodu):
    """SVP test cihazı eşleşmesi için referans anahtarı (boşluksuz, BÜYÜK harf).

    TEL ADIM EKİ ATILIR (2026-08-19 saha hatası): tel kaydında kod adım ekiyle durur
    ('93.00 3062 YARI OTOMAT') ama test cihazı ürünü BASE koduyla bildirir
    ('93.00 3062' → test_conf_name). Ek atılmazsa referans_norm eşleşmesi HİÇ tutmaz,
    sayaç sessizce 0 okur ve operatör "test cihazı sayamıyor" der.
    Tel dışı kodlarda no-op (yalnız bilinen adım ekleri ayıklanır)."""
    return tel_ek_ayikla(referans_kodu).strip().upper().replace(' ', '')


def _test_basari_say(conn, cihaz_id, referans_kodu, basla_ts, biti_ts=None):
    """Cofle test cihazından (cofle_test poller'ı doldurur) basla_ts ile biti_ts
    arasında o referansa ait BAŞARILI test sayısı. ESP32 pulse sayımının test-cihazı
    karşılığı: 1 başarılı test = 1 pulse. Kaynak: test_sonuclari (ana DB).
    basla_ts/biti_ts yerel '%Y-%m-%d %H:%M:%S' string; epoch'a çevrilir. Hata → None."""
    if not cihaz_id or not basla_ts:
        return None
    try:
        bas_epoch = int(datetime.strptime(basla_ts, '%Y-%m-%d %H:%M:%S').timestamp())
    except Exception:
        return None
    norm = _test_ref_norm(referans_kodu)
    # UPPER(referans_norm): eşleşme HARF DUYARSIZ (kullanıcı 2026-08-19). Poller
    # kaydı zaten büyütüyor ama SVP'de kod küçük harfle tanımlanırsa ya da eski
    # kayıtlar farklı yazımla düştüyse sayaç sessizce 0 okurdu — SQLite '=' harfe
    # duyarlıdır, bu yüzden karşılaştırma açıkça normalize edilir.
    q = ("SELECT COUNT(*) FROM test_sonuclari "
         "WHERE cihaz_id=? AND basarili=1 AND ts_epoch>=? "
         "AND (?='' OR UPPER(referans_norm)=?)")
    params = [cihaz_id, bas_epoch, norm, norm]
    if biti_ts:
        try:
            params.append(int(datetime.strptime(biti_ts, '%Y-%m-%d %H:%M:%S').timestamp()))
            q += " AND ts_epoch < ?"
        except Exception:
            pass
    try:
        row = conn.execute(q, params).fetchone()
        return row[0] if row else 0
    except Exception:
        return None   # tablo yok/hata: ok_adet'i SIFIRLAMA


def _test_son_aktivite_dk(conn, vardiya_id):
    """Vardiyanın AKTİF test-cihazı kayıtları (sayac_otomatik=1 + test_cihaz_id) için
    son BAŞARILI testten beri geçen dakika. Pilot pulse'ın test-cihazı karşılığı:
    operatör test cihazıyla çalışırken ESP32'ye pulse düşmez — '10dk sinyal yok'
    duruş uyarısı test aktivitesine bakmazsa YANLIŞ duruş sayar.
    Henüz hiç test yoksa referans başlangıcından beri sayar (o da gerçek duruştur).
    Test-cihazı kaydı yoksa None (pilot mantığı tek başına geçerli)."""
    try:
        rows = conn.execute(
            "SELECT test_cihaz_id, referans_kodu, sayac_baslangic_ts FROM uretim_kayitlari "
            "WHERE vardiya_id=? AND sayac_otomatik=1 AND test_cihaz_id IS NOT NULL "
            "AND sayac_baslangic_ts IS NOT NULL",
            (vardiya_id,)
        ).fetchall()
        if not rows:
            return None
        en_yeni_epoch = None
        for r in rows:
            try:
                bas_epoch = int(datetime.strptime(r['sayac_baslangic_ts'], '%Y-%m-%d %H:%M:%S').timestamp())
            except Exception:
                continue
            norm = _test_ref_norm(r['referans_kodu'])
            row = conn.execute(
                "SELECT MAX(ts_epoch) FROM test_sonuclari "
                "WHERE cihaz_id=? AND basarili=1 AND ts_epoch>=? "
                "AND (?='' OR UPPER(referans_norm)=?)",
                (r['test_cihaz_id'], bas_epoch, norm, norm)
            ).fetchone()
            aktivite = (row[0] if row and row[0] else bas_epoch)  # hiç test yok → başlangıç anı
            if en_yeni_epoch is None or aktivite > en_yeni_epoch:
                en_yeni_epoch = aktivite
        if en_yeni_epoch is None:
            return None
        return max(0, int((datetime.now().timestamp() - en_yeni_epoch) // 60))
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────
# MAKİNE BAŞINA SİNYAL BÖLENİ (kullanıcı 2026-08-21)
# ─────────────────────────────────────────────────────────────
# Bazı makineler BİR PARÇA için birden fazla röle sinyali üretir. Bu, referansın
# değil MAKİNENİN özelliğidir — o makinedeki her referans için geçerlidir, o
# yüzden referans bazlı bukum_operasyon ile çözülmez.
#
# BROŞ (saha ölçümü 2026-08-21): broş aşağı inip çekerken röle çekiyor, tekrar
# ilk konuma çıkarken BİR KEZ DAHA çekiyor → 1 parça = 2 sinyal.
# İki hareket AYNI SÜREDE olduğu için sinyaller birbirinden ayırt EDİLEMEZ:
# tanı verisinde 406 sayımın tamamı ~25 sn aralıkla, pulse'lar 6,5-6,9 sn —
# yani dağılım tek tepeli. Gerçek çevrim ~50 sn, biz yarısında bir sayıyoruz.
# Kullanıcı doğruladı: "görülen adetin yarısı kadar üretim yapılmış oluyor."
#
# NEDEN FIRMWARE'DE DEĞİL SUNUCUDA:
#   · Firmware'de "her ikinci sinyali gönder" demek PARİTE durumu tutmak demek;
#     tek bir sinyal kaçarsa parite ters döner ve o andan sonra HEP yanlış sayar.
#   · Sunucuda bölme ham TOPLAM üzerinden yapılır ve her senkronda yeniden
#     hesaplanır — kaçan sinyal en fazla yarım parçalık sapma yaratır, kalıcı
#     kaymaz. (Aynı gerekçe _bukum_bol'un taban bölmesinde de geçerli.)
#   · OTA gerekmez; andon "makine çalışıyor" göstergesi ham sinyalle beslendiği
#     için etkilenmez (makine gerçekten sinyal üretiyor).
#
# YENİ MAKİNE EKLERKEN: önce ÖLÇ (python pilot\tani_analiz.py "<makine>" →
# [6] SİNYAL ↔ ÜRETİM oranı), tahminle değer yazma.
MAKINE_SINYAL_BOLEN = {
    'Bros': 2,      # broş: iniş + çıkış = 2 sinyal, 1 parça
}


def _sinyal_bolen(robot_no, istasyon, bukum_op):
    """Ham sinyali parçaya çevirmek için TOPLAM bölen.

    İki bölen ÇARPILIR çünkü bağımsızdırlar: makine bir parça için 2 sinyal
    üretiyorsa ve referans 3 büküm istiyorsa, 1 parça = 6 sinyaldir."""
    makine = kayit_makine_ad(robot_no, istasyon) or robot_no
    return max(1, int(bukum_op or 1)) * MAKINE_SINYAL_BOLEN.get(makine, 1)


def _bukum_bol(pulse, bukum_op):
    """Ham pulse sayısını ÜRETİLEN PARÇAYA çevirir (Pres Abkant büküm modeli).

    Bükümde bir parçaya sırayla tüm büküm operasyonları uygulanır, sonra sıradaki
    parçaya geçilir. 3 operasyonlu bir referansta abkant 3 kez sinyal üretir ama
    ortaya 1 parça çıkar → üretim teyidi 3. sinyaldir.

    TABAN BÖLME bilinçli: 7 pulse / 3 op = 2 parça (7. pulse üçüncü parçanın ilk
    bükümü, parça henüz BİTMEDİ). Kalan, kayıt açık kaldığı sürece bir sonraki
    senkronda tamamlanır — ok_adet her seferinde ham pulse'tan yeniden hesaplandığı
    için kayıp olmaz.

    pulse None (pilot.db okunamadı) ise None döner: çağıran ok_adet'i EZMEZ.
    bukum_op ≤ 1 ise dokunmaz — tüm eski kayıtlar ve diğer bölümler etkilenmez."""
    if pulse is None:
        return None
    try:
        n = int(bukum_op or 1)
    except (TypeError, ValueError):
        n = 1
    if n <= 1:
        return pulse
    return pulse // n


def _bukum_excel_yaz(ref, adet):
    """Büküm operasyon sayısını 'Pres Abkant Referans' sayfasına yazar (D kolonu).
    Sayfa 3 kolonluydu (Kod | Açıklama | Süre) → D yeni. Başlık yoksa açılır.
    EN İYİ ÇABA: Excel biri tarafından açıksa PermissionError gelir, üretim kaydı
    bundan ETKİLENMEZ — hata yalnız loglanır (bkz. referans/sureler aynı kalıp)."""
    try:
        from import_excel import EXCEL_YOL, BOLUM_SAYFA, ana_veri_aktif
        import openpyxl, os
        if ana_veri_aktif():                 # tek liste: Ana Veri'nin 'Büküm op.' sütunu
            s = export_referans_cycle_times(bolum='pres')
            if not s.get('basarili'):
                print(f"[bukum] Ana Veri sync hatasi ({ref}): {s.get('hata')}")
            return
        if not os.path.exists(EXCEL_YOL):
            return
        wb = openpyxl.load_workbook(EXCEL_YOL)
        sayfa_adi = BOLUM_SAYFA['pres']['ref']
        if sayfa_adi not in wb.sheetnames:
            return
        ws = wb[sayfa_adi]
        if not ws.cell(row=1, column=4).value:
            ws.cell(row=1, column=4, value='Büküm Op.')
        hedef = str(ref).upper().replace(' ', '')
        for r in range(2, ws.max_row + 1):
            hucre = ws.cell(row=r, column=1).value
            if hucre and str(hucre).upper().replace(' ', '') == hedef:
                ws.cell(row=r, column=4, value=int(adet))
                break
        wb.save(EXCEL_YOL)
    except Exception as e:
        print(f'[bukum] Excel sync hatasi ({ref}): {e}')


def _paket_carp(adet, paket):
    """Sayılan adedi PAKET ADEDİYLE çarpar (TK1 montaj: 1 buton = 10 ürün).

    _bukum_bol'un TERSİ: o böler (N sinyal = 1 parça), bu çarpar (1 sinyal = N
    parça). TK1'de tel ürünleri 10'arlı montajlanıyor — operatör sepeti bitirince
    bir kez basıyor, sepette 10 adet var.
    adet None (kaynak okunamadı) ise None döner: çağıran ok_adet'i EZMEZ.
    paket <= 1 ise dokunmaz — tüm eski kayıtlar ve diğer bölümler etkilenmez."""
    if adet is None:
        return None
    try:
        n = int(paket or 1)
    except (TypeError, ValueError):
        n = 1
    return adet if n <= 1 else adet * n


def _paket_acik_mi(bolum, lokasyon, hat):
    """Paket (montaj adet) çarpanı bu kayıtta anlamlı mı?

    YALNIZ tel bölümünün 'Son Montaj' adımı (kullanıcı 2026-08-20: "tk1 montaj
    masalarında olmasın, sadece son montaj hatları için geçerli"). Ürün orada
    10'arlı sepetlerle toplanıyor: operatör sepeti bitirince bir kez basıyor.
    Başka hiçbir yerde açılmaz — TK1/TK2 montajda 1 basış = 1 parça, çarpan açık
    kalsa üretim 10 katına çıkardı."""
    if (lokasyon or 'TK2').upper() != 'TK1':
        return False
    return (bolum or '') == 'tel' and tel_hat_adimi(hat) == 'Son Montaj'


KALIP_GOZ_UST = 64


def _kalip_goz(c, ref, bolum, lokasyon):
    """Metal enjeksiyon KALIP GÖZ SAYISI (kullanıcı 2026-09-14: "130.3914W
    referansının kalıbı 4 gözlü, her baskıda 4 adet saymalı").

    Sensör BASKIYI sayar; bir baskıda kalıptaki göz kadar parça çıkar. Değer
    referans kartında tutulur (tanım sayfası, varsayılan 1) ve üretim kaydına
    SAYAÇ ÇARPANI olarak kopyalanır (uretim_kayitlari.paket_adedi) — senkron,
    dondurma ve devir yolları çarpanı zaten uyguladığı için ayrıca değişmez.
    Metal dışında her zaman 1."""
    if (bolum or '') != 'metal':
        return 1
    try:
        row = c.execute(
            "SELECT COALESCE(kalip_goz,1) AS g FROM referans_listesi "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(bolum,'kaynak')='metal' AND COALESCE(lokasyon,'TK2')=? LIMIT 1",
            (ref, lokasyon or 'TK2')).fetchone()
        return max(1, min(KALIP_GOZ_UST, int(row['g'] or 1))) if row else 1
    except Exception:
        return 1


def _paket_coz(c, gelen, ref, bolum, lokasyon, hat=None):
    """Üretim kaydına yazılacak paket adedini belirler (_bukum_op_coz kalıbı).
    Kapsam dışında her zaman 1 → özellik kapalı, hiçbir şey değişmez.
    METAL (2026-09-14): çarpan = referans kartındaki KALIP GÖZ SAYISI; istemcinin
    gönderdiği değere bakılmaz (operatör girmez, tanım sayfasından yönetilir)."""
    if (bolum or '') == 'metal':
        return _kalip_goz(c, ref, bolum, lokasyon)
    if not _paket_acik_mi(bolum, lokasyon, hat):
        return 1
    kayitli = 1
    try:
        row = c.execute(
            "SELECT COALESCE(paket_adedi,1) AS p FROM referans_listesi "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? LIMIT 1",
            (ref, bolum, lokasyon)
        ).fetchone()
        if row:
            kayitli = int(row['p'] or 1)
    except Exception:
        kayitli = 1

    if gelen in (None, '', 0, '0'):
        return max(1, kayitli)
    try:
        yeni = int(gelen)
    except (TypeError, ValueError):
        return max(1, kayitli)
    yeni = max(1, min(999, yeni))   # 1..999 — sepet adedi büyük olabilir
    if yeni != kayitli:
        try:
            c.execute(
                "UPDATE referans_listesi SET paket_adedi=? "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
                (yeni, ref, bolum, lokasyon)
            )
        except Exception as e:
            print(f'[paket] referans guncellenemedi ({ref}): {e}')
    return yeni


def _bukum_op_coz(c, gelen, ref, bolum, lokasyon, hat=None):
    """Üretim kaydına yazılacak "1 parça = kaç sinyal" sayısını belirler.

    İKİ YERDE AÇIK (2026-08-19):
      · pres (abkant büküm operasyonu)
      · tel KAPAMA hatları — kullanıcı: "bir ürün için birden fazla kez prese
        basabiliyorlar". Kapama dışındaki tel adımlarında (kesim/otomat/son montaj)
        KAPALI: orada 1 sinyal = 1 parça, açık bırakılsa referansın hatırlanan
        kapama değeri o adımın sayacını da bölerdi.
    - Diğer bölümlerde her zaman 1 → özellik kapalı, hiçbir şey değişmez.
    - İstemci değer gönderdiyse: referansa da YAZILIR (bir sonraki üretimde hazır
      gelsin) ve Excel'e senkronlanır — ama YALNIZ değer gerçekten değiştiyse,
      yoksa her üretim kaydında 700 satırlık Excel açılıp kaydedilirdi.
    - Göndermediyse: referansın hatırlanan değeri kullanılır (yoksa 1)."""
    _acik = ((bolum or '') == 'pres'
             or ((bolum or '') == 'tel' and tel_hat_adimi(hat) == 'Kapama'))
    if not _acik:
        return 1
    kayitli = 1
    try:
        row = c.execute(
            "SELECT COALESCE(bukum_operasyon,1) AS b FROM referans_listesi "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
            "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? LIMIT 1",
            (ref, bolum, lokasyon)
        ).fetchone()
        if row:
            kayitli = int(row['b'] or 1)
    except Exception:
        kayitli = 1

    if gelen in (None, '', 0, '0'):
        return max(1, kayitli)
    try:
        yeni = int(gelen)
    except (TypeError, ValueError):
        return max(1, kayitli)
    yeni = max(1, min(99, yeni))   # 1..99 — sıfır/negatif bölme çöktürür, 99 üstü hatalı giriş

    if yeni != kayitli:
        try:
            c.execute(
                "UPDATE referans_listesi SET bukum_operasyon=? "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=?",
                (yeni, ref, bolum, lokasyon)
            )
        except Exception as e:
            print(f'[bukum] referans guncellenemedi ({ref}): {e}')
        # Excel senkronu YALNIZ pres: hedef dosya Pres Abkant referans sayfası,
        # tel kodu oraya yazılırsa sayfaya ait olmayan satır açar.
        if (bolum or '') == 'pres':
            _bukum_excel_yaz(ref, yeni)
    return yeni


# Bu süreden eski başlayan AÇIK vardiya unutulmuştur: sayacı canlı sayılmaz (2026-12-23).
UNUTULMUS_VARDIYA_SAAT = 16


def _vardiya_baslangic_dt(vardiya):
    return _ts_parse(f"{vardiya['tarih']} {str(vardiya['baslangic_saati'] or '')[:5]}")


def _uretim_sayac_senkron(conn, vardiya_id, biti_ts=None):
    """Auto modlu (sayac_otomatik=1) üretim kayıtlarının ok_adet'ini sensör sayımıyla
    günceller. GET /api/vardiya ve OEE okumadan önce çağrılır, böylece liste/rapor/OEE
    hep güncel sensör sayısını gösterir. İki sayaç kaynağı:
      • test_cihaz_id dolu → Cofle test cihazı (test_sonuclari, başarılı test)
      • aksi + robot allowlist'te → ESP32 pulse (pilot.db)

    biti_ts verilirse sayım o anda biter (geriye dönük kapanış). Verilmezse sayım ŞİMDİye
    kadardır; bu yüzden UNUTULMUŞ açık vardiyada hiç çalışmaz — günler sonra açılıp
    bakılan vardiyaya sonraki günlerin üretimi yazılıyordu (2026-12-23)."""
    try:
        v = conn.execute(
            "SELECT COALESCE(bolum,'kaynak') as bolum, robot_no, tarih, baslangic_saati "
            "FROM vardiyalar WHERE id=?",
            (vardiya_id,)
        ).fetchone()
        if not v:
            return
        if biti_ts is None:
            _bas = _vardiya_baslangic_dt(v)
            if _bas and datetime.now() - _bas > timedelta(hours=UNUTULMUS_VARDIYA_SAAT):
                return
        rows = conn.execute(
            "SELECT id, istasyon, sayac_baslangic_ts, test_cihaz_id, referans_kodu, "
            "       COALESCE(bukum_operasyon, 1) AS bukum_operasyon, "
            "       COALESCE(paket_adedi, 1) AS paket_adedi, "
            "       COALESCE(sayac_devir_adet, 0) AS sayac_devir_adet "
            "FROM uretim_kayitlari "
            "WHERE vardiya_id=? AND sayac_otomatik=1 AND sayac_baslangic_ts IS NOT NULL",
            (vardiya_id,)
        ).fetchall()
        # Paylaşım adayları BİR KEZ çekilir (satır başına değil): bu senkron
        # dashboard/andon her yenilendiğinde çalışır, satır başına sorgu maliyeti
        # gereksiz yere katlanırdı.
        canli = _canli_auto_kayitlar(conn, vardiya_id) if rows else []
        for r in rows:
            # Allowlist kontrolü SATIR bazlı: pres'te makine üretim kaydındadır
            # (istasyon), dolayısıyla desteklenirlik satırdan satıra değişebilir.
            robot_allow = bool(v['robot_no']) and _sayac_destekli(
                v['bolum'], v['robot_no'], r['istasyon'] or 0)
            if r['test_cihaz_id']:
                cnt = _test_basari_say(conn, r['test_cihaz_id'], r['referans_kodu'],
                                       r['sayac_baslangic_ts'], biti_ts=biti_ts)
            elif robot_allow:
                # Aynı makinede aynı referansta başka canlı kayıt varsa sinyal
                # PAYLAŞILIR (bkz. _sayac_oku) — yoksa tek sorgulu eski yol.
                cnt = _sayac_oku(conn, vardiya_id, r['id'], v['bolum'], v['robot_no'],
                                 r['istasyon'] or 0, r['sayac_baslangic_ts'],
                                 r['referans_kodu'], biti_ts=biti_ts, canli=canli)
                cnt = _bukum_bol(cnt, _sinyal_bolen(v['robot_no'], r['istasyon'] or 0,
                                                   r['bukum_operasyon']))
            else:
                cnt = None
            # PAKET ÇARPANI en sona: sinyal sayısı önce parçaya çevrilir
            # (büküm bölmesi), sonra sepet adediyle çarpılır. Test cihazı
            # sayımında da geçerli — 1 başarılı test = 1 sepet olabilir.
            cnt = _paket_carp(cnt, r['paket_adedi'])
            # DEVİR en sonda: 'tamamlandı'dan geri alınan kayıt kaldığı yerden devam eder
            cnt = _devir_ekle(cnt, r['sayac_devir_adet'])
            if cnt is not None:   # kaynak okunamadıysa ok_adet'i SIFIRLAMA (gerçek üretimi ezme)
                conn.execute("UPDATE uretim_kayitlari SET ok_adet=? WHERE id=?", (cnt, r['id']))
        conn.commit()
    except Exception as e:
        print(f"[_uretim_sayac_senkron] hata: {e}")


def _acik_auto_vardiyalari_senkronla(conn, bolum=None, lokasyon=None):
    """Bugünün AÇIK vardiyalarındaki TÜM auto sayaç kayıtlarını (ESP32 + test cihazı)
    sensör sayımıyla tazeler. Andon ve dashboard-özet okumaları ÖNCESİ çağrılır —
    yoksa canlı makine adetleri (pilot rozeti) akarken performans/OEE bayat ok_adet'le
    hesaplanır (operatör mobili açık değilse saatlerce güncellenmez). Yalnız AÇIK
    vardiyalar: kapalı vardiyanın sayacı kapanış değerinde donuk kalmalı."""
    try:
        sql = ("SELECT DISTINCT v.id FROM vardiyalar v "
               "JOIN uretim_kayitlari u ON u.vardiya_id = v.id "
               "WHERE v.tarih = date('now','localtime') "
               "AND COALESCE(v.durum,'acik') != 'kapali' AND u.sayac_otomatik = 1")
        params = []
        if bolum:
            sql += " AND COALESCE(v.bolum,'kaynak') = ?"
            params.append(bolum)
        if lokasyon:
            sql += " AND COALESCE(v.lokasyon,'TK2') = ?"
            params.append(lokasyon)
        for r in conn.execute(sql, params).fetchall():
            _uretim_sayac_senkron(conn, r['id'])
    except Exception as e:
        print(f"[auto-senkron] hata: {e}")


# ─────────────────────────────────────────────────────────────
# OTOMATIK MOLALAR — sabit saatlerde planlı duruş (çay + yemek)
# ─────────────────────────────────────────────────────────────
# Şirket politikası: 09:00/13:00/15:00 çay (10dk), 11:00 yemek (30dk). Vardiya o
# saatten ÖNCE açıldıysa ve saat GELDİYSE duruş otomatik işlenir — operatör elle
# girmesin. AYNI TÜRDEN molalar tek duruş kaydında BİRİKİR (süre üzerine eklenir);
# yeni satır sadece o türden kayıt yoksa açılır. cay_molasi_bayrak bitmask'i her
# molayı bir kez işler (operatör kaydı silse de geri gelmez). Sadece BUGÜN.
# Çay tüm bölümlerde aynı; YEMEK bölüme göre değişir:
#   metal → 'Maden Tkv. ve Yemek Molası' 40dk (döküm alanı: maden takviyesi + yemek)
#   diğer → 'Yemek Molası' 30dk
_CAY_BITLERI = (1, 2, 4, 16, 32, 64)        # 8 = yemek (eski vardiyalarla uyumlu)


def _bolum_molalari(bolum, yemek_grubu=None):
    # KURULUM PROFİLİ (kullanıcı 2026-10-26, Aspanda): çay saatleri profilden ("10:00, 14:00,
    # 16:00 — 10'ar dk"); yemek İKİ GRUP (12:00–12:30 / 12:30–13:00), operatörün grubu
    # operatorler.yemek_grubu'nda — panelde admin seçer. Grubu seçilmemiş kişi 1. grupta.
    prof = KUR.molalar()
    if prof:
        m = [(bit, str(saat), int(dk), 'Çay Molası')
             for bit, (saat, dk) in zip(_CAY_BITLERI, prof.get('cay') or [])]
        gruplar = prof.get('yemek_gruplari') or {}
        g = gruplar.get(str(yemek_grubu or '')) or (gruplar[sorted(gruplar)[0]] if gruplar else None)
        if g:
            m.append((8, str(g.get('saat')), int(g.get('dk') or 30), prof.get('yemek_sebep') or 'Yemek Molası'))
        return sorted(m, key=lambda x: x[1])
    m = [
        (1, '09:00', 10, 'Çay Molası'),
        (2, '13:00', 10, 'Çay Molası'),
        (4, '15:00', 10, 'Çay Molası'),
    ]
    if (bolum or 'kaynak') == 'metal':
        m.append((8, '11:00', 40, 'Maden Tkv. ve Yemek Molası'))
    else:
        m.append((8, '11:00', 30, 'Yemek Molası'))
    return sorted(m, key=lambda x: x[1])

def _otomatik_mola_uygula(conn, vardiya):
    """Saati gelmiş otomatik molaları bu vardiyaya işler. Aynı türden planlı kayıt
    varsa süresini ARTIRIR, yoksa yeni satır açar. Idempotent (bitmask). Caller
    commit eder. Sadece bugünkü vardiya; eksik kolon/bozuk veri sessizce geçilir."""
    try:
        if 'cay_molasi_bayrak' not in vardiya.keys():
            return                      # migration henüz çalışmadı
    except Exception:
        return
    if (vardiya['tarih'] or '') != datetime.now().strftime('%Y-%m-%d'):
        return                          # geçmiş ayrı (tek seferlik düzenleme yapıldı)
    bas_t = _saat_to_time(vardiya['baslangic_saati'])
    if bas_t is None:
        return
    # Etkin bitiş: vardiya açıksa ŞİMDİ, kapalıysa bitiş saati
    if (vardiya['durum'] or '') == 'kapali':
        etkin_bitis = _saat_to_time(vardiya['bitis_saati']) or datetime.now().time()
    else:
        etkin_bitis = datetime.now().time()
    try:
        vardiya_bolum = (vardiya['bolum'] if 'bolum' in vardiya.keys() else 'kaynak') or 'kaynak'
    except Exception:
        vardiya_bolum = 'kaynak'
    bayrak = vardiya['cay_molasi_bayrak'] or 0
    yeni = bayrak
    yemek_grubu = None
    if KUR.molalar():                   # yemek saati operatörün grubundan (profil, 2026-10-26)
        try:
            _r = conn.execute(
                "SELECT yemek_grubu FROM operatorler WHERE ad=? AND COALESCE(lokasyon,'TK2')=? "
                "AND COALESCE(yemek_grubu,'')<>'' LIMIT 1",
                (vardiya['operator_adi'], (vardiya['lokasyon'] if 'lokasyon' in vardiya.keys() else '') or 'TK2')).fetchone()
            yemek_grubu = _r[0] if _r else None
        except Exception:
            yemek_grubu = None
    for bit, mola_saati, mola_dk, sebep in _bolum_molalari(vardiya_bolum, yemek_grubu):
        if bayrak & bit:
            continue                    # bu mola zaten islendi
        mola_t = _saat_to_time(mola_saati)
        # Vardiya moladan ÖNCE açılmış + mola saati gelmiş olmalı
        if not (mola_t and bas_t < mola_t <= etkin_bitis):
            continue
        # Aynı türden mevcut planlı kayıt var mı? (yazım varyantlarına dayanıklı)
        hedef_id = None
        for r in conn.execute(
                "SELECT id, durus_sebebi FROM duruslar WHERE vardiya_id=? AND durus_tipi='planli' ORDER BY id",
                (vardiya['id'],)).fetchall():
            if _mola_norm(r['durus_sebebi']) == _mola_norm(sebep):
                hedef_id = r['id']
                break
        if hedef_id is not None:
            # BİRİKTİR: süreyi üzerine ekle, açıklamaya saati not düş
            # Süre büyüdü → bitiş damgası da uzamalı; başlangıç damgası boşsa
            # (elle girilmiş eski satır) molanın saatinden doldurulur.
            _mb, _mbit = _durus_ts_hesapla(vardiya, mola_saati, mola_dk)
            conn.execute(
                "UPDATE duruslar SET sure_dk = sure_dk + ?, "
                "aciklama = CASE WHEN COALESCE(aciklama,'')='' THEN ? ELSE aciklama || ' + ' || ? END, "
                "baslangic_ts = COALESCE(baslangic_ts, ?), "
                "bitis_ts = datetime(COALESCE(baslangic_ts, ?), "
                "                    '+' || CAST(sure_dk + ? AS TEXT) || ' minutes') "
                "WHERE id=?",
                (mola_dk, f'Otomatik: {mola_saati} ({mola_dk}dk)', f'{mola_saati} ({mola_dk}dk)',
                 _mb, _mb, mola_dk, hedef_id)
            )
        else:
            # Damga: molanın saati BELLİ (mola_saati) → doğrudan türetilir.
            # Zaman çizelgesinde çay/yemek molası da bar olarak görünür.
            _mb, _mbit = _durus_ts_hesapla(vardiya, mola_saati, mola_dk)
            conn.execute(
                "INSERT INTO duruslar (vardiya_id, durus_sebebi, aciklama, sure_dk, baslangic_saati, durus_tipi, baslangic_ts, bitis_ts) "
                "VALUES (?, ?, ?, ?, ?, 'planli', ?, ?)",
                (vardiya['id'], sebep, f'Otomatik: {mola_saati} ({mola_dk}dk)', mola_dk, mola_saati,
                 _mb, _mbit)
            )
        yeni |= bit
    if yeni != bayrak:
        conn.execute("UPDATE vardiyalar SET cay_molasi_bayrak=? WHERE id=?", (yeni, vardiya['id']))


def _vardiya_efektif_dk(vardiya):
    """Vardiyanın EFEKTİF süresi (dk) — canlı performans/kullanılabilirlik paydası.
    Kapalı: toplam_sure_dk (gerçek açılış→kapanış; kapatırken yazılır).
    Açık (bugün): başlangıçtan ŞU ANA kadar geçen dakika — süre ilerledikçe artar,
    performans buna göre canlı değişir. Açık ama eski günde unutulmuş: kayıtlı süre."""
    try:
        durum = (vardiya['durum'] or 'kapali')
        if durum == 'kapali':
            return vardiya['toplam_sure_dk'] or 0
        if (vardiya['tarih'] or '') == datetime.now().strftime('%Y-%m-%d'):
            bas = _saat_to_time(vardiya['baslangic_saati'])
            if bas is None:
                return vardiya['toplam_sure_dk'] or 0
            simdi = datetime.now().time()
            gecen = (simdi.hour * 60 + simdi.minute) - (bas.hour * 60 + bas.minute)
            if gecen < 0:
                gecen += 1440   # gece yarısını geçen vardiya
            return max(0, gecen)
        return vardiya['toplam_sure_dk'] or 0
    except Exception:
        try:
            return vardiya['toplam_sure_dk'] or 0
        except Exception:
            return 0
