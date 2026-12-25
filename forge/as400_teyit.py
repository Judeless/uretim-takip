# -*- coding: utf-8 -*-
"""AS400 üretim teyidi: liste, gönderim, geçmiş."""
import threading as _threading
import os
import re
from datetime import date, datetime, timedelta

from database import get_db as db_connect
from flask import g, jsonify, request

from forge.as400_import import (
    _cfi_gonder_calistir, _cop_gonder_calistir, _gec_islenenleri_esitle, _gun_ref_gonderilen,
    _gun_ref_uretim, _import_log_yaz, _teyit_import_gonder)
from forge.as400_ortak import (
    _AS400_DURDUR, _AS400_KILIT, _as400_launch_durum, _as400_oturum_hazirla,
    _as400_robot_calistir, _hata_kontrole_ayir, _import_canli, _import_program_kapali,
    _kapasite_reddi, _operator_eki_engeli)
from forge.cekirdek import KOK, app, get_db, panel_gerekli
from forge.is_emri import _is_emri_dus_router
from forge.oto_ayar import _oto_config
from forge.sayac import _cop_key


# ─────────────────────────────────────────────────────────────
# AS400 (ERP) TEYIT — günün üretimi ↔ açık launch eşlemesi
# Kaynak: as400/launch_esle.py → canlı TKC0301F.XPRO90 (pyodbc; şifre Windows
# Kimlik Bilgileri Yöneticisi'nde). Salt-okunur; ERP'ye hiçbir şey yazmaz.
# ─────────────────────────────────────────────────────────────
@app.route('/api/as400/teyit_listesi', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_listesi():
    """Sabah teyit KUYRUĞU. İki mod:
      ?gunler=3[&bugun=1]  → son 3 ÜRETİM gününün listesi (takvim günü değil —
                             hafta sonu/tatil/duruş pencereyi kaydırmasın);
                             bugun=1 ise bugünü de ekler (varsayılan mod)
      ?tarih=YYYY-MM-DD    → tek gün (geçmiş inceleme)
    AS400 okumaları tek sefer yapılır (esle_coklu). Yanıt her gün için
    kategorili liste + son robot gönderimleri (as400_teyit_log) içerir."""
    tarih = (request.args.get('tarih') or '').strip()
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
    except Exception as e:
        return jsonify({'hata': f'AS400 modülü yüklenemedi: {e}'}), 424
    if tarih:
        tarihler = [tarih]
    else:
        try:
            gunler = max(1, min(7, int(request.args.get('gunler') or 3)))
        except ValueError:
            gunler = 3
        tarihler = []
        if (request.args.get('bugun') or '') in ('1', 'true'):
            tarihler.append(date.today().isoformat())
        # SON N ÜRETİM GÜNÜ (2026-08-17) — takvim günü DEĞİL. Üretimsiz günler
        # (hafta sonu / tatil / duruş) pencereyi yiyordu: her pazartesi pencere
        # pratikte tek güne iniyor, 07.08'deki bir haftalık aradan sonra da o günün
        # teyit edilmemiş kodları "Yenile" ile HİÇ görünmüyordu (yalnız elle tarih
        # filtresiyle). Üretim yapılan günleri seçince ara pencereyi kaydırmaz.
        # DB okunamazsa eski takvim davranışına düşülür (kuyruk hiç boş kalmasın).
        tarihler += (_le.son_uretim_gunleri(gunler) or
                     [(date.today() - timedelta(days=i)).isoformat() for i in range(1, gunler + 1)])
    # Zaman aşımına düşüp SONRADAN işlenen satırlar log'da 'ok' olsun ki kuyruk onları
    # yeniden önermesin (2026-11-13). Aday yoksa AS400'e bağlanmaz.
    try:
        _gec_islenenleri_esitle(get_db())
    except Exception as e:
        print(f'[teyit_listesi] geç işlenen eşitleme atlandı: {e}')
    try:
        coklu = _le.esle_coklu(tarihler)
    except Exception as e:
        # AS400 kapalı/şifre yok/ağ hatası → paneli kırmadan anlaşılır mesaj
        return jsonify({'hata': f'AS400 sorgusu başarısız: {e}'}), 424
    conn = get_db()
    son_gonderimler = [dict(r) for r in conn.execute(
        "SELECT id, created_at, uretim_tarihi, yil, launch_no, referans, adet, sonuc, mesaj, olusturan "
        "FROM as400_teyit_log ORDER BY id DESC LIMIT 15").fetchall()]

    # COP verilmiş hurdalar (2026-07-24): "♻ Hurda → COP" bölümü zaten COP'lanmış
    # satırları TEKRAR göstermesin (sayfa yenilenince mükerrer görünüyordu). Anahtar =
    # "uretim_tarihi|article" (article = COP log'daki launch_no). Dedup ile aynı mantık.
    cop_verildi = {}
    cop_hatali = {}   # basarisiz COP denemeleri (ERP'de girilmis OLABILIR)
    try:
        for _cr in conn.execute(
            "SELECT uretim_tarihi, launch_no, SUM(adet) tp FROM as400_teyit_log "
            "WHERE yil='CO' AND sonuc='ok' GROUP BY uretim_tarihi, launch_no").fetchall():
            cop_verildi[_cop_key(_cr['uretim_tarihi'], _cr['launch_no'])] = _cr['tp']
        # BASARISIZ COP DENEMELERI (2026-08-17). Panel "COP verildi"yi YALNIZ kendi
        # log'undan (sonuc='ok') turetiyor; ERP'ye bakmiyor. Hareket sorgusu da COP'u
        # kapsamiyor (MGCACD IN ('RPR','CFI')) — COP'u oraya eklemek YANLIS olur,
        # hurda hareketi uretim teyidi sayilip mukerrer frenini bozardi.
        # Sonuc: robot COP'u ERP'ye yazdigi halde dogrulama tutmazsa satir sessizce
        # "hic COP verilmemis" gibi gorunuyordu (10.130.6206b vakasi: ERP'de kayit
        # 269526 duruyordu, panel bekliyor diyordu). Artik basarisiz deneme de
        # doner ve satirda UYARI olarak gosterilir; tekrar gondermek ERP'de mevcut
        # hareketi bulup kaydi 'ok' ile ESITLER (mukerrer COP YAZMAZ).
        for _cr in conn.execute(
            "SELECT uretim_tarihi, launch_no, MAX(created_at) son, COUNT(*) n FROM as400_teyit_log "
            "WHERE yil='CO' AND sonuc<>'ok' GROUP BY uretim_tarihi, launch_no").fetchall():
            _k = _cop_key(_cr['uretim_tarihi'], _cr['launch_no'])
            if _k not in cop_verildi:
                cop_hatali[_k] = {'son': _cr['son'], 'deneme': _cr['n']}
    except Exception as _e:
        print(f'[teyit_listesi] cop_verildi atlandı: {_e}')

    # İŞARETLER (2026-07-20): günlük 'kontrol edildi' + kalıcı 'gerek_yok'.
    # Backend kanonik eşleştirir → her satıra 'isaret'/'kalici_haric' enjekte edilir
    # (frontend'in normalize etmesine gerek kalmaz). Tablo yoksa (eski DB) sessiz geç.
    try:
        gun_isaret = {}
        for t in tarihler:
            gun_isaret[t] = {r['referans']: {'durum': r['durum'], 'aciklama': r['aciklama']}
                             for r in conn.execute(
                                 "SELECT referans, durum, aciklama FROM as400_teyit_isaret "
                                 "WHERE kapsam='gun' AND uretim_tarihi=?", (t,)).fetchall()}
        kalici_isaret = {r['referans']: r['aciklama'] for r in conn.execute(
            "SELECT referans, aciklama FROM as400_teyit_isaret WHERE kapsam='kalici' AND durum='gerek_yok'").fetchall()}
        # Hurda yoksay (kapsam='cop', 2026-09-14) — satıra 'cop_yoksay' işaretlenir
        cop_isaret = {t: {r['referans'] for r in conn.execute(
            "SELECT referans FROM as400_teyit_isaret WHERE kapsam='cop' AND uretim_tarihi=?", (t,)).fetchall()}
            for t in tarihler}
        for t in tarihler:
            for satirlar in coklu[t].values():
                for r in satirlar:
                    kn = _le.kanonik(r.get('referans', ''))
                    # günlük işaret ekli yazımda KENDİ ekiyle (isaret_anahtari, 2026-12-01)
                    ik = _le.isaret_anahtari(r.get('referans', ''))
                    if ik in gun_isaret[t]:
                        r['isaret'] = gun_isaret[t][ik]
                    if kn in kalici_isaret:
                        r['kalici_haric'] = True
                    if kn in cop_isaret.get(t, ()):
                        r['cop_yoksay'] = True
    except Exception as e:
        print(f'[teyit_listesi] işaret enjeksiyonu atlandı: {e}')

    return jsonify({
        'gunler': [{'tarih': t,
                    'ozet': {k: len(v) for k, v in coklu[t].items()},
                    'liste': coklu[t]} for t in tarihler],
        'son_gonderimler': son_gonderimler,
        'cop_verildi': cop_verildi,
        'cop_hatali': cop_hatali,
    })


@app.route('/api/as400/teyit_isaret', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_isaret():
    """Teyit ekranında bir satırı işaretle / işareti kaldır.
    Body: {kapsam:'gun'|'kalici', durum?:'kontrol'|'gerek_yok', referans, bolum?,
           uretim_tarihi?, aciklama?, kaldir?}
    kapsam='kalici' → referans HER GÜN teyit dışı (HARIC). kapsam='gun' → o güne özel.
    durum='teyit_ver' (2026-07-27, 4536B vakası): satır Dikkat/varyant/ara-op'a düşse
    bile 'kod DOĞRU, teyit ver' demektir → CFI kuyruğuna zorlanır (robot + oto koşu).
    Referans launch_esle.kanonik ile normalize saklanır (eşleşme tutarlı)."""
    data = request.get_json(silent=True) or {}
    kapsam = (data.get('kapsam') or 'gun').strip()
    durum = (data.get('durum') or '').strip()
    referans = (data.get('referans') or '').strip()
    bolum = (data.get('bolum') or '').strip()
    u_tarih = (data.get('uretim_tarihi') or '').strip()
    aciklama = (data.get('aciklama') or '').strip()
    kaldir = bool(data.get('kaldir'))
    if kapsam not in ('gun', 'kalici', 'cop') or not referans:
        return jsonify({'hata': 'kapsam ve referans zorunlu'}), 400
    if kapsam == 'kalici':
        u_tarih = ''
        durum = 'gerek_yok'
    elif kapsam == 'cop':
        # HURDA YOKSAY (kullanıcı 2026-09-14, '10.130.6209A Numune'): o günün bu
        # referansının hurdası ERP'ye COP olarak GÖNDERİLMEZ (panel + 17:10 koşusu).
        # AYRI KAPSAM bilinçli: tablo (kapsam, tarih, bölüm, referans) tekil;
        # 'gun' kapsamında tutulsaydı aynı satırın 'teyit_ver'/'kontrol' işaretinin
        # ÜSTÜNE yazar, ana teyidi bozardı. Ana teyit bu işaretten etkilenmez.
        if not u_tarih:
            return jsonify({'hata': 'hurda yoksayma için uretim_tarihi zorunlu'}), 400
        durum = 'yoksay'
    else:
        if not u_tarih:
            return jsonify({'hata': 'günlük işaret için uretim_tarihi zorunlu'}), 400
        if durum not in ('kontrol', 'gerek_yok', 'teyit_ver'):
            durum = 'kontrol'
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
        ref_norm = _le.kanonik(referans)
        # GÜNLÜK işaret ekli yazımda kendi ekiyle (2026-12-01, 10.130.4453A 1.op): ara op
        # satırının '⊘ gerek yok'u ana ürünü de işaretliyordu. Kalıcı/cop kanonik kalır.
        ref_key = _le.isaret_anahtari(referans) if kapsam == 'gun' else ref_norm
    except Exception:
        ref_norm = ref_key = referans.upper().replace(' ', '')
    # EKLİ REFERANS (kullanıcı 2026-10-02, '10.300.2757W-10(hazırlık)'): eşleşme anahtarı
    # parantez / op / ist ekini atar → kalıcı işaret ANA ÜRÜNÜ (10.300.2757W-10) her gün
    # teyit dışı yapardı ve hazırlık satırı yine listede kalırdı. Bu satırlar için
    # 'gerek yok' panelde o güne özel verilir; kalıcı istenirse burada durdurulur.
    if kapsam == 'kalici' and not kaldir and ref_norm != re.sub(r'\s+', '', referans).upper():
        return jsonify({'hata': f'"{referans}" kalıcı işaretlenirse ana ürün {ref_norm} de HER GÜN '
                                f'teyit dışı olur. Bu satır için "gerek yok" o güne özel verilir.'}), 409
    conn = get_db()
    kullanici = g.panel_ku['kullanici_adi']
    try:
        if kaldir and kapsam == 'gun':
            # Günlük işaret kuyrukta/listede yalnız (gün, kanonik referans) ile okunur → silerken de
            # bölüme bakılmaz (sistemin koyduğu 'hata' işaretinde bölüm boş olabilir, 2026-10-14)
            conn.execute(
                "DELETE FROM as400_teyit_isaret WHERE kapsam='gun' AND uretim_tarihi=? AND referans=?",
                (u_tarih, ref_key))
        elif kaldir:
            conn.execute(
                "DELETE FROM as400_teyit_isaret WHERE kapsam=? AND uretim_tarihi=? AND bolum=? AND referans=?",
                (kapsam, u_tarih, bolum, ref_key))
        else:
            if kapsam == 'gun':
                # (gün, referans) başına TEK günlük işaret: okuma bölüme bakmıyor; sistemin bölümsüz
                # 'hata' işaretinin yanına ikinci satır açılırsa hangisinin okunacağı belirsizdi
                conn.execute("DELETE FROM as400_teyit_isaret WHERE kapsam='gun' AND uretim_tarihi=? "
                             "AND referans=? AND bolum<>?", (u_tarih, ref_key, bolum))
            conn.execute(
                "INSERT INTO as400_teyit_isaret (kapsam, uretim_tarihi, bolum, referans, durum, aciklama, olusturan) "
                "VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(kapsam, uretim_tarihi, bolum, referans) "
                "DO UPDATE SET durum=excluded.durum, aciklama=excluded.aciklama, olusturan=excluded.olusturan",
                (kapsam, u_tarih, bolum, ref_key, durum, aciklama, kullanici))
        conn.commit()
        return jsonify({'basarili': True, 'kapsam': kapsam, 'durum': durum, 'referans': ref_key, 'kaldirildi': kaldir})
    except Exception as e:
        conn.rollback()
        return jsonify({'hata': str(e)}), 400


@app.route('/api/as400/kalici_isaretler', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_kalici_isaretler():
    """Kalıcı 'teyit gerekmez' işaretlerinin TAMAMI (kullanıcı 2026-11-12: "yanlış
    işaretlenen varsa düzeltmek için hepsini göreyim"). Kuyruktaki '↩ geri al' yalnız
    ekrandaki günlerin satırlarında çıkıyor; 10.130.4031A-S'nin 14.09'daki işareti
    03.11 üretimini sessizce teyit dışı bıraktı ve pencerede görünmediği için
    kaldırılamadı. Her işaret için: kapsadığı üretim yazımları, işaretten beri
    üretilen, son üretim ve (?erp=1) ERP'de AÇIK launch'ı — açık launch'ı olan
    kodun işareti büyük olasılıkla yanlıştır."""
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
    except Exception as e:
        return jsonify({'hata': f'AS400 modülü yüklenemedi: {e}'}), 424
    conn = get_db()
    isaretler = [dict(r) for r in conn.execute(
        "SELECT id, referans, bolum, aciklama, olusturan, created_at FROM as400_teyit_isaret "
        "WHERE kapsam='kalici' AND durum='gerek_yok' ORDER BY created_at DESC, id DESC").fetchall()]
    anahtar = {}
    for i in isaretler:
        i['anahtar'] = _le.kanonik(i['referans'])
        anahtar.setdefault(i['anahtar'], []).append(i)
    # Üretim: teyit kapsamındaki (tesis, bölüm) kayıtları, işaretin eşleştiği anahtarla
    _ksql, _kparm = _le._kapsam_where('v')
    uretim = {}
    for r in conn.execute(
            f"SELECT u.referans_kodu ref, v.tarih tarih, COALESCE(v.bolum,'kaynak') bolum, "
            f"SUM(COALESCE(u.ok_adet,0)) adet FROM uretim_kayitlari u "
            f"JOIN vardiyalar v ON v.id=u.vardiya_id WHERE {_ksql} "
            f"GROUP BY u.referans_kodu, v.tarih, v.bolum", _kparm).fetchall():
        k = _le.kanonik(r['ref'])
        if k in anahtar:
            uretim.setdefault(k, []).append(dict(r))
    erp, erp_hata = None, ''
    if (request.args.get('erp') or '') in ('1', 'true'):
        try:
            tam, gev, _kokm = _le.as400_launchlar()
            erp = (tam, gev)
        except Exception as e:
            erp_hata = f'AS400 okunamadı: {e}'
    for i in isaretler:
        ur = uretim.get(i['anahtar'], [])
        isaret_gunu = str(i['created_at'] or '')[:10]
        sonra = [u for u in ur if u['tarih'] >= isaret_gunu]
        i['son_uretim'] = max((u['tarih'] for u in ur), default='')
        i['sonra_adet'] = sum(u['adet'] or 0 for u in sonra)
        i['sonra_gun'] = len({u['tarih'] for u in sonra})
        i['sonra_bolumler'] = sorted({u['bolum'] for u in sonra})
        i['yazimlar'] = sorted({u['ref'] for u in ur if re.sub(r'\s+', '', u['ref']).upper() != i['anahtar']})[:6]
        if erp:
            l = erp[0].get(i['anahtar']) or erp[1].get(_le.gevsek(i['referans'])) or []
            i['launchlar'] = [{'launch': x['launch'], 'article': x['article'], 'durum': x['durum'],
                               'kalan': x['kalan']} for x in l][:4]
    return jsonify({'isaretler': isaretler, 'erp': erp is not None, 'erp_hata': erp_hata})


@app.route('/api/as400/kalici_isaret/<int:isaret_id>', methods=['DELETE'])
@panel_gerekli(izin='as400-teyit')
def as400_kalici_isaret_kaldir(isaret_id):
    """Kalıcı işareti KİMLİĞİYLE kaldırır. teyit_isaret'in kaldır yolu (bölüm + kanonik
    referans) üretim satırının bölümüne bağlı; işaret başka bölümden konmuşsa ya da eski
    bir yazımla saklanmışsa hiçbir satır silmeden 'başarılı' dönüyordu."""
    conn = get_db()
    r = conn.execute("SELECT * FROM as400_teyit_isaret WHERE id=? AND kapsam='kalici'",
                     (isaret_id,)).fetchone()
    if not r:
        return jsonify({'hata': 'İşaret bulunamadı (zaten kaldırılmış olabilir)'}), 404
    conn.execute("DELETE FROM as400_teyit_isaret WHERE id=?", (isaret_id,))
    conn.commit()
    print(f"[TEYIT-ISARET] kalıcı işaret kaldırıldı: {r['referans']} ({r['bolum']}) "
          f"— koyan {r['olusturan']} {r['created_at']}, kaldıran {g.panel_ku['kullanici_adi']}")
    return jsonify({'basarili': True, 'referans': r['referans'], 'bolum': r['bolum']})


def _teyit_gonder_calistir(conn, satirlar, kullanici, varsayilan_tarih='', zorla=False,
                           sonuc_kanal=None):
    """Launch teyit satırlarını robotla işler — endpoint VE 17:10 oto koşusu ortak
    çekirdeği. ÇAĞIRAN _AS400_KILIT'i tutuyor olmalı. Döner: sonuclar listesi.
    Her satır BAĞIMSIZ denenir — bir launch hata/iptal verirse SONRAKİ launch'lara
    DEVAM edilir (kullanıcı 2026-07-20: hata alınca ilk sayfaya çıkıp sıradaki
    launch'tan devam et). Robot her çağrıda G0'da B'yi temizler + record-lock kurtarır.

    sonuc_kanal: verilirse sonuçlar BU listeye yazılır. Arka plan işi (bkz.
    _as400_is_calistir) aynı listeyi paylaşır ve satır satır ilerlemeyi okur —
    append noktalarına hiç dokunmadan canlı ilerleme."""
    sonuclar = sonuc_kanal if sonuc_kanal is not None else []
    _bas = len(sonuclar)
    if _import_canli('teyit_import'):
        # Program kapalıyken tabloya YAZMA; önce geç işlenen eski satırları eşitle
        # (log 'ok' olmazsa aşağıdaki frenler gönderileni eksik sayar) — 2026-11-13
        _kapali = _import_program_kapali()
        if _kapali:
            for s in satirlar:
                sonuclar.append({'yil': str(s.get('yil') or '').strip(), 'no': str(s.get('no') or '').strip(),
                                 'article': str(s.get('article') or '').strip(),
                                 'referans': str(s.get('referans') or '').strip(), 'adet': s.get('adet'),
                                 'uretim_tarihi': str(s.get('uretim_tarihi') or varsayilan_tarih),
                                 'sonuc': 'atlandi', 'mesaj': _kapali})
            return sonuclar
        try:
            _gec_islenenleri_esitle(conn)
        except Exception as e:
            print(f'[TEYIT] geç işlenen eşitleme atlandı: {e}')
    # Session B ön kontrolü (bkz. _as400_oturum_hazirla) — ölü oturumda
    # launch teyitleri de satır satır hata veriyordu. Teyit IMPORT tablosundan
    # gidiyorsa ekran oturumu kullanılmaz → sign-on denemesi YAPILMAZ (2026-10-12).
    if not _import_canli('teyit_import'):
        _od, _om = _as400_oturum_hazirla()
        if _od == 'OK':
            print(f'[TEYIT] {_om}')
        elif _od is None:
            print(f'[TEYIT] oturum ön kontrolü: {_om}')

    for idx, s in enumerate(satirlar):
        # NAZIK DURDURMA: kullanıcı "Durdur"a bastıysa kalan satırlara GEÇME (çalışan
        # cscript öldürülMEZ; mevcut satır zaten bittiğinde bu kontrole geliriz).
        if _AS400_DURDUR.is_set():
            for kalan in satirlar[idx:]:
                sonuclar.append({
                    'yil': str(kalan.get('yil') or '').strip(),
                    'no': str(kalan.get('no') or '').strip(),
                    'article': str(kalan.get('article') or '').strip(),
                    'referans': str(kalan.get('referans') or '').strip(),
                    'adet': kalan.get('adet'), 'sonuc': 'atlandi',
                    'mesaj': 'Kullanıcı durdurdu'})
            break
        yil = str(s.get('yil') or '').strip()
        no = str(s.get('no') or '').strip()
        article = str(s.get('article') or '').strip()
        referans = str(s.get('referans') or '').strip()
        # Üretim tarihi SATIR bazlı (kuyruk görünümü birden çok günü birlikte gönderir)
        u_tarih = (str(s.get('uretim_tarihi') or '').strip() or varsayilan_tarih)
        try:
            adet = int(s.get('adet') or 0)
        except (TypeError, ValueError):
            adet = 0
        kayit = {'yil': yil, 'no': no, 'article': article, 'referans': referans,
                 'adet': adet, 'uretim_tarihi': u_tarih}

        if not (yil.isdigit() and len(yil) == 2 and no.isdigit() and 0 < adet <= 99999 and article and u_tarih):
            sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': 'Geçersiz satır parametresi'})
            continue
        _engel = _operator_eki_engeli(referans, article)
        if _engel:
            sonuclar.append({**kayit, 'sonuc': 'atlandi', 'mesaj': _engel})
            continue
        # Mükerrer koruması 1: kendi gönderim log'umuz — ADET DAHİL (2026-08-06).
        # ESKİDEN gün+launch yeterliydi: o güne bir kez teyit verildiyse İKİNCİSİ
        # asla gönderilemiyordu. Gerçek olay (94.LTK.890): aynı gün AYNI referansı
        # İKİ OPERATÖR üretti, yalnız birinin adedi teyit edildi; kalan adet için
        # gönderim "zaten gönderilmiş" diye sessizce atlanıyor ve teyit hiç
        # tamamlanamıyordu. Adet karşılaştırması kısmi teyide izin verir, gerçek
        # mükerrerliği (aynı satırı iki kez göndermek) yine engeller.
        # Aynı gün aynı adet MEŞRU şekilde iki kez gerekiyorsa (iki operatör eşit
        # adet üretmişse) 'zorla' ile gönderilir — arayüzde "yine de gönder" butonu.
        var = conn.execute(
            "SELECT id, adet FROM as400_teyit_log WHERE uretim_tarihi=? AND yil=? AND launch_no=? "
            "AND sonuc='ok' AND CAST(adet AS INTEGER)=?",
            (u_tarih, yil, no, int(adet))).fetchone()
        if var and not zorla:
            # GÜN ÜRETİMİ (2026-09-14, 94.LTK.685): aynı launch'a aynı gün AYNI adet
            # daha önce gitti diye durmak, iki operatörün eşit adetli işini
            # (12 + 12 = 24) kesiyordu. Gönderilen + bu, günün üretimini aşmıyorsa
            # parçalı üretimdir; aşıyorsa aşağıdaki fren (log #) devrede kalır.
            _g1 = _gun_ref_gonderilen(conn, u_tarih, referans)
            _u1 = _gun_ref_uretim(u_tarih, referans)
            if _u1 is not None and _g1 + adet <= _u1 + 0.5:
                print(f'[TEYIT] parçalı üretim (aynı adet): {referans} {u_tarih} — '
                      f'gönderilen {_g1:g} + {adet} <= üretim {_u1:g}')
                var = None
        if var and not zorla:
            sonuclar.append({**kayit, 'sonuc': 'atlandi',
                             'mesaj': f'Bu launch\'a bu gün için {int(adet)} adet ZATEN gönderilmiş '
                                      f'(log #{var["id"]}). Farklı adet göndermek serbest; aynı adedi '
                                      f'tekrar göndermek gerekiyorsa "yine de gönder" seçeneğini kullanın.'})
            continue
        # Mükerrer koruması 1b — REFERANS+GÜN (2026-07-30, 94.LTK.487/10 olayı):
        # yukarıdaki kontrol launch numarasına bağlı; ilk launch kapanıp YENİ launch
        # açılınca (26-150830 → 26-153549) anahtar değişiyor ve aynı üretim günü
        # İKİNCİ KEZ teyit alabiliyordu. Aynı gün + aynı referans için başarılı bir
        # launch teyidi varsa dur. Meşru bölünmüş teyit için 'zorla' ile aşılabilir.
        # CFI GÖNDERİMLERİ DE SAYILIR (2026-08-21). Eskiden bu sorgu
        # `yil NOT IN ('CF','CO')` ile CFI kayıtlarını DIŞLIYORDU; CFI tarafındaki
        # eş kontrol de yalnız yil='CF' satırlarına bakıyordu. Yani iki gönderim
        # yolu birbirini HİÇ görmüyordu ve aynı üretim bir kez CFI'dan, bir kez
        # launch'tan teyit edilebiliyordu — 94.LTK.215'te ERP'de tam bu şekil var
        # (2×RPR + 1×CFI, hepsi aynı gün). Artık 'CO' (COP/hurda — bağımsız bir
        # depo hareketi) dışında her başarılı gönderim engel sayılır.
        if not zorla:
            var2 = conn.execute(
                "SELECT id, yil, launch_no, adet FROM as400_teyit_log "
                "WHERE uretim_tarihi=? AND sonuc='ok' AND yil != 'CO' "
                "AND UPPER(REPLACE(referans,' ',''))=UPPER(REPLACE(?,' ','')) LIMIT 1",
                (u_tarih, referans)).fetchone()
            if var2:
                # ── ADEDE DUYARLI FREN (kullanıcı 2026-08-25) ────────────────
                # Eski hâli ADEDE HİÇ BAKMIYORDU: o güne bir kez teyit verildiyse
                # ikinci parça ASLA gönderilemiyor, meşru bölünmüş teyit için her
                # seferinde "yine de gönder" gerekiyordu — ve o düğme freni TAMAMEN
                # kaldırdığı için gerçek mükerrerlik de aynı düğmeden geçiyordu.
                # Yeni ölçüt: GÜNÜN ÜRETİMİNİ AŞIYOR MUYUZ?
                #   gönderilen + gönderilecek <= o gün üretilen  → MEŞRU, izin ver
                #   aşıyorsa                                     → dur (asıl risk bu)
                # Gerçek olay (10.300.2756W, 2026-08-21): gün 98 üretti (16+10+41+31),
                # 41'i gönderilmişti; panel 98 daha öneriyordu → 139 olurdu.
                _gonderilen = _gun_ref_gonderilen(conn, u_tarih, referans)
                _uretilen = _gun_ref_uretim(u_tarih, referans)
                _nereden = ('CFI olarak' if var2['yil'] == 'CF'
                            else f'launch {var2["launch_no"]} ile')
                if _uretilen is None:
                    # Üretim okunamadı → ESKİ katı davranış (emniyetli taraf)
                    sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                     'mesaj': f'Bu üretim günü ({u_tarih}) için bu referansa zaten teyit '
                                              f'verilmiş: {_nereden}, {var2["adet"]} adet (log #{var2["id"]}). '
                                              f'Günün üretimi okunamadığı için bölünmüş teyit kontrolü '
                                              f'yapılamadı — emin olduğunuz durumda "zorla" ile gönderin.'})
                    continue
                if _gonderilen + adet > _uretilen:
                    _kalan = max(0, int(round(_uretilen - _gonderilen)))
                    sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                     'mesaj': f'ÜRETİMİ AŞIYOR — {u_tarih} günü bu referanstan '
                                              f'{int(_uretilen)} adet üretildi, {int(_gonderilen)} adedi '
                                              f'zaten teyit edildi ({_nereden}, log #{var2["id"]}). '
                                              f'{adet} daha gönderilirse ERP\'ye toplam '
                                              f'{int(_gonderilen + adet)} yazılır. '
                                              + (f'Gönderilebilecek kalan: {_kalan} adet.'
                                                 if _kalan else 'Bu günün teyidi TAMAMLANMIŞ.')})
                    continue
                # Aşmıyor → MEŞRU bölünmüş teyit, engelleme yok (loga düş)
                print(f'[TEYIT] bölünmüş teyit: {referans} {u_tarih} — '
                      f'gönderilen {int(_gonderilen)} + {adet} <= üretim {int(_uretilen)}')
        # Mükerrer koruması 2 (ASIL): ERP'nin GERÇEK teyit hareketleri —
        # operatörün ELLE girdiği teyitler de burada görünür. Frontend
        # atlansa/eski liste gönderilse bile burada yakalanır.
        if not zorla:
            try:
                import launch_esle as _le2
                # ERP kanıtı GÜNÜN ÜRETİMİYLE karşılaştırılır (2026-09-14): gönderilen
                # parça (12) ile karşılaştırılınca ERP'deki ilk 12 'kesin' sayılıyor,
                # kalan 12 hiç gidemiyordu — ve bu frende "yine de gönder" de çıkmıyor.
                _u2 = _gun_ref_uretim(u_tarih, referans)
                _kiyas2 = max(_u2, adet) if _u2 else adet
                hrk = _le2.teyit_hareketleri([article]).get(_le2.kanonik(article), [])
                zt, ilgili = _le2._zaten_teyitli(hrk, u_tarih, _kiyas2,
                                                 _le2.ref_uretim_gecmisi(referans, u_tarih))
            except Exception:
                zt, ilgili = None, []
            if zt == 'kesin':
                det = ', '.join(f"{h['tarih']}: {h['adet']:g}" for h in ilgili)
                sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                 'mesaj': f'ERP\'de bu üretim için zaten teyit var ({det}) — mükerrer olurdu'})
                continue
            if zt == 'kismi' and _u2:
                # Günün bir kısmı ERP'de teyitli: yalnız KALAN kadar gönderilebilir.
                _teyitli2 = sum(float(h.get('adet') or 0) for h in ilgili)
                _kalan2 = max(0.0, _u2 - _teyitli2)
                if adet > _kalan2 + 0.5:
                    sonuclar.append({**kayit, 'sonuc': 'atlandi',
                                     'mesaj': f"ERP'de bu gün için zaten {_teyitli2:g} adet teyitli "
                                              f"(gün üretimi {_u2:g}); kalan {_kalan2:g}, istenen {adet} "
                                              f"— fazla teyit olur. Kalan adedi gönderin."})
                    continue
            # Mükerrer koruması 3: KAPASİTE (2026-07-30) — hayali stok girişini engeller
            kap = _kapasite_reddi(conn, referans, u_tarih, adet)
            if kap:
                sonuclar.append({**kayit, 'sonuc': 'hata', 'mesaj': kap})
                continue

        bayrak = 'S' if str(s.get('bayrak') or 'A').upper() == 'S' else 'A'
        try:
            once, once_durum = _as400_launch_durum(yil, no)
        except Exception as e:
            sonuclar.append({**kayit, 'bayrak': bayrak, 'sonuc': 'hata', 'mesaj': f'Ön okuma hatası: {e}'})
            continue

        # TABLODAN TEYİT (Simone Rota; program canlıya 28.09.2026 10:00 İtalya
        # saatinde alınıyor). Ekran robotu yerine COFLEFORGE.BPRCF0I: satır ~2 sn
        # içinde işlenir. CFI'daki kalıp: etkin + canli_onay İKİSİ BİRDEN gerekir.
        # Doğrulama yine BPROF0'dan okunur — tabloya yazmak 'teyit oldu' demek değil.
        _timp = (_oto_config().get('teyit_import') or {})
        if _timp.get('etkin') and not _timp.get('canli_onay'):
            print('[TEYIT-IMPORT] etkin ama canli_onay yok — program test veritabanında olabilir; robot yolu kullanılıyor')
        if _timp.get('etkin') and _timp.get('canli_onay'):
            sonuc, mesaj, _tr = _teyit_import_gonder(yil, no, adet, bayrak, _timp, zorla)
            try:
                sonra, sonra_durum = _as400_launch_durum(yil, no)
            except Exception:
                sonra, sonra_durum = None, None
            if sonuc == 'ok':
                teyit_ok = (once is not None and sonra is not None
                            and abs(sonra - once - adet) < 0.001)
                kapanma_ok = (bayrak == 'A') or (sonra_durum == 70)
                if not teyit_ok and _tr.get('durum') == 'mevcut':
                    sonuc = 'hata'
                    mesaj = (f'Bu launch\'a {adet} adet az önce zaten işlenmiş (hareket '
                             f'{_tr.get("hareket_no") or "?"}) — ikinci satır YAZILMADI, ERP\'de fazla yok. '
                             f'Gerçekten ikinci kez gerekiyorsa 30 dk sonra tekrar deneyin.')
                elif not teyit_ok:
                    sonuc = 'hata'
                    mesaj += (f' ⚠ AMA launch teyitlisi beklendiği gibi artmadı '
                              f'(önce {once} sonra {sonra}) — ERP tarafını kontrol edin')
                elif not kapanma_ok:
                    sonuc = 'hata'
                    mesaj += (f' · teyit işlendi ({once:g}→{sonra:g}) ama S ile KAPANMADI '
                              f'(durum {sonra_durum}) — kontrol edin')
                else:
                    mesaj += f' · doğrulandı: teyitli {once:g} → {sonra:g}'
                    mesaj += _is_emri_dus_router(conn, referans, adet, article)
            conn.execute(
                "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, teyitli_once, teyitli_sonra, olusturan) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (u_tarih, yil, no, referans, article, adet, bayrak, sonuc, mesaj,
                 once, sonra, kullanici))
            conn.commit()
            _import_log_yaz(conn, 'RPR', article, referans, adet, '', '', u_tarih,
                            sonuc, mesaj, _tr, kullanici)
            sonuclar.append({**kayit, 'bayrak': bayrak, 'sonuc': sonuc, 'mesaj': mesaj,
                             'teyitli_once': once, 'teyitli_sonra': sonra, 'yol': 'tablo'})
            continue
        cikti, robot_hata = _as400_robot_calistir('teyit_gir.js', [yil, no, article, adet, bayrak], 150)
        if robot_hata:
            # ROBOT HATA VERDİ AMA YAZMIŞ OLABİLİR (2026-08-17). Eskiden burada
            # sonra-okuması YAPILMIYORDU: "robot iptal" denip geçiliyor, ekranda
            # gerçekten teyit girilmişse KİMSE görmüyordu. Çıktısız/hatalı koşuda
            # tek güvenilir kanıt BPROF0'ın teyitli değeridir — okuyup söyle.
            try:
                sonra_h, _ = _as400_launch_durum(yil, no)
            except Exception:
                sonra_h = None
            if once is not None and sonra_h is not None and abs(sonra_h - once) > 0.001:
                robot_hata += (f'  ⚠ DİKKAT: robot hata verdi AMA launch teyitlisi DEĞİŞTİ '
                               f'({once:g} → {sonra_h:g}) — ERP\'ye yazılmış olabilir, TEKRAR '
                               f'GÖNDERMEDEN ÖNCE Session B\'yi ve launch\'ı kontrol edin.')
                # Log'a da 'hata' olarak düşsün ki mükerrer freni bunu görebilsin
                conn.execute(
                    "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, teyitli_once, teyitli_sonra, olusturan) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (u_tarih, yil, no, referans, article, adet, bayrak, 'hata', robot_hata, once, sonra_h, kullanici))
                conn.commit()
            elif once is not None and sonra_h is not None:
                robot_hata += f'  ✔ Kontrol edildi: launch teyitlisi DEĞİŞMEDİ ({once:g}) — ERP\'ye yazılmadı.'
            sonuclar.append({**kayit, 'bayrak': bayrak, 'sonuc': 'hata', 'mesaj': robot_hata,
                             'teyitli_once': once, 'teyitli_sonra': sonra_h})
            continue

        robot_ok = 'SONUC=OK' in cikti
        try:
            sonra, sonra_durum = _as400_launch_durum(yil, no)
        except Exception:
            sonra, sonra_durum = None, None
        # Doğrulama: teyitli tam +adet artmalı; S ise launch KAPANMIŞ (durum 70) olmalı.
        teyit_ok = (once is not None and sonra is not None and abs(sonra - once - adet) < 0.001)
        kapanma_ok = (bayrak == 'A') or (sonra_durum == 70)
        dogrulandi = robot_ok and teyit_ok and kapanma_ok
        son_satirlar = ' | '.join(l for l in cikti.splitlines() if l.strip())[-500:]
        sonuc = 'ok' if dogrulandi else 'hata'
        if dogrulandi:
            mesaj = f'Doğrulandı: teyitli {once:g} → {sonra:g}' + (
                f' · launch KAPANDI (durum {sonra_durum})' if bayrak == 'S' else '')
            mesaj += _is_emri_dus_router(conn, referans, adet, article)
            # COP (hurda) BURADA GİRİLMEZ (kullanıcı 2026-07-23: robot Rientro↔07>01
            # mekik dokuyordu) — hurda ayrı /cop_gonder fazında EN SONA girilir.
        elif robot_ok and teyit_ok and not kapanma_ok:
            mesaj = f'Teyit işlendi ({once:g}→{sonra:g}) ama S ile KAPANMADI (durum {sonra_durum}) — kontrol edin'
        elif robot_ok:
            mesaj = f'Robot OK ama doğrulama tutmadı (önce {once} sonra {sonra}, durum {sonra_durum})'
        else:
            mesaj = (f'Robot iptal: {son_satirlar}' if son_satirlar
                     else 'Robot iptal — çıktı yok (robot ekrana hiç ulaşamadı)')
        conn.execute(
            "INSERT INTO as400_teyit_log (uretim_tarihi, yil, launch_no, referans, article, adet, bayrak, sonuc, mesaj, teyitli_once, teyitli_sonra, olusturan) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (u_tarih, yil, no, referans, article, adet, bayrak, sonuc, mesaj, once, sonra, kullanici))
        conn.commit()
        sonuclar.append({**kayit, 'bayrak': bayrak, 'sonuc': sonuc, 'mesaj': mesaj,
                         'teyitli_once': once, 'teyitli_sonra': sonra})
        # Hata olsa bile SONRAKİ satıra devam (durdurma YOK).

    _hata_kontrole_ayir(conn, satirlar, sonuclar, _bas, kullanici)
    return sonuclar


@app.route('/api/as400/teyit_gonder', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_gonder():
    """Seçili satırları AS400'e teyit olarak girer (Session B ekran robotu).
    Body: {uretim_tarihi, satirlar: [{yil, no, article, referans, adet, bayrak}], zorla}
    Çekirdek _teyit_gonder_calistir'da (17:10 oto koşusuyla ORTAK). Aynı üretim
    günü + launch için ikinci gönderim reddedilir (zorla=true hariç). Her satır
    sonrası BPROF0.Q0QTRI ile bağımsız doğrulama."""
    data = request.get_json(silent=True) or {}
    varsayilan_tarih = (data.get('uretim_tarihi') or '').strip()
    satirlar = data.get('satirlar') or []
    zorla = bool(data.get('zorla'))
    if not satirlar:
        return jsonify({'hata': 'satirlar zorunlu'}), 400
    if len(satirlar) > 60:
        return jsonify({'hata': 'Tek seferde en fazla 60 satır'}), 400
    if not _AS400_KILIT.acquire(blocking=False):
        return jsonify({'hata': 'Devam eden bir AS400 gönderimi var — bitmesini bekleyin'}), 409
    try:
        _AS400_DURDUR.clear()   # yeni gönderim → önceki "durdur" bayrağını sıfırla
        sonuclar = _teyit_gonder_calistir(get_db(), satirlar, g.panel_ku['kullanici_adi'],
                                          varsayilan_tarih, zorla)
        ozet = {k: sum(1 for r in sonuclar if r['sonuc'] == k) for k in ('ok', 'hata', 'atlandi')}
        return jsonify({'ozet': ozet, 'sonuclar': sonuclar, 'durduruldu': _AS400_DURDUR.is_set()})
    finally:
        _AS400_DURDUR.clear()
        _AS400_KILIT.release()


@app.route('/api/as400/teyit_durum', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_durum():
    """Şu an bir AS400 gönderimi çalışıyor mu? (Gönder butonundan sonra Durdur'u
    doğru göstermek için sayfa açılışında sorulur.)"""
    return jsonify({'calisiyor': _AS400_KILIT.locked(), 'durduruluyor': _AS400_DURDUR.is_set(),
                    # Arka plan işi varsa panel ona yeniden BAĞLANABİLİR (sayfa
                    # yenilendi / tarayıcı kapandı senaryosu).
                    'is_id': _AS400_IS['id'], 'is_durum': _AS400_IS['durum'],
                    'is_faz': _AS400_IS['faz']})


# ══ ARKA PLAN GÖNDERİM İŞİ (kullanıcı 2026-08-27) ═══════════════════════════
# NEDEN: gönderim SENKRON bir HTTP isteğiydi. Bir launch robotu 15-150 sn sürdüğü
# için istek dakikalarca açık kalıyor; sistem Cloudflare tünelinden yayınlandığı
# için ağ geçidi 100 sn'de kesip 524 dönüyordu. Panel tekrar denediğinde sunucu
# hâlâ meşgul olduğundan 409 alıyor ve gönderim "durmuş" görünüyordu — oysa robot
# çalışmaya devam ediyordu (kullanıcı: "birkaç teyit verdikten sonra bot durdu").
#
# ŞİMDİ: iş sunucuda thread'de koşar, panel yalnız ilerlemeyi yoklar. Bağlantı
# kopsa, sayfa yenilense, tarayıcı kapansa bile koşu devam eder ve panel tekrar
# bağlanıp kaldığı yerden izler. HTTP isteklerinin hiçbiri uzun sürmez.
#
# TEK İŞ: Session B fiziksel olarak tek — aynı anda tek iş (_AS400_KILIT zaten
# bunu garanti ediyor). Yeni iş, öncekinin sonucunu EZER; panel biten işi
# 'id' ile takip ettiğinden yanlış işi okumaz (id uyuşmazsa 409).
_AS400_IS = {
    'id': '', 'faz': '', 'durum': 'bos',      # bos | calisiyor | bitti | hata
    'toplam': 0, 'sonuclar': [], 'mesaj': '', 'durduruldu': False,
    'baslangic': '', 'bitis': '', 'kullanici': '',
}
_AS400_FAZ_AD = {'launch': 'Launch teyidi', 'cfi': 'CFI girişi', 'cop': 'Hurda COP'}


def _as400_is_calistir(faz, satirlar, kullanici, varsayilan_tarih, zorla, kanal):
    """İş thread'i. conn THREAD'E ÖZEL (db_connect yeni bağlantı açar; flask.g
    request-scoped olduğu için burada KULLANILAMAZ) ve sonunda kapatılır."""
    conn = db_connect()
    try:
        if not _AS400_KILIT.acquire(blocking=False):
            _AS400_IS.update({'durum': 'hata', 'mesaj': 'AS400 kilidi meşgul — iş başlatılamadı',
                              'bitis': datetime.now().strftime('%H:%M:%S')})
            return
        try:
            _AS400_DURDUR.clear()
            if faz == 'launch':
                _teyit_gonder_calistir(conn, satirlar, kullanici, varsayilan_tarih, zorla,
                                       sonuc_kanal=kanal)
            elif faz == 'cfi':
                _cfi_gonder_calistir(conn, satirlar, kullanici, zorla, sonuc_kanal=kanal)
            else:
                _cop_gonder_calistir(conn, satirlar, kullanici, zorla, sonuc_kanal=kanal)
            _AS400_IS['durduruldu'] = _AS400_DURDUR.is_set()
            _AS400_IS['durum'] = 'bitti'
            print(f'[AS400-IS] {faz} bitti — {len(kanal)}/{len(satirlar)} satır'
                  + (' (durduruldu)' if _AS400_IS['durduruldu'] else ''))
        except Exception as e:
            # İŞLENMİŞ SATIRLAR KAYBOLMAZ: kanal paylaşımlı, o ana kadarki sonuçlar
            # panelde zaten görünür. Burada yalnız sebep işaretlenir.
            _AS400_IS.update({'durum': 'hata', 'mesaj': f'{type(e).__name__}: {e}'})
            print(f'[AS400-IS] {faz} HATA: {e}')
        finally:
            _AS400_DURDUR.clear()
            _AS400_KILIT.release()
            _AS400_IS['bitis'] = datetime.now().strftime('%H:%M:%S')
    finally:
        conn.close()


@app.route('/api/as400/is_baslat', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_is_baslat():
    """Gönderimi arka planda başlatır. Body: {faz: launch|cfi|cop, satirlar, zorla?,
    uretim_tarihi?}. Döner: {id, durum, toplam}. İlerleme /api/as400/is_durum'dan."""
    d = request.get_json(silent=True) or {}
    faz = str(d.get('faz') or '').strip().lower()
    satirlar = d.get('satirlar') or []
    if faz not in ('launch', 'cfi', 'cop'):
        return jsonify({'hata': 'faz: launch | cfi | cop'}), 400
    if not satirlar:
        return jsonify({'hata': 'satirlar zorunlu'}), 400
    # Sınır senkron uçtakinden yüksek (60 → 200): iş artık HTTP zaman aşımına
    # bağlı değil, yalnız kaçak koşuya karşı bir tavan.
    if len(satirlar) > 200:
        return jsonify({'hata': 'Tek seferde en fazla 200 satır'}), 400
    if _AS400_IS['durum'] == 'calisiyor' or _AS400_KILIT.locked():
        return jsonify({'hata': 'Devam eden bir AS400 gönderimi var — bitmesini bekleyin'}), 409
    kanal = []
    _AS400_IS.update({
        'id': datetime.now().strftime('%Y%m%d%H%M%S') + '-' + faz,
        'faz': faz, 'durum': 'calisiyor', 'toplam': len(satirlar),
        'sonuclar': kanal, 'mesaj': '', 'durduruldu': False,
        'baslangic': datetime.now().strftime('%H:%M:%S'), 'bitis': '',
        'kullanici': g.panel_ku['kullanici_adi'],
    })
    _threading.Thread(
        target=_as400_is_calistir, daemon=True,
        args=(faz, satirlar, g.panel_ku['kullanici_adi'],
              (d.get('uretim_tarihi') or '').strip(), bool(d.get('zorla')), kanal)).start()
    print(f'[AS400-IS] {faz} başladı — {len(satirlar)} satır ({_AS400_IS["kullanici"]})')
    return jsonify({'id': _AS400_IS['id'], 'durum': 'calisiyor', 'toplam': len(satirlar)})


@app.route('/api/as400/is_durum', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_is_durum():
    """İşin ilerlemesi. ?id= (opsiyonel) + ?offset= (o satırdan sonrası).
    id verilmez ise GÜNCEL iş döner — sayfa yenilendiğinde panel koşuya yeniden
    bağlanabilsin (bağlantı kopsa da gönderim sürüyor)."""
    try:
        off = max(0, int(request.args.get('offset') or 0))
    except (TypeError, ValueError):
        off = 0
    istenen = (request.args.get('id') or '').strip()
    kanal = list(_AS400_IS['sonuclar'])      # anlık kopya (thread yazmaya devam eder)
    if istenen and istenen != _AS400_IS['id']:
        return jsonify({'hata': 'Bu iş artık takip edilmiyor — yeni bir gönderim başlamış',
                        'id': _AS400_IS['id'], 'durum': _AS400_IS['durum']}), 409
    return jsonify({
        'id': _AS400_IS['id'], 'faz': _AS400_IS['faz'],
        'faz_ad': _AS400_FAZ_AD.get(_AS400_IS['faz'], _AS400_IS['faz']),
        'durum': _AS400_IS['durum'], 'toplam': _AS400_IS['toplam'],
        'islenen': len(kanal),
        'ozet': {k: sum(1 for r in kanal if r.get('sonuc') == k) for k in ('ok', 'hata', 'atlandi')},
        'yeni': kanal[off:], 'mesaj': _AS400_IS['mesaj'],
        'durduruldu': _AS400_IS['durduruldu'], 'baslangic': _AS400_IS['baslangic'],
        'bitis': _AS400_IS['bitis'], 'kullanici': _AS400_IS['kullanici'],
    })


@app.route('/api/as400/teyit_durdur', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_durdur():
    """Devam eden gönderimi NAZİKÇE durdurur: bayrağı set eder; döngü işlenmekte
    olan launch'ı bitirince kalan satırlara GEÇMEZ. Çalışan cscript ASLA öldürülmez
    (record-lock riski). Gönderim yoksa 'bos' döner."""
    if not _AS400_KILIT.locked():
        return jsonify({'durum': 'bos', 'mesaj': 'Şu an devam eden gönderim yok'})
    _AS400_DURDUR.set()
    return jsonify({'durum': 'durduruluyor',
                    'mesaj': 'Durdurma istendi — işlenmekte olan launch bitince duracak'})


@app.route('/api/as400/teyit_gecmisi', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_teyit_gecmisi():
    """Geçmişe dönük teyit kaydı (2026-07-30, kullanıcı isteği: "hangi gün ne
    teyit verildiğini görebileceğimiz bir filtre bölümü olsun").

    Sayfadaki listeler yalnızca SON birkaç günü ve robotun SON 15 gönderimini
    gösteriyordu; "geçen hafta şu koda teyit verdik mi" sorusunun cevabı yoktu.
    Kaynak as400_teyit_log — yani BİZİM gönderdiklerimiz (ERP'nin tamamı değil).

    Parametreler: bas, bit (YYYY-MM-DD) · alan=uretim|gonderim (hangi tarihe göre
    filtrelenecek) · tip=hepsi|launch|cfi|cop · sonuc=hepsi|ok|hata|atlandi ·
    ref (kod parçası, opsiyonel)."""
    bas = (request.args.get('bas') or '').strip()
    bit = (request.args.get('bit') or '').strip()
    if not (bas and bit):
        bit = date.today().isoformat()
        bas = (date.today() - timedelta(days=7)).isoformat()
    alan = 'gonderim' if (request.args.get('alan') == 'gonderim') else 'uretim'
    tip = (request.args.get('tip') or 'hepsi').lower()
    sonuc_f = (request.args.get('sonuc') or 'hepsi').lower()
    ref = (request.args.get('ref') or '').strip()

    # gonderim tarihi created_at'in gun kismi; uretim tarihi zaten YYYY-MM-DD
    tarih_ifade = "DATE(created_at)" if alan == 'gonderim' else "uretim_tarihi"
    kosul = [f"{tarih_ifade} BETWEEN ? AND ?"]
    par = [bas, bit]
    if tip == 'launch':
        kosul.append("yil NOT IN ('CF','CO')")
    elif tip == 'cfi':
        kosul.append("yil='CF'")
    elif tip == 'cop':
        kosul.append("yil='CO'")
    if sonuc_f in ('ok', 'hata', 'atlandi'):
        kosul.append("sonuc=?"); par.append(sonuc_f)
    if ref:
        kosul.append("UPPER(REPLACE(referans,' ','')) LIKE ?")
        par.append('%' + ref.upper().replace(' ', '') + '%')

    conn = get_db()
    satirlar = [dict(r) for r in conn.execute(
        "SELECT id, created_at, uretim_tarihi, yil, launch_no, referans, article, adet, "
        "bayrak, sonuc, mesaj, olusturan FROM as400_teyit_log "
        f"WHERE {' AND '.join(kosul)} ORDER BY id DESC LIMIT 500", par).fetchall()]
    for s in satirlar:
        s['tip'] = 'COP' if s['yil'] == 'CO' else ('CFI' if s['yil'] == 'CF' else 'LAUNCH')

    ozet = {'satir': len(satirlar), 'ok': 0, 'hata': 0, 'atlandi': 0,
            'LAUNCH': 0, 'CFI': 0, 'COP': 0, 'adet_ok': 0.0}
    gunler = {}
    for s in satirlar:
        ozet[s['sonuc']] = ozet.get(s['sonuc'], 0) + 1
        ozet[s['tip']] += 1
        g = (s['created_at'] or '')[:10] if alan == 'gonderim' else s['uretim_tarihi']
        d = gunler.setdefault(g, {'tarih': g, 'ok': 0, 'hata': 0, 'atlandi': 0, 'adet': 0.0})
        d[s['sonuc']] = d.get(s['sonuc'], 0) + 1
        if s['sonuc'] == 'ok':
            ozet['adet_ok'] += float(s['adet'] or 0)
            d['adet'] += float(s['adet'] or 0)
    return jsonify({'satirlar': satirlar, 'ozet': ozet,
                    'gunler': sorted(gunler.values(), key=lambda x: x['tarih'] or '', reverse=True),
                    'filtre': {'bas': bas, 'bit': bit, 'alan': alan, 'tip': tip,
                               'sonuc': sonuc_f, 'ref': ref},
                    'limit_asildi': len(satirlar) >= 500})
