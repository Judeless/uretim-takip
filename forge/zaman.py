# -*- coding: utf-8 -*-
"""Vardiya saati ve zaman damgası yardımcıları."""
from datetime import datetime, timedelta


def _saat_to_time(s):
    """'HH:MM' / 'HH:MM:SS' metnini datetime.time'a çevir; bozuksa None."""
    s = (s or '').strip()
    try:
        return datetime.strptime(s[:5], '%H:%M').time()
    except ValueError:
        return None

_TR_FOLD = str.maketrans('çÇıİöÖşŞüÜğĞ', 'cciioossuugg')
def _mola_norm(s):
    """Sebep adını eşleştirme için normalize et: Türkçe harf katla + küçült.
    'Çay Molası' / 'Cay Molasi' / 'ÇAY MOLASI' → 'cay molasi'."""
    return (s or '').translate(_TR_FOLD).lower().strip()


# ─────────────────────────────────────────────────────────────
# ZAMAN DAMGASI TÜRETME (kullanıcı 2026-08-21)
# ─────────────────────────────────────────────────────────────
# Duruş ve üretim kayıtlarına TAM damga ('YYYY-MM-DD HH:MM:SS') yazılır; zaman
# çizelgesi sayfası bunlardan çizilir. Kurallar database.py'deki geriye-dönük
# doldurma SQL'i ile BİREBİR aynı olmalı — biri değişirse eski ve yeni kayıtlar
# aynı çizelgede farklı mantıkla yerleşir ve fark sessizce görünmez kalır.
TS_FMT = '%Y-%m-%d %H:%M:%S'


def _ts_metin(dt):
    return dt.strftime(TS_FMT) if dt else None


def _ts_parse(deger):
    """'YYYY-MM-DD HH:MM[:SS]' (ya da ISO 'T' ayraçlı) metni datetime'a çevirir.
    Bozuk/boş girdi None döner — çağıran 400 verir, HTML 500'e düşmez."""
    t = str(deger or '').strip().replace('T', ' ')
    if not t:
        return None
    for f in (TS_FMT, '%Y-%m-%d %H:%M'):
        try:
            return datetime.strptime(t[:len('2026-01-01 00:00:00') if f == TS_FMT else 16], f)
        except ValueError:
            continue
    return None


def _vardiya_pencere(vardiya):
    """Vardiyanın (baslangic_dt, bitis_dt) penceresi.

    Vardiya AÇIKSA bitiş = ŞİMDİ (çizelgede bar 'şu ana kadar' uzar).
    GECE VARDİYASI: bitiş saati başlangıçtan küçükse ertesi güne taşınır —
    22:00-06:00 vardiyası tek günde 'negatif uzunlukta' görünmesin."""
    try:
        tarih = str(vardiya['tarih'] or '')
        bas = _ts_parse(f"{tarih} {str(vardiya['baslangic_saati'] or '')[:5]}")
    except Exception:
        bas = None
    if bas is None:
        return None, None
    if (vardiya['durum'] or '') == 'kapali' and vardiya['bitis_saati']:
        bit = _ts_parse(f"{tarih} {str(vardiya['bitis_saati'])[:5]}")
        if bit and bit < bas:
            bit += timedelta(days=1)
    else:
        bit = datetime.now()
        if bit < bas:            # gelecek tarihli/hatalı vardiya — bar ters dönmesin
            bit = bas
    return bas, bit


def _durus_ts_hesapla(vardiya, baslangic_saati, sure_dk, anchor_ts=None):
    """Duruşun (baslangic_ts, bitis_ts) damgasını türetir.

    İKİ KAYNAK, İKİ KURAL:
      · Operatör SAAT yazdıysa  → başlangıç odur (vardiyanın gününe oturtulur;
        vardiya başlangıcından önceki saat ERTESİ gündür — gece vardiyası).
      · Saat YOKSA              → duruş girildiği ANDA bitmiştir kabul edilir:
        bitiş = anchor (kaydın created_at'i / şimdi), başlangıç = bitiş − süre.
        Kayıtların çoğunda saat boş (bkz. /api/sinyal_analiz notu) — bu kural
        olmasaydı o duruşlar çizelgede hiç görünmezdi.
    Vardiya penceresi çözülemezse (bozuk saat) (None, None) döner; kayıt yine
    yazılır, çizelgede 'zamanı belirsiz' listesine düşer."""
    try:
        sure = max(0, int(sure_dk or 0))
    except (TypeError, ValueError):
        sure = 0
    saat = str(baslangic_saati or '').strip()[:5]
    bas = None
    if len(saat) >= 4:
        try:
            v_bas = str(vardiya['baslangic_saati'] or '')[:5]
            bas = _ts_parse(f"{vardiya['tarih']} {saat}")
            if bas and v_bas and saat < v_bas:
                bas += timedelta(days=1)      # gece vardiyası: ertesi güne taşı
        except Exception:
            bas = None
    if bas is None:
        bit_anchor = _ts_parse(anchor_ts) or datetime.now()
        bas = bit_anchor - timedelta(minutes=sure)
    return _ts_metin(bas), _ts_metin(bas + timedelta(minutes=sure))
