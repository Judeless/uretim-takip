# -*- coding: utf-8 -*-
"""AS400 import (RPR/CFI/COP) gönderimleri."""
import os
import re
from datetime import date, datetime

from flask import g, jsonify, request, send_file

from forge.as400_ortak import (
    _AS400_DURDUR, _AS400_KILIT, _article_gecersiz_mi, _as400_import_modulu,
    _as400_oturum_hazirla, _as400_robot_calistir, _as400_teyit_import_modulu,
    _hata_kontrole_ayir, _import_canli, _import_program_kapali, _kapasite_reddi,
    _operator_eki_engeli)
from forge.cekirdek import KOK, app, get_db, panel_gerekli
from forge.is_emri import _is_emri_dus_router
from forge.oto_ayar import _oto_config


_GEC_ISLENEN_RE = re.compile(r'içinde işlenmedi \(RRN (\d+)\)')


def _gec_islenenleri_esitle(conn, gun=7):
    """Zaman aşımına düşen import satırlarını (log: '… işlenmedi (RRN n)') tablodaki SON
    durumlarıyla eşitler. Döner: güncellenen kayıt sayısı.

    NEDEN (2026-11-13): program kapalıyken yazılan satır tabloda bekliyor, program açılınca
    işleniyor — ama log 'hata' kalıyordu. Sonuç: (1) panel ve erken teyit aynı adedi
    yeniden önerip gönderiyor (mükerrer riski), (2) 'bizim gönderdiğimiz' toplamı eksik
    kaldığından frenler yanlış hesaplıyor (10.130.3546W: 11.11'in geç işlenen 22'si).
    İşlenmişse log 'ok' olur; reddedildiyse sebebi yazılır; hâlâ bekliyorsa dokunulmaz.
    Aday yoksa AS400'e HİÇ bağlanılmaz. Satır kimliği RRN + emir/kod + adetle doğrulanır."""
    adaylar = []
    for r in conn.execute(
            "SELECT id, yil, launch_no, article, adet, mesaj FROM as400_teyit_log "
            "WHERE sonuc='hata' AND mesaj LIKE '%içinde işlenmedi (RRN %' "
            "AND mesaj NOT LIKE 'Program SONRADAN REDDETT%' "
            "AND created_at >= datetime('now','localtime', ?)", (f'-{int(gun)} days',)).fetchall():
        m = _GEC_ISLENEN_RE.search(r['mesaj'] or '')
        if m:
            adaylar.append((dict(r), int(m.group(1))))
    if not adaylar:
        return 0
    guncellenen = 0
    for cfi_mi in (False, True):
        grup = [(r, rrn) for r, rrn in adaylar if (r['yil'] in ('CF', 'CO')) == cfi_mi]
        if not grup:
            continue
        try:
            mod = _as400_import_modulu() if cfi_mi else _as400_teyit_import_modulu()
            k, t = mod._ad(mod.KUTUPHANE, 'kütüphane'), mod._ad(mod.TABLO, 'tablo')
            cn = mod.baglan()
        except Exception as e:
            print(f'[GEC-ISLENEN] {"CFI" if cfi_mi else "teyit"} tablosuna bağlanılamadı: {e}')
            continue
        try:
            cur = cn.cursor()
            for r, rrn in grup:
                try:
                    if cfi_mi:
                        x = cur.execute(f"SELECT MGARCD, MGQTA, MGSTAT FROM {k}.{t} x WHERE RRN(x)=?",
                                        (rrn,)).fetchone()
                        ayni = bool(x) and (str(x[0] or '').strip().upper()
                                            == str(r['article'] or r['launch_no'] or '').strip().upper())
                    else:
                        x = cur.execute(f"SELECT J0RED2, J0RENU, J0QTRI, J0STAT FROM {k}.{t} x WHERE RRN(x)=?",
                                        (rrn,)).fetchone()
                        ayni = bool(x) and int(x[0] or 0) == int(r['yil'] or 0) and int(x[1] or 0) == int(r['launch_no'] or 0)
                    if not ayni or abs(float(x[-2] or 0) - float(r['adet'] or 0)) > 0.001:
                        continue            # satır silinmiş / RRN başka kayda geçmiş → elle bakılır
                    d = (mod.hareket_durum(rrn, k, t, cn=cn) if cfi_mi else mod.teyit_durum(rrn, k, t, cn=cn))
                except Exception as e:
                    print(f'[GEC-ISLENEN] RRN {rrn} okunamadı: {e}')
                    continue
                durum = d.get('durum')
                if durum not in ('islendi', 'uyarili', 'reddedildi'):
                    continue                # hâlâ bekliyor
                if durum == 'reddedildi':
                    yeni, sonuc = (f"Program SONRADAN REDDETTİ (RRN {rrn}): {d.get('not') or '?'} "
                                   f"· ilk deneme: {r['mesaj']}"), 'hata'
                else:
                    yeni = (f"GEÇ İŞLENDİ — program satırı sonradan işledi (RRN {rrn}"
                            + (f", hareket {d['hareket_no']}" if d.get('hareket_no') else '') + ')'
                            + (f" · UYARI: {d.get('not')}" if durum == 'uyarili' else '')
                            + f" · ilk deneme: {r['mesaj']}")
                    sonuc = 'ok'
                conn.execute("UPDATE as400_teyit_log SET sonuc=?, mesaj=? WHERE id=?", (sonuc, yeni, r['id']))
                try:
                    conn.execute("UPDATE as400_import_log SET sonuc=?, durum=?, mesaj=?, "
                                 "hareket_no=COALESCE(NULLIF(?,''), hareket_no) "
                                 "WHERE rrn=? AND sonuc='hata' AND causal " + ("<>'RPR'" if cfi_mi else "='RPR'"),
                                 (sonuc, durum, yeni, d.get('hareket_no') or '', rrn))
                except Exception:
                    pass
                conn.commit()
                guncellenen += 1
                print(f"[GEC-ISLENEN] log #{r['id']} {r['launch_no']} {r['adet']:g} ad → {durum} (RRN {rrn})")
        finally:
            try:
                cn.close()
            except Exception:
                pass
    return guncellenen


def _as400_cfi_bugun(article, causal='CFI'):
    """BUGÜN girilen CFI/COP hareket adetleri (bağımsız doğrulama kanalı).
    Döner: [adet, ...] — BMMAF0 MGCACD=causal, hareket tarihi = bugün."""
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import keyring, pyodbc
    import as400_config as _cfg
    bugun = date.today()
    cn = _cfg.baglan(timeout=20)   # kilit + şifresiz deneme yok (2026-09-15)
    try:
        # HARF DUYARLILIGI (2026-08-17): MGARCD=? karsilastirmasi harf duyarli.
        # '10.130.6206b' COP'u ERP'ye BASARIYLA girildi (ekranda 10.130.6206B
        # olarak duruyor) ama bu sorgu kucuk harfli kodu arayip bulamadi →
        # dogrulama 'False' dondu → satir 'hata' loglandi → panel COP'u hala
        # BEKLIYOR gosterdi. Kodun iki bicimini de sor (indeks korunur).
        rows = cn.cursor().execute(
            "SELECT MGQTA FROM tkc0301F.BMMAF0 WHERE MGCACD=? AND MGARCD IN (?, ?) "
            "AND MGDSSO=? AND MGDAAO=? AND MGDMMO=? AND MGDGGO=?",
            (causal, article, str(article).upper(),
             bugun.year // 100, bugun.year % 100, bugun.month, bugun.day)).fetchall()
        return [float(r[0] or 0) for r in rows]
    finally:
        cn.close()


# TK1 plastikte teyit AYNI DEPOYA gitmez: her urunun Warehouse cd ve
# Counterpart War.cd'si farkli (kullanici 2026-08-25). Kodlar referans kartinda
# tanimlanir (referans_listesi.depo_kodu / karsi_depo_kodu).
# BOSSA TEYIT VERILMEZ (kullanici karari): yanlis depoya stok yazmak, gec
# teyitten cok daha pahalidir ve fark edilmesi zordur.
CFI_VARSAYILAN_DEPO = ('01D', '01D')      # TK2 davranisi — cfi_gir.js varsayilani
CFI_DEPO_ZORUNLU_KAPSAM = {('TK1', 'plastik')}


def _cfi_depo_kodlari(conn, referans, tesis, bolum):
    """(warehouse, counterpart, hata_mesaji). Hata varsa satir GONDERILMEZ.

    KAPSAM EKSIKSE TAHMIN YOK (kullanici 2026-08-26 hata bildirimi): cagiran
    tesis/bolum gondermeyi unutunca kapsam ('', 'plastik') gibi cikiyor, zorunlu
    kapsamla eslesmiyor ve SESSIZCE TK2 varsayilanina (01D) dusuyordu. Tek bir
    eksik alan, ERP'ye yanlis depoya stok yazilmasina yetti. Artik eksik alan
    REFERANS KARTINDAN cozulur; birden cok zorunlu kapsamda gorunuyorsa satir
    GONDERILMEZ (yanlis depoya yazmaktansa gec teyit)."""
    kapsam = (str(tesis or '').upper(), str(bolum or ''))
    if kapsam not in CFI_DEPO_ZORUNLU_KAPSAM and not (kapsam[0] and kapsam[1]):
        try:
            adaylar = {
                (str(r['lok'] or '').upper(), str(r['bol'] or ''))
                for r in conn.execute(
                    "SELECT DISTINCT COALESCE(lokasyon,'TK2') lok, "
                    "       COALESCE(bolum,'kaynak') bol FROM referans_listesi "
                    "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ',''))",
                    (referans,)).fetchall()}
        except Exception as _e:
            print(f'[CFI-DEPO] kapsam cozulemedi: {_e}')
            adaylar = set()
        # Verilen alanlarla daralt (yalniz biri gelmis olabilir)
        if kapsam[0]:
            adaylar = {a for a in adaylar if a[0] == kapsam[0]}
        if kapsam[1]:
            adaylar = {a for a in adaylar if a[1] == kapsam[1]}
        zorunlu = sorted(adaylar & CFI_DEPO_ZORUNLU_KAPSAM)
        if len(zorunlu) == 1:
            kapsam = zorunlu[0]
        elif len(zorunlu) > 1:
            return None, None, (
                'Bu referans birden fazla tesis/bölümde tanımlı, hangi deponun '
                'kullanılacağı belirlenemedi — teyit gönderilmedi. '
                f'Adaylar: {", ".join(a[0] + "/" + a[1] for a in zorunlu)}')
    if kapsam not in CFI_DEPO_ZORUNLU_KAPSAM:
        return CFI_VARSAYILAN_DEPO[0], CFI_VARSAYILAN_DEPO[1], None
    r = conn.execute(
        "SELECT COALESCE(depo_kodu,'') d, COALESCE(karsi_depo_kodu,'') k "
        "FROM referans_listesi "
        "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
        "  AND COALESCE(bolum,'kaynak')=? AND COALESCE(lokasyon,'TK2')=? LIMIT 1",
        (referans, kapsam[1], kapsam[0])).fetchone()
    d = (r['d'] or '').strip() if r else ''
    k = (r['k'] or '').strip() if r else ''
    if not d:
        return None, None, ('Depo kodu tanımlı değil — Referanslar sayfasında bu referansın '
                            '"Warehouse cd" alanını doldurun (yanlış depoya stok yazılmasın diye '
                            'teyit gönderilmedi).')
    if not k:
        return None, None, ('Counterpart War.cd tanımlı değil — Referanslar sayfasında doldurun '
                            '(teyit gönderilmedi).')
    return d, k, None


def _gun_ref_gonderilen(conn, uretim_tarihi, referans):
    """Bu ÜRETİM GÜNÜ + referans için BİZİM başarıyla gönderdiğimiz toplam adet.
    COP (yil='CO') sayılmaz — hurda ayrı bir depo hareketidir, üretim teyidi değil."""
    # NOKTA DUYARSIZ (2026-09-14): '94.LTK.685' ile '94LTK.685' aynı iştir
    # (launch_esle.birlestirme_anahtari ile aynı kural).
    r = conn.execute(
        "SELECT COALESCE(SUM(CAST(adet AS REAL)),0) t FROM as400_teyit_log "
        "WHERE uretim_tarihi=? AND sonuc='ok' AND yil != 'CO' "
        "AND UPPER(REPLACE(REPLACE(referans,' ',''),'.',''))=UPPER(REPLACE(REPLACE(?,' ',''),'.',''))",
        (uretim_tarihi, referans)).fetchone()
    return float(r['t'] or 0) if r else 0.0


_GUN_URETIM_TTL_SN = 60


def _gun_ref_uretim(uretim_tarihi, referans, _onbellek={}):
    """O günün o referans için ÜRETİLEN toplamı (rework hariç).

    launch_esle.gun_uretimi ile AYNI kuralları kullanır (rework ayıklama, tesis/
    bölüm kapsamı) — burada ayrı bir SQL yazmak iki kuralın zamanla ayrışması
    demekti.

    ÖNBELLEK KISA ÖMÜRLÜ (2026-11-12). Eskiden gün başına SÜREÇ ÖMRÜ BOYUNCA bir kez
    okunuyordu: günün ilk teyidi (sabah) o anki üretimi önbelleğe koyuyor,
    üretim akşam 140'a çıksa da fren 10 görmeye devam ediyordu → ertesi gün kalan
    adetler 'ÜRETİMİ AŞIYOR ... teyidi TAMAMLANMIŞ' diye atlandı (10.130.5046W
    11-11: 10/140, 10.300.4682W: 15/211, 94.PBL.83/10: 0/151). Artık 60 sn: bir
    gönderim turunda tekrar tekrar okumaz, gün içinde artan üretimi de kaçırmaz."""
    _simdi = datetime.now().timestamp()
    _kayit = _onbellek.get(uretim_tarihi)
    if _kayit is None or _simdi - _kayit[0] > _GUN_URETIM_TTL_SN:
        for _eski in [k for k, v in _onbellek.items() if _simdi - v[0] > _GUN_URETIM_TTL_SN]:
            _onbellek.pop(_eski, None)
        try:
            import sys as _sys
            _d = os.path.join(KOK, 'as400')
            if _d not in _sys.path:
                _sys.path.insert(0, _d)
            import launch_esle as _le
            harita = {}
            for u in _le.gun_uretimi(uretim_tarihi):
                # TEYIT DISI SATIRLAR SAYILMAZ (2026-08-27): gun_uretimi artik
                # rework/tamir/punta kayitlarini SILMIYOR, bayrakliyor. Burada
                # elenmezlerse mutabakat onlari "teyit edilmemis uretim" sanip
                # ERP'ye fark gonderirdi — tam da onlemeye calistigimiz sey.
                if u.get('teyit_disi'):
                    continue
                _k = getattr(_le, 'birlestirme_anahtari', _le.kanonik)(u.get('referans'))
                harita[_k] = harita.get(_k, 0) + (u.get('adet') or 0)
        except Exception as e:
            print(f'[_gun_ref_uretim] okunamadi ({uretim_tarihi}): {e}')
            harita = None
        _onbellek[uretim_tarihi] = (_simdi, harita)
    harita = _onbellek[uretim_tarihi][1]
    if harita is None:
        return None            # okunamadı → çağıran ESKİ (katı) davranışa düşer
    try:
        import launch_esle as _le
        return harita.get(getattr(_le, 'birlestirme_anahtari', _le.kanonik)(referans), 0)
    except Exception:
        return None


def _teyit_import_gonder(yil, no, adet, bayrak, imp, zorla=False):
    """Launch teyidini COFLEFORGE.BPRCF0I ile verir. (sonuc, mesaj, ayrinti).

    EKRAN ROBOTUNUN YERİNE. Emir anahtarı: yüzyıl 20 + panelin yıl/launch numarası
    (XPRO90'daki Q0RED1/Q0RED2/Q0RENU ile birebir).
    LAUNCH ADEDİ FRENİ YOK (kullanıcı 2026-10-02: "launch adedinden fazla launch
    kapatma emri gönderebilmeliyim"). ERP fazla teyidi kabul ediyor (2026-09-22:
    297 kalanlı emre 500 adet J0STAT=1). Fazla stok riskine karşı fren LAUNCH'a
    değil ÜRETİME bağlı ve teyit_gonder'de zaten duruyor: günün üretimi, bizim
    gönderdiğimiz, ERP'deki teyit hareketleri (kesin/kısmi) ve kapasite."""
    try:
        _ti = _as400_teyit_import_modulu()
        r = _ti.teyit_yaz((20, int(yil), int(no)), adet, flsa=bayrak,
                          bekleme_sn=int(imp.get('bekleme_sn') or 60),
                          zorla=zorla, kalan_kontrol=False)
    except Exception as e:
        print(f'[TEYIT-IMPORT] {yil}-{no} {adet}: {e!r}')
        return 'hata', f'Teyit import hatası: {e!r}', {}
    d = r.get('durum')
    if r.get('ok'):
        mesaj = (f'Teyit tablodan verildi: {adet} adet ({bayrak}) · hareket '
                 f'{r.get("hareket_no") or "?"} · sıra {r.get("teyit_sira") or "?"}'
                 + (f' · UYARI: {r.get("not") or ""}' if str(r.get('j0stat')) == '3' else '')
                 + (f' · {r["anahtar"]}' if r.get('anahtar') else ''))
        return 'ok', mesaj, r
    if d == 'reddedildi':
        return 'hata', (f'Tablo REDDETTİ (J0STAT=2): {r.get("not") or "?"} '
                        f'— satır RRN {r.get("rrn")}'), r
    if d == 'mevcut':
        return 'hata', (f'Engellendi — {r.get("mesaj") or "aynı teyit kuyrukta ya da işlenmiş"} '
                        f'(RRN {r.get("rrn")}) — ikinci satır YAZILMADI; program işleyince ERP\'ye '
                        f'geçer, sonra kalan adet önerilir'), r
    if d == 'zaman_asimi':
        return 'hata', (f'Teyit {imp.get("bekleme_sn") or 60} sn içinde işlenmedi '
                        f'(RRN {r.get("rrn")}) — satır tabloda duruyor, program çalışıyor mu?'), r
    return 'hata', f'Teyit import: {r.get("not") or d}', r

def _import_log_yaz(conn, causal, article, referans, adet, wh, cp, u_tarih, sonuc, mesaj, r, olusturan):
    """Import ile yazılan hareketi as400_import_log'a işler (kullanıcı 2026-09-09:
    İtalya'ya "bunlara teyit verdik, kontrol eder misiniz" listesi için).
    Başarısız denemeler de yazılır (sonuc='hata') — listede ayrı bölümde çıkar."""
    r = r or {}
    try:
        _imp = (_oto_config().get('cfi_import') or {})
        try:
            _db_ku = _imp.get('kullanici') or _as400_import_modulu().KULLANICI
        except Exception:
            _db_ku = _imp.get('kullanici') or 'COFLEFORGE'
        conn.execute(
            "INSERT INTO as400_import_log (uretim_tarihi, causal, article, referans, adet, wh, cp, kutuphane, "
            "hareket_no, anahtar, rrn, durum, sonuc, mesaj, olusturan, db_kullanici) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (u_tarih or '', causal, article, referans or '', float(adet), wh or '', cp or '',
             _imp.get('kutuphane') or 'COFLEFORGE',
             r.get('hareket_no') or '', r.get('anahtar') or '', r.get('rrn'), r.get('durum') or '',
             sonuc, mesaj or '', olusturan or '', _db_ku))
        conn.commit()
    except Exception as e:
        print(f'[CFI-IMPORT] import_log yazılamadı: {e}')


def _import_gonderimleri(conn, tarih='', gun=0, sadece_bildirilmemis=False):
    """İtalya kontrol listesi satırları. tarih: yazım günü (created_at); gun: son N gün."""
    kosul, parm = [], []
    if tarih:
        kosul.append("substr(created_at,1,10)=?"); parm.append(tarih)
    elif gun:
        kosul.append("substr(created_at,1,10) >= date('now','localtime',?)"); parm.append(f'-{int(gun) - 1} days')
    if sadece_bildirilmemis:
        kosul.append("COALESCE(bildirildi,0)=0")
    sql = "SELECT * FROM as400_import_log" + (" WHERE " + " AND ".join(kosul) if kosul else "") + " ORDER BY id"
    return [dict(r) for r in conn.execute(sql, parm).fetchall()]


def _import_mail_metni(satirlar, etiket):
    """İtalya IT'ye (Simone) İngilizce kontrol maili — panel 'kopyala' düğmesi."""
    ok = [s for s in satirlar if s.get('sonuc') == 'ok']
    hata = [s for s in satirlar if s.get('sonuc') != 'ok']
    def _adet(v):
        try:
            f = float(v); return str(int(f)) if f == int(f) else f'{f:g}'
        except (TypeError, ValueError):
            return str(v)
    L = ['Dear Simone,', '',
         f'Cofle Forge posted the following {"/".join(sorted({s["causal"] for s in ok}) or ["CFI"])} movements through '
         f'COFLEFORGE.BMMAF0I {etiket}. Could you check on your side that they are correct?', '',
         '#  | Time  | Causal | Article | Qty | Movement | MGSTE2 key']
    for i, s in enumerate(ok, 1):
        L.append(f'{i} | {(s.get("created_at") or "")[11:16]} | {s.get("causal")} | {s.get("article")} | {_adet(s.get("adet"))} | '
                 f'{s.get("hareket_no") or "?"} | {s.get("anahtar") or "-"}')
    toplam = sum(float(s.get('adet') or 0) for s in ok)
    L += ['', f'Total: {len(ok)} movements, {_adet(toplam)} pieces.']
    if hata:
        # İç mesaj Türkçe; İtalya'ya durum İngilizce, MGNOTE köşeli parantezden alınır.
        def _neden(s):
            d = s.get('durum') or ''
            m = re.search(r'\[[^\]]+\]', s.get('mesaj') or '')
            note = m.group(0) if m else ''
            if d == 'reddedildi':
                return f'rejected by the import program (MGSTAT 2) {note}'.strip()
            if d == 'islendi':
                return 'processed by the program (MGSTAT 1) but not found in BMMAF0 on our check'
            if d == 'zaman_asimi':
                return f'not processed by the program in time (row still in BMMAF0I, RRN {s.get("rrn")})'
            if d == 'mevcut':
                return 'duplicate row already waiting in BMMAF0I, not written again'
            return d or 'error on our side before the INSERT'
        L += ['', f'{len(hata)} row(s) were NOT posted successfully (handled on our side, please ignore unless you see them):']
        for s in hata:
            L.append(f'- {(s.get("created_at") or "")[11:16]} {s.get("causal")} {s.get("article")} x {_adet(s.get("adet"))}: {_neden(s)}')
    L += ['', 'Best regards,', 'Emre']
    return '\n'.join(L)


@app.route('/api/as400/import_gonderimler', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_import_gonderimler():
    """Import ile yazılan hareketler (İtalya kontrol listesi). ?tarih=YYYY-MM-DD
    (varsayılan bugün) | ?gun=N ; &bildirilmemis=1 yalnız henüz bildirilmeyenler."""
    tarih = (request.args.get('tarih') or '').strip()
    try:
        gun = int(request.args.get('gun') or 0)
    except (TypeError, ValueError):
        gun = 0
    if not tarih and not gun:
        tarih = date.today().isoformat()
    sb = request.args.get('bildirilmemis') in ('1', 'true')
    satirlar = _import_gonderimleri(get_db(), tarih, gun, sb)
    etiket = (f'on {datetime.strptime(tarih, "%Y-%m-%d").strftime("%d/%m/%Y")}' if tarih else f'in the last {gun} days')
    ok = [s for s in satirlar if s['sonuc'] == 'ok']
    return jsonify({'tarih': tarih, 'gun': gun, 'satirlar': satirlar,
                    'ozet': {'toplam': len(satirlar), 'ok': len(ok), 'hata': len(satirlar) - len(ok),
                             'adet': sum(float(s['adet'] or 0) for s in ok),
                             'bildirilmemis': sum(1 for s in satirlar if not s.get('bildirildi'))},
                    'mail_metni': _import_mail_metni(satirlar, etiket)})


@app.route('/api/as400/import_bildirildi', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_import_bildirildi():
    """Listeyi İtalya'ya gönderdim işareti. Body: {ids:[...]}."""
    d = request.get_json(silent=True) or {}
    ids = [int(i) for i in (d.get('ids') or []) if str(i).isdigit()]
    if not ids:
        return jsonify({'hata': 'ids zorunlu'}), 400
    conn = get_db()
    conn.execute(f"UPDATE as400_import_log SET bildirildi=1 WHERE id IN ({','.join('?' * len(ids))})", ids)
    conn.commit()
    return jsonify({'basarili': True, 'adet': len(ids)})


@app.route('/api/as400/import_gonderimler_excel', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_import_gonderimler_excel():
    """Aynı liste Excel olarak (mail eki)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    import io
    tarih = (request.args.get('tarih') or '').strip()
    try:
        gun = int(request.args.get('gun') or 0)
    except (TypeError, ValueError):
        gun = 0
    if not tarih and not gun:
        tarih = date.today().isoformat()
    satirlar = _import_gonderimleri(get_db(), tarih, gun, request.args.get('bildirilmemis') in ('1', 'true'))
    wb = Workbook(); ws = wb.active; ws.title = 'Import movements'
    basliklar = ['Posted at', 'Production day', 'Causal', 'Article', 'Qty', 'Warehouse', 'Counterpart',
                 'Movement', 'MGSTE2 key', 'RRN', 'Status', 'Result', 'Note', 'By', 'AS400 user']
    ws.append(basliklar)
    _bf, _bd = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='6D28D9')
    for h in ws[1]:
        h.font, h.fill = _bf, _bd
        h.alignment = Alignment(horizontal='center', vertical='center')
    for s in satirlar:
        ws.append([s.get('created_at'), s.get('uretim_tarihi'), s.get('causal'), s.get('article'), s.get('adet'),
                   s.get('wh'), s.get('cp'), s.get('hareket_no'), s.get('anahtar'), s.get('rrn'), s.get('durum'),
                   s.get('sonuc'), s.get('mesaj'), s.get('olusturan'), s.get('db_kullanici')])
    for i, _b in enumerate(basliklar, start=1):
        en = max([len(str(_b))] + [len(str(c.value or '')) for c in ws[chr(64 + i)]][:500])
        ws.column_dimensions[chr(64 + i)].width = min(max(en + 3, 10), 48)
    ws.freeze_panes = 'A2'
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    ad = f'cofle_forge_import_{tarih or ("son" + str(gun) + "gun")}.xlsx'
    return send_file(buf, as_attachment=True, download_name=ad,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def _cfi_import_gonder(article, adet, causal, wh, cp, u_tarih, referans, imp, zorla=False):
    """Depo hareketini COFLEFORGE.BMMAF0I üzerinden yazar. (sonuc, mesaj, ayrinti).

    EKRAN ROBOTUNUN YERİNE (IT staging tablosu). Doğrulama = programın MGSTAT='1'
    + hareket numarası; dogrulama_bmmaf0 açıksa ayrıca bugünkü hareketlerde adet
    aranır (canlıda). Zaman aşımında satır tabloda DURUR — mesaj RRN verir,
    panelden "son satırlar" ile takip edilir; tekrar gönderim mükerrer freni
    (aynı kod/causal/adet/tarih) sayesinde ikinci satır AÇMAZ."""
    # MGSTE2 anahtarı MODÜLDE üretilir (alan 15 karakter — kod sığmaz);
    # mükerrer freni bileşik alanlara (kod/causal/adet/tarih) bakar.
    try:
        _ai = _as400_import_modulu()
        r = _ai.hareket_yaz(article, adet, causal=causal, wh=wh, cp=cp,
                            uretim_tarihi=(u_tarih if imp.get('tarih_gonder') else None),
                            referans=None, kutuphane=imp.get('kutuphane') or 'COFLEFORGE',
                            tablo=imp.get('tablo') or 'BMMAF0I',
                            bekleme_sn=int(imp.get('bekleme_sn') or 60), zorla=zorla,
                            kullanici=imp.get('kullanici') or None)
    except Exception as e:
        print(f'[CFI-IMPORT] {causal} {article} {adet}: {e!r}')
        return 'hata', f'Import hatası: {e!r}', {}
    etiket = '♻ Hurda COP' if causal == 'COP' else 'CFI'
    if r.get('ok'):
        mesaj = (f'{etiket} import: {article} → {adet} adet · hareket {r.get("hareket_no") or "?"} '
                 f'(COFLEFORGE{" · zaten işlenmişti" if r.get("durum") == "mevcut" else ""}'
                 f'{" · " + r["anahtar"] if r.get("anahtar") else ""})')
        if imp.get('dogrulama_bmmaf0'):
            try:
                dogru = any(abs(q - float(adet)) < 0.001 for q in _as400_cfi_bugun(article, causal=causal))
            except Exception:
                dogru = None
            if dogru is False:
                return 'hata', f'Import işlendi ama bugünkü {causal} hareketlerinde {adet} bulunamadı — elle kontrol edin', r
        return 'ok', mesaj, r
    d = r.get('durum')
    if d == 'reddedildi':
        return 'hata', (f'Import reddedildi (MGSTAT=2): {r.get("not") or "?"} — satır RRN {r.get("rrn")}'
                        + (' · aynı satır bugün zaten reddedilmişti, YENİDEN YAZILMADI' if r.get('tekrar_yazilmadi') else '')), r
    if d == 'mevcut':
        return 'hata', (f'Engellendi — {r.get("mesaj") or "aynı satır kuyrukta bekliyor"} (RRN {r.get("rrn")}) '
                        f'— program işlemedi, ikinci satır yazılmadı; işlenince kalan adet önerilir'), r
    if d == 'zaman_asimi':
        return 'hata', f'Import {imp.get("bekleme_sn") or 60} sn içinde işlenmedi (RRN {r.get("rrn")}) — program çalışıyor mu? Satır tabloda duruyor', r
    return 'hata', f'Import: {r.get("not") or d}', r


def _gun_uretim_toplami(referans, u_tarih, tesis=None):
    """Günün üretim toplamı — panelin 'ÜRETİLEN' sütunuyla AYNI hesap
    (launch_esle.gun_uretimi + op kuralı + aynı iş birleştirme). Bulunamazsa
    None: frenler eski (sıkı) davranışa düşer."""
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
        satirlar, _ = _le.op_kurali_uygula(_le.gun_uretimi(u_tarih))
        satirlar = _le.ayni_isi_birlestir(satirlar)
        _anah = getattr(_le, 'birlestirme_anahtari', _le.kanonik)   # nokta duyarsiz (2026-09-10)
        k = _anah(referans)
        top, var = 0.0, False
        for r in satirlar:
            if _anah(r.get('referans')) != k:
                continue
            if r.get('teyit_disi'):
                continue            # rework/test cihazı vb. teyit dışı — üretim sayılmaz
            if tesis and str(r.get('tesis') or '').strip().upper() != str(tesis).strip().upper():
                continue
            top += float(r.get('adet') or 0)
            var = True
        return top if var else None
    except Exception as e:
        print(f'[CFI] gün üretimi okunamadı ({referans} {u_tarih}): {e}')
        return None


def _cfi_gonder_calistir(conn, satirlar, kullanici, zorla=False, sonuc_kanal=None):
    """CFI depo girişi satırlarını robotla işler — endpoint VE 17:10 oto koşusu
    ortak çekirdeği. ÇAĞIRAN _AS400_KILIT'i tutuyor olmalı. Döner: sonuclar.
    Kullanıcı akışı (2026-07-20): Warehouse=01D, Causal=CFI, Counterpart=01D,
    kod + adet + Enter. Mükerrer koruması: (1) as400_teyit_log (yil='CF'),
    (2) BMMAF0 RPR+CFI hareketleri (_zaten_teyitli). Doğrulama: bugünkü CFI
    hareketlerinde adet birebir aranır.
    sonuc_kanal: bkz. _teyit_gonder_calistir (canlı ilerleme kanalı)."""
    sonuclar = sonuc_kanal if sonuc_kanal is not None else []
    _bas = len(sonuclar)
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import launch_esle as _le
    if _import_canli('cfi_import', 'CFI'):
        _kapali = _import_program_kapali()          # bkz. _teyit_gonder_calistir (2026-11-13)
        if _kapali:
            for s in satirlar:
                sonuclar.append({'referans': str(s.get('referans') or '').strip(),
                                 'article': str(s.get('article') or '').strip(), 'adet': s.get('adet'),
                                 'uretim_tarihi': str(s.get('uretim_tarihi') or ''),
                                 'sonuc': 'atlandi', 'mesaj': _kapali})
            return sonuclar
        try:
            _gec_islenenleri_esitle(conn)
        except Exception as e:
            print(f'[CFI] geç işlenen eşitleme atlandı: {e}')
    # Session B ön kontrolü — ölü oturumda her satır tek tek hata verirdi.
    # CFI import tablosundan gidiyorsa ekran kullanılmaz → sign-on YOK (2026-10-12).
    if not _import_canli('cfi_import', 'CFI'):
        _od, _om = _as400_oturum_hazirla()
        if _od == 'OK':
            print(f'[CFI] {_om}')
        elif _od is None:
            print(f'[CFI] oturum ön kontrolü: {_om}')
    for idx, s in enumerate(satirlar):
        if _AS400_DURDUR.is_set():
            for kalan in satirlar[idx:]:
                sonuclar.append({'referans': str(kalan.get('referans') or '').strip(),
                                 'article': str(kalan.get('article') or '').strip(),
                                 'adet': kalan.get('adet'), 'sonuc': 'atlandi',
                                 'mesaj': 'Kullanıcı durdurdu'})
            break
        referans = str(s.get('referans') or '').strip()
        # ERP kodu BÜYÜK HARF (2026-10-14): Forge referansı '10.300.6680b' gibi küçük harfle
        # açılmış olabilir — AS400 programı '01-Item code error' ile reddediyordu
        article = (str(s.get('article') or '').strip() or referans).upper()
        u_tarih = str(s.get('uretim_tarihi') or '').strip()
        try:
            adet = int(s.get('adet') or 0)
        except (TypeError, ValueError):
            adet = 0
        kayit = {'referans': referans, 'article': article, 'adet': adet, 'uretim_tarihi': u_tarih}
        if not (article and 0 < adet <= 99999 and u_tarih):
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': 'Geçersiz satır parametresi'})
            continue
        _engel = _operator_eki_engeli(referans, article)
        if _engel:
            sonuclar.append({**kayit, 'sonuc': 'atlandi', 'mesaj': _engel})
            continue
        # Mükerrer 1: kendi log'umuz (CFI kayıtları yil='CF', launch_no=article).
        # ADET DAHİL (2026-08-06) — bkz. launch tarafındaki aynı düzeltme: aynı gün
        # aynı referansı iki operatör üretince kalan adet gönderilemiyordu.
        # GÜN ÜRETİMİ (2026-09-09, 94.PZ.01 olayı): frenler gönderilen ADEDE değil
        # günün ÜRETİMİNE göre karar vermeli. 30 üretimin 15'i sabah gitmişti;
        # kalan 15 gönderilince (a) kendi log'umuzda 15 vardı → "zaten gönderilmiş",
        # (b) ERP'de aynı gün 15 vardı → 'kesin' sayıldı → satır ATLANDI. Oysa
        # 15+15=30 üretimi aşmıyor. Üretim toplamı bilinemiyorsa eski (sıkı) yol.
        uretim_toplam = _gun_uretim_toplami(referans, u_tarih, s.get('tesis'))
        var = conn.execute(
            "SELECT id, adet FROM as400_teyit_log WHERE uretim_tarihi=? AND yil='CF' AND launch_no=? "
            "AND sonuc='ok' AND CAST(adet AS INTEGER)=?",
            (u_tarih, article, int(adet))).fetchone()
        if var and not zorla:
            gonderilen = float(conn.execute(
                "SELECT COALESCE(SUM(adet),0) FROM as400_teyit_log WHERE uretim_tarihi=? AND yil='CF' "
                "AND launch_no=? AND sonuc='ok'", (u_tarih, article)).fetchone()[0] or 0)
            if uretim_toplam and gonderilen + adet <= uretim_toplam + 0.5:
                pass        # parçalı üretim: gönderilen + bu = üretimi aşmıyor → mükerrer değil
            else:
                sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                 'mesaj': f'Bu koda bu gün için {int(adet)} adet CFI ZATEN gönderilmiş '
                                          f'(log #{var["id"]}); gönderilen toplam {gonderilen:g}'
                                          + (f', gün üretimi {uretim_toplam:g}' if uretim_toplam else '')
                                          + ' — tekrar gönderilirse ERP\'ye FAZLA stok girer. '
                                            'Gerçekten gerekiyorsa "zorla" ile gönderin.'})
                continue
        # Mükerrer 1b — LAUNCH GÖNDERİMLERİ DE SAYILIR (2026-08-21, 94.LTK.215).
        # Yukarıdaki kontrol yalnız yil='CF' satırlarına bakar; launch tarafındaki
        # eş kontrol de CFI'yı dışlıyordu → aynı üretim bir kez launch'tan, bir kez
        # CFI'dan teyit edilebiliyordu. İki yol artık birbirinin log'unu görüyor.
        if not zorla:
            var1b = conn.execute(
                "SELECT id, yil, launch_no, adet FROM as400_teyit_log "
                "WHERE uretim_tarihi=? AND sonuc='ok' AND yil NOT IN ('CF','CO') "
                "AND UPPER(REPLACE(referans,' ',''))=UPPER(REPLACE(?,' ','')) LIMIT 1",
                (u_tarih, referans)).fetchone()
            if var1b:
                sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                 'mesaj': f'Bu üretim günü ({u_tarih}) için bu referansa LAUNCH '
                                          f'teyidi zaten verilmiş: {var1b["yil"]}-{var1b["launch_no"]}, '
                                          f'{var1b["adet"]} adet (log #{var1b["id"]}). Aynı üretim hem '
                                          f'launch hem CFI ile teyit edilmemeli — gerçekten gerekiyorsa '
                                          f'"zorla" ile gönderin.'})
                continue
        # Mükerrer 2: ERP hareketleri (RPR+CFI) — HEM article HEM üretim referansı
        # (2026-07-21 4082W dersi: launch teyidi gerçek article'a, CFI adayı çıplak
        # koda bakıyordu → aynı üretim iki kez gitti). Aynı-gün + geçmiş-açıklama kurallı.
        try:
            hrk_map = _le.teyit_hareketleri([article, referans])
            hrk = list(hrk_map.get(_le.kanonik(article), []))
            if _le.kanonik(referans) != _le.kanonik(article):
                hrk += hrk_map.get(_le.kanonik(referans), [])
            # ERP kanıtı GÜNÜN ÜRETİMİYLE karşılaştırılır (gönderilen parçayla değil):
            # aynı günkü 15'lik hareket, 15 gönderirken 'kesin' görünüyordu.
            _kiyas = max(uretim_toplam, adet) if uretim_toplam else adet
            zt, ilgili = _le._zaten_teyitli(hrk, u_tarih, _kiyas,
                                            _le.ref_uretim_gecmisi(referans, u_tarih))
        except Exception:
            zt, ilgili = None, []
        if zt == 'kesin' and not zorla:
            h0 = ilgili[0] if ilgili else {}
            sonuclar.append({**kayit, 'sonuc': 'atlandi',
                             'mesaj': f"ERP'de karşılığı var: {h0.get('tarih','')} {h0.get('adet',0):g} adet ({h0.get('tur','')})"
                                      + (f" — gün üretimi {uretim_toplam:g} zaten teyitli" if uretim_toplam else '')})
            continue
        if zt == 'kismi' and uretim_toplam and not zorla:
            # Günün bir kısmı ERP'de teyitli: yalnız KALAN kadar gönderilebilir.
            teyitli = sum(float(h.get('adet') or 0) for h in ilgili)
            kalan = max(0.0, uretim_toplam - teyitli)
            if adet > kalan + 0.5:
                sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                 'mesaj': f"ERP'de bu gün için zaten {teyitli:g} adet teyitli (gün üretimi "
                                          f"{uretim_toplam:g}); kalan {kalan:g}, istenen {adet} — fazla teyit olur. "
                                          f"Kalan adedi gönderin ya da \"zorla\" ile onaylayın."})
                continue
        # Mükerrer 3: KAPASİTE (2026-07-30) — CFI de depoya stok yazar, aynı fren
        if not zorla:
            kap = _kapasite_reddi(conn, referans, u_tarih, adet)
            if kap:
                sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': kap})
                continue
        # KOD DOĞRULAMA (2026-07-30): article ERP master'ında yoksa robota GÖNDERME.
        # '10.300.1992A.OP.1' vakası: operatör kod alanına operasyon bilgisi yazmış;
        # robot ekrana yazamayınca alan taştı ve AYNI KOŞUDAKİ DİĞER satırlar da
        # gönderilemedi. Tek bozuk kod tüm kuyruğu durduruyordu.
        # ZORLA = kullanıcının açık onayı → master kontrolü ATLANIR (2026-08-17).
        # Gerekçe: bu kontrol ERP master'ını okuyamadığında/kod harf farkıyla
        # bulunamadığında MEŞRU teyidi de reddediyordu ('10.130.6202b' vakası).
        # Kod artık ekranı KİLİTLEMİYOR (cfi_gir iptalinde ana menüye dönüyor),
        # yani zorlamanın bedeli tek satırın hatası — kuyruk durmuyor.
        gecersiz = None if zorla else _article_gecersiz_mi(article)
        if gecersiz:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': gecersiz})
            continue
        # DEPO KODLARI — TK1 plastikte referanstan gelir, eksikse SATIR ATLANIR.
        # 'zorla' bunu ATLAMAZ: eksik depo kodu bir kod-eşleşme şüphesi değil,
        # bilginin HİÇ olmamasıdır; zorlamak yanlış depoya yazmak demektir.
        _wh, _cp, _depo_hata = _cfi_depo_kodlari(
            conn, referans, s.get('tesis'), s.get('bolum'))
        if _depo_hata:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': _depo_hata})
            continue
        _imp = (_oto_config().get('cfi_import') or {})
        if _imp.get('etkin') and not _imp.get('canli_onay'):
            print('[CFI-IMPORT] etkin ama canli_onay yok — IT programı test veritabanında; robot yolu kullanılıyor')
        if _imp.get('etkin') and _imp.get('canli_onay') and 'CFI' in (_imp.get('causals') or ['CFI']):
            sonuc, mesaj, _r = _cfi_import_gonder(article, adet, 'CFI', _wh, _cp, u_tarih, referans, _imp, zorla)
            if sonuc == 'ok':
                mesaj += _is_emri_dus_router(conn, referans, adet, article)
            conn.execute(
                "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, olusturan) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (u_tarih, 'CF', article, referans, article, adet, 'CFI-IMP', sonuc, mesaj, kullanici))
            conn.commit()
            _import_log_yaz(conn, 'CFI', article, referans, adet, _wh, _cp, u_tarih, sonuc, mesaj, _r, kullanici)
            sonuclar.append({**kayit, 'sonuc': sonuc, 'mesaj': mesaj})
            continue
        _robot_arg = [article, adet, 'CFI', f'WH={_wh}', f'CP={_cp}']
        cikti, robot_hata = _as400_robot_calistir('cfi_gir.js', _robot_arg, 120)
        if robot_hata:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': robot_hata})
            continue
        robot_ok = 'SONUC=OK' in cikti
        # Bağımsız doğrulama: bugünkü CFI hareketlerinde adet birebir var mı
        try:
            dogru = any(abs(q - adet) < 0.001 for q in _as400_cfi_bugun(article))
        except Exception:
            dogru = None   # okunamadı — yalnız robot çıktısına güven
        dogrulandi = robot_ok and (dogru is not False)
        son_satirlar = ' | '.join(l for l in cikti.splitlines() if l.strip())[-400:]
        sonuc = 'ok' if dogrulandi else 'hata'
        if dogrulandi:
            mesaj = f'CFI girildi: {article} → {adet} adet' + ('' if dogru else ' (hareket sorgusu doğrulanamadı, robot OK)')
            mesaj += _is_emri_dus_router(conn, referans, adet, article)
            # COP (hurda) ayrı fazda EN SONA girilir (bkz. /api/as400/cop_gonder)
        elif robot_ok:
            mesaj = f'Robot OK ama bugünkü CFI hareketlerinde {adet} bulunamadı — elle kontrol edin'
        else:
            mesaj = (f'Robot iptal: {son_satirlar}' if son_satirlar
                     else 'Robot iptal — çıktı yok (robot ekrana hiç ulaşamadı)')
        conn.execute(
            "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, olusturan) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (u_tarih, 'CF', article, referans, article, adet, 'CFI', sonuc, mesaj, kullanici))
        conn.commit()
        sonuclar.append({**kayit, 'sonuc': sonuc, 'mesaj': mesaj})
    _hata_kontrole_ayir(conn, satirlar, sonuclar, _bas, kullanici)
    return sonuclar


@app.route('/api/as400/cfi_gonder', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_cfi_gonder():
    """Launch'sız üretim için CFI depo girişi (Session B robotu, 07>01>F1 ekranı).
    Body: {satirlar: [{referans, article?, adet, uretim_tarihi}], zorla}
    Çekirdek _cfi_gonder_calistir'da (17:10 oto koşusuyla ORTAK)."""
    data = request.get_json(silent=True) or {}
    satirlar = data.get('satirlar') or []
    zorla = bool(data.get('zorla'))
    if not satirlar:
        return jsonify({'hata': 'satirlar zorunlu'}), 400
    if len(satirlar) > 60:
        return jsonify({'hata': 'Tek seferde en fazla 60 satır'}), 400
    if not _AS400_KILIT.acquire(blocking=False):
        return jsonify({'hata': 'Devam eden bir AS400 gönderimi var — bitmesini bekleyin'}), 409
    try:
        _AS400_DURDUR.clear()
        sonuclar = _cfi_gonder_calistir(get_db(), satirlar, g.panel_ku['kullanici_adi'], zorla)
        ozet = {k: sum(1 for r in sonuclar if r['sonuc'] == k) for k in ('ok', 'hata', 'atlandi')}
        return jsonify({'ozet': ozet, 'sonuclar': sonuclar, 'durduruldu': _AS400_DURDUR.is_set()})
    finally:
        _AS400_DURDUR.clear()
        _AS400_KILIT.release()


# ── AS400 PLANLAMA (kaynak MRP yardımcısı, kullanıcı 2026-07-23 akışı öğretti) ──
# Manuel akış: 07>10>01 stok → sipariş yoksa üst kodlar (implosion) → üst siparişleri
# → üretilecekse alt parça stok kontrolü → launch. Dosyalar (keşif 2026-07-23,
# çapalarla doğrulandı): STOK=TKC0300F.BSMAF0 (partita nedeniyle DAİMA GROUP BY);
# SİPARİŞ=TKC0301F.BORDF1 (açık: OCDOSO<>'C' AND OCQTOR>OCQTCO; PR/BFABF0 KULLANMA —
# operasyon süreli MRP önerileri); BOM=TKC0301F.BSPEF2 (Y2ARTI üst, Y2RICD alt,
# Y2IVQT birim miktar — Y2QTA hep 0, kullanma). CHAR(21) alanlar boşluk dolgulu →
# eşitlik parametreyle (DB2 blank-pad), TRIM yalnız SELECT'te.

def _plan_stoklar(cn, articles):
    """{artikel: {'depolar': {depo: {...}}, 'kullanilabilir': 01D+CF2+MK2+MT2 stok toplamı}}"""
    if not articles:
        return {}
    yer = ','.join('?' * len(articles))
    sonuc = {}
    for r in cn.cursor().execute(
            f"SELECT TRIM(S0ARTI), TRIM(S0MGCD), SUM(S0GIAD), SUM(S0IMPP)+SUM(S0IMPC), "
            f"SUM(S0ORDF)+SUM(S0ORDP) FROM TKC0300F.BSMAF0 "
            f"WHERE S0SOCI='01' AND S0ARTI IN ({yer}) GROUP BY TRIM(S0ARTI), TRIM(S0MGCD)",
            list(articles)):
        art, depo = r[0], r[1]
        stok, engaged, ordered = float(r[2] or 0), float(r[3] or 0), float(r[4] or 0)
        if not (stok or engaged or ordered):
            continue
        a = sonuc.setdefault(art, {'depolar': {}, 'kullanilabilir': 0.0, 'toplam_stok': 0.0})
        a['depolar'][depo] = {'stok': stok, 'engaged': engaged, 'ordered': ordered,
                              'avail': stok - engaged + ordered}
        a['toplam_stok'] += stok
        if depo in ('01D', 'CF2', 'MK2', 'MT2'):
            a['kullanilabilir'] += stok
    return sonuc


def _plan_siparisler(cn, articles):
    """{artikel: {'acik_toplam': N, 'satirlar': [{siparis, musteri, adet, acik, teslim}]}}"""
    if not articles:
        return {}
    yer = ','.join('?' * len(articles))
    sonuc = {}
    for r in cn.cursor().execute(
            f"SELECT TRIM(d.OCARCD), d.OCRED2, d.OCRENU, TRIM(a.ABRGSC), "
            f"d.OCQTOR, d.OCQTCO, d.OCCCD2, d.OCCCD3, d.OCCCD4 "
            f"FROM TKC0301F.BORDF1 d LEFT JOIN TKC0301F.BANAF0 a ON a.ABCFCD=d.OCCFCD "
            f"WHERE d.OCARCD IN ({yer}) AND d.OCDOSO<>'C' AND d.OCQTOR>d.OCQTCO "
            f"ORDER BY d.OCCCD2, d.OCCCD3, d.OCCCD4",
            list(articles)):
        art = r[0]
        acik = float(r[4] or 0) - float(r[5] or 0)
        s = sonuc.setdefault(art, {'acik_toplam': 0.0, 'satirlar': []})
        s['acik_toplam'] += acik
        if len(s['satirlar']) < 10:
            # EBCDIC(1026)→ODBC çevirisinde Türkçe harfler bozuk gelir: "=Ü £=Ö $=İ §=Ş
            musteri = str(r[3] or '').strip().translate(str.maketrans('"£$§', 'ÜÖİŞ'))
            s['satirlar'].append({
                'siparis': f'{int(r[1])}-{int(r[2])}',
                'musteri': musteri,
                'acik': acik,
                'teslim': f'20{int(r[6] or 0):02d}-{int(r[7] or 0):02d}-{int(r[8] or 0):02d}',
            })
    return sonuc


def _cop_gonder_calistir(conn, satirlar, kullanici, zorla=False, sonuc_kanal=None):
    """HURDA (COP) girişi satırlarını robotla işler — endpoint VE 17:10 oto koşusu
    ortak çekirdeği. ÇAĞIRAN _AS400_KILIT'i tutuyor olmalı. Döner: sonuclar.
    COP'lar EN SON faz (kullanıcı 2026-07-23: launch/CFI fazlarına ARAYA GİRMESİN;
    robot Rientro↔07>01 mekik dokuyordu). Tüm hurdalar ardışık girilir: B,
    07>01>F1 ekranında kalır (alanlar kalıcı — hızlı).
    sonuc_kanal: bkz. _teyit_gonder_calistir (canlı ilerleme kanalı)."""
    sonuclar = sonuc_kanal if sonuc_kanal is not None else []
    if _import_canli('cfi_import', 'COP'):
        _kapali = _import_program_kapali()          # bkz. _teyit_gonder_calistir (2026-11-13)
        if _kapali:
            for s in satirlar:
                sonuclar.append({'referans': str(s.get('referans') or '').strip(),
                                 'article': str(s.get('article') or '').strip(), 'adet': s.get('adet'),
                                 'uretim_tarihi': str(s.get('uretim_tarihi') or ''), 'bayrak': 'COP',
                                 'sonuc': 'atlandi', 'mesaj': _kapali})
            return sonuclar
    for idx, s in enumerate(satirlar):
        if _AS400_DURDUR.is_set():
            for kalan in satirlar[idx:]:
                sonuclar.append({'referans': str(kalan.get('referans') or '').strip(),
                                 'article': str(kalan.get('article') or '').strip(),
                                 'adet': kalan.get('adet'), 'bayrak': 'COP',
                                 'sonuc': 'atlandi', 'mesaj': 'Kullanıcı durdurdu'})
            break
        referans = str(s.get('referans') or '').strip()
        article = (str(s.get('article') or '').strip() or referans)
        u_tarih = str(s.get('uretim_tarihi') or '').strip()
        try:
            adet = int(s.get('adet') or 0)
        except (TypeError, ValueError):
            adet = 0
        kayit = {'referans': referans, 'article': article, 'adet': adet,
                 'uretim_tarihi': u_tarih, 'bayrak': 'COP',
                 'tesis': str(s.get('tesis') or ''), 'bolum': str(s.get('bolum') or '')}
        if not (article and 0 < adet <= 99999 and u_tarih):
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': 'Geçersiz satır parametresi'})
            continue
        _engel = _operator_eki_engeli(referans, article)
        if _engel:
            sonuclar.append({**kayit, 'sonuc': 'atlandi', 'mesaj': _engel})
            continue
        # Mükerrer: aynı üretim günü + article + AYNI ADET için COP girildiyse atla.
        # ADET DAHİL (2026-08-06) — launch/CFI ile aynı gerekçe: aynı gün iki
        # operatör hurda çıkarırsa ikincisinin adedi de girilebilmeli.
        # KARSILASTIRMA NORMALIZE (2026-08-17): eskiden launch_no=? HARF/BOSLUK
        # DUYARLI esitlikti. Panel ise anahtari normalize ederek (bosluk sil+upper)
        # kuruyor. Ikisi ayrismasi KISIR DONGU uretiyordu: gonderim "zaten girilmis"
        # diye atliyor, panel ayni satiri "bekliyor" gostermeye devam ediyordu ve
        # satir hicbir zaman listeden dusmuyordu (kullanici 10.130.6206b vakasi).
        # Artik iki taraf AYNI normalizasyonu kullanir.
        _norm = "REPLACE(REPLACE(REPLACE(UPPER(launch_no),' ',''),CHAR(9),''),CHAR(10),'')"
        var = conn.execute(
            f"SELECT id, uretim_tarihi, launch_no, adet, created_at FROM as400_teyit_log "
            f"WHERE uretim_tarihi=? AND yil='CO' AND sonuc='ok' AND CAST(adet AS INTEGER)=? "
            f"AND {_norm} = ?",
            (u_tarih, int(adet), re.sub(r'\s+', '', str(article or '')).upper())).fetchone()
        if var:
            # Mesaj log satirini KIMLIKLENDIRIR: panel yine bekliyor gosteriyorsa
            # anahtarin nerede ayristigi buradan gorulur (sessiz dongu bitti).
            sonuclar.append({**kayit, 'sonuc': 'atlandi',
                             'mesaj': (f'Bu üretim günü için hurda COP zaten girilmiş '
                                       f'(log #{var["id"]}: {var["uretim_tarihi"]} · '
                                       f'kod "{var["launch_no"]}" · {var["adet"]} adet · '
                                       f'{var["created_at"]}). Satır listeden düşmüyorsa '
                                       f'bu kaydı bildir.')})
            continue
        # Mükerrer koruması 2 — ERP'NİN KENDİSİ (2026-07-30, 10.300.4180A olayı):
        # yukarıdaki kontrol yalnızca KENDİ log'umuza bakar. Robot COP'u ERP'ye
        # yazdığı hâlde 'SONUC=OK' dönmezse (ekran akışı beklenmedik bitti,
        # bağlantı koptu) log'a 'hata' düşer; satır COP bekleyenlerde kalır ve
        # tekrar gönderilirse ERP'ye İKİNCİ kez COP girilir. 4180A'da ERP'de COP
        # 18 vardı ama panel hâlâ bekliyor gösteriyordu. ERP'de bugün bu adet
        # zaten varsa gönderme; log'a 'ok' yaz ki panel de düzelsin.
        if not zorla:
            try:
                _mevcut = _as400_cfi_bugun(article, causal='COP')
            except Exception:
                _mevcut = None          # ERP okunamadı → engelleme (güvenli yön)
            if _mevcut and any(abs(q - adet) < 0.001 for q in _mevcut):
                _msg = (f'ERP\'de bugün {article} için {adet:g} adetlik COP hareketi ZATEN var '
                        f'(robot daha önce yazmış ama log\'a "ok" düşmemiş). Mükerrer COP '
                        f'girilmedi; kayıt eşitlendi.')
                conn.execute(
                    "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, "
                    "adet, bayrak, sonuc, mesaj, olusturan) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (u_tarih, 'CO', article, referans, article, adet, 'COP', 'ok', _msg, kullanici))
                conn.commit()
                sonuclar.append({**kayit, 'sonuc': 'atlandi', 'mesaj': _msg})
                continue
        # COP da aynı ekranı (07>01>F1) kullanır — bozuk kod burada da kuyruğu kilitler.
        # zorla ile atlanabilir (bkz. CFI tarafındaki aynı gerekçe).
        gecersiz = None if zorla else _article_gecersiz_mi(article)
        if gecersiz:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': gecersiz})
            continue
        # HURDA DEPOSU (kullanıcı 2026-10-08: "TK1 plastik hurdası ürünün kendi deposundan
        # düşülsün"). CFI'nın depo kuralı (_cfi_depo_kodlari) aynen: TK1 plastikte referans
        # kartındaki Warehouse cd, başka her yerde 01D. Karşı depo COP'ta HEP BOŞ
        # (kullanıcı 2026-07-23). Depo tanımsızsa hurda GÖNDERİLMEZ — 'zorla' da atlamaz.
        # Eskiden COP her yerde 01D'ye gidiyordu: 2026-08-25'ten beri TK1 plastik
        # hurdaları (CFI'ı 01/02'ye giden ürünler) 01D stoğundan düşülmüştü.
        _wh, _cp_yok, _depo_hata = _cfi_depo_kodlari(conn, referans, s.get('tesis'), s.get('bolum'))
        if _depo_hata:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': 'Hurda: ' + _depo_hata})
            continue
        _depo_notu = '' if _wh == CFI_VARSAYILAN_DEPO[0] else f' · depo {_wh}'
        _imp = (_oto_config().get('cfi_import') or {})
        if _imp.get('etkin') and not _imp.get('canli_onay'):
            print('[CFI-IMPORT] etkin ama canli_onay yok — IT programı test veritabanında; robot yolu kullanılıyor')
        if _imp.get('etkin') and _imp.get('canli_onay') and 'COP' in (_imp.get('causals') or ['CFI']):
            sonuc, mesaj, _r = _cfi_import_gonder(article, adet, 'COP', _wh, '',
                                                  u_tarih, referans, _imp, zorla)
            mesaj += _depo_notu
            conn.execute(
                "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, olusturan) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (u_tarih, 'CO', article, referans, article, adet, 'COP-IMP', sonuc, mesaj, kullanici))
            conn.commit()
            _import_log_yaz(conn, 'COP', article, referans, adet, _wh, '', u_tarih, sonuc, mesaj, _r, kullanici)
            sonuclar.append({**kayit, 'sonuc': sonuc, 'mesaj': mesaj})
            continue
        # Robot: depo yalnız varsayılandan farklıysa verilir (TK2 çağrısı eskisiyle aynı kalsın)
        _robot_arg = [article, adet, 'COP'] + ([f'WH={_wh}'] if _wh != CFI_VARSAYILAN_DEPO[0] else [])
        cikti, robot_hata = _as400_robot_calistir('cfi_gir.js', _robot_arg, 120)
        if robot_hata:
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': robot_hata})
            continue
        robot_ok = 'SONUC=OK' in cikti
        try:
            dogru = any(abs(q - adet) < 0.001 for q in _as400_cfi_bugun(article, causal='COP'))
        except Exception:
            dogru = None
        dogrulandi = robot_ok and (dogru is not False)
        sonuc = 'ok' if dogrulandi else 'hata'
        if dogrulandi:
            mesaj = f'♻ Hurda COP girildi: {article} → {adet} adet{_depo_notu}'
        elif robot_ok:
            mesaj = f'Robot OK ama bugünkü COP hareketlerinde {adet} bulunamadı — elle kontrol edin'
        else:
            son_satirlar = ' | '.join(l for l in cikti.splitlines() if l.strip())[-300:]
            mesaj = (f'Robot iptal: {son_satirlar}' if son_satirlar
                     else 'Robot iptal — çıktı yok (robot ekrana hiç ulaşamadı)')
        conn.execute(
            "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, olusturan) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (u_tarih, 'CO', article, referans, article, adet, 'COP', sonuc, mesaj, kullanici))
        conn.commit()
        sonuclar.append({**kayit, 'sonuc': sonuc, 'mesaj': mesaj})
    return sonuclar


@app.route('/api/as400/import_durum', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_import_durum():
    """Import modu + tablo kolonları + son satırlar (panel kartı). ?kolon=1 ile
    QSYS2.SYSCOLUMNS okunur (salt okunur), ?son=N ile son N satır."""
    imp = _oto_config().get('cfi_import') or {}
    out = {'etkin': bool(imp.get('etkin')), 'canli_onay': bool(imp.get('canli_onay')),
           'aktif': bool(imp.get('etkin') and imp.get('canli_onay')),
           'kutuphane': imp.get('kutuphane'), 'tablo': imp.get('tablo'),
           'bekleme_sn': imp.get('bekleme_sn'), 'dogrulama_bmmaf0': bool(imp.get('dogrulama_bmmaf0')),
           'tarih_gonder': bool(imp.get('tarih_gonder')), 'causals': imp.get('causals') or ['CFI'],
           'kullanici': imp.get('kullanici') or 'COFLEFORGE'}
    # LAUNCH TEYİDİ (BPRCF0I) ayrı bir anahtar: CFI import'tan bağımsız açılır.
    # Yazım ODBC okuma profiliyle yapılır (ayrı COFLEFORGE şifresi gerekmez).
    timp = _oto_config().get('teyit_import') or {}
    out['teyit'] = {'etkin': bool(timp.get('etkin')),
                    'canli_onay': bool(timp.get('canli_onay')),
                    'aktif': bool(timp.get('etkin') and timp.get('canli_onay')),
                    'tablo': 'COFLEFORGE.BPRCF0I',
                    'bekleme_sn': timp.get('bekleme_sn') or 60}
    # ODBC okuma profili (odbc_config.json → as400_config.DB_KULLANICI, 2026-09-10):
    # panelde görünsün ki geçiş sunucuda gerçekten oldu mu bir bakışta anlaşılsın.
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import as400_config as _acfg
        out['odbc_kullanici'] = _acfg.DB_KULLANICI
        out['robot_kullanici'] = _acfg.ROBOT_VARSAYILAN
    except Exception as e:
        out['odbc_kullanici'] = f'? ({e})'
    try:
        _ai = _as400_import_modulu()
        _ku = imp.get('kullanici') or None
        # Şifre kasada mı? (bağlanmaz) — 🚀 düğmesinden önce panelde görünür.
        out['sifre_var'] = _ai.sifre_var(_ku)
        if request.args.get('kolon'):
            out['kolonlar'] = _ai.kolonlar(imp.get('kutuphane') or 'COFLEFORGE', imp.get('tablo') or 'BMMAF0I',
                                           tazele=True, kullanici=_ku)
        n = int(request.args.get('son') or 0)
        if n:
            out['son_satirlar'] = _ai.son_satirlar(min(100, n), imp.get('kutuphane') or 'COFLEFORGE',
                                                   imp.get('tablo') or 'BMMAF0I', kullanici=_ku)
    except Exception as e:
        out['hata'] = f'{e!r}'
        return jsonify(out), 424
    return jsonify(out)


@app.route('/api/as400/import_deneme', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_import_deneme():
    """TEK satır yaz ve programın cevabını bekle — ilk gerçek INSERT panelden,
    göz önünde. Body: {article, adet, causal?, wh?, cp?, uretim_tarihi?, zorla?}.
    as400_teyit_log'a YAZILMAZ (test veritabanı denemesi, teyit değil)."""
    d = request.get_json(silent=True) or {}
    imp = _oto_config().get('cfi_import') or {}
    try:
        adet = float(d.get('adet') or 0)
    except (TypeError, ValueError):
        adet = 0
    article = str(d.get('article') or '').strip()
    causal = (str(d.get('causal') or 'CFI').strip().upper())
    if not article or adet <= 0:
        return jsonify({'hata': 'article ve adet zorunlu'}), 400
    wh = str(d.get('wh') or CFI_VARSAYILAN_DEPO[0]).strip().upper()
    cp = ('' if causal == 'COP' else str(d.get('cp') or CFI_VARSAYILAN_DEPO[1]).strip().upper())
    try:
        _ai = _as400_import_modulu()
        r = _ai.hareket_yaz(article, adet, causal=causal, wh=wh, cp=cp,
                            uretim_tarihi=str(d.get('uretim_tarihi') or '') or None,
                            referans=_as400_import_modulu().anahtar_uret('T'),   # 'T' + zaman + sayaç = 15 kr
                            kutuphane=imp.get('kutuphane') or 'COFLEFORGE', tablo=imp.get('tablo') or 'BMMAF0I',
                            bekleme_sn=int(d.get('bekleme_sn') or imp.get('bekleme_sn') or 60),
                            zorla=bool(d.get('zorla')), kullanici=imp.get('kullanici') or None)
    except Exception as e:
        return jsonify({'hata': f'Import hatası: {e!r}'}), 424
    print(f'[CFI-IMPORT] deneme {causal} {article} {adet} → {r.get("durum")} {r.get("hareket_no") or r.get("not") or ""}')
    r.pop('alanlar', None)
    # CANLI KANITI (2026-09-09): program satırı işlediyse hareket ÜRETİM
    # kütüphanesinin BMMAF0'ında bugün görünüyor mu? Görünüyorsa IT programı
    # COFLETK'ye (canlı) yazıyor → import'a geçilebilir; görünmüyorsa hâlâ
    # TEST veritabanında (COFLETKPR). Tarih verilmişse bakılmaz (bugün değil).
    r['canli_bmmaf0'] = None
    if r.get('ok') and r.get('durum') in ('islendi', 'mevcut') and not d.get('uretim_tarihi'):
        try:
            r['canli_bmmaf0'] = any(abs(q - float(adet)) < 0.001
                                    for q in _as400_cfi_bugun(article, causal=causal))
        except Exception as e:
            r['canli_hata'] = f'{e!r}'
    # Program CANLIDA (Simone 2026-09-09): deneme satırı da gerçek harekettir →
    # İtalya kontrol listesine 'deneme' etiketiyle girer.
    _import_log_yaz(get_db(), causal, article, '', adet, wh, cp, str(d.get('uretim_tarihi') or ''),
                    'ok' if r.get('ok') else 'hata',
                    f'deneme: {r.get("durum") or ""} {r.get("not") or ""}'.strip(), r,
                    (g.panel_ku or {}).get('kullanici_adi') or 'deneme')
    return jsonify({'basarili': bool(r.get('ok')), **r})


@app.route('/api/as400/cop_gonder', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_cop_gonder():
    """HURDA (COP) girişleri — EN SON faz. Çekirdek _cop_gonder_calistir'da
    (17:10 oto koşusuyla ORTAK). Body: {satirlar: [{referans, article, adet(hurda),
    uretim_tarihi}]}"""
    data = request.get_json(silent=True) or {}
    satirlar = data.get('satirlar') or []
    if not satirlar:
        return jsonify({'hata': 'satirlar zorunlu'}), 400
    if len(satirlar) > 60:
        return jsonify({'hata': 'Tek seferde en fazla 60 satır'}), 400
    if not _AS400_KILIT.acquire(blocking=False):
        return jsonify({'hata': 'Devam eden bir AS400 gönderimi var — bitmesini bekleyin'}), 409
    try:
        _AS400_DURDUR.clear()
        sonuclar = _cop_gonder_calistir(get_db(), satirlar, g.panel_ku['kullanici_adi'],
                                        zorla=bool(data.get('zorla')))
        ozet = {k: sum(1 for r in sonuclar if r['sonuc'] == k) for k in ('ok', 'hata', 'atlandi')}
        return jsonify({'ozet': ozet, 'sonuclar': sonuclar, 'durduruldu': _AS400_DURDUR.is_set()})
    finally:
        _AS400_DURDUR.clear()
        _AS400_KILIT.release()
