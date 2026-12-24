# -*- coding: utf-8 -*-
"""Kapasite ve Bölüm Kapasitesi sayfaları (hesap: kapasite.py, bolum_kapasite.py)."""
import os

import bolum_kapasite as BKAP
import kapasite as KAP
import kurulum as KUR
from database import get_db as db_connect
from flask import g, jsonify, request

from forge.cekirdek import app, get_db, panel_gerekli
from forge.hatlar import BOLUM_AD, GECERLI_BOLUMLER


# ══ KAPASİTE MODÜLÜ (kullanıcı 2026-09-17) ═════════════════════════════════
# "TK1 ve TK2 kapasite hesabı modülü oluşturalım. Önce bütün referansları AS400'den
#  çekip P olan kodları ayıralım… sonra bölümlere göre ayıracağız… yeni ve tanımlı
#  olmayan referanslar için atama yapabilelim… süre tanımlamaları da gerekecek."
# Sınıflandırma ELLE DEĞİL ROTADAN gelir: ERP'de (BSPEF1) aktif P kodların %92'sinin
# rotası ve saniye cinsinden süresi tanımlı. Panel yalnız eşlemeyi ve istisnaları alır.


# ── BÖLÜM KAPASİTESİ (kullanıcı 2026-10-21) — Ana Veri'ye göre 4 haftalık kişi ihtiyacı ──
# İhtiyaç KAP.talep_senkron'un kapasite_talep tablosundan (AS400 XPRO90), bölüm + süre Ana
# Veri'den. Hesap bolum_kapasite.py'de; gereken kişi / doluluk istemcide (kişi kutusu anlık).
@app.route('/api/bolum_kapasite', methods=['GET'])
@panel_gerekli(izin='kapasite')
def bolum_kapasite_api():
    try:
        hafta = max(1, min(8, int(request.args.get('hafta') or 4)))
    except (TypeError, ValueError):
        hafta = 4
    try:
        return jsonify(BKAP.hesapla(get_db(), hafta))
    except FileNotFoundError:
        return jsonify({'hata': "Ana Veri dosyası (data/AnaVeri.xlsx) yok — önce Referanslar › Ana Veri Yükle"}), 404
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400


@app.route('/api/bolum_kapasite/detay', methods=['GET'])
@panel_gerekli(izin='kapasite')
def bolum_kapasite_detay_api():
    anahtar = (request.args.get('anahtar') or '').strip()
    hafta_no = (request.args.get('hafta') or '').strip()
    if not anahtar or not hafta_no:
        return jsonify({'hata': 'anahtar ve hafta gerekli'}), 400
    try:
        n = max(1, min(8, int(request.args.get('n_hafta') or 4)))
    except (TypeError, ValueError):
        n = 4
    return jsonify({'anahtar': anahtar, 'hafta': hafta_no,
                    'urunler': BKAP.detay(get_db(), anahtar, hafta_no, n)})


@app.route('/api/bolum_kapasite/ayar', methods=['POST'])
@panel_gerekli(izin='kapasite')
def bolum_kapasite_ayar_api():
    """Body: {anahtar, kisi?, gunluk_saat?, verim?, uyum?, birim? (kisi|makine), kurulu?}
    — gönderilmeyen alan korunur."""
    d = request.get_json(silent=True) or {}
    anahtar = str(d.get('anahtar') or '').strip()
    if not anahtar or '|' not in anahtar:
        return jsonify({'hata': 'Geçersiz bölüm'}), 400
    try:
        BKAP.ayar_kaydet(get_db(), anahtar, d.get('kisi'), d.get('gunluk_saat'), d.get('verim'),
                         g.panel_ku['kullanici_adi'], uyum=d.get('uyum'), birim=d.get('birim'),
                         kurulu=d.get('kurulu'))
    except (TypeError, ValueError) as e:
        return jsonify({'hata': f'Geçersiz değer: {e}'}), 400
    return jsonify({'basarili': True})


@app.route('/api/bolum_kapasite/hafta_gun', methods=['POST'])
@panel_gerekli(izin='kapasite')
def bolum_kapasite_hafta_gun_api():
    """Body: {bas: 'YYYY-MM-DD' (pazartesi), gun: 0–7 | null (varsayılana dön)} — tüm bölümlere."""
    d = request.get_json(silent=True) or {}
    try:
        BKAP.hafta_gun_kaydet(get_db(), str(d.get('bas') or '')[:10], d.get('gun'), g.panel_ku['kullanici_adi'])
    except (TypeError, ValueError) as e:
        return jsonify({'hata': f'Geçersiz değer: {e}'}), 400
    return jsonify({'basarili': True})


def bolum_kapasite_talep_job():
    """Her sabah AS400 açık iş emirlerini tazeler — kapasite ekranı bayat ihtiyaçla
    hesaplamasın (eskiden yalnız Ürün Havuzu'ndaki düğmeyle çekiliyordu; 21.10'da
    son çekim 17.09'du)."""
    conn = db_connect()
    try:
        t = KAP.talep_senkron(conn, 'oto')
        print(f"[KAPASITE] açık iş emirleri tazelendi: {t.get('acik', 0)} emir · {t.get('kod', 0)} kod")
    except Exception as e:
        print(f'[KAPASITE] iş emri tazeleme hatası: {e}')
    finally:
        conn.close()


def _kapasite_bolum_gecerli(bolum):
    """Atanabilir bölüm mü? ERP'de olup bizde ÜRETİM BÖLÜMÜ olmayanlar (CNC büküm)
    atanamaz — referans_listesi o bölümü tanımıyor, sessizce yanlış yere yazmayalım."""
    return bolum in GECERLI_BOLUMLER


@app.route('/api/kapasite/ozet', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_ozet_api():
    """Havuz özeti: kaç üretim (P) / fason (A) kodu, kaçının rotası var, kaçı bizde
    tanımlı, kaçının süresi var + son senkron bilgisi."""
    lokasyon = (request.args.get('lokasyon') or '').strip().upper()
    return jsonify(KAP.ozet(get_db(), lokasyon))


@app.route('/api/kapasite/senkron', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_senkron_api():
    """AS400'den ürün havuzunu + rotaları + AÇIK ÜRETİM İHTİYACINI (OPR) çeker.
    ELLE TETİKLENİR: ERP'yi her istekte taramak ne gerekli ne de nazik.
    ?sadece_talep=1 → yalnız OPR listesini tazeler (saniyeler sürer; ürün/rota
    ayda bir değişir, ihtiyaç her gün)."""
    sadece_talep = str(request.args.get('sadece_talep') or '') == '1'
    try:
        if sadece_talep:
            sonuc = {'talep': KAP.talep_senkron(get_db(), g.panel_ku['kullanici_adi'])}
        else:
            sonuc = KAP.senkron(get_db(), g.panel_ku['kullanici_adi'])
            sonuc['turetilen'] = KAP.turet(get_db())
            sonuc['talep'] = KAP.talep_senkron(get_db(), g.panel_ku['kullanici_adi'])
    except Exception as e:
        # Kimlik/profil hatasında as400_config KİLİT koyar (COFLEFORGE disabilitato
        # olayı) — mesajı olduğu gibi göster, kullanıcı kilidi bilsin.
        return jsonify({'hata': f'AS400 okunamadı: {e}'}), 502
    t = sonuc.get('talep') or {}
    if sadece_talep:
        mesaj = (f"{t.get('acik', 0):,} açık emir · {t.get('kod', 0):,} kod · "
                 f"{t.get('adet', 0):,} adet".replace(',', '.'))
    else:
        mesaj = (f"{sonuc['uretim']:,} üretim (P) + {sonuc['fason']:,} fason (A) kodu, "
                 f"{sonuc['rota']:,} rota satırı, {t.get('acik', 0):,} açık üretim ihtiyacı "
                 f"({t.get('kod', 0):,} kod) alındı".replace(',', '.'))
        if sonuc.get('yeni_kaynak'):
            mesaj += f" · bölümü atanmamış YENİ kaynak: {', '.join(sonuc['yeni_kaynak'][:6])}"
    if t.get('gecikmis'):
        mesaj += f" · {t['gecikmis']:,} emrin termini GEÇMİŞ".replace(',', '.')
    return jsonify({'basarili': True, 'mesaj': mesaj, **sonuc})


@app.route('/api/kapasite/talep_ozet', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_talep_ozet_api():
    """Bölüm bazlı haftalık iş yükü: 2 / 4 / 6 / 8 haftada kaç adet ve kaç SAAT iş var.
    ?lokasyon=TK2&haftalar=2,4,6,8
    Süre önceliği bizim tanımımız → ERP rotası; süresi hiç olmayan kod ayrıca sayılır
    (kapasite o kodlar için EKSİK hesaplanır, panel bunu söyler)."""
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    try:
        haftalar = tuple(sorted({max(1, min(52, int(h)))
                                 for h in (request.args.get('haftalar') or '2,4,6,8').split(',') if h.strip()}))
    except (TypeError, ValueError):
        return jsonify({'hata': 'haftalar sayı listesi olmalı (2,4,6,8)'}), 400
    return jsonify(KAP.talep_ozet(get_db(), lokasyon, haftalar or (2, 4, 6, 8)))


# ── ÜRETİM MÜDÜRÜ KAPASİTE EXCEL'İ (kullanıcı 2026-09-17) ──────────────────
# "Q:\UretimPlanlama\Aylık Kapasite Sunum\Kapasite Kullanım Oranı 2026.xlsx"
# Database sayfası süreyi (saatlik üretim adedi) ve bölümü (üretim hattı), Çalışma
# Saati sayfası kapasiteyi (kişi bazlı aylık saat) verir. Dosya panelden YÜKLENİR;
# sunucuda Q: sürücüsü haritalı değilse yol ile okumak çalışmaz.
KAPASITE_EXCEL_VARSAYILAN = r'Q:\UretimPlanlama\Aylık Kapasite Sunum\Kapasite Kullanım Oranı 2026.xlsx'


def _kapasite_excel_kaynak():
    """İstekteki dosya (multipart 'dosya') ya da sunucudaki yol. (kaynak, ad) döner."""
    import io as _io
    f = request.files.get('dosya')
    if f and f.filename:
        if not f.filename.lower().endswith(('.xlsx', '.xlsm')):
            return None, 'Yalnız .xlsx / .xlsm dosyası yüklenebilir'
        return _io.BytesIO(f.read()), f.filename
    yol = (request.form.get('yol') or request.args.get('yol') or '').strip()
    if yol:
        if not os.path.exists(yol):
            return None, f'Dosya sunucuda bulunamadı: {yol}'
        return yol, os.path.basename(yol)
    return None, 'Excel dosyası seçilmedi'


@app.route('/api/kapasite/excel_onizle', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_excel_onizle():
    """Excel'i okur, NE DEĞİŞECEĞİNİ döner — hiçbir şey yazmaz."""
    kaynak, ad = _kapasite_excel_kaynak()
    if kaynak is None:
        return jsonify({'hata': ad}), 400
    try:
        veri = KAP.excel_oku(kaynak)
    except Exception as e:
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    conn = get_db()
    onizleme = KAP.excel_onizle(conn, veri)
    return jsonify({'dosya': ad, 'sure': onizleme, 'calisma': veri['calisma'],
                    'hatlar': veri['hatlar'], 'uyarilar': veri['uyarilar'],
                    'aylar': veri['aylar']})


@app.route('/api/kapasite/excel_uygula', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_excel_uygula():
    """Excel'i uygular. Form alanları:
      dosya (multipart) ya da yol · sureler=1 · calisma=1 · lokasyon= · sadece_opr=1
      · sadece_bos=0 · fark_atla=1 · fark_esik=50
    Süreler YALNIZ kapasite tablosuna (kapasite_sure) yazılır — referans_listesi ve OEE
    ETKİLENMEZ. Çalışma saatleri bölümün haftalık kapasitesi olur."""
    kaynak, ad = _kapasite_excel_kaynak()
    if kaynak is None:
        return jsonify({'hata': ad}), 400
    al = lambda k, v='': (request.form.get(k) or request.args.get(k) or v).strip()
    lokasyon = al('lokasyon').upper()
    if lokasyon and lokasyon not in ('TK1', 'TK2'):
        return jsonify({'hata': f'Geçersiz lokasyon: {lokasyon}'}), 400
    try:
        veri = KAP.excel_oku(kaynak)
    except Exception as e:
        return jsonify({'hata': f'Excel okunamadı: {e}'}), 400
    conn = get_db()
    sonuc, parca = {}, []
    if al('sureler', '1') == '1':
        try:
            esik = float(al('fark_esik', '50').replace(',', '.') or 50)
        except ValueError:
            return jsonify({'hata': 'fark_esik sayı olmalı'}), 400
        sonuc['sure'] = KAP.excel_sure_uygula(
            conn, veri, g.panel_ku['kullanici_adi'], lokasyon,
            sadece_opr=al('sadece_opr') == '1',
            sadece_bos=al('sadece_bos', '0') == '1',      # varsayılan: Excel EZER
            fark_atla=al('fark_atla', '1') == '1',        # varsayılan: aykırıları bekletir
            fark_esik=max(1.0, min(1000.0, esik)))
        _s = sonuc['sure']
        parca.append(f"{_s['yeni']} yeni + {_s['guncel']} güncel KAPASİTE süresi "
                     f"(Forge süreleri değişmedi)")
        if _s.get('atlanan', {}).get('buyuk_fark'):
            parca.append(f"{_s['atlanan']['buyuk_fark']} kod kontrol listesinde bekliyor "
                         f"(fark > %{esik:g})")
        if _s.get('atlanan', {}).get('metal'):
            parca.append(f"{_s['atlanan']['metal']} metal kodu hariç (süresi Forge'dan)")
    if al('calisma', '1') == '1':
        sonuc['calisma'] = KAP.excel_calisma_uygula(conn, veri, g.panel_ku['kullanici_adi'])
        parca.append(f"{sonuc['calisma']['bolum']} bölümün çalışma saati")
    if not parca:
        return jsonify({'hata': 'Uygulanacak bir şey seçilmedi'}), 400
    return jsonify({'basarili': True, 'dosya': ad, 'mesaj': ' · '.join(parca) + ' işlendi', **sonuc})


@app.route('/api/kapasite/parametre', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_parametre_listesi():
    """Bölümlerin kapasite parametreleri + haftalık kapasite saati.
    Tanımsız bölüm varsayılanla döner (kaydedilmemiş olduğu 'varsayilan' ile bellidir)."""
    lokasyon = (request.args.get('lokasyon') or 'TK2').strip().upper() or 'TK2'
    par = KAP.parametreler(get_db(), lokasyon, [b for b in GECERLI_BOLUMLER if b not in KUR.FAALIYET_BOLUMLERI])
    out = []
    for b in sorted(par, key=lambda x: list(GECERLI_BOLUMLER).index(x) if x in GECERLI_BOLUMLER else 99):
        p = dict(par[b])
        p['bolum_ad'] = BOLUM_AD.get(b, b)
        if p.get('oee_kullan'):
            p['gerceklesen_oee'] = KAP.gerceklesen_oee(b, lokasyon)
        cs = get_db().execute(
            "SELECT ay, saat, kisi FROM kapasite_calisma_saati WHERE COALESCE(lokasyon,'TK2')=? "
            "AND bolum=? ORDER BY ay DESC LIMIT 1", (lokasyon, b)).fetchone()
        if cs:
            p['excel_calisma'] = {'ay': cs['ay'], 'saat': cs['saat'], 'kisi': cs['kisi'],
                                  'haftalik': round(float(cs['saat'] or 0) / 4.345, 1)}
        out.append(p)
    return jsonify({'lokasyon': lokasyon, 'parametreler': out})


@app.route('/api/kapasite/parametre', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_parametre_kaydet():
    """Body: {bolum, lokasyon, makine, vardiya, vardiya_saat, gun, verimlilik, oee_kullan, not}
    Haftalık kapasite = makine × vardiya × vardiya_saat × gün × verimlilik."""
    d = request.get_json(silent=True) or {}
    bolum = str(d.get('bolum') or '').strip()
    lokasyon = (str(d.get('lokasyon') or 'TK2').strip().upper() or 'TK2')
    if bolum not in GECERLI_BOLUMLER:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    if lokasyon not in ('TK1', 'TK2'):
        return jsonify({'hata': f'Geçersiz lokasyon: {lokasyon}'}), 400
    alanlar, ust = {}, {'makine': 500, 'vardiya': 4, 'vardiya_saat': 24, 'gun': 7, 'verimlilik': 100}
    for ad, tavan in ust.items():
        try:
            v = float(str(d.get(ad, '')).replace(',', '.'))
        except (TypeError, ValueError):
            return jsonify({'hata': f'{ad} sayı olmalı'}), 400
        if v < 0 or v > tavan:
            return jsonify({'hata': f'{ad} 0 ile {tavan:g} arasında olmalı'}), 400
        alanlar[ad] = v
    oee_kullan = 0 if str(d.get('oee_kullan', 0)).lower() in ('0', 'false', '', 'none') else 1
    # Haftalık saat DOĞRUDAN girilebilir (Excel'den gelen gerçek çalışma saati);
    # 0 = formülü kullan (makine × vardiya × saat × gün × verimlilik).
    try:
        elle = float(str(d.get('haftalik_saat_elle', 0) or 0).replace(',', '.'))
    except (TypeError, ValueError):
        return jsonify({'hata': 'haftalik_saat_elle sayı olmalı'}), 400
    if elle < 0 or elle > 2000:
        return jsonify({'hata': 'haftalik_saat_elle 0 ile 2000 arasında olmalı'}), 400
    conn = get_db()
    conn.execute(
        "INSERT INTO kapasite_parametre (lokasyon, bolum, makine, vardiya, vardiya_saat, gun, "
        "verimlilik, oee_kullan, haftalik_saat_elle, not_metni, guncelleyen, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime')) "
        "ON CONFLICT(lokasyon, bolum) DO UPDATE SET makine=excluded.makine, vardiya=excluded.vardiya, "
        "vardiya_saat=excluded.vardiya_saat, gun=excluded.gun, verimlilik=excluded.verimlilik, "
        "oee_kullan=excluded.oee_kullan, haftalik_saat_elle=excluded.haftalik_saat_elle, "
        "not_metni=excluded.not_metni, "
        "guncelleyen=excluded.guncelleyen, updated_at=datetime('now','localtime')",
        (lokasyon, bolum, alanlar['makine'], alanlar['vardiya'], alanlar['vardiya_saat'],
         alanlar['gun'], alanlar['verimlilik'], oee_kullan, elle, str(d.get('not') or '')[:200],
         g.panel_ku['kullanici_adi']))
    conn.commit()
    p = KAP.parametreler(conn, lokasyon, [bolum])[bolum]
    return jsonify({'basarili': True, 'parametre': p,
                    'mesaj': f"{BOLUM_AD.get(bolum, bolum)}: haftalık {p['haftalik_saat']:g} saat kapasite"})


@app.route('/api/kapasite/urunler', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_urunler_api():
    """Ürün havuzu listesi. ?prov=P&durum=atanmamis&bolum=kaynak&lokasyon=TK2&ara=&limit&offset"""
    a = request.args
    try:
        limit = max(1, min(500, int(a.get('limit') or 100)))
        offset = max(0, int(a.get('offset') or 0))
    except (TypeError, ValueError):
        return jsonify({'hata': 'limit/offset sayı olmalı'}), 400
    d = KAP.liste(get_db(),
                  prov=(a.get('prov') if a.get('prov') is not None else 'P').strip().upper(),
                  durum=(a.get('durum') or '').strip(),
                  bolum=(a.get('bolum') or '').strip(),
                  lokasyon=(a.get('lokasyon') or '').strip().upper(),
                  ara=(a.get('ara') or '').strip(),
                  sirala=(a.get('sirala') or 'kod').strip(),
                  talep=(a.get('talep') if a.get('talep') is not None else '1').strip(),
                  limit=limit, offset=offset)
    d['bolum_disi'] = list(KAP.BOLUM_DISI)
    return jsonify(d)


@app.route('/api/kapasite/kaynaklar', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_kaynaklar_api():
    """ERP kaynağı → bölüm eşlemesi + her kaynağın kaç kodda kullanıldığı."""
    conn = get_db()
    kullanim = {str(r['kaynak_kod']).upper(): r['n'] for r in conn.execute(
        "SELECT kaynak_kod, COUNT(DISTINCT kod) n FROM kapasite_rota GROUP BY kaynak_kod")}
    out = []
    for r in conn.execute("SELECT * FROM kapasite_kaynak ORDER BY reparto_ad, kaynak_kod"):
        out.append({'kaynak_kod': r['kaynak_kod'], 'aciklama': r['aciklama'],
                    'reparto': r['reparto'], 'reparto_ad': r['reparto_ad'],
                    'bolum': r['bolum'] or '', 'iptal': bool(r['iptal']),
                    'elle': bool(r['elle']), 'kullanim': kullanim.get(str(r['kaynak_kod']).upper(), 0),
                    'iscilik': str(r['kaynak_kod']).upper() in KAP.ISCILIK_KAYNAKLARI})
    return jsonify({'kaynaklar': out, 'bolumler': [b for b in GECERLI_BOLUMLER if b not in KUR.FAALIYET_BOLUMLERI],
                    'bolum_disi': list(KAP.BOLUM_DISI)})


@app.route('/api/kapasite/kaynak', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_kaynak_kaydet():
    """Kaynağın bölümünü değiştirir ve TÜRETMEYİ YENİLER (liste anında değişir).
    Body: {kaynak_kod, bolum}  ·  bolum='' → kapasiteye sayılmaz."""
    d = request.get_json(silent=True) or {}
    kod = str(d.get('kaynak_kod') or '').strip()
    bolum = str(d.get('bolum') or '').strip()
    if not kod:
        return jsonify({'hata': 'kaynak_kod gerekli'}), 400
    if bolum and bolum not in GECERLI_BOLUMLER and bolum not in KAP.BOLUM_DISI:
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}'}), 400
    conn = get_db()
    if not conn.execute("SELECT 1 FROM kapasite_kaynak WHERE kaynak_kod=?", (kod,)).fetchone():
        return jsonify({'hata': f'Kaynak bulunamadı: {kod}'}), 404
    conn.execute("UPDATE kapasite_kaynak SET bolum=?, elle=1, updated_at=datetime('now','localtime') "
                 "WHERE kaynak_kod=?", (bolum, kod))
    conn.commit()
    n = KAP.turet(conn)
    return jsonify({'basarili': True, 'turetilen': n,
                    'mesaj': f'{kod} → {bolum or "sayılmaz"} · {n} ürün-bölüm satırı yenilendi'})


@app.route('/api/kapasite/ata', methods=['POST'])
@panel_gerekli(izin='kapasite')
def kapasite_ata():
    """Kodları bir bölüme atar ve/veya süresini yazar — hedef referans_listesi.

    Body: {kodlar: [...], bolum, lokasyon, sure_sn?, erp_suresi?: bool}
      · sure_sn verilirse o süre yazılır.
      · erp_suresi=true → her kod için ERP rotasındaki O BÖLÜMÜN süresi yazılır
        (kodun kendi süresi; toplu 'AS400 süresini uygula' düğmesi bunu kullanır).
      · Süre verilmezse yalnız bölüm ataması yapılır (süre 0 kalır, listede 'süresiz').
    Var olan referans satırının süresi ASLA 0'a çekilmez; bir süre yazılmadıkça dokunulmaz.
    """
    d = request.get_json(silent=True) or {}
    kodlar = [str(k).strip() for k in (d.get('kodlar') or []) if str(k).strip()]
    bolum = str(d.get('bolum') or '').strip()
    lokasyon = (str(d.get('lokasyon') or 'TK2').strip().upper() or 'TK2')
    erp = bool(d.get('erp_suresi'))
    sure = d.get('sure_sn')
    if not kodlar:
        return jsonify({'hata': 'kod listesi boş'}), 400
    if len(kodlar) > 500:
        return jsonify({'hata': 'tek seferde en fazla 500 kod'}), 400
    if not _kapasite_bolum_gecerli(bolum):
        ek = ' (bu bölüm sistemde tanımlı değil — önce üretim bölümü olarak eklenmeli)' \
             if bolum in KAP.BOLUM_DISI else ''
        return jsonify({'hata': f'Geçersiz bölüm: {bolum}{ek}'}), 400
    if lokasyon not in ('TK1', 'TK2'):
        return jsonify({'hata': f'Geçersiz lokasyon: {lokasyon}'}), 400
    if sure not in (None, ''):
        try:
            sure = float(str(sure).replace(',', '.'))
        except (TypeError, ValueError):
            return jsonify({'hata': f'Geçersiz süre: {sure!r}'}), 400
        if sure < 0 or sure > 100000:
            return jsonify({'hata': f'Geçersiz süre: {sure:g}'}), 400
    else:
        sure = None
    conn = get_db()
    erp_sure = {}
    if erp:
        isaret = ','.join('?' * len(kodlar))
        erp_sure = {str(r['kod']).upper(): float(r['sure_sn'] or 0) for r in conn.execute(
            f"SELECT kod, sure_sn FROM kapasite_urun_bolum WHERE bolum=? AND kod IN ({isaret})",
            [bolum] + kodlar)}
    yeni = guncel = sure_yazilan = atlanan = 0
    for kod in kodlar:
        ct = sure if sure is not None else erp_sure.get(kod.upper())
        if erp and ct is None:
            atlanan += 1            # bu kodun ERP'de o bölümde süresi yok
        aciklama = (conn.execute("SELECT aciklama FROM kapasite_urun WHERE kod=?", (kod,)).fetchone()
                    or {'aciklama': ''})['aciklama']
        var = conn.execute(
            "SELECT id, COALESCE(hedef_cycle_time_sn,0) ct FROM referans_listesi "
            "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) AND bolum=? "
            "AND COALESCE(lokasyon,'TK2')=?", (kod, bolum, lokasyon)).fetchone()
        if var is None:
            conn.execute(
                "INSERT INTO referans_listesi (referans_kodu, aciklama, hedef_cycle_time_sn, "
                "bolum, lokasyon) VALUES (?,?,?,?,?)",
                (kod, aciklama or '', ct or 0, bolum, lokasyon))
            yeni += 1
        elif ct is not None and abs(float(var['ct']) - ct) > 0.001:
            conn.execute("UPDATE referans_listesi SET hedef_cycle_time_sn=? WHERE id=?", (ct, var['id']))
            guncel += 1
        if ct is not None and ct > 0:
            sure_yazilan += 1
            # Geçmiş üretim kayıtlarının cycle'ı — /api/referanslar ve sure_yukle ile aynı kural
            conn.execute(
                "UPDATE uretim_kayitlari SET cycle_time_sn=? "
                "WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ','')) "
                "AND vardiya_id IN (SELECT id FROM vardiyalar WHERE COALESCE(lokasyon,'TK2')=? "
                "                   AND COALESCE(bolum,'kaynak')=?)", (ct, kod, lokasyon, bolum))
    conn.commit()
    mesaj = f'{len(kodlar)} kod {BOLUM_AD.get(bolum, bolum)} / {lokasyon}: {yeni} yeni tanım'
    if guncel:
        mesaj += f', {guncel} süre güncellendi'
    if sure_yazilan:
        mesaj += f', {sure_yazilan} kodun süresi yazıldı'
    if atlanan:
        mesaj += f' · {atlanan} kodun ERP süresi yok (elle girin)'
    return jsonify({'basarili': True, 'mesaj': mesaj, 'yeni': yeni, 'guncel': guncel,
                    'sure_yazilan': sure_yazilan, 'atlanan': atlanan})


@app.route('/api/kapasite/urun/<path:kod>', methods=['GET'])
@panel_gerekli(izin='kapasite')
def kapasite_urun_detay(kod):
    """Tek ürünün ERP rota satırları (hangi kaynakta kaç sn) + bizdeki tanımları."""
    kod = (kod or '').strip()
    conn = get_db()
    u = conn.execute("SELECT * FROM kapasite_urun WHERE kod=?", (kod,)).fetchone()
    if not u:
        return jsonify({'hata': f'Kod havuzda yok: {kod}'}), 404
    harita = KAP.kaynak_haritasi(conn)
    rota = [dict(r) for r in conn.execute(
        "SELECT surum, faz, sira, kaynak_kod, um, miktar, sure_sn, hazirlik_sn, kisi "
        "FROM kapasite_rota WHERE kod=? ORDER BY surum, faz, sira", (kod,))]
    for r in rota:
        b, ad = harita.get(str(r['kaynak_kod']).upper(), ('', ''))
        r['bolum'] = b
        r['kaynak_ad'] = ad
    tanimlar = [dict(r) for r in conn.execute(
        "SELECT referans_kodu, bolum, COALESCE(lokasyon,'TK2') lokasyon, "
        "COALESCE(hedef_cycle_time_sn,0) hedef_cycle_time_sn, COALESCE(aciklama,'') aciklama "
        "FROM referans_listesi WHERE UPPER(REPLACE(referans_kodu,' ',''))=UPPER(REPLACE(?,' ',''))",
        (kod,))]
    return jsonify({'urun': dict(u), 'rota': rota, 'tanimlar': tanimlar,
                    'bolumler': {r['bolum']: round(float(r['sure_sn']), 1) for r in conn.execute(
                        "SELECT bolum, sure_sn FROM kapasite_urun_bolum WHERE kod=?", (kod,))}})
