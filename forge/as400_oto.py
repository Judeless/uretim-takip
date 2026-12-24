# -*- coding: utf-8 -*-
"""Otomatik teyit koşuları, mutabakat, transfer iptali."""
import json
import os
import re
from datetime import date, datetime, timedelta

from database import get_db as db_connect
from flask import g, jsonify, request

from forge.as400_import import (
    _cfi_gonder_calistir, _cop_gonder_calistir, _plan_siparisler, _plan_stoklar)
from forge.as400_ortak import (
    _AS400_DURDUR, _AS400_KILIT, _as400_robot_calistir, _ekran_robotu_gerekli, _import_canli,
    _import_program_kapali, _teyit_agent_durum, _teyit_agent_var)
from forge.as400_teyit import _teyit_gonder_calistir
from forge.cekirdek import KOK, app, get_db, panel_gerekli
from forge.oto_ayar import (
    _OTO_CONFIG_HATA, _OTO_VARSAYILAN, _oto_config, _oto_config_yaz, _teknik_uyari_mail)


@app.route('/api/as400/planlama', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_planlama():
    """Tek referans için planlama görünümü: depo stokları + doğrudan açık
    siparişler + üst kodlar (3 seviye implosion; her biri stok+sipariş ile) +
    alt parçalar (1 seviye explosion; 01D/CF2/MK2/MT2 stoklarıyla)."""
    ref = (request.args.get('ref') or '').strip()
    if not ref or len(ref) > 21:
        return jsonify({'hata': 'ref zorunlu (en fazla 21 karakter)'}), 400
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import keyring, pyodbc
    import launch_esle as _le
    import as400_config as _cfg
    ref = _le.bosluk_nokta(ref)
    # ASCII dışı karakter (Türkçe İ/Ü/Ö...) AS400 sorgusunu CWBNL0107 ile patlatır
    import re as _re2
    if not _re2.match(r'^[A-Za-z0-9./\-]{3,21}$', ref):
        return jsonify({'hata': f"Geçersiz referans: '{ref}' — yalnız harf/rakam/nokta/tire (Türkçe karakter olmadan)"}), 400
    try:
        cn = _cfg.baglan(timeout=30)   # kilit + şifresiz deneme yok (2026-09-15)
    except Exception as e:
        return jsonify({'hata': f'AS400 bağlantısı kurulamadı: {e}'}), 424
    try:
        # ÜST KODLAR — 3 seviyeye kadar implosion (iteratif; döngü/patlama korumalı)
        ustler = []          # [{kod, seviye, birim}]
        gorulen = {ref}
        seviye_kume = [ref]
        for seviye in (1, 2, 3):
            if not seviye_kume or len(gorulen) > 40:
                break
            yer = ','.join('?' * len(seviye_kume))
            yeni = []
            for r in cn.cursor().execute(
                    f"SELECT DISTINCT TRIM(Y2ARTI), TRIM(Y2RICD), Y2IVQT "
                    f"FROM TKC0301F.BSPEF2 WHERE Y2RICD IN ({yer})", seviye_kume):
                ust = r[0]
                if ust and ust not in gorulen:
                    gorulen.add(ust)
                    ustler.append({'kod': ust, 'seviye': seviye,
                                   'alt': r[1], 'birim': float(r[2] or 0)})
                    yeni.append(ust)
            seviye_kume = yeni
        # ALT PARÇA AĞACI — ÇOK SEVİYELİ explosion (kullanıcı 2026-07-23 kademeli
        # kontrol: bu kademenin stoğu yetmiyorsa bir alt kademenin parçalarıyla
        # üretilebilir mi? — derinlik 4, toplam ≤ 80 düğüm, döngü korumalı).
        agac_kodlari = set()

        def _patlat(kod, derinlik, yol):
            if derinlik <= 0 or len(agac_kodlari) > 80 or kod in yol:
                return []
            cocuklar = []
            for r in cn.cursor().execute(
                    "SELECT TRIM(Y2RICD), Y2IVQT, Y2IVUM FROM TKC0301F.BSPEF2 "
                    "WHERE Y2ARTI = ? ORDER BY Y2RIPR", (kod,)):
                alt_kod = str(r[0] or '').strip()
                if not alt_kod:
                    continue
                agac_kodlari.add(alt_kod)
                cocuklar.append({
                    'kod': alt_kod, 'birim': float(r[1] or 0), 'um': str(r[2] or '').strip(),
                    'cocuklar': _patlat(alt_kod, derinlik - 1, yol | {kod}),
                })
            return cocuklar

        agac = _patlat(ref, 4, set())
        # STOK + SİPARİŞLER (ref + üstler + ağaçtaki tüm kodlar tek seferde)
        tum_kodlar = [ref] + [u['kod'] for u in ustler] + sorted(agac_kodlari)
        stoklar = _plan_stoklar(cn, tum_kodlar)
        siparisler = _plan_siparisler(cn, [ref] + [u['kod'] for u in ustler])
        for u in ustler:
            u['stok'] = stoklar.get(u['kod'], {'depolar': {}, 'kullanilabilir': 0, 'toplam_stok': 0})
            u['siparis'] = siparisler.get(u['kod'], {'acik_toplam': 0, 'satirlar': []})

        def _stok_bagla(dugumler):
            for d in dugumler:
                s = stoklar.get(d['kod'], {'depolar': {}, 'kullanilabilir': 0, 'toplam_stok': 0})
                d['stok'] = s
                # MDT = FASONDA (kullanıcı 2026-07-23): üretilmiş, dış işlemde; dönüşte
                # ÜST koda girer → arz sayılır ama ayrı gösterilir.
                d['fasonda'] = float((s['depolar'].get('MDT') or {}).get('stok', 0) or 0)
                _stok_bagla(d['cocuklar'])
        _stok_bagla(agac)
        kok_stok = stoklar.get(ref, {'depolar': {}, 'kullanilabilir': 0, 'toplam_stok': 0})
        return jsonify({
            'ref': ref,
            'stok': kok_stok,
            'fasonda': float((kok_stok['depolar'].get('MDT') or {}).get('stok', 0) or 0),
            'dogrudan_siparis': siparisler.get(ref, {'acik_toplam': 0, 'satirlar': []}),
            'ustler': ustler,
            'agac': agac,
        })
    except Exception as e:
        return jsonify({'hata': f'AS400 planlama sorgusu başarısız: {e}'}), 424
    finally:
        cn.close()


def _acik_transferler_sorgula(gunler=60):
    """BMMAF0'daki iptal edilmemiş TA 02→01 transferlerini döndürür (liste).
    GET endpoint'i VE 16:45 oto iptal koşusu ortak sorgusu. Hata → raise."""
    bas = date.today() - timedelta(days=gunler)
    esik = bas.year * 10000 + bas.month * 100 + bas.day   # YYYYMMDD karşılaştırma
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import keyring, pyodbc
    import as400_config as _cfg
    cn = _cfg.baglan(timeout=30)   # kilit + şifresiz deneme yok (2026-09-15)
    try:
        rows = cn.cursor().execute(
            "SELECT MGDSSO, MGDAAO, MGDMMO, MGDGGO, MGARCD, MGQTA, MGUTVA, MGANRE, MGNURE, MGPRRE "
            "FROM tkc0301F.BMMAF0 "
            "WHERE MGCACD='TA' AND MGMGCD='02' AND MGMCCD='01' "
            "  AND (MGDSSO*1000000 + MGDAAO*10000 + MGDMMO*100 + MGDGGO) >= ? "
            "ORDER BY (MGDSSO*1000000 + MGDAAO*10000 + MGDMMO*100 + MGDGGO) DESC, MGNURE DESC, MGPRRE",
            (esik,)).fetchall()
        return [{
            'tarih': f'{int(r[0])}{int(r[1]):02d}-{int(r[2]):02d}-{int(r[3]):02d}',
            'article': str(r[4]).strip(),
            'adet': float(r[5] or 0),
            'kullanici': str(r[6]).strip(),
            'kayit': f'{int(r[7])}-{int(r[8])}',
            'satir': int(r[9]),
        } for r in rows]
    finally:
        cn.close()


@app.route('/api/as400/acik_transferler', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_acik_transferler():
    """TK1 'hayali stok' transferleri (kullanıcı 2026-07-22 öğretti): alt parça
    yolda iken launch açabilmek için 07>01>F1'den TA causal ile 02→01 stok
    taşınır (02 eksiye düşer); parça gelince Shift+F4 ile İPTAL edilmeli —
    iptal kaydı fiziksel SİLER. Dolayısıyla BMMAF0'da hâlâ duran her TA 02→01
    hareketi = iptal edilmemiş transfer. Tarih bazlı liste döner."""
    try:
        gunler = max(7, min(365, int(request.args.get('gunler') or 60)))
    except (TypeError, ValueError):
        gunler = 60
    try:
        transferler = _acik_transferler_sorgula(gunler)
        return jsonify({'gunler': gunler, 'transferler': transferler})
    except Exception as e:
        return jsonify({'hata': f'AS400 sorgusu başarısız: {e}'}), 424


def _transfer_kayit_duruyor_mu(kayit, satir):
    """İptal DOĞRULAMASI: BMMAF0'da (MGANRE-MGNURE, MGPRRE) hâlâ var mı?
    İptal (Shift+F4) kaydı FİZİKSEL siler → yoksa iptal kesinleşmiştir.
    Döner: True (duruyor) | False (silinmiş) | None (okunamadı)."""
    try:
        yil, no = str(kayit).split('-', 1)
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import keyring, pyodbc
        import as400_config as _cfg
        cn = _cfg.baglan(timeout=15)   # kilit + şifresiz deneme yok (2026-09-15)
        try:
            r = cn.cursor().execute(
                "SELECT COUNT(*) FROM tkc0301F.BMMAF0 "
                "WHERE MGCACD='TA' AND MGANRE=? AND MGNURE=? AND MGPRRE=?",
                (int(yil), int(no), int(satir))).fetchone()
            return bool(r and int(r[0]) > 0)
        finally:
            cn.close()
    except Exception:
        return None


def _transfer_iptal_calistir(conn, satirlar, kullanici, dryrun=False):
    """Transfer iptal satırlarını robotla işler (transfer_iptal.js) — manuel
    endpoint VE 16:45 oto koşusu ortak çekirdeği. ÇAĞIRAN _AS400_KILIT'i tutmalı.
    satirlar: [{kayit:'26-245458', satir:200, article, adet, tarih?}]
    Doğrulama: robot SONUC=OK dese bile BMMAF0'da kayıt aranır — silinmişse 'ok'.
    Her sonuç as400_transfer_log'a yazılır. Döner: sonuclar."""
    sonuclar = []
    ust_uste_robot_hata = 0
    _ot = str(_oto_config()['transfer_iptal'].get('oturum') or 'B').strip().upper()
    oturum_arg = [f'OTURUM={_ot}'] if re.fullmatch(r'[A-Z]', _ot) and _ot != 'B' else []
    for idx, s in enumerate(satirlar):
        if _AS400_DURDUR.is_set():
            for kalan in satirlar[idx:]:
                sonuclar.append({'kayit': str(kalan.get('kayit') or ''), 'satir': kalan.get('satir'),
                                 'article': str(kalan.get('article') or ''), 'adet': kalan.get('adet'),
                                 'sonuc': 'atlandi', 'mesaj': 'Kullanıcı durdurdu'})
            break
        kayit = str(s.get('kayit') or '').strip()
        article = str(s.get('article') or '').strip()
        tarih = str(s.get('tarih') or '').strip()
        try:
            satir = int(s.get('satir') or 0)
        except (TypeError, ValueError):
            satir = 0
        try:
            adet = float(s.get('adet') or 0)
        except (TypeError, ValueError):
            adet = 0
        kaydet = {'kayit': kayit, 'satir': satir, 'article': article, 'adet': adet, 'tarih': tarih}
        m = re.match(r'^(\d{2})-(\d{1,7})$', kayit)
        if not (m and satir > 0 and article and adet > 0):
            sonuclar.append({**kaydet, 'sonuc': 'hata', 'mesaj': 'Geçersiz satır parametresi'})
            continue
        # Mükerrer/bayat koruması: kayıt AS400'de hâlâ duruyor mu? (Başka biri
        # elle iptal etmiş olabilir; robot boşuna ekrana girmesin.)
        duruyor = _transfer_kayit_duruyor_mu(kayit, satir)
        if duruyor is False:
            sonuclar.append({**kaydet, 'sonuc': 'atlandi', 'mesaj': 'Kayıt AS400\'de zaten yok (iptal edilmiş)'})
            _transfer_logla(conn, kaydet, 'atlandi', 'Zaten iptal edilmiş', kullanici)
            continue
        adet_arg = ('%g' % adet)
        robot_args = [m.group(1), m.group(2), satir, article, adet_arg] + (['DRYRUN'] if dryrun else []) + oturum_arg
        cikti, robot_hata = _as400_robot_calistir('transfer_iptal.js', robot_args, 90)
        if robot_hata:
            sonuclar.append({**kaydet, 'sonuc': 'hata', 'mesaj': robot_hata})
            _transfer_logla(conn, kaydet, 'hata', robot_hata, kullanici)
            ust_uste_robot_hata += 1
            # ROBOT YANIT VERMİYOR (2026-10-12): ekran oturumu ölüyken her satır 90 sn
            # zaman aşımı bekliyordu — 87 transfer AS400 kilidini ~2 saat tuttu ve
            # 17:10 teyit koşusu 'kilit alınamadı' ile düştü (09–11.10). İki ARDIŞIK
            # robot hatasında kalanlar denenmez, kilit teyit koşusuna bırakılır.
            if ust_uste_robot_hata >= 2 and idx + 1 < len(satirlar):
                for kalan in satirlar[idx + 1:]:
                    sonuclar.append({'kayit': str(kalan.get('kayit') or ''), 'satir': kalan.get('satir'),
                                     'article': str(kalan.get('article') or ''), 'adet': kalan.get('adet'),
                                     'tarih': str(kalan.get('tarih') or ''), 'sonuc': 'hata',
                                     'mesaj': 'Denenmedi — ekran robotu art arda yanıt vermedi '
                                              '(PCOMM/Session B kapalı olabilir)'})
                break
            continue
        ust_uste_robot_hata = 0
        robot_ok = ('SONUC=OK' in cikti) or (dryrun and 'SONUC=DRYRUN-OK' in cikti)
        son_satirlar = ' | '.join(l for l in cikti.splitlines() if l.strip())[-400:]
        if dryrun:
            sonuc = 'ok' if robot_ok else 'hata'
            mesaj = ('DRYRUN doğrulandı (Shift+F4 basılmadı)' if robot_ok
                     else f'DRYRUN iptal: {son_satirlar}')
        else:
            # ASIL doğrulama: kayıt BMMAF0'dan silindi mi?
            silindi = _transfer_kayit_duruyor_mu(kayit, satir)
            if robot_ok and silindi is False:
                sonuc, mesaj = 'ok', f'İptal doğrulandı: {kayit} satır {satir} ({article}, {adet:g}) BMMAF0\'dan silindi'
            elif robot_ok and silindi is None:
                sonuc, mesaj = 'ok', 'Robot OK; BMMAF0 doğrulaması okunamadı — sabah kontrol edin'
            elif robot_ok:
                sonuc, mesaj = 'hata', 'Robot OK dedi ama kayıt BMMAF0\'da HÂLÂ DURUYOR — elle kontrol edin'
            else:
                sonuc, mesaj = 'hata', (f'Robot iptal: {son_satirlar}' if son_satirlar
                                        else 'Robot iptal — çıktı yok (robot ekrana hiç ulaşamadı)')
        _transfer_logla(conn, kaydet, sonuc, mesaj, kullanici)
        sonuclar.append({**kaydet, 'sonuc': sonuc, 'mesaj': mesaj})
    return sonuclar


def _transfer_logla(conn, k, sonuc, mesaj, kullanici):
    try:
        conn.execute(
            "INSERT INTO as400_transfer_log (kayit, satir, article, adet, hareket_tarihi, sonuc, mesaj, olusturan) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (k['kayit'], k['satir'], k['article'], k['adet'], k.get('tarih') or '', sonuc, mesaj, kullanici))
        conn.commit()
    except Exception as e:
        print(f'[transfer_iptal] log yazılamadı: {e}')


@app.route('/api/as400/transfer_iptal', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_transfer_iptal():
    """Seçili açık transferleri ROBOTLA iptal eder (07>01, satır başına 2 + Enter,
    Shift+F4). Body: {satirlar: [{kayit, satir, article, adet, tarih?}], dryrun?}
    dryrun=true → robot ekrana girer, satırı doğrular ama Shift+F4'e BASMAZ."""
    data = request.get_json(silent=True) or {}
    satirlar = data.get('satirlar') or []
    dryrun = bool(data.get('dryrun'))
    if not satirlar:
        return jsonify({'hata': 'satirlar zorunlu'}), 400
    if len(satirlar) > 80:
        return jsonify({'hata': 'Tek seferde en fazla 80 satır'}), 400
    if not _AS400_KILIT.acquire(blocking=False):
        return jsonify({'hata': 'Devam eden bir AS400 gönderimi var — bitmesini bekleyin'}), 409
    try:
        _AS400_DURDUR.clear()
        sonuclar = _transfer_iptal_calistir(get_db(), satirlar, g.panel_ku['kullanici_adi'], dryrun)
        ozet = {k: sum(1 for r in sonuclar if r['sonuc'] == k) for k in ('ok', 'hata', 'atlandi')}
        return jsonify({'ozet': ozet, 'sonuclar': sonuclar, 'durduruldu': _AS400_DURDUR.is_set()})
    finally:
        _AS400_DURDUR.clear()
        _AS400_KILIT.release()


# Nöbetin hafızası: aynı arıza için tekrar tekrar mail atılmasın.
# 'sorun' None ise her şey yolunda. Süreç ömrü boyunca yaşar — app restart
# olursa ilk turda arıza varsa yeniden bir uyarı gider (istenen davranış:
# restart'tan sonra durumu bir kez daha duyurmak).
_AGENT_NOBET = {'sorun': None, 'basladi': None, 'son_uyari': None}


def _agent_sorunu():
    """AS400 otomasyonunda ŞU AN bir arıza var mı? (kısa_ad, açıklama) | (None, '')"""
    d = _teyit_agent_durum()
    if not d['agent']:
        return ('agent kapalı',
                'teyit-agent (127.0.0.1:5010) yanıt vermiyor. PCOMM ve agent '
                'promanage oturumunda yaşar; sunucu yeniden başladıysa ya da '
                'oturum kapandıysa ikisi de ölmüştür.')
    gz = d['gozcu'] or {}
    if gz.get('thread_hata'):
        return ('gözcü döngüsü hatalı',
                f'Oturum gözcüsü istisna alıyor: {gz["thread_hata"]}')
    if gz.get('etkin') and gz.get('son_durum') in ('IPTAL', 'TIMEOUT', 'KASA-BOS',
                                                   'KASA-HATA', 'BILINMEYEN'):
        return (f'Session B kurtarılamıyor ({gz["son_durum"]})',
                f'Oturum gözcüsü çalışıyor ama Session B\'yi geri getiremiyor. '
                f'Son kontrol {gz.get("son_zaman") or "?"} — {gz.get("son_detay") or ""}')
    return (None, '')


def agent_nobet_job():
    """AS400 otomasyonu ayakta mı? Düşerse/dönerse mail atar (periyodik).

    NEDEN (kullanıcı 2026-08-27): hafta sonu sunucu yeniden başladı, PCOMM+agent
    kalkmadı ve bu pazartesi sabahına kadar FARK EDİLMEDİ — iki günün teyidi
    gecikti. Panelde rozet var ama kimse bakmıyorsa işe yaramıyor; arıza kendini
    haber vermeli. Uyarı ARIZA DEĞİŞİNCE gider (spam yok), sürerse
    hatirlatma_saat'te bir tekrarlanır, düzelince 'geri geldi' maili atılır."""
    cfg = (_oto_config().get('agent_nobeti') or {})
    if not cfg.get('etkin'):
        return
    if not _ekran_robotu_gerekli():
        # Teyit import tablolarından gidiyor (2026-10-12) → PCOMM/agent izlenmez,
        # "AS400 otomasyonu DURDU" maili atılmaz. Hafıza sıfırlanır: robota dönülürse
        # ilk arıza yeniden duyurulsun.
        _AGENT_NOBET.update({'sorun': None, 'basladi': None, 'son_uyari': None})
        return
    try:
        sorun, aciklama = _agent_sorunu()
        # TEK ÖLÇÜMLE ALARM VERME: agent kendini yeniden başlatırken (bkz.
        # Teyit_Agent_Baslat.bat döngüsü) ~10 sn kapalı görünür. Yeni bir arıza
        # ancak 20 sn sonra HÂLÂ duruyorsa gerçektir; aksi halde her agent
        # yenilenmesi yanlış alarm üretirdi.
        if sorun and sorun != _AGENT_NOBET['sorun']:
            import time as _time      # app.py modül düzeyinde time import ETMEZ
            _time.sleep(20)
            sorun, aciklama = _agent_sorunu()
    except Exception as e:
        print(f'[AGENT-NOBET] durum okunamadı: {e}')
        return
    simdi = datetime.now()
    onceki = _AGENT_NOBET['sorun']

    if not sorun:
        if onceki:
            dk = int((simdi - (_AGENT_NOBET['basladi'] or simdi)).total_seconds() // 60)
            ok, kime = _teknik_uyari_mail(
                'Cofle Forge — AS400 otomasyonu geri geldi',
                f'AS400 otomasyonu tekrar çalışıyor.\n\n'
                f'Arıza      : {onceki}\n'
                f'Süre       : yaklaşık {dk} dakika\n'
                f'Düzelme    : {simdi.strftime("%d.%m.%Y %H:%M")}\n\n'
                f'Bu süre boyunca gönderilemeyen teyitler kuyrukta duruyor; '
                f'panelden gönderebilir ya da 17:10 koşusunu bekleyebilirsin.\n')
            print(f'[AGENT-NOBET] düzeldi ({onceki}, {dk} dk) — mail: {ok} {kime}')
        _AGENT_NOBET.update({'sorun': None, 'basladi': None, 'son_uyari': None})
        return

    yeni_ariza = (sorun != onceki)
    try:
        hatirlatma = max(1, int(cfg.get('hatirlatma_saat') or 6))
    except (TypeError, ValueError):
        hatirlatma = 6
    tekrar_zamani = (_AGENT_NOBET['son_uyari'] is None
                     or (simdi - _AGENT_NOBET['son_uyari']).total_seconds() >= hatirlatma * 3600)
    if yeni_ariza:
        _AGENT_NOBET.update({'sorun': sorun, 'basladi': simdi})
    if not (yeni_ariza or tekrar_zamani):
        return

    sure = ''
    if not yeni_ariza and _AGENT_NOBET['basladi']:
        sure = f'\nSüre       : {int((simdi - _AGENT_NOBET["basladi"]).total_seconds() // 60)} dakikadır sürüyor'
    ok, kime = _teknik_uyari_mail(
        f'Cofle Forge — AS400 otomasyonu DURDU ({sorun})',
        f'AS400 teyit otomasyonu şu anda çalışmıyor.\n\n'
        f'Arıza      : {sorun}\n'
        f'Zaman      : {simdi.strftime("%d.%m.%Y %H:%M")}{sure}\n\n'
        f'{aciklama}\n\n'
        f'ETKİSİ: bu sürede hiçbir teyit ERP\'ye gitmez — panelden gönderim de, '
        f'16:45 transfer ve 17:10 teyit koşuları da atlanır.\n\n'
        f'YAPILACAK (sunucuda, promanage oturumunda):\n'
        f'  1. RDP ile bağlan (oturumu KAPATMA, çıkarken Disconnect).\n'
        f'  2. PCOMM A ve B pencerelerini aç, sign-on yap.\n'
        f'  3. Teyit-agent penceresi yoksa: as400\\Teyit_Agent_Baslat.bat\n'
        f'  4. Doğrula: as400\\Robot_Tani.bat -> 2 bağlantı, [A] ve [B].\n'
        f'  5. Panelde AS400 blogunda "teyit-agent bağlı" rozetini gör.\n\n'
        f'Bu uyarı düzelene kadar {hatirlatma} saatte bir tekrarlanır.\n')
    _AGENT_NOBET['son_uyari'] = simdi
    print(f'[AGENT-NOBET] {"YENİ" if yeni_ariza else "sürüyor"}: {sorun} — mail: {ok} {kime}')


def _oto_telafi_gerek_mi(kosu_turu):
    """scheduler'a verilecek 'bugün kaçırıldı mı?' yordamını üretir (closure).

    True döner ⇔ as400_oto_kosu'da BUGÜNE ait o türden HİÇ kayıt yok. Yani iş ne
    çalıştı ne de atlandı → uygulama planlı saatte ayakta değildi.
    Atlama da kayıt bıraktığı için (_oto_atlandi_kaydet), "ayar kapalıydı" durumu
    telafi TETİKLEMEZ — kapalı iş zaten tekrar atlanacaktı, boşuna koşmasın."""
    def _kontrol():
        try:
            _c = db_connect()
            try:
                r = _c.execute(
                    "SELECT 1 FROM as400_oto_kosu WHERE tur=? "
                    "AND date(created_at) = date('now','localtime') LIMIT 1",
                    (kosu_turu,)
                ).fetchone()
                return r is None
            finally:
                _c.close()
        except Exception as e:
            # Okuyamadıysak telafi ETME — belirsizken robot koşturmak yanlış yön
            print(f'[SCHED] telafi kontrolü okunamadı ({kosu_turu}): {e}')
            return False
    return _kontrol


def _oto_atlandi_kaydet(tur, ozet_metin, neden):
    """Erken ÇIKIŞ (atlama) durumlarını da as400_oto_kosu'ya yazar — böylece Sabah
    Kontrol paneli 'hiç çalışmadı mı yoksa atladı mı' ayırt edilebilir (2026-07-28
    dersi: agent kapalı/bölüm kapalı olunca job sessizce dönüyordu → panelde iz yok,
    'dün akşam neden verilmedi' cevaplanamıyordu). Kendi bağlantısını açar/kapatır."""
    try:
        _c = db_connect()
        try:
            _oto_kosu_kaydet(_c, tur, [], [{'tip': 'atlandi', 'neden': neden}], ozet_metin)
        finally:
            _c.close()
    except Exception as e:
        print(f'[OTO-{tur.upper()}] atlanma kaydı yazılamadı: {e}')


def _oto_kosu_kaydet(conn, tur, sonuclar, sabah_kontrol, ozet_metin):
    """Koşu raporunu as400_oto_kosu'ya yazar (Sabah Kontrol paneli buradan okur)."""
    try:
        say = {k: sum(1 for r in sonuclar if r.get('sonuc') == k) for k in ('ok', 'hata', 'atlandi')}
        conn.execute(
            "INSERT INTO as400_oto_kosu (tur, ozet, detay, ok, hata, atlandi, kontrol) VALUES (?,?,?,?,?,?,?)",
            (tur, ozet_metin, json.dumps({'sonuclar': sonuclar, 'sabah_kontrol': sabah_kontrol},
                                         ensure_ascii=False, default=str),
             say['ok'], say['hata'], say['atlandi'], len(sabah_kontrol)))
        # Eski koşuları buda (son 120 kalsın)
        conn.execute("DELETE FROM as400_oto_kosu WHERE id NOT IN "
                     "(SELECT id FROM as400_oto_kosu ORDER BY id DESC LIMIT 120)")
        conn.commit()
        print(f'[OTO-{tur.upper()}] {ozet_metin}')
    except Exception as e:
        print(f'[OTO-{tur.upper()}] koşu raporu yazılamadı: {e}')


def _kilit_bekleyerek_al(maks_sn, etiket):
    """_AS400_KILIT'i sabırla alır (16:45 koşusu uzarsa 17:10 bekleyebilsin).
    Döner: True (alındı) | False (süre doldu)."""
    import time as _t
    son = _t.time() + maks_sn
    while _t.time() < son:
        if _AS400_KILIT.acquire(blocking=False):
            return True
        print(f'[{etiket}] AS400 kilidi meşgul — 15 sn sonra tekrar denenecek')
        _t.sleep(15)
    return False


def oto_transfer_iptal_job():
    """16:45 — açık TA 02→01 transferlerinin TÜMÜNÜ robotla iptal eder."""
    cfg = _oto_config()['transfer_iptal']
    if not cfg.get('etkin'):
        print('[OTO-TRANSFER] kapalı (oto_config) — atlandı')
        _oto_atlandi_kaydet('transfer', 'ATLANDI: oto transfer iptali KAPALI (oto_config)',
                            'Ayar kapalı — Sabah Kontrol panelinden aç.')
        return
    if not _teyit_agent_var():
        print('[OTO-TRANSFER] teyit-agent yok — bu makine robot koşusu için yapılandırılmamış, atlandı')
        _oto_atlandi_kaydet('transfer', 'ATLANDI: teyit-agent kapalı (PCOMM/Session B yok)',
                            'teyit-agent 127.0.0.1:5010 yanıt vermedi — RDP oturumunda PCOMM+agent açık olmalı.')
        return
    conn = db_connect()
    try:
        try:
            transferler = _acik_transferler_sorgula(int(cfg.get('gunler') or 60))
        except Exception as e:
            _oto_kosu_kaydet(conn, 'transfer', [], [{'neden': f'AS400 sorgusu başarısız: {e}'}],
                             f'HATA: açık transferler okunamadı ({e})')
            return
        if not transferler:
            _oto_kosu_kaydet(conn, 'transfer', [], [], 'Açık transfer yok — iptal edilecek hareket bulunmadı')
            return
        # Aynı kayıt numarasının satırları ardışık işlensin (robot her çağrıda
        # kayıt no'yu yeniden girer; sıralı gidince ekran akışı kısa kalır).
        satirlar = sorted(transferler, key=lambda t: (t['kayit'], t['satir']))
        if not _kilit_bekleyerek_al(20 * 60, 'OTO-TRANSFER'):
            _oto_kosu_kaydet(conn, 'transfer', [], [{'neden': 'AS400 kilidi 20 dk boşalmadı — koşu yapılamadı'}],
                             'HATA: kilit alınamadı')
            return
        try:
            _AS400_DURDUR.clear()
            dryrun = bool(cfg.get('dryrun'))
            sonuclar = _transfer_iptal_calistir(conn, satirlar, 'oto-16:45', dryrun=dryrun)
        finally:
            _AS400_DURDUR.clear()
            _AS400_KILIT.release()
        sabah = [{'tip': 'transfer', 'neden': s.get('mesaj', ''), **{k: s.get(k) for k in ('kayit', 'satir', 'article', 'adet', 'tarih')}}
                 for s in sonuclar if s.get('sonuc') != 'ok']
        ok_n = sum(1 for s in sonuclar if s.get('sonuc') == 'ok')
        _oto_kosu_kaydet(conn, 'transfer', sonuclar, sabah,
                         f'{len(satirlar)} açık transfer: {ok_n} iptal edildi'
                         + (f', {len(sabah)} sabah kontrole ayrıldı' if sabah else '')
                         + (' [DRYRUN]' if dryrun else ''))
    finally:
        conn.close()


def _oto_gonderilecek_adet(r, l=None):
    """Oto koşuda gönderilecek adet — panelin as4GonderilecekAdet(r, l) kuralının
    Python karşılığı: günün TAMAMI değil, zaten teyitli kısım düşülmüş KALAN.

    OLAY (kullanıcı 2026-09-08, 10.300.2283B): erken teyit sabah 09:42'de 293
    gönderdi; 17:10 koşusu günün toplamı 422'yi gördü ve 129 yerine 422'yi de
    gönderdi → ERP'de 293 FAZLA stok. launch_esle 'kalan_gonderilecek'i tam bu
    iş için hesaplıyordu (2026-08-25, parçalı üretim) ama yalnız panel
    kullanıyordu; oto koşu tam adedi alıyordu.

    İki bağımsız kanıt, ikisi de eksik olabilir: kalan_gonderilecek (BİZİM
    log'umuz) ve kalan_adet ('kismi' — ERP hareketleri, teyidi başkası da
    vermiş olabilir; satırda VEYA launch'ta). EN KÜÇÜĞÜ alınır: fazla göndermek
    ERP'ye olmayan stok yazar, eksik göndermek bir sonraki koşuda tamamlanır."""
    def _sayi(v):
        try:
            return int(round(float(v)))
        except (TypeError, ValueError):
            return None
    aday = [_sayi(r.get('adet')) or 0]
    if r.get('kalan_gonderilecek') is not None:
        aday.append(_sayi(r.get('kalan_gonderilecek')))
    if r.get('zaten_teyitli') == 'kismi' and r.get('kalan_adet') is not None:
        aday.append(_sayi(r.get('kalan_adet')))
    if l and l.get('zaten_teyitli') == 'kismi' and l.get('kalan_adet') is not None:
        aday.append(_sayi(l.get('kalan_adet')))
    aday = [a for a in aday if a is not None]
    return max(0, min(aday)) if aday else 0


def _launch_sira(l):
    """Launch'ın açılış sırası — 'RED1-RED2-RENU' (yüzyıl-yıl-numara), küçük = eski.
    AS400 sorgusu sırasız gelir; 'ilk launch' en eskisi olmayabilir."""
    try:
        return tuple(int(x) for x in str(l.get('launch') or '').split('-'))
    except ValueError:
        return tuple(int(x) if str(x).isdigit() else 0 for x in (l.get('red2'), l.get('renu')))


def _launch_dagit(launchlar, adet):
    """Teyit adedini açık launch'lara ESKİDEN YENİYE dağıtır (kullanıcı 2026-10-20):
    "bir mekanizmada 2 launch varsa eski olanı önce kapatıyoruz, fakat bütün adedi eski
    launch'a giriş yapma — 180 üretim, eski launch 40, yeni 100 → eskiyi 40 kapat,
    yeniyi 140 kapat." Eski launch'lar KALAN adetleri kadar alır; artan EN YENİYE gider
    (launch adedini aşsa da). Bayrak tek launch'taki kuralla aynı: adet ≥ kalan − 1 → S.
    Döner: [(launch, adet, bayrak)] — adet yetmezse yalnız eskiler (A ile) dolar."""
    sirali = sorted(launchlar, key=_launch_sira)
    out, kalan_adet = [], int(adet or 0)
    for i, l in enumerate(sirali):
        if kalan_adet <= 0:
            break
        lk = float(l.get('kalan') or 0)
        pay = kalan_adet if i == len(sirali) - 1 else min(kalan_adet, max(0, int(lk)))
        if pay <= 0:
            continue
        out.append((l, pay, 'S' if pay >= lk - 1 else 'A'))
        kalan_adet -= pay
    return out


def _fazla_teyit_bul(conn, gun=30):
    """Son N günde ERP'ye üretimden FAZLA teyit gitmiş referanslar
    (_mutabakat_farklari fark<0) + o gün kimin ne gönderdiği. Teşhis:
    erken teyit + akşam koşusu çakışması (2026-09-08) başka gün de oldu mu?"""
    out = []
    for i in range(int(gun)):
        t = (date.today() - timedelta(days=i)).isoformat()
        try:
            farklar = _mutabakat_farklari(conn, t)
        except Exception as e:
            print(f'[FAZLA-TEYIT] {t}: {e}')
            continue
        for f in farklar:
            if f['fark'] >= 0:
                continue
            gonderimler = [dict(g) for g in conn.execute(
                "SELECT created_at, yil, launch_no, adet, olusturan, mesaj FROM as400_teyit_log "
                "WHERE uretim_tarihi=? AND sonuc='ok' AND yil <> 'CO' "
                "  AND UPPER(REPLACE(referans,' ',''))=UPPER(REPLACE(?,' ','')) ORDER BY id",
                (t, f['referans'])).fetchall()]
            out.append({'uretim_tarihi': t, 'referans': f['referans'], 'uretim': f['uretim'],
                        'teyit': f['teyit'], 'fazla': -f['fark'], 'gonderimler': gonderimler,
                        'erken_var': any((g.get('olusturan') or '') == 'oto-erken' for g in gonderimler)})
    return out


@app.route('/api/as400/fazla_teyit', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_fazla_teyit():
    """?gun=30 — üretimden fazla teyit edilmiş (ERP'de fazla stok) referanslar."""
    try:
        gun = max(1, min(120, int(request.args.get('gun') or 30)))
    except (TypeError, ValueError):
        gun = 30
    return jsonify({'gun': gun, 'satirlar': _fazla_teyit_bul(get_db(), gun)})


def _oto_kuyruk_olustur(conn, tarihler):
    """17:10 koşusu için kuyrukları kurar — dashboard as4Render bucket mantığının
    Python karşılığı. Döner: (launchQ, cfiQ, copQ, sabah_kontrol).
    KURALLAR (UI ile aynı): zaten_teyitli 'kesin' → dokunma; 'olasi'/zombi/varyant →
    sabah kontrol; işaret 'kontrol' → elle ilgilenildi, dokunma; işaret 'teyit_ver' →
    kod DOĞRU, CFI kuyruğuna zorla (4536B vakası). Bugün DAHİL (17:00'da gün bitti)."""
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import launch_esle as _le
    coklu = _le.esle_coklu(tarihler)
    gun_isaret = {}
    for t in tarihler:
        gun_isaret[t] = {r['referans']: r['durum'] for r in conn.execute(
            "SELECT referans, durum FROM as400_teyit_isaret WHERE kapsam='gun' AND uretim_tarihi=?",
            (t,)).fetchall()}
    # Hurda yoksay işaretleri (kapsam='cop', 2026-09-14): o günün hurdası COP'a gitmez
    cop_yoksay = set()
    for t in tarihler:
        for r in conn.execute(
                "SELECT referans FROM as400_teyit_isaret WHERE kapsam='cop' AND uretim_tarihi=?", (t,)).fetchall():
            cop_yoksay.add(f"{t}|{r['referans']}")
    cop_verildi = {f"{r['uretim_tarihi']}|{r['launch_no']}" for r in conn.execute(
        "SELECT uretim_tarihi, launch_no FROM as400_teyit_log WHERE yil='CO' AND sonuc='ok'").fetchall()}

    launchQ, cfiQ, copQ, sabah = [], [], [], []

    def isr(t, r):
        # ekli yazım ('X 1.op') KENDİ ekiyle aranır — ana ürünün işaretini almaz (2026-12-01)
        d = gun_isaret.get(t, {}).get(_le.isaret_anahtari(r.get('referans', '')), '')
        # gönderim hatası → otomatik tekrar YOK; 'gerek_yok' = BU SEFERLİK teyit gerekmez
        # (kullanıcı 2026-11-13) → o gün dokunulmaz, sonraki günler normal akar
        return 'kontrol' if d in ('hata', 'gerek_yok') else d

    def sabaha(tip, t, r, neden, launch=''):
        sabah.append({'tip': tip, 'tarih': t, 'bolum': r.get('bolum', ''),
                      'referans': r.get('referans', ''), 'adet': r.get('adet', 0),
                      'launch': launch, 'neden': neden})

    def cfiye(t, r, article=''):
        # SADECE HURDA satırı (ok_adet=0, nok_adet>0) — 2026-07-31: bu satırlar
        # artık listeden düşmüyor, ama teyit edilecek adetleri YOK. Kuyruğa
        # girerlerse gönderim 'Geçersiz satır parametresi' hatası üretir; hurdaları
        # zaten aşağıdaki COP fazında toplanır. ACIK kolunda aynı kapı zaten var.
        _adet = _oto_gonderilecek_adet(r)
        if _adet <= 0:
            return
        # TESİS DE ŞART (kullanıcı 2026-08-26 hata bildirimi): depo kodu
        # (lokasyon, bolum) ikilisiyle çözülüyor. Burada yalnız 'bolum'
        # gönderiliyordu; kapsam ('', 'plastik') olarak çıkıp zorunlu kapsamla
        # eşleşmiyor ve TK2 varsayılanına (01D) düşüyordu — TK1 plastik
        # teyitleri YANLIŞ DEPOYA yazıldı.
        cfiQ.append({'referans': r['referans'], 'article': (article or r['referans']),
                     'adet': _adet, 'uretim_tarihi': t,
                     'tesis': r.get('tesis', ''), 'bolum': r.get('bolum', '')})

    def kapasite_asti(t, r):
        """Kapasite aşımı → oto koşuda HİÇBİR kuyruğa girmez, sabah kontrole düşer.
        UI ile aynı kural (2026-07-30): cycle time tanımlı + vardiya süresinde
        fiziken üretilemeyecek adet. '➕ teyit ver' işareti kullanıcı onayıdır."""
        k = r.get('kapasite_asim')
        if not k or isr(t, r) == 'teyit_ver':
            return False
        sabaha('kapasite', t, r,
               f"ADET ŞÜPHELİ: {k.get('adet')} adet × {k.get('ct')} sn = "
               f"{k.get('gerekli_saat')} saat gerekir, vardiya "
               f"{round((k.get('sure_dk') or 0) / 60.0, 1)} saat — makul üst sınır "
               f"~{k.get('azami')} adet. Operatör kaydını düzeltin ya da ➕ teyit ver ile onaylayın.",
               (( r.get('launchlar') or [{}])[0] or {}).get('launch', ''))
        return True

    for t in tarihler:
        L = coklu.get(t) or {}
        for r in L.get('ACIK', []):
            ls = r.get('launchlar') or []
            if any(l.get('zaten_teyitli') == 'kesin' for l in ls):
                continue
            # SATIR düzeyi teyit: teyit KENDİ koduna CFI ile verilmiş olabilir —
            # launch'ın article'ında görünmez (2026-07-30, 6175B vakası).
            if r.get('zaten_teyitli') == 'kesin':
                continue
            if kapasite_asti(t, r):
                continue
            im = isr(t, r)
            if im == 'kontrol':
                continue
            temiz = [l for l in ls if not l.get('zombi')]
            if not temiz and im == 'teyit_ver' and ls:
                # ZOMBİ + '➕ teyit ver' (kullanıcı 2026-10-02): launch adedini aşan
                # üretim yine de teyit edilir; kalan ≤ 0 olduğundan bayrak S (kapat).
                temiz = ls
            if not temiz:
                sabaha('zombi', t, r, 'Launch kalanı ≤ 0 (S unutulmuş olabilir) — elle S ile kapatın',
                       (ls[0] or {}).get('launch', '') if ls else '')
                continue
            # 'olasi' şüphesi kullanıcı ➕ teyit ver işaretiyle EZİLEBİLİR (karar insanın)
            # Launch article'ı VEYA satırın kendi kodu 'olasi' ise elle kontrol.
            if ((any(l.get('zaten_teyitli') == 'olasi' for l in ls)
                 or r.get('zaten_teyitli') == 'olasi') and im != 'teyit_ver'):
                sabaha('olasi', t, r, 'Kısmi/uyuşmayan teyit görünüyor — elle kontrol edin',
                       temiz[0].get('launch', ''))
                continue
            adet = _oto_gonderilecek_adet(r, min(temiz, key=_launch_sira))
            if adet <= 0:
                continue
            # Birden çok açık launch: eskiden yeniye dağıt (bkz. _launch_dagit)
            for l, pay, bayrak in _launch_dagit(temiz, adet):
                launchQ.append({'yil': l['red2'], 'no': l['renu'], 'article': l['article'],
                                'referans': r['referans'], 'adet': pay, 'uretim_tarihi': t,
                                'bayrak': bayrak})
        for r in L.get('SUPHELI', []):
            ls = r.get('launchlar') or []
            if any(l.get('zaten_teyitli') == 'kesin' for l in ls):
                continue
            # SATIR düzeyi teyit: varyantta teyit KENDİ koduna CFI ile verilmiş
            # olabilir (2026-07-30, 6175B) — launch article'ında görünmez.
            if r.get('zaten_teyitli') == 'kesin':
                continue
            if kapasite_asti(t, r):
                continue
            im = isr(t, r)
            if im == 'kontrol':
                continue
            if r.get('zaten_teyitli') == 'olasi' and im != 'teyit_ver':
                sabaha('olasi', t, r, 'Kısmi/uyuşmayan teyit görünüyor — elle kontrol edin',
                       (ls[0] or {}).get('launch', '') if ls else '')
                continue
            if im == 'teyit_ver':
                cfiye(t, r)   # kullanıcı 'kod doğru' dedi → kendi koduna CFI
                continue
            sabaha('varyant', t, r, 'Yazım/varyant farkı — panelden 🔁 düzelt ya da ➕ teyit ver',
                   (ls[0] or {}).get('launch', '') if ls else '')
        for kat in ('OPR10', 'YOK'):
            for r in L.get(kat, []):
                if r.get('zaten_teyitli') == 'kesin':
                    continue
                if kapasite_asti(t, r):
                    continue
                im = isr(t, r)
                if im == 'kontrol':
                    continue
                if r.get('zaten_teyitli') == 'olasi' and im != 'teyit_ver':
                    sabaha('olasi', t, r, 'Kısmi/uyuşmayan teyit görünüyor — elle kontrol edin')
                    continue
                art = ''
                if kat == 'OPR10':
                    ls = r.get('launchlar') or []
                    art = (ls[0] or {}).get('article', '') if ls else ''
                cfiye(t, r, art)
        for r in L.get('KAPALI', []):
            im = isr(t, r)
            if r.get('zaten_teyitli') == 'kesin' or im == 'kontrol':
                continue
            if kapasite_asti(t, r):
                continue
            if im == 'teyit_ver':
                cfiye(t, r)
            # değilse: TK1 akışı (durum 45/50) — bilgi, sabah listesini şişirme
        for r in L.get('ARAOP', []):
            if isr(t, r) == 'teyit_ver':
                cfiye(t, r)
        # ── Hurda → COP (HARIC ve ARAOP hariç tüm kovalar) ──
        for kat, rows in L.items():
            if kat in ('HARIC', 'ARAOP'):
                continue
            for r in rows:
                try:
                    h = int(round(float(r.get('hurda') or 0)))
                except (TypeError, ValueError):
                    h = 0
                if h <= 0:
                    continue
                if f"{t}|{_le.kanonik(r.get('referans', ''))}" in cop_yoksay:
                    continue        # panelden 'yoksay' işaretli hurda (2026-09-14)
                if gun_isaret.get(t, {}).get(_le.kanonik(r.get('referans', ''))) == 'gerek_yok':
                    continue        # bu seferlik teyit gerekmez = o gün kalıcı işaret gibi: COP da yok
                ls = r.get('launchlar') or []
                if kat == 'SUPHELI':
                    sabaha('cop_supheli', t, r, f'Hurda {h} adet: varyant eşleşme — COP kodunu doğrulayıp elle gönderin')
                    continue
                art = ((ls[0] or {}).get('article') or r['referans']) if ls else r['referans']
                if f'{t}|{art}' in cop_verildi:
                    continue
                # TESİS DE ŞART (2026-10-08): hurda deposu (tesis, bölüm) ile çözülür
                copQ.append({'referans': r['referans'], 'article': art, 'adet': h,
                             'uretim_tarihi': t, 'bolum': r.get('bolum', ''),
                             'tesis': r.get('tesis', '')})
    return launchQ, cfiQ, copQ, sabah


def _erken_teyit_adaylari(conn, tarih, gecikme_dk):
    """ERKEN TEYİT adayı referanslar (2026-08-18).

    Aday olmanın şartları:
      1) O günün üretimi, teyit kapsamındaki bölüm + TK2 (launch_esle ile aynı kapsam)
      2) Referansın O GÜNKÜ TÜM kayıtları 'tamamlandı' işaretli.
         NEDEN "tümü": kuyruk motoru (gun_uretimi) satırları REFERANS BAZINDA
         toplar. Referansın açık (devam eden) bir kaydı varken teyit gönderirsek
         o an ki kısmi adet gider, kalanı gün sonunda FARK olarak takılır.
         Aynı referansa sonradan DÖNÜLÜRSE yeni kayıt açılır ve o kayıt
         tamamlanana kadar aday listesinden düşer — kendiliğinden doğru.
      3) İşaretten bu yana gecikme_dk geçmiş (operatör adedi düzeltebilsin /
         işareti geri alabilsin diye bilerek bekleniyor)
      4) ok_adet > 0 (yalnız hurdalı satır teyit almaz)
      5) O gün + o referans için as400_teyit_log'da BAŞARILI kayıt yok
         (COP hariç — yil='CO' hurda hareketidir, üretim teyidi değil)

    Döner: {kanonik_referans: {'referans','toplam','son_ts'}}
    """
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le
    except Exception as e:
        print(f'[ERKEN] launch_esle yüklenemedi: {e}')
        return {}
    bolumler = _le.LAUNCH_BOLUMLERI
    try:
        rows = conn.execute(f"""
            SELECT u.referans_kodu ref,
                   SUM(COALESCE(u.ok_adet,0)) toplam,
                   MAX(u.tamamlandi_ts) son_ts,
                   SUM(CASE WHEN COALESCE(u.tamamlandi,0)=1 THEN 0 ELSE 1 END) acik
            FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id
            WHERE v.tarih = ?
              AND COALESCE(v.lokasyon,'TK2') = ?
              AND COALESCE(v.bolum,'kaynak') IN ({','.join('?'*len(bolumler))})
              AND u.referans_kodu IS NOT NULL AND u.referans_kodu != ''
            GROUP BY u.referans_kodu
            HAVING acik = 0 AND toplam > 0 AND son_ts IS NOT NULL
               AND son_ts <= datetime('now','localtime', ?)
        """, (tarih, _le.LOKASYON) + tuple(bolumler) + (f'-{int(gecikme_dk)} minutes',)).fetchall()
    except Exception as e:
        print(f'[ERKEN] aday sorgusu hatası: {e}')
        return {}
    # Zaten teyit edilmişleri düş (bosuna robot koşturma)
    teyitli = set()
    try:
        for r in conn.execute(
            "SELECT referans FROM as400_teyit_log "
            "WHERE uretim_tarihi=? AND sonuc='ok' AND yil <> 'CO'", (tarih,)).fetchall():
            teyitli.add(_le.kanonik(r['referans']))
    except Exception:
        pass
    adaylar = {}
    for r in rows:
        kn = _le.kanonik(r['ref'])
        if kn in teyitli:
            continue
        adaylar[kn] = {'referans': r['ref'], 'toplam': r['toplam'], 'son_ts': r['son_ts']}
    return adaylar


def _mutabakat_farklari(conn, tarih):
    """GÜN SONU MUTABAKATI (2026-08-18): o gün teyit EDİLEN adet ile üretim
    kaydındaki GÜNCEL adet tutuyor mu?

    Gerekçe (kullanıcı): erken teyit gün içinde gidiyor, ama operatör gün sonunda
    adedi değiştirebiliyor. Değişikliği kimse fark etmezse ERP ile üretim kaydı
    kalıcı olarak ayrışır.

    Döner: [{'referans','uretim','teyit','fark'}] — yalnız fark != 0 olanlar.
      fark > 0  → EKSİK teyit (gün sonu adet arttı) → farkı göndermek GEREKİR
      fark < 0  → FAZLA teyit (adet düşürüldü) → ERP'de fazla stok var; geri almak
                  NEGATİF hareket demektir, otomatik YAPILMAZ, yalnız raporlanır.
    COP (yil='CO') hurda hareketidir, üretim teyidi sayılmaz — hesaba katılmaz.
    """
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import launch_esle as _le
    bolumler = _le.LAUNCH_BOLUMLERI
    uretim = {}
    for r in conn.execute(f"""
            SELECT u.referans_kodu ref, SUM(COALESCE(u.ok_adet,0)) toplam
            FROM uretim_kayitlari u JOIN vardiyalar v ON v.id = u.vardiya_id
            WHERE v.tarih = ? AND COALESCE(v.lokasyon,'TK2') = ?
              AND COALESCE(v.bolum,'kaynak') IN ({','.join('?'*len(bolumler))})
              AND u.referans_kodu IS NOT NULL AND u.referans_kodu != ''
            GROUP BY u.referans_kodu""",
            (tarih, _le.LOKASYON) + tuple(bolumler)).fetchall():
        kn = _le.kanonik(r['ref'])
        g = uretim.setdefault(kn, {'referans': r['ref'], 'uretim': 0, 'teyit': 0})
        g['uretim'] += int(r['toplam'] or 0)
    for r in conn.execute(
            "SELECT referans, SUM(CAST(adet AS INTEGER)) tp FROM as400_teyit_log "
            "WHERE uretim_tarihi=? AND sonuc='ok' AND yil <> 'CO' "
            "GROUP BY referans", (tarih,)).fetchall():
        kn = _le.kanonik(r['referans'])
        g = uretim.setdefault(kn, {'referans': r['referans'], 'uretim': 0, 'teyit': 0})
        g['teyit'] += int(r['tp'] or 0)
    out = []
    for kn, g in uretim.items():
        fark = g['uretim'] - g['teyit']
        if fark != 0:
            out.append({**g, 'kanonik': kn, 'fark': fark})
    out.sort(key=lambda x: -abs(x['fark']))
    return out


def _mutabakat_uygula(conn, tarih, kullanici='oto-mutabakat'):
    """Farkları işle: ARTAN farkı gönder, AZALANI yalnız raporla.

    Artan fark için satır, o günün AS400 eşlemesinden kurulur (açık launch varsa
    launch teyidi, yoksa CFI) ama ADET = FARK'tır — tam adet DEĞİL. Tam adedi
    tekrar göndermek mükerrer olurdu; zaten mükerrer frenleri de reddederdi.
    Döner: (gonderilen_sonuclar, rapor_satirlari)
    """
    farklar = _mutabakat_farklari(conn, tarih)
    if not farklar:
        return [], []
    import sys as _sys
    _d = os.path.join(KOK, 'as400')
    if _d not in _sys.path:
        _sys.path.insert(0, _d)
    import launch_esle as _le
    try:
        gun = _le.esle_coklu([tarih])[tarih]
    except Exception as e:
        return [], [{**f, 'karar': f'AS400 eşlemesi okunamadı: {e}'} for f in farklar]

    # kanonik referans -> (kategori, satir)
    harita = {}
    for kat, satirlar in gun.items():
        for r in satirlar:
            kn = _le.kanonik(r.get('referans') or '')
            # Ara op ('X 1.op') ile ana ürün (X) aynı kanonik koda düşer; ERP farkı ana
            # ürünündür → ana ürün satırı tercih edilir (2026-12-01)
            if kn not in harita or (harita[kn][0] == 'ARAOP' and kat != 'ARAOP'):
                harita[kn] = (kat, r)
    # O günün kullanıcı işaretleri (kuyrukla aynı kaynak) — kalıcı 'gerek_yok'
    # zaten HARIC kategorisi olarak geliyor. Anahtar isaret_anahtari (saklandığı gibi).
    gun_isaret = {(r['referans'] or ''): ('kontrol' if r['durum'] == 'hata' else r['durum'])
                  for r in conn.execute(
        "SELECT referans, durum FROM as400_teyit_isaret WHERE kapsam='gun' AND uretim_tarihi=?",
        (tarih,)).fetchall()}

    launchQ, cfiQ, rapor = [], [], []
    for f in farklar:
        if f['fark'] < 0:
            rapor.append({**f, 'karar': "FAZLA TEYİT — ERP'de fazla stok var, "
                                        "geri alma NEGATİF hareket gerektirir, elle düzeltin"})
            continue
        # MUTABAKAT YALNIZ TAMAMLAR (2026-10-12, 94.PBL.57-20 olayı): kod 03.09'dan
        # beri kalıcı 'teyit gerekmez' işaretliydi; kuyruk ona dokunmuyordu ama
        # mutabakat "üretim 24 / teyit 0 → fark 24" deyip 01.10'da CFI gönderdi.
        # Mutabakatın işi gün içinde KISMİ teyit almış kodun artan adedini
        # göndermek. O gün hiç teyit almamış kodda karar normal kuyruğundur —
        # göndermediyse bir sebebi var (işaret, ara op, sabah kontrol, kapasite …).
        if f['teyit'] <= 0:
            continue
        kat_satir = harita.get(f['kanonik'])
        if not kat_satir:
            rapor.append({**f, 'karar': 'Eksik teyit ama AS400 eşlemesi bulunamadı — elle bakın'})
            continue
        kat, r = kat_satir
        im = gun_isaret.get(_le.isaret_anahtari(r.get('referans') or ''), '')
        if kat == 'HARIC':
            rapor.append({**f, 'karar': 'Teyit gerekmez işaretli / teyit dışı — fark GÖNDERİLMEDİ'})
            continue
        if kat in ('ARAOP', 'KAPALI') and im != 'teyit_ver':
            rapor.append({**f, 'karar': f'{kat} kovasında (➕ teyit ver işareti yok) — fark GÖNDERİLMEDİ'})
            continue
        if im == 'kontrol':
            rapor.append({**f, 'karar': "O gün '✓ kontrol edildi' işaretli — fark GÖNDERİLMEDİ"})
            continue
        launchlar = [l for l in (r.get('launchlar') or []) if l.get('durum') == 40]
        if launchlar:
            # Eskiden yeniye dağıt (kullanıcı 2026-10-20); kalanı biten launch zombi
            # sayılır — hepsi zombiyse eskisi gibi tümüne bakılır.
            parcalar = _launch_dagit([l for l in launchlar if not l.get('zombi')] or launchlar,
                                     f['fark'])
            for l, pay, bayrak in parcalar:
                launchQ.append({'uretim_tarihi': tarih, 'yil': l['red2'], 'no': l['renu'],
                                'article': l['article'], 'referans': r['referans'],
                                'adet': pay, 'bayrak': bayrak})
            rapor.append({**f, 'karar': 'EKSİK TEYİT → ' + ', '.join(
                f'launch {l["launch"]} ile {pay} adet' + (' (S)' if b == 'S' else '')
                for l, pay, b in parcalar) + ' gönderildi'})
        else:
            # tesis/bolum ŞART — depo kodu bunlarla çözülür (bkz. _cfi_depo_kodlari)
            cfiQ.append({'uretim_tarihi': tarih, 'referans': r['referans'],
                         'article': r['referans'], 'adet': f['fark'],
                         'tesis': r.get('tesis', ''), 'bolum': r.get('bolum', '')})
            rapor.append({**f, 'karar': f'EKSİK TEYİT → CFI ile {f["fark"]} adet gönderildi'})
    sonuclar = []
    if launchQ:
        sonuclar += [{**x, 'faz': 'mutabakat-launch'} for x in
                     _teyit_gonder_calistir(conn, launchQ, kullanici)]
    if cfiQ:
        sonuclar += [{**x, 'faz': 'mutabakat-cfi'} for x in
                     _cfi_gonder_calistir(conn, cfiQ, kullanici)]
    return sonuclar, rapor


def erken_teyit_job():
    """Gün İÇİ teyit: 'tamamlandı' işaretli referansları gecikme sonrası gönderir.

    Kuyruk motoru YENİDEN YAZILMAZ — _oto_kuyruk_olustur (17:10 koşusuyla ORTAK)
    bugünün kuyruğunu kurar, biz yalnız ADAY referanslara süzeriz. Üçüncü bir
    kova mantığı kopyası çıkarmak drift riskidir (bkz. _oto_kuyruk_olustur notu).
    """
    cfg = _oto_config().get('erken_teyit') or {}
    if not cfg.get('etkin'):
        return
    if _ekran_robotu_gerekli() and not _teyit_agent_var():
        return          # robot yolu gerekli ama agent yok — sessiz geç (import canlıysa agent aranmaz)
    if (_import_canli('teyit_import') or _import_canli('cfi_import', 'CFI')) and _import_program_kapali():
        return          # İtalya'daki program henüz açılmadı (TR 08:00 öncesi) — 2 dk'da bir boşuna yazma (2026-11-13)
    bugun = date.today().isoformat()
    conn = db_connect()
    try:
        adaylar = _erken_teyit_adaylari(conn, bugun, cfg.get('gecikme_dk', 5))
        if not adaylar:
            return
        # Kilit BEKLEMEDEN alınır: meşguls (elle gönderim / 17:10) bir sonraki tura kalsın.
        if not _AS400_KILIT.acquire(blocking=False):
            print(f'[ERKEN] AS400 meşgul — {len(adaylar)} aday sonraki tura ertelendi')
            return
        try:
            _AS400_DURDUR.clear()
            try:
                launchQ, cfiQ, copQ, _sabah = _oto_kuyruk_olustur(conn, [bugun])
            except Exception as e:
                print(f'[ERKEN] kuyruk oluşturulamadı: {e}')
                return
            import launch_esle as _le

            def _suz(kuyruk):
                return [r for r in kuyruk
                        if _le.kanonik(r.get('referans') or '') in adaylar]
            lq, cq = _suz(launchQ), _suz(cfiQ)
            # COP (hurda) erken fazda GÖNDERİLMEZ: hurda gün sonunda tek seferde
            # girilir (17:10 koşusunun COP fazı) — gün içinde ekranlar arası mekik
            # dokumamak için alınmış karar (2026-07-23) burada da geçerli.
            if not lq and not cq:
                return
            print(f'[ERKEN] {len(lq)} launch + {len(cq)} CFI gönderiliyor '
                  f'(adaylar: {", ".join(a["referans"] for a in adaylar.values())})')
            sonuclar = []
            if lq:
                sonuclar += [{**r, 'faz': 'launch'} for r in
                             _teyit_gonder_calistir(conn, lq, 'oto-erken')]
            if cq:
                sonuclar += [{**r, 'faz': 'cfi'} for r in
                             _cfi_gonder_calistir(conn, cq, 'oto-erken')]
            ok = sum(1 for r in sonuclar if r.get('sonuc') == 'ok')
            print(f'[ERKEN] sonuç: {ok} ok / {len(sonuclar)} satır')
            try:
                _oto_kosu_kaydet(conn, 'erken', sonuclar, [],
                                 f'Erken teyit: {ok}/{len(sonuclar)} ok')
            except Exception:
                pass
        finally:
            _AS400_DURDUR.clear()
            _AS400_KILIT.release()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def oto_teyit_job():
    """17:10 — günün tüm teyit kuyruğu: launch (A/S) → CFI → COP."""
    cfg = _oto_config()['oto_teyit']
    if not cfg.get('etkin'):
        print('[OTO-TEYIT] kapalı (oto_config) — atlandı')
        _oto_atlandi_kaydet('teyit', 'ATLANDI: oto teyit KAPALI (oto_config)',
                            'Ayar kapalı — Sabah Kontrol panelinden aç.')
        return
    if _ekran_robotu_gerekli() and not _teyit_agent_var():
        print('[OTO-TEYIT] teyit-agent yok — bu makine robot koşusu için yapılandırılmamış, atlandı')
        _oto_atlandi_kaydet('teyit', 'ATLANDI: teyit-agent kapalı (PCOMM/Session B yok)',
                            'teyit-agent 127.0.0.1:5010 yanıt vermedi — RDP oturumunda PCOMM+agent açık olmalı.')
        return
    gunler = max(1, min(7, int(cfg.get('gunler') or 3)))
    tarihler = [date.today().isoformat()] + [(date.today() - timedelta(days=i)).isoformat()
                                             for i in range(1, gunler + 1)]
    conn = db_connect()
    try:
        if not _kilit_bekleyerek_al(45 * 60, 'OTO-TEYIT'):
            _oto_kosu_kaydet(conn, 'teyit', [], [{'neden': 'AS400 kilidi 45 dk boşalmadı — koşu yapılamadı'}],
                             'HATA: kilit alınamadı')
            return
        try:
            _AS400_DURDUR.clear()
            try:
                launchQ, cfiQ, copQ, sabah = _oto_kuyruk_olustur(conn, tarihler)
            except Exception as e:
                _oto_kosu_kaydet(conn, 'teyit', [], [{'neden': f'Kuyruk oluşturulamadı: {e}'}],
                                 f'HATA: AS400 eşleme başarısız ({e})')
                return
            sonuclar = []
            mutabakat_rapor = []
            for faz, kuyruk in (('launch', launchQ), ('cfi', cfiQ), ('cop', copQ)):
                if _AS400_DURDUR.is_set():
                    break
                if not kuyruk:
                    continue
                if faz == 'launch':
                    s = _teyit_gonder_calistir(conn, kuyruk, 'oto-17:10')
                elif faz == 'cfi':
                    s = _cfi_gonder_calistir(conn, kuyruk, 'oto-17:10')
                else:
                    s = _cop_gonder_calistir(conn, kuyruk, 'oto-17:10')
                sonuclar += [{**r, 'faz': faz} for r in s]
            # GÜN SONU MUTABAKATI (2026-08-18) — normal kuyruktan SONRA.
            # Erken teyit gün içinde kısmi adet göndermiş olabilir; operatör gün
            # sonunda adedi değiştirmiş olabilir. Burada teyit edilen toplam ile
            # üretim kaydı karşılaştırılır: ARTAN fark gönderilir, AZALAN yalnız
            # raporlanır (negatif hareket otomatik yapılmaz).
            if not _AS400_DURDUR.is_set():
                try:
                    _ms, mutabakat_rapor = _mutabakat_uygula(conn, date.today().isoformat())
                    sonuclar += _ms
                    for _r in mutabakat_rapor:
                        print(f"[MUTABAKAT] {_r['referans']}: üretim {_r['uretim']} / "
                              f"teyit {_r['teyit']} / fark {_r['fark']:+d} — {_r['karar']}")
                except Exception as _e:
                    print(f'[MUTABAKAT] hata: {_e}')
        finally:
            _AS400_DURDUR.clear()
            _AS400_KILIT.release()
        # Hatalı gönderimler de sabah kontrolüne düşsün
        for r in sonuclar:
            if r.get('sonuc') == 'hata':
                sabah.append({'tip': 'gonderim_hata', 'tarih': r.get('uretim_tarihi', ''),
                              'bolum': r.get('bolum', ''), 'referans': r.get('referans', ''),
                              'adet': r.get('adet', 0), 'launch': r.get('no', '') or r.get('article', ''),
                              'neden': f"{r.get('faz', '')}: {r.get('mesaj', '')}"})
        ok_n = sum(1 for r in sonuclar if r.get('sonuc') == 'ok')
        atl_n = sum(1 for r in sonuclar if r.get('sonuc') == 'atlandi')
        _oto_kosu_kaydet(conn, 'teyit', sonuclar, sabah,
                         f'{len(launchQ)} launch + {len(cfiQ)} CFI + {len(copQ)} COP kuyruğa alındı: '
                         f'{ok_n} ok, {atl_n} atlandı'
                         + (f', {len(sabah)} satır sabah kontrole ayrıldı' if sabah else ''))
    finally:
        conn.close()


@app.route('/api/as400/oto_kosu', methods=['GET'])
@panel_gerekli(izin='as400-teyit')
def as400_oto_kosu():
    """Sabah Kontrol paneli: son otomatik koşular (16:45 transfer + 17:10 teyit)."""
    try:
        limit = max(1, min(30, int(request.args.get('limit') or 6)))
    except (TypeError, ValueError):
        limit = 6
    conn = get_db()
    _oto_config()          # taze oku — bozuksa _OTO_CONFIG_HATA dolar
    kosular = []
    try:
        for r in conn.execute(
                "SELECT id, tur, ozet, detay, ok, hata, atlandi, kontrol, created_at "
                "FROM as400_oto_kosu ORDER BY id DESC LIMIT ?", (limit,)).fetchall():
            d = dict(r)
            try:
                d['detay'] = json.loads(d.get('detay') or '{}')
            except Exception:
                d['detay'] = {}
            kosular.append(d)
    except Exception as e:
        return jsonify({'hata': str(e)}), 500

    # ── ÇÖZÜLMÜŞ SATIRLARI İŞARETLE (2026-07-30, kullanıcı: "kontrol kısmında
    # düzeltilen şeyleri göstermeyelim") ─────────────────────────────────────
    # Sabah kontrol listesi koşu ANINDA donuyor: o gün emin olunamayan satırlar
    # JSON'a yazılıyor ve bir daha güncellenmiyordu. Sonradan teyit verilse veya
    # kullanıcı "gerek yok"/"kontrol edildi" işaretlese bile satır listede
    # kalıyor, panel çözülmüş işleri bekliyormuş gibi gösteriyordu.
    # Burada her satır CANLI durumla karşılaştırılır; çözülmüşler cozuldu=True
    # alır ve panelde gizlenir (sayısı ayrıca bildirilir — sessiz kesme yok).
    try:
        import sys as _sys
        _d = os.path.join(KOK, 'as400')
        if _d not in _sys.path:
            _sys.path.insert(0, _d)
        import launch_esle as _le

        # (üretim günü, kanonik kod) → o güne o koda BAŞARILI gönderim yapılmış
        basarili = set()
        for r in conn.execute(
                "SELECT uretim_tarihi, referans, article FROM as400_teyit_log WHERE sonuc='ok'").fetchall():
            for kod in (r['referans'], r['article']):
                if kod:
                    basarili.add((r['uretim_tarihi'] or '', _le.kanonik(kod)))
        # kullanıcı işaretleri: kalıcı 'gerek_yok' + o güne özel her işaret
        kalici = _le.kalici_haric_set()
        gunluk = set()
        for r in conn.execute(
                "SELECT uretim_tarihi, referans FROM as400_teyit_isaret WHERE kapsam='gun' "
                "AND durum <> 'hata'").fetchall():
            gunluk.add((r['uretim_tarihi'] or '', r['referans'] or ''))   # isaret_anahtari olarak saklı

        # ERP KANALI (2026-07-30, 94.ltk.704 olayı): robot hareketi ERP'ye YAZDIĞI
        # hâlde ekran doğrulaması tutmazsa log'a 'hata' düşer ve satır sonsuza
        # kadar "kontrol bekliyor" görünür. 704'te ERP'de 07-29 CFI 24 vardı ama
        # panel hata gösteriyordu. Kendi log'umuz tek kanal olamaz — ERP'ye de bak.
        # Sorgu yalnız listede GERÇEKTEN açık kalan kodlar için yapılır (pahalı).
        acik_adaylar = set()
        for k in kosular:
            for s in ((k.get('detay') or {}).get('sabah_kontrol') or []):
                kod = (s.get('referans') or s.get('article') or '').strip()
                kn = _le.kanonik(kod)
                if kod and kn and kn not in kalici and (s.get('tarih') or '', kn) not in basarili \
                        and (s.get('tarih') or '', _le.isaret_anahtari(kod)) not in gunluk:
                    # ERP sorgusu TAM eşleşme; operatör kodu küçük harfle yazmış
                    # olabilir (94.ltk.704 ⇄ ERP'de 94.LTK.704). Her iki yazımı da
                    # sor — sonuç zaten kanonik anahtarla toplanıyor.
                    acik_adaylar.add(kod)
                    acik_adaylar.add(kod.upper())
        erp_hrk = {}
        if acik_adaylar:
            try:
                erp_hrk = _le.teyit_hareketleri(sorted(acik_adaylar)) or {}
            except Exception as _e:
                print(f'[oto_kosu] ERP kanali atlandi: {_e}')

        for k in kosular:
            sabah = (k.get('detay') or {}).get('sabah_kontrol') or []
            acik = 0
            for s in sabah:
                kn = _le.kanonik(s.get('referans') or s.get('article') or '')
                t = s.get('tarih') or ''
                if not kn:
                    acik += 1
                    continue
                if kn in kalici:
                    s['cozuldu'], s['cozum'] = True, 'kalıcı olarak "teyit gerekmez" işaretli'
                elif (t, kn) in basarili:
                    s['cozuldu'], s['cozum'] = True, 'bu üretim günü için teyit sonradan verilmiş'
                elif (t, kn) in gunluk:
                    s['cozuldu'], s['cozum'] = True, 'panelden elle işaretlenmiş'
                else:
                    # ERP'de üretim gününde VEYA sonrasında bu adetle hareket var mı?
                    _h = [x for x in (erp_hrk.get(kn) or [])
                          if (not t or x.get('tarih', '') >= t)
                          and abs(float(x.get('adet') or 0) - float(s.get('adet') or 0)) < 0.001]
                    if _h:
                        s['cozuldu'] = True
                        s['cozum'] = (f"ERP'de kayıtlı: {_h[0]['tarih']} · {_h[0].get('tur', '')} "
                                      f"{_h[0]['adet']:g} adet (robot yazdı, ekran doğrulaması tutmamış)")
                    else:
                        acik += 1
            k['acik_kontrol'] = acik
            k['cozulen_kontrol'] = len(sabah) - acik
    except Exception as e:
        # Tespit edilemezse hiçbir satır gizlenmez (güvenli yön: eksik gösterme)
        print(f'[oto_kosu] cozuldu tespiti atlandi: {e}')

    # config_hata: oto_config.json bozuksa panel bunu GOSTERIR. Aksi halde tek bir
    # eksik virgul tum ayarlari varsayilana dusurur ve kullanici farketmez.
    _ajan = _teyit_agent_durum()
    return jsonify({'kosular': kosular, 'config': _oto_config(),
                    'config_hata': dict(_OTO_CONFIG_HATA),
                    'agent': _ajan['agent'], 'gozcu': _ajan['gozcu'],
                    'ekran_robotu': _ekran_robotu_gerekli()})


@app.route('/api/as400/oto_config', methods=['POST'])
@panel_gerekli(izin='as400-teyit')
def as400_oto_config_degistir():
    """Oto koşu aç/kapat (+ transfer dryrun). Body: {tur, etkin?, dryrun?}.
    Saat değişikliği DOSYADAN yapılır ve restart ister (thread saati startta okur)."""
    data = request.get_json(silent=True) or {}
    tur = (data.get('tur') or '').strip()
    if tur not in _OTO_VARSAYILAN:
        return jsonify({'hata': f'geçersiz tur: {tur}'}), 400
    cfg = _oto_config()
    if 'etkin' in data:
        cfg[tur]['etkin'] = bool(data.get('etkin'))
    if 'dryrun' in data and tur == 'transfer_iptal':
        cfg[tur]['dryrun'] = bool(data.get('dryrun'))
    if 'oturum' in data and tur == 'transfer_iptal':
        ot = str(data.get('oturum') or '').strip().upper()
        if not re.fullmatch(r'[A-Z]', ot):
            return jsonify({'hata': 'oturum tek harf olmalı (A–Z)'}), 400
        cfg[tur]['oturum'] = ot
    # CFI IMPORT'A GEÇİŞ (kullanıcı 2026-09-09, Stefano "start with CFI"):
    # panelden tek düğmeyle etkin + canli_onay + dogrulama_bmmaf0 birlikte
    # açılır/kapanır — sunucuda JSON elle düzenlenmesin (bozuk config dersi).
    # kutuphane/tablo/causals DOSYADAN: IT sözleşmesi, panelden değişmez.
    if tur in ('cfi_import', 'teyit_import'):
        # teyit_import'ta dogrulama_bmmaf0 YOK: teyidin doğrulaması launch'ın
        # teyitli adedinden (BPROF0) okunur, ayrı bayrak gerekmiyor.
        for k in (('canli_onay', 'dogrulama_bmmaf0') if tur == 'cfi_import'
                  else ('canli_onay',)):
            if k in data:
                cfg[tur][k] = bool(data.get(k))
        # COP'u da import'a al / robota döndür (Simone 2026-10-07). Yalnız bu iki
        # liste kabul edilir — causal adı panelden serbest yazılamaz.
        if tur == 'cfi_import' and 'cop' in data:
            cfg[tur]['causals'] = ['CFI', 'COP'] if data.get('cop') else ['CFI']
    try:
        _oto_config_yaz(cfg)
    except Exception as e:
        return jsonify({'hata': f'config yazılamadı: {e}'}), 500
    return jsonify({'basarili': True, 'config': cfg})
