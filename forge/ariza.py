# -*- coding: utf-8 -*-
"""Arıza bildirimi, amir onayı, makine eşleştirme."""
import re
from datetime import datetime

import kurulum as KUR
from database import get_db as db_connect
from flask import g, jsonify, request

from forge.bakim import (
    ARIZA_ONCELIK, BAKIM_MAKINE_YOLU, BAKIM_PING_YOLU, BAKIM_WORK_ORDER_YOLU, _ariza_ara_norm,
    _ariza_secim_grubu, _bakim_config, _bakim_durum_etiketi, _bakim_durum_isle,
    _bakim_durum_sorgula, _bakim_eslesme_yaz, _bakim_get, _bakim_hazir, _bakim_katalog,
    _bakim_katalog_yaz, _bakim_kodu, _bakim_kullanici, _bakim_makine_adi, _bakim_post)
from forge.bildirim import _push_gonder_async
from forge.cekirdek import app, get_db, operator_required, panel_gerekli
from forge.hatlar import (
    BAKIM_VARSAYILAN_ESLESME, GIZLI_HATLAR, HAT_MAKINELERI, ISLEME_MAKINELERI,
    KALDIRILAN_MAKINELER, KAYITTA_HAT, KAYIT_MAKINE_ETIKETI, KAYNAK_ROBOTLARI, _BAKIM_KOD_RE)
from forge.otonom import OTONOM_EK_HATLAR, _otonom_ayar, _otonom_hat_makineleri


def _ariza_amirler(cfg, lokasyon):
    """O tesisin amirleri: [{'panel','ad'}]. Config yoksa boş liste."""
    ham = (cfg.get('amirler') or {}).get((lokasyon or 'TK2').upper()) or []
    out = []
    for a in ham:
        if isinstance(a, dict):
            out.append({'panel': str(a.get('panel') or '').strip(),
                        'ad': str(a.get('ad') or '').strip()})
        elif str(a).strip():
            out.append({'panel': str(a).strip(), 'ad': str(a).strip()})
    return out


def _ariza_amir_mi(cfg, kullanici_adi, lokasyon=None):
    """Bu panel kullanıcısı arıza onaylayabilir mi?

    Admin DAİMA onaylayabilir (kilitli kalmasın); ayrıca config'te o tesisin
    amiri olarak tanımlı kullanıcılar. lokasyon None ise herhangi bir tesiste
    amir olması yeterlidir (kuyruk listesi için)."""
    lokler = [lokasyon.upper()] if lokasyon else ['TK1', 'TK2']
    ka = (kullanici_adi or '').strip().lower()
    for lok in lokler:
        for a in _ariza_amirler(cfg, lok):
            if a['panel'].lower() == ka:
                return True
    return False


def _ariza_satir(r, conn=None):
    d = dict(r)
    # Amir ekranda kodu değil MAKİNENİN ADINI görsün (TKHP04 kimseye bir şey
    # anlatmıyor; 'HİDROLİK PRES · TK 1 Pres Hattı 2' anlatıyor).
    d['bakim_ad'] = _bakim_makine_adi(conn, d.get('bakim_kodu')) if conn else ''
    d['bakim_etiket'] = _bakim_durum_etiketi(d.get('bakim_durum'), d.get('bakim_bekleme_sebebi'))
    d['secim_grubu'] = bool(_ariza_secim_grubu(d.get('makine')))
    d['bekleme_dk'] = None
    try:
        bas = datetime.strptime(d['olusturma_ts'][:19], '%Y-%m-%d %H:%M:%S')
        bit = (datetime.strptime(d['karar_ts'][:19], '%Y-%m-%d %H:%M:%S')
               if d.get('karar_ts') else datetime.now())
        d['bekleme_dk'] = max(0, int((bit - bas).total_seconds() // 60))
    except Exception:
        pass
    return d


def _ariza_amirlere_haber(cfg, kayit, hatirlatma=False):
    """Yeni bildirimde (ya da onay gecikince) amirlere push. Push yoksa sessiz
    geçer — panel kuyruğu ve rozet zaten her açılışta gösteriyor."""
    amirler = _ariza_amirler(cfg, kayit.get('lokasyon'))
    adlar = [a['ad'] for a in amirler if a['ad']]
    if not adlar:
        return
    acil = (kayit.get('oncelik') == 'acil')
    baslik = ('⏰ Arıza bildirimi ONAY BEKLİYOR' if hatirlatma
              else ('🚨 ACİL arıza bildirimi' if acil else '🔧 Yeni arıza bildirimi'))
    govde = (f"{kayit.get('makine')} · {kayit.get('operator_adi')} — "
             f"{(kayit.get('aciklama') or '')[:80]}")
    try:
        _push_gonder_async(adlar, baslik, govde, '/dashboard')
    except Exception as e:
        print(f'[ARIZA] push atlandı: {e}')


def _ariza_bakima_gonder(conn, kayit, yol, amir=''):
    """Bildirimi bakım sistemine iletir. (basarili, mesaj, url) döner.

    v0.9.8 (Halil Bilgin, 2026-09-07): work-order ucu VARSAYILAN — talep
    sunucudan sunucuya doğrudan açılır; amir, acil ve zaman aşımı üçü de aynı
    yoldan gider. Yanıttaki work_order_no (TLP-YYYY-NNNNN), status ve url kayda
    işlenir; aynı external_id ikinci kez giderse bakım 200 + duplicate:true
    döner — hata DEĞİL, aynı talep. Eski handoff (bilet) yolu yalnız config'te
    work_order_yolu: "handoff" yazılırsa kullanılır."""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return False, 'Bakım entegrasyonu yapılandırılmamış', ''
    # Kayıtta kod VARSA o gider: operatör (kesim/pres seçimi) ya da amir
    # (atama) hangi makineyi kastettiğini zaten söylemiş; ad üzerinden tekrar
    # tahmin yürütmek yanlış makineye iş emri açma riski.
    kod = (kayit.get('bakim_kodu') or '').strip().upper() or \
        _bakim_kodu(cfg, kayit['makine'], kayit.get('lokasyon'), conn)
    if not kod:
        return False, f"{kayit['makine']} bakım sisteminde eşlenmemiş — amir makine ataması yapmalı", ''

    govde = {
        'machine_code': kod,
        'external_id': f"ariza-{kayit['id']}",
        'title': f"{kayit['makine']} — {(kayit.get('aciklama') or '')[:90]}"[:120],
        'description': ((kayit.get('aciklama') or '') +
                        (f"\n\nMES onayı: {amir}" if amir else '') +
                        (f"\nAmir notu: {kayit.get('karar_notu')}" if kayit.get('karar_notu') else '')
                        )[:2000],
        'priority': kayit.get('oncelik') or 'yuksek',
    }
    if kayit.get('baslangic_ts'):
        govde['started_at'] = str(kayit['baslangic_ts'])[:19].replace('T', ' ')

    # KULLANICI BLOĞU — HER ÇAĞRIDA (Halil Bilgin 2026-09-07 16:29: "zaman
    # aşımı yükseltmesi ve acil yol dahil her work-order çağrısında user
    # gönderin; 'Açan' alanında operatör görünsün"). Üç yol da bu fonksiyondan
    # geçtiği için tek yer.
    #   · MES'in kendi sistem hesabı 'Admin' (PIN 9999) gerçek kişi değil ve
    #     slug'ı 'admin' bakımın yönetici hesabıyla ÇAKIŞIYOR (2026-09-08: 403).
    #     Bu yüzden ayrı bir adla gider: 'forge.mes' — bakım tarafında hesap
    #     yoksa "Talep Açan" rolünde otomatik açılır, "Açan" alanında
    #     "MES Admin (sistem hesabı)" görünür.
    #   · Bakım yine de 403 dönerse (hesap pasif / lokasyon yetkisi yok) aynı
    #     talep user'sız BİR KEZ daha denenir (aşağıda) — üretim, bakım
    #     tarafındaki bir hesap ayarı yüzünden beklemesin.
    operator = str(kayit.get('operator_adi') or '').strip()
    if operator.lower() == 'admin':
        govde['user'] = {'username': 'forge.mes', 'full_name': 'MES Admin (sistem hesabı)',
                         'location': kayit['lokasyon'], 'lang': 'tr'}
    else:
        govde['user'] = {'username': _bakim_kullanici(conn, operator, kayit['lokasyon']),
                         'full_name': operator, 'location': kayit['lokasyon'], 'lang': 'tr'}

    wo = (cfg.get('work_order_yolu') or '').strip()
    handoff = (wo.lower() == 'handoff')
    hedef = (cfg['api_url'].rstrip('/') +
             ('/api/integrations/forge/handoff' if handoff else (wo or BAKIM_WORK_ORDER_YOLU)))
    yedek_not = ''
    try:
        r = _bakim_post(hedef, cfg['api_anahtari'], govde)
        d = r.json() if r.status_code < 500 else {}
        if r.status_code == 403 and 'user' in govde:
            # Hesap pasif ya da makine kullanıcının lokasyonunda değil → MES
            # sistem kullanıcısı adına yeniden dene (bkz. yukarıdaki not).
            print(f'[ARIZA] #{kayit.get("id")} bakım 403 ({govde["user"]["username"]}) '
                  f'→ user\'sız yeniden deneniyor')
            govde = dict(govde)
            govde.pop('user')
            govde['description'] = (govde['description'] +
                                    f"\nBildiren operatör: {operator} "
                                    f"(bakım hesabı pasif/yetkisiz — MES adına açıldı)")[:2000]
            r = _bakim_post(hedef, cfg['api_anahtari'], govde)
            d = r.json() if r.status_code < 500 else {}
            if r.status_code == 200:
                yedek_not = f' (operatör hesabı bakımda pasif/yetkisiz — MES adına açıldı: {operator})'
    except Exception as e:
        print(f'[ARIZA] bakım çağrısı hatası: {e}')
        return False, 'Bakım sistemine ulaşılamadı', ''
    if r.status_code != 200:
        print(f'[ARIZA] bakım {r.status_code}: {d}')
        aciklama = {400: 'eksik alan', 401: 'API anahtarı reddedildi',
                    403: 'kullanıcı pasif ya da makine lokasyon dışı',
                    404: 'makine bakım sisteminde bulunamadı'}.get(r.status_code, '')
        return False, (f'Bakım sistemi reddetti (HTTP {r.status_code}'
                       + (f' — {aciklama}' if aciklama else '') + ')'), ''
    d = d or {}
    if handoff:
        return True, 'Bakım sistemine iletildi', (d.get('url') or '')
    # Talep no / durum kayda: operatör "talebiniz açıldı, no: TLP-…" görsün
    talep = str(d.get('work_order_no') or d.get('code') or '').strip()
    try:
        _bakim_durum_isle(conn, kayit['id'], d)
    except Exception as e:
        print(f'[ARIZA] talep no yazılamadı (#{kayit.get("id")}): {e}')
    mesaj = ('Bakım sistemine iletildi' + (f' — talep {talep}' if talep else '') + yedek_not)
    if d.get('duplicate'):
        mesaj = 'Bu bildirim bakıma zaten iletilmişti' + (f' — talep {talep}' if talep else '')
    return True, mesaj, (d.get('url') or '')


@app.route('/api/ariza/secenek', methods=['GET'])
@operator_required
def ariza_secenek():
    """Operatör arıza formunda hangi makineyi seçecek? (?makine=&lokasyon=)

    İki adımlı, çünkü sabit hatlı bölümlerde vardiyanın makinesi HAT adıdır
    ('Tel Üretimi') — bakım gerçek makineyi ister:
      1) makine = HAT ise  → o hattın makineleri döner, operatör kendisininkini seçer
      2) makine = MAKİNE ise → o makinenin bakım karşılığı:
           · tanimli  : kalıcı/config eşleşme var, seçim sorulmaz
           · secim    : kesim/pres grubu — operatör bakım makinesini kendi seçer
           · yok      : eşleşme yok; talep bu adla açılır, AMİR atamayı yapar

    PIN ŞART: uç internete açık (coflemanage.online) ve makine envanterimizi —
    hatlarımızı, bakım kod/adlarını — döküyor. operator_required başlıksız
    istekte kimlik ARAMAZ (geriye uyum), o yüzden kontrol burada açıkça
    yapılır; /api/ariza ve /api/bakim/handoff da aynı kalıbı kullanıyor."""
    if not g.operator_adi:
        return jsonify({'hata': 'Operatör girişi gerekli — PIN ile giriş yapın'}), 401
    lok = (g.operator_lokasyon or request.args.get('lokasyon') or 'TK2').upper()
    makine = str(request.args.get('makine') or '').strip()
    conn = get_db()
    hat_makineleri = HAT_MAKINELERI.get(makine)
    if hat_makineleri:
        # GIZLI_HATLAR: numarası kaymasın diye listede tutulan ama sahada
        # KARŞILIĞI OLMAYAN slotlar ('Son Montaj 903/904') — operatöre gösterilmez.
        return jsonify({'tip': 'hat', 'makine': makine,
                        'etiket': KAYIT_MAKINE_ETIKETI.get(makine, 'Makine'),
                        'makineler': [m for m in hat_makineleri if m not in GIZLI_HATLAR]})
    cfg = _bakim_config()
    kod = _bakim_kodu(cfg, makine, lok, conn)
    if kod:
        return jsonify({'tip': 'makine', 'makine': makine, 'durum': 'tanimli',
                        'bakim_kodu': kod, 'bakim_ad': _bakim_makine_adi(conn, kod)})
    grup = _ariza_secim_grubu(makine)
    if grup:
        return jsonify({'tip': 'makine', 'makine': makine, 'durum': 'secim',
                        'baslik': grup['baslik'],
                        'secenekler': [{'kod': m['kod'], 'ad': m['ad'],
                                        'yer': (m['yol'] or '').split('›')[-1].strip()}
                                       for m in _bakim_katalog(conn, lok, grup['onek'])]})
    return jsonify({'tip': 'makine', 'makine': makine, 'durum': 'yok'})


def _bakim_qr_kod(conn, metin):
    """QR/barkod içeriğinden bakım makine kodunu çıkarır; yoksa ''.

    Etiketteki QR bazen düz kod ('TKHP12'), bazen adres taşıyor
    ('https://bakim.cofletk.com.tr/makine/TKHP12'). Metindeki her harf+rakam
    parçasını KATALOGLA doğrularız — uydurma kod kabul edilmez."""
    m = _ariza_ara_norm(metin)
    for kod in re.findall(r'[A-Z]{2,5}[0-9]{1,4}', m):
        r = conn.execute(
            "SELECT kod FROM bakim_makineleri WHERE kod=? AND durum='aktif'", (kod,)).fetchone()
        if r:
            return r['kod']
    return ''


@app.route('/api/ariza/katalog', methods=['GET'])
@operator_required
def ariza_katalog():
    """Operatörün seçebileceği BAKIM makineleri + teknik birimler (arama/QR).

    Kullanıcı 2026-09-23: "operatör sadece çalıştığı makineyi değil, bakım
    uygulamasındaki makineleri, makine dışı ise teknik birim bölümlerini
    görsün; arayabilsin, gerekirse makinedeki QR'ı okutup adı bulabilsin."

    ?q= arama metni ya da QR içeriği · ?lokasyon= · ?hepsi=1 (iki tesis birden)
    Dönen: {makineler, birimler, qr_kod, toplam, kesildi}

    PIN ŞART: uç internete açık (coflemanage.online) ve makine envanterimizi
    döküyor — /api/ariza/secenek ile aynı kalıp."""
    if not g.operator_adi:
        return jsonify({'hata': 'Operatör girişi gerekli — PIN ile giriş yapın'}), 401
    conn = get_db()
    lok = (request.args.get('lokasyon') or g.operator_lokasyon or 'TK2').upper()
    hepsi = str(request.args.get('hepsi') or '') in ('1', 'true', 'evet')
    q = ' '.join(str(request.args.get('q') or '').split())
    lok_suz = None if hepsi else (lok if lok in ('TK1', 'TK2') else None)
    satirlar = _bakim_katalog(conn, lok_suz)
    qr = _bakim_qr_kod(conn, q) if q else ''
    if qr:
        # QR okundu: makineyi lokasyon süzgecine BAKMADAN getir — operatör
        # hangi makinenin başındaysa onun etiketini okutur.
        satirlar = [r for r in _bakim_katalog(conn) if r['kod'] == qr]
    elif q:
        parcalar = [x for x in _ariza_ara_norm(q).split(' ') if x]
        satirlar = [r for r in satirlar
                    if all(x in _ariza_ara_norm(
                        f"{r['kod']} {r['ad']} {r['birim']} {r['yol']}") for x in parcalar)]
    toplam = len(satirlar)
    makineler = [{'kod': r['kod'], 'ad': r['ad'], 'birim': (r['birim'] or '').strip(),
                  'yer': (r['yol'] or '').split('›')[-1].strip(),
                  'lokasyon': r['lokasyon'] or ''} for r in satirlar[:150]]
    birim_sayac = {}
    for r in satirlar:
        ad = (r['birim'] or '').strip()
        if not ad:
            continue
        b = birim_sayac.setdefault(ad, {'ad': ad, 'lokasyon': r['lokasyon'] or '', 'makine': 0})
        b['makine'] += 1
    birimler = sorted(birim_sayac.values(), key=lambda b: b['ad'])
    return jsonify({'makineler': makineler, 'birimler': birimler, 'qr_kod': qr,
                    'toplam': toplam, 'kesildi': toplam > len(makineler), 'lokasyon': lok})

@app.route('/api/ariza', methods=['POST'])
@operator_required
def ariza_bildir():
    """Operatör arıza bildirir → amir kuyruğuna düşer.
    Body: {makine?, bolum?, vardiya_id?, durus_id?, baslangic_ts?, aciklama, oncelik}"""
    if not g.operator_adi:
        return jsonify({'hata': 'Operatör girişi gerekli — PIN ile giriş yapın'}), 401
    d = request.get_json(silent=True) or {}
    aciklama = ' '.join(str(d.get('aciklama') or '').split())
    if len(aciklama) < 5:
        return jsonify({'hata': 'Arızayı kısaca yazın (en az 5 karakter)'}), 400
    makine = str(d.get('makine') or '').strip()
    if not makine:
        return jsonify({'hata': 'Makine bilgisi eksik'}), 400
    # Operatörün seçtiği bakım makinesi (kesim/pres grupları). Katalogda
    # DOĞRULANIR: uydurulmuş bir kod bakım sisteminde 404 talebe dönerdi.
    bkod = str(d.get('bakim_kodu') or '').strip().upper()
    if bkod and not get_db().execute(
            "SELECT 1 FROM bakim_makineleri WHERE kod=? AND durum='aktif'", (bkod,)).fetchone():
        return jsonify({'hata': f'{bkod} bakım makine listesinde yok'}), 400
    oncelik = str(d.get('oncelik') or 'yuksek').strip().lower()
    if oncelik not in ARIZA_ONCELIK:
        oncelik = 'yuksek'
    lokasyon = (g.operator_lokasyon or request.args.get('lokasyon') or 'TK2').upper()
    bas_ts = str(d.get('baslangic_ts') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}', bas_ts):
        bas_ts = ''

    conn = get_db()
    # TEKNİK BİRİM (makine dışı arıza): operatör bakım uygulamasındaki birimi
    # seçer, makine kodu boş kalır — atamayı amir yapar. Katalogda DOĞRULANIR.
    birim = ' '.join(str(d.get('bakim_birim') or '').split())
    if birim and not conn.execute(
            "SELECT 1 FROM bakim_makineleri WHERE birim=? AND durum='aktif' LIMIT 1",
            (birim,)).fetchone():
        return jsonify({'hata': f'{birim} bakım birim listesinde yok'}), 400

    # MÜKERRER FRENİ: aynı makine için son 30 dk'da bekleyen bildirim varsa
    # ikincisini açma — iki operatör aynı arızayı arka arkaya bildirebiliyor
    # (Gökhan Bey'in "mükerrer talepler" maddesi, MES tarafında da geçerli).
    var = conn.execute(
        "SELECT id, operator_adi FROM ariza_bildirimleri "
        "WHERE makine=? AND lokasyon=? AND durum='bekliyor' "
        "  AND olusturma_ts >= datetime('now','localtime','-30 minutes')",
        (makine, lokasyon)).fetchone()
    if var:
        return jsonify({'hata': f'Bu makine için {var["operator_adi"]} zaten bir arıza '
                                f'bildirmiş (#{var["id"]}) — amir onayında bekliyor.',
                        'mevcut_id': var['id']}), 409

    cur = conn.execute(
        "INSERT INTO ariza_bildirimleri (olusturma_ts, lokasyon, bolum, makine, vardiya_id, "
        "  durus_id, baslangic_ts, operator_adi, aciklama, oncelik, durum, bakim_kodu, "
        "  bakim_birim) "
        "VALUES (datetime('now','localtime'),?,?,?,?,?,?,?,?,?,'bekliyor',?,?)",
        (lokasyon, (d.get('bolum') or '').strip() or None, makine,
         d.get('vardiya_id') or None, d.get('durus_id') or None,
         bas_ts.replace('T', ' ')[:19] or None, g.operator_adi, aciklama, oncelik,
         bkod or _bakim_kodu(_bakim_config(), makine, lokasyon, conn) or None,
         birim or None))
    conn.commit()
    kayit = dict(conn.execute("SELECT * FROM ariza_bildirimleri WHERE id=?",
                              (cur.lastrowid,)).fetchone())
    cfg = _bakim_config()
    _ariza_amirlere_haber(cfg, kayit)

    # ACİL DAHİL HİÇBİR BİLDİRİM AMİR ONAYI OLMADAN BAKIMA GİTMEZ (kullanıcı
    # 2026-09-23). Eskiden 'acil' işaretli bildirim amiri beklemeden bakıma
    # düşüyordu (acil_hizli_yol); o yol KALDIRILDI. Acil bildirim de kuyruğa
    # girer — ayrıcalığı amire giden push'un başlığı ve kuyrukta öne çıkması.
    print(f'[ARIZA] #{kayit["id"]} {kayit["makine"]} · {g.operator_adi} · {oncelik} → {kayit["durum"]}')
    return jsonify({'basarili': True, 'id': kayit['id'], 'durum': kayit['durum']}), 201


@app.route('/api/ariza/benim', methods=['GET'])
@operator_required
def ariza_benim():
    """Operatörün kendi bildirimleri (son 7 gün) — durumunu MES'te görsün."""
    if not g.operator_adi:
        return jsonify([])
    conn = get_db()
    rows = conn.execute(
        "SELECT id, olusturma_ts, makine, aciklama, oncelik, durum, karar_notu, "
        "       bakim_talep_no, bakim_durum, bakim_bekleme_sebebi FROM ariza_bildirimleri "
        "WHERE operator_adi=? AND olusturma_ts >= datetime('now','localtime','-7 days') "
        "ORDER BY id DESC LIMIT 20", (g.operator_adi,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d['bakim_etiket'] = _bakim_durum_etiketi(d.get('bakim_durum'), d.get('bakim_bekleme_sebebi'))
        out.append(d)
    return jsonify(out)


def _ariza_haftalik_ozet(conn, gun=7, tesis=''):
    """İlk hafta ölçüleri (Gökhan Küçük / Halil Bilgin): son N günde bildirim
    sayısı, bakıma iletilen (yol kırılımıyla), reddedilen, bekleyen ve amir
    kuyruğunda bekleme süresi (olusturma→karar; ortalama, medyan, en uzun).
    Bekleyenler için 'şimdi'ye kadar geçen süre sayılır — yığılma görünsün."""
    sql = ("SELECT durum, gonderim_yolu, olusturma_ts, karar_ts FROM ariza_bildirimleri "
           f"WHERE olusturma_ts >= datetime('now','localtime','-{int(gun)} days')")
    par = []
    if tesis in ('TK1', 'TK2'):
        sql += " AND lokasyon=?"
        par.append(tesis)
    rows = conn.execute(sql, par).fetchall()
    ozet = {'gun': gun, 'toplam': len(rows), 'gonderildi': 0, 'reddedildi': 0, 'bekliyor': 0,
            'yol': {'amir': 0, 'acil': 0, 'zaman_asimi': 0}, 'bekleme': []}
    simdi = datetime.now()
    for r in rows:
        d = r['durum']
        if d == 'gonderildi':
            ozet['gonderildi'] += 1
            y = r['gonderim_yolu'] or 'amir'
            ozet['yol'][y] = ozet['yol'].get(y, 0) + 1
        elif d == 'reddedildi':
            ozet['reddedildi'] += 1
        elif d == 'bekliyor':
            ozet['bekliyor'] += 1
        try:
            bas = datetime.strptime(str(r['olusturma_ts'])[:19], '%Y-%m-%d %H:%M:%S')
            bit = (datetime.strptime(str(r['karar_ts'])[:19], '%Y-%m-%d %H:%M:%S')
                   if r['karar_ts'] else simdi)
            ozet['bekleme'].append(max(0, int((bit - bas).total_seconds() // 60)))
        except Exception:
            pass
    b = sorted(ozet.pop('bekleme'))
    ozet['bekleme_ort_dk'] = int(sum(b) / len(b)) if b else None
    ozet['bekleme_medyan_dk'] = b[len(b) // 2] if b else None
    ozet['bekleme_maks_dk'] = b[-1] if b else None
    return ozet


@app.route('/api/ariza/kuyruk', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def ariza_kuyruk():
    """Amir onay kuyruğu + son kararlar. ?durum=bekliyor|hepsi&gun=7"""
    conn = get_db()
    durum = (request.args.get('durum') or 'bekliyor').strip()
    try:
        gun = max(1, min(90, int(request.args.get('gun') or 7)))
    except (TypeError, ValueError):
        gun = 7
    sql = "SELECT * FROM ariza_bildirimleri WHERE 1=1"
    par = []
    if durum != 'hepsi':
        sql += " AND durum=?"
        par.append(durum)
    else:
        sql += f" AND olusturma_ts >= datetime('now','localtime','-{gun} days')"
    # TESİS SÜZGECİ 'lokasyon' DEĞİL 'tesis' PARAMETRESİYLE (2026-09-07):
    # panelin fetch sarmalayıcısı HER /api/ isteğine aktif tesisi (lokasyon=)
    # otomatik ekliyor. Uç bunu süzgeç sayınca üstteki TK1/TK2 anahtarı arıza
    # bildirimlerini SESSİZCE gizliyordu — rozet "1 bekleyen" derken liste boş
    # görünüyordu (kullanıcı 2026-09-07). Arıza kuyruğu tesisten bağımsızdır:
    # varsayılan TÜM tesisler; süzmek isteyen sayfadaki seçiciyi kullanır.
    tesis = (request.args.get('tesis') or '').strip().upper()
    if tesis in ('TK1', 'TK2'):
        sql += " AND lokasyon=?"
        par.append(tesis)
    sql += " ORDER BY (durum='bekliyor') DESC, (oncelik='acil') DESC, id DESC LIMIT 200"
    rows = conn.execute(sql, par).fetchall()
    bekleyen = conn.execute(
        "SELECT COUNT(*) n FROM ariza_bildirimleri WHERE durum='bekliyor'").fetchone()['n']
    cfg = _bakim_config()
    return jsonify({
        'kayitlar': [_ariza_satir(r, conn) for r in rows],
        'bekleyen': bekleyen,
        'amir': _ariza_amir_mi(cfg, g.panel_ku['kullanici_adi']) or g.panel_ku['admin'],
        'bakim_hazir': _bakim_hazir(cfg),
        # İlk hafta ölçüleri (Halil/Gökhan): tesis süzgeciyle uyumlu, 7 gün
        'haftalik': _ariza_haftalik_ozet(conn, 7, tesis),
    })


def _ariza_makine_listesi(lokasyon):
    """Amirin secebilecegi makineler: sahada GERCEKTEN kullanilanlar.

    İki kaynak birlestirilir:
      · son 90 gunun vardiya hat adlari (kaynak/metal/TK2 montaj: hat = makine)
      · sabit hatli bolumlerin MAKINE listeleri (tel/pres/plastik/TK1 montaj —
        operatorun vardiyasi 'Tel Üretimi' gibi HAT adi tasir, bakim ise gercek
        makineyi ister; amirin duzeltmesi gereken en sik alan budur)
    Her makinede bakim eslesmesi olup olmadigi da doner — amir kod eslenmemis
    bir makineyi secerse bunu onceden gorur."""
    lok = (lokasyon or 'TK2').upper()
    adlar = []
    conn = get_db()
    try:
        for r in conn.execute(
                "SELECT DISTINCT robot_no FROM vardiyalar "
                "WHERE COALESCE(lokasyon,'TK2')=? AND robot_no IS NOT NULL "
                "  AND tarih >= date('now','localtime','-90 day') ORDER BY robot_no", (lok,)):
            # Kaldırılan makineler (Iveco, Tezgah 1) eski vardiyalarıyla geri gelmesin
            if (r['robot_no'] and r['robot_no'] not in adlar
                    and (lok, r['robot_no']) not in KALDIRILAN_MAKINELER):
                adlar.append(r['robot_no'])
    except Exception as e:
        print(f'[ARIZA] makine listesi (vardiya) okunamadi: {e}')
    # Sabit hatli bolumlerin makineleri
    for (kl, kb), hat in KAYITTA_HAT.items():
        if kl != lok:
            continue
        for m in HAT_MAKINELERI.get(hat, ()):
            if m not in adlar and m not in GIZLI_HATLAR:
                adlar.append(m)
    cfg = _bakim_config()
    return [{'ad': a, 'bakim_kodu': _bakim_kodu(cfg, a, lok, conn)} for a in adlar]


@app.route('/api/ariza/makineler', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def ariza_makineler():
    """Düzeltme ekranındaki makine seçeneği (?lokasyon=TK1|TK2)."""
    return jsonify(_ariza_makine_listesi(request.args.get('lokasyon')))


@app.route('/api/ariza/bakim_makineleri', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def ariza_bakim_makineleri():
    """Amirin atama yapacağı BAKIM makineleri (?lokasyon=TK1|TK2).

    Birim yoluna göre gruplanır: bakım sisteminde onlarca makine aynı adı
    taşıyor ('HİDROLİK PRES'), ayırt eden şey hattı."""
    lok = (request.args.get('lokasyon') or '').strip().upper()
    liste = _bakim_katalog(get_db(), lok if lok in ('TK1', 'TK2') else None)
    return jsonify([{'kod': m['kod'], 'ad': m['ad'],
                     'yer': (m['yol'] or '').split('›')[-1].strip(),
                     'lokasyon': m['lokasyon']} for m in liste])


# ── MAKİNE EŞLEŞTİRME PANELİ (kullanıcı 2026-11-27) ──────────────────────
# "Forge'dan bir panel oluştur, bizdeki makine listesi ile bakım programındaki
#  makineleri eşleştireyim." Bakım API'si yalnız KENDİ kodunu tanır (TKRK01);
# operatör Forge makinesinde (ABB1, Hidrolik Pres 12, M5) vardiya açar. Otonom
# özet/form ve arıza talebi bu çeviriyle gider — çevirisi olmayan makine için
# bakıma HİÇBİR ŞEY gitmez (2026-11-26 sayımı: 75 aktif makinenin 37'si).
# Panel eşleşmesi bakim_makine_eslesme'ye yazılır ve config'ten ÖNCE gelir.
# SEÇİM GRUBU (hidrolik pres / kesim) BURADA YAZILABİLİR: arıza onayındaki
# otomatik yazım o gruplarda kapalı (her talepte makine değişiyor), ama bu
# ekranda kullanıcı sahadaki makineyi bilerek eşliyor. Eşlenen makinede arıza
# formu artık "hangi pres?" diye sormaz, doğrudan bu kodu kullanır.
ESLESME_GUN = 60           # makine listesi: son N günde vardiya/kayıt görülenler — 120'de
                           # sabit hata geçişten önceki eski hat adları (LF-LFP, TK1-M2) da makine gibi görünüyordu


def _eslesme_forge_makineleri(conn, lok):
    """Forge'un bildiği makineler → {ad: {'bolum', 'kullanim', 'son'}}.

    Kaynaklar: (1) son ESLESME_GUN günün vardiya hat adları (kaynak/metal/TK2
    montaj/işleme: hat = makine); (2) sabit hatlı bölümlerin makine listeleri
    (tel, plastik, pres, TK1 montaj, lazer) — kullanım, kaydın istasyonundan;
    (3) eşleşmesi tanımlı ama son dönemde kullanılmamış makineler."""
    out = {}

    def ekle(ad, bolum, n=0, son=''):
        ad = str(ad or '').strip()
        if not ad or ad in GIZLI_HATLAR or (lok, ad) in KALDIRILAN_MAKINELER:
            return
        d = out.setdefault(ad, {'bolum': bolum or '', 'kullanim': 0, 'son': ''})
        d['bolum'] = d['bolum'] or (bolum or '')
        d['kullanim'] += int(n or 0)
        if son and son > d['son']:
            d['son'] = son
    sinir = f'-{ESLESME_GUN} day'
    for r in conn.execute(
            "SELECT robot_no, bolum, COUNT(*) n, MAX(tarih) son FROM vardiyalar "
            "WHERE COALESCE(lokasyon,'TK2')=? AND robot_no IS NOT NULL AND robot_no<>'' "
            "  AND tarih >= date('now','localtime',?) GROUP BY robot_no, bolum", (lok, sinir)):
        hat = str(r['robot_no']).strip()
        if _otonom_hat_makineleri(hat):
            continue                      # sabit hat adı ('Tel Üretimi') makine değil
        ekle(hat, r['bolum'], r['n'], r['son'])
    hatlar = [(hat, kb) for (kl, kb), hat in KAYITTA_HAT.items() if kl == lok]
    if lok == 'TK2':
        hatlar += [(h, 'lazer') for h in OTONOM_EK_HATLAR]
    for hat, kb in hatlar:
        mak = _otonom_hat_makineleri(hat)
        for m in mak:
            ekle(m, kb)
        for r in conn.execute(
                "SELECT u.istasyon, COUNT(*) n, MAX(v.tarih) son FROM uretim_kayitlari u "
                "JOIN vardiyalar v ON v.id=u.vardiya_id WHERE v.robot_no=? "
                "  AND COALESCE(v.lokasyon,'TK2')=? AND v.tarih >= date('now','localtime',?) "
                "GROUP BY u.istasyon", (hat, lok, sinir)):
            try:
                i = int(r['istasyon'] or 0)
            except (TypeError, ValueError):
                i = 0
            if 1 <= i <= len(mak):
                ekle(mak[i - 1], kb, r['n'], r['son'])
    for r in conn.execute("SELECT forge_makine FROM bakim_makine_eslesme WHERE lokasyon=?", (lok,)):
        ekle(r['forge_makine'], '')
    # Sabit makine listeleri (2026-12-02): kullanılmamış olsalar da görünsünler —
    # ABB9 (9. robot) ve işleme makineleri (TKMA…) son 60 günde vardiya görmemiş olabilir.
    if lok == 'TK2' and KUR.cofle_mi():
        for m in KAYNAK_ROBOTLARI:
            ekle(m, 'kaynak')
        for m in ISLEME_MAKINELERI:
            ekle(m, 'isleme')
    return out


@app.route('/api/bakim/eslesme', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def bakim_eslesme_liste():
    """Eşleştirme paneli (?tesis=TK1|TK2): Forge makineleri + bakım karşılığı +
    bakım kataloğu. 'tesis' BİLEREK 'lokasyon' değil: panelFetch her isteğe
    üstteki TK1/TK2 anahtarının lokasyon= değerini ekliyor."""
    lok = (request.args.get('tesis') or request.args.get('lokasyon') or 'TK2').strip().upper()
    if lok not in ('TK1', 'TK2'):
        lok = 'TK2'
    conn = get_db()
    cfg = _bakim_config()
    katalog = {r['kod']: dict(r) for r in conn.execute(
        "SELECT kod, ad, yol, durum, lokasyon FROM bakim_makineleri")}
    panel = {r['forge_makine'].strip().lower(): dict(r) for r in conn.execute(
        "SELECT forge_makine, bakim_kodu, tanimlayan, tanim_ts FROM bakim_makine_eslesme WHERE lokasyon=?",
        (lok,))}
    cfg_es = {k.lower(): v for k, v in BAKIM_VARSAYILAN_ESLESME.items()}   # en düşük öncelik
    cfg_es.update({str(k).strip().lower(): str(v or '').strip().upper()
                   for k, v in (cfg.get('makine_eslesme') or {}).items() if str(v or '').strip()})
    otonom = {}
    try:
        for r in conn.execute(
                "SELECT bakim_kodu, COUNT(DISTINCT tarih) gun, MAX(form_bekleniyor) fb FROM otonom_uretim "
                "WHERE tarih >= date('now','localtime','-30 day') GROUP BY bakim_kodu"):
            otonom[r['bakim_kodu']] = (r['gun'], bool(r['fb']))
    except Exception:
        pass                              # otonom tablosu henüz yoksa
    makineler = []
    for ad, d in _eslesme_forge_makineleri(conn, lok).items():
        p = panel.get(ad.lower())
        if p and p['bakim_kodu']:
            kod, kaynak = p['bakim_kodu'].strip().upper(), 'panel'
        elif cfg_es.get(ad.lower()):
            kod, kaynak, p = cfg_es[ad.lower()], 'ayar', None
        elif _BAKIM_KOD_RE.fullmatch(ad.upper()) and (katalog.get(ad.upper()) or {}).get('durum') == 'aktif':
            kod, kaynak, p = ad.upper(), 'ad', None       # adı bakım kodu (işleme TKMA…)
        else:
            kod, kaynak, p = '', '', None
        k = katalog.get(kod) or {}
        gun, fb = otonom.get(kod, (0, False))
        makineler.append({
            'ad': ad, 'bolum': d['bolum'], 'kullanim': d['kullanim'], 'son': d['son'],
            'bakim_kodu': kod, 'kaynak': kaynak,
            'tanimlayan': (p or {}).get('tanimlayan') or '', 'tanim_ts': (p or {}).get('tanim_ts') or '',
            'bakim_ad': k.get('ad') or '', 'bakim_yer': (k.get('yol') or '').split('›')[-1].strip(),
            'bakim_durum': (k.get('durum') or ('yok' if kod else '')),
            'otonom_gun': gun, 'form_bekleniyor': fb,
            'secim_grubu': bool(_ariza_secim_grubu(ad)),
        })
    makineler.sort(key=lambda m: (m['bolum'], -m['kullanim'], m['ad']))
    # PASİF KARTLAR DA LİSTELENİR (2026-11-30): TK1 hidrolik preslerin bakımdaki 52
    # kartından yalnız 13'ü aktif (TKHP01-06, 13-18, 47 — bakımın teyidi). Forge'daki
    # pres numarası 2026-12-16'ya kadar (Hidrolik Pres 12, 19…) TKHP numarası DEĞİLDİ;
    # artık etiket 1..12 = TKHP01..12 (BAKIM_VARSAYILAN_ESLESME). Pasif kart SEÇİLEMEZ (bakım pasif makinede formu 409 ile
    # reddeder) ama görünür: etikette pasif kod çıkarsa "bakımda aktif edilmeli".
    def _dogal(s):
        return [int(p) if p.isdigit() else p for p in re.split(r'(\d+)', s or '')]
    kat = [{'kod': r['kod'], 'ad': r['ad'], 'yer': (r['yol'] or '').split('›')[-1].strip(),
            'durum': r['durum']}
           for r in conn.execute("SELECT kod, ad, yol, durum FROM bakim_makineleri "
                                 "WHERE lokasyon=? AND durum IN ('aktif','pasif')", (lok,))]
    kat.sort(key=lambda k: (_dogal(k['yer']), _dogal(k['kod'])))
    return jsonify({'tesis': lok, 'makineler': makineler, 'katalog': kat,
                    'gun': ESLESME_GUN, 'bakim_hazir': _bakim_hazir(cfg)})


@app.route('/api/bakim/eslesme', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def bakim_eslesme_kaydet():
    """{makine, tesis, bakim_kodu} — kod boşsa panel eşleşmesi SİLİNİR (varsa
    ayar dosyasındaki eşleşmeye döner). Kod bakım kataloğunda AKTİF olmalı."""
    d = request.get_json(silent=True) or {}
    makine = ' '.join(str(d.get('makine') or '').split())[:80]
    lok = str(d.get('tesis') or d.get('lokasyon') or '').strip().upper()
    kod = str(d.get('bakim_kodu') or '').strip().upper()
    if not makine or lok not in ('TK1', 'TK2'):
        return jsonify({'hata': 'makine ve tesis (TK1/TK2) zorunlu'}), 400
    conn = get_db()
    kim = (getattr(g, 'panel_ku', None) or {}).get('kullanici_adi') or ''
    if not kod:
        conn.execute("DELETE FROM bakim_makine_eslesme WHERE lower(forge_makine)=lower(?) AND lokasyon=?",
                     (makine, lok))
        conn.commit()
        print(f'[BAKIM] eşleşme kaldırıldı (panel): {makine} ({lok}) · {kim}')
        return jsonify({'ok': True, 'makine': makine, 'bakim_kodu': ''})
    r = conn.execute("SELECT kod, ad, durum, lokasyon FROM bakim_makineleri WHERE kod=?", (kod,)).fetchone()
    if not r:
        return jsonify({'hata': f'{kod} bakım kataloğunda yok — önce "Makine listesini tazele"'}), 400
    if (r['durum'] or '') != 'aktif':
        return jsonify({'hata': f'{kod} bakım kataloğunda {r["durum"]} — aktif bir makine seçin'}), 400
    if r['lokasyon'] and r['lokasyon'] != lok:
        return jsonify({'hata': f'{kod} {r["lokasyon"]} makinesi — {lok} makinesiyle eşlenemez'}), 400
    conn.execute("DELETE FROM bakim_makine_eslesme WHERE lower(forge_makine)=lower(?) AND lokasyon=?",
                 (makine, lok))
    conn.execute("INSERT INTO bakim_makine_eslesme (forge_makine, lokasyon, bakim_kodu, tanimlayan, tanim_ts) "
                 "VALUES (?,?,?,?,datetime('now','localtime'))", (makine, lok, kod, kim))
    conn.commit()
    print(f'[BAKIM] eşleşme tanımlandı (panel): {makine} ({lok}) → {kod} · {kim}')
    return jsonify({'ok': True, 'makine': makine, 'bakim_kodu': kod, 'bakim_ad': r['ad']})


def _ariza_duzelt_uygula(conn, kayit, d, amir):
    """Gövdedeki düzeltmeleri kayda işler; (degisti, kayit) döner.

    İlk düzeltmede operatörün ORİJİNAL metni/makinesi saklanır — sonraki
    düzeltmeler onu ezmez, çünkü değerli olan operatörün ilk ifadesidir."""
    yeni_acik = ' '.join(str(d.get('aciklama') or '').split())
    yeni_mak = str(d.get('makine') or '').strip()
    yeni_onc = str(d.get('oncelik') or '').strip().lower()
    alan, par = [], []
    if yeni_acik and yeni_acik != kayit['aciklama']:
        if len(yeni_acik) < 5:
            return None, 'Açıklama en az 5 karakter olmalı'
        if not kayit.get('orijinal_aciklama'):
            alan.append('orijinal_aciklama=?')
            par.append(kayit['aciklama'])
        alan.append('aciklama=?')
        par.append(yeni_acik)
        kayit['aciklama'] = yeni_acik
    if yeni_mak and yeni_mak != kayit['makine']:
        if not kayit.get('orijinal_makine'):
            alan.append('orijinal_makine=?')
            par.append(kayit['makine'])
        alan.append('makine=?')
        par.append(yeni_mak)
        kayit['makine'] = yeni_mak
    if yeni_onc in ARIZA_ONCELIK and yeni_onc != kayit['oncelik']:
        alan.append('oncelik=?')
        par.append(yeni_onc)
        kayit['oncelik'] = yeni_onc
    # BAKIM MAKİNESİ ATAMASI (kullanıcı 2026-09-07): amir hangi bakım
    # makinesinin kastedildiğini seçer; seçim grubu dışındaki makinelerde bu
    # atama KALICI olur — operatör sonraki bildiriminde tanımlı makineyi görür.
    yeni_kod = str(d.get('bakim_kodu') or '').strip().upper()
    if yeni_kod and yeni_kod != (kayit.get('bakim_kodu') or ''):
        if not conn.execute("SELECT 1 FROM bakim_makineleri WHERE kod=?", (yeni_kod,)).fetchone():
            return None, f'{yeni_kod} bakım makine listesinde yok'
        alan.append('bakim_kodu=?')
        par.append(yeni_kod)
        kayit['bakim_kodu'] = yeni_kod
        _bakim_eslesme_yaz(conn, kayit['makine'], kayit.get('lokasyon'), yeni_kod, amir)
    if not alan:
        return False, kayit
    alan += ['duzenleyen=?', "duzenleme_ts=datetime('now','localtime')"]
    par.append(amir)
    par.append(kayit['id'])
    conn.execute(f"UPDATE ariza_bildirimleri SET {', '.join(alan)} WHERE id=?", par)
    conn.commit()
    return True, kayit


@app.route('/api/ariza/<int:aid>/duzelt', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def ariza_duzelt(aid):
    """Amir bildirimi düzeltir (bakıma göndermeden). Body: {aciklama?, makine?, oncelik?}

    NEDEN AYRI UÇ: amir bazen düzeltip beklemeye devam eder (makineyi teyit
    edecek, operatöre soracak). Düzeltmenin onaya bağlı olması bunu engellerdi."""
    conn = get_db()
    r = conn.execute("SELECT * FROM ariza_bildirimleri WHERE id=?", (aid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Bildirim bulunamadı'}), 404
    if r['durum'] != 'bekliyor':
        return jsonify({'hata': f'Bu bildirim zaten işlenmiş ({r["durum"]}) — düzeltilemez'}), 409
    amir = g.panel_ku['ad_soyad'] or g.panel_ku['kullanici_adi']
    degisti, sonuc = _ariza_duzelt_uygula(conn, dict(r), request.get_json(silent=True) or {}, amir)
    if degisti is None:
        return jsonify({'hata': sonuc}), 400
    if degisti:
        print(f'[ARIZA] #{aid} düzeltildi ({amir}): {sonuc["makine"]} · {sonuc["aciklama"][:50]}')
    return jsonify({'basarili': True, 'degisti': bool(degisti)})


@app.route('/api/ariza/<int:aid>/onayla', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def ariza_onayla(aid):
    """Amir bildirimi onaylar → bakım sistemine iletilir.
    Body: {not?, oncelik?} — amir önceliği düzeltebilir (üretim durumunu O bilir)."""
    conn = get_db()
    r = conn.execute("SELECT * FROM ariza_bildirimleri WHERE id=?", (aid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Bildirim bulunamadı'}), 404
    if r['durum'] != 'bekliyor':
        return jsonify({'hata': f'Bu bildirim zaten işlenmiş ({r["durum"]})'}), 409
    d = request.get_json(silent=True) or {}
    amir = g.panel_ku['ad_soyad'] or g.panel_ku['kullanici_adi']
    # HER HÂLDE JSON (2026-09-08 saha): bir istisna HTML 500 sayfası üretiyor,
    # panel de "Bağlantı hatası" deyip sebebi yutuyordu. Sebep artık toast'ta.
    try:
        # Ekrandaki düzeltmeler (açıklama/makine/öncelik) ÖNCE kaydedilir: bakıma
        # gönderim başarısız olsa bile amirin emeği kaybolmasın.
        degisti, kayit = _ariza_duzelt_uygula(conn, dict(r), d, amir)
        if degisti is None:
            return jsonify({'hata': kayit}), 400
        kayit['karar_notu'] = ' '.join(str(d.get('not') or '').split())[:500] or None

        ok, mesaj, url = _ariza_bakima_gonder(conn, kayit, 'amir', amir)
        if not ok:
            return jsonify({'hata': mesaj}), 424
        conn.execute(
            "UPDATE ariza_bildirimleri SET durum='gonderildi', amir=?, oncelik=?, "
            "karar_notu=?, karar_ts=datetime('now','localtime'), gonderim_yolu='amir' WHERE id=?",
            (amir, kayit['oncelik'], kayit['karar_notu'], aid))
        conn.commit()
    except Exception as e:
        import traceback
        print(f'[ARIZA] #{aid} onay HATASI: {e!r}\n{traceback.format_exc()}')
        return jsonify({'hata': f'Sunucu hatası: {e!r}', 'asama': 'onay'}), 500
    print(f'[ARIZA] #{aid} onaylandı ({amir}) -> bakım')
    return jsonify({'basarili': True, 'mesaj': mesaj, 'url': url})


@app.route('/api/ariza/<int:aid>/reddet', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def ariza_reddet(aid):
    """Amir bildirimi reddeder. SEBEP ZORUNLU — kayıt sistemde kalır (eğitim verisi)."""
    d = request.get_json(silent=True) or {}
    sebep = ' '.join(str(d.get('sebep') or '').split())
    if len(sebep) < 3:
        return jsonify({'hata': 'Red sebebi zorunlu — operatör neden reddedildiğini görmeli'}), 400
    conn = get_db()
    r = conn.execute("SELECT durum FROM ariza_bildirimleri WHERE id=?", (aid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Bildirim bulunamadı'}), 404
    if r['durum'] != 'bekliyor':
        return jsonify({'hata': f'Bu bildirim zaten işlenmiş ({r["durum"]})'}), 409
    amir = g.panel_ku['ad_soyad'] or g.panel_ku['kullanici_adi']
    conn.execute(
        "UPDATE ariza_bildirimleri SET durum='reddedildi', amir=?, karar_notu=?, "
        "karar_ts=datetime('now','localtime') WHERE id=?", (amir, sebep[:500], aid))
    conn.commit()
    print(f'[ARIZA] #{aid} reddedildi ({amir}): {sebep[:60]}')
    return jsonify({'basarili': True})


def ariza_hatirlatma_job():
    """Amir onayı bekleyen bildirimlerde AMİRE HATIRLATMA (periyodik).

    KURAL (kullanıcı 2026-09-23): "Talep acil bile olsa amir kontrolüne düşsün,
    hiçbir şekilde bakım programına otomatik iletilmesin." İki otomatik yol da
    kaldırıldı: 30 dakikalık zaman aşımı (2026-09-18) ve acil hızlı yolu
    (2026-09-23). Acil bildirimin ayrıcalığı yalnız kuyrukta öne çıkması ve
    amire giden push'un başlığıdır.

    İş, bekleyen bildirimi bakıma GÖNDERMEZ — amirlere hatırlatma push'u atar ve
    damgalar. Damga olmasa 5 dakikalık periyotta her turda push giderdi.
    Süre config'ten: hatirlatma_dk (eski ad yukseltme_dk), 0 = hatırlatma kapalı.
    Kayıt hiçbir hâlde kendiliğinden kapanmaz; amir onaylar ya da reddeder."""
    cfg = _bakim_config()
    try:
        dk = int(cfg.get('hatirlatma_dk', cfg.get('yukseltme_dk', 30)))
    except (TypeError, ValueError):
        dk = 30
    if dk <= 0:
        return
    conn = db_connect()
    try:
        rows = conn.execute(
            "SELECT * FROM ariza_bildirimleri WHERE durum='bekliyor' "
            f"  AND olusturma_ts <= datetime('now','localtime','-{dk} minutes') "
            "  AND (hatirlatma_ts IS NULL OR "
            f"       hatirlatma_ts <= datetime('now','localtime','-{dk} minutes'))").fetchall()
        for r in rows:
            kayit = dict(r)
            _ariza_amirlere_haber(cfg, kayit, hatirlatma=True)
            conn.execute(
                "UPDATE ariza_bildirimleri SET hatirlatma_ts=datetime('now','localtime'), "
                "hatirlatma_sayisi=COALESCE(hatirlatma_sayisi,0)+1 WHERE id=?", (kayit['id'],))
            conn.commit()
            print(f'[ARIZA] #{kayit["id"]} {dk} dk onay bekliyor — amirlere hatırlatıldı')
    except Exception as e:
        print(f'[ARIZA] hatırlatma işi hatası: {e}')
    finally:
        conn.close()


@app.route('/api/bakim/uygun', methods=['GET'])
def bakim_uygun():
    """Mobil buton görünürlüğü: operatör bu makinede arıza bildirebilir mi?

    BAKIM API'SİNDEN BAĞIMSIZ (2026-09-07): amir onaylı akışta bildirim önce
    MES'te toplanır; bakım sistemine iletim AMİR ADIMINDA gerekir. Buton
    görünürlüğünü API anahtarına bağlamak, anahtar gelene kadar operatörün
    hiç arıza bildirememesi demekti — akışın MES tarafı zaten çalışıyor.
    Kural: bakim_config.json VARSA (özellik kurulmuş) ve ariza_bildirimi
    kapatılmamışsa buton görünür. Makine eşlemesi ve API hazırlığı bilgi
    olarak döner — amir tarafındaki uyarılar bunları kullanır.
    Oturumsuz ve salt-bilgi: sır sızdırmaz."""
    cfg = _bakim_config()
    if not cfg or cfg.get('ariza_bildirimi') is False:
        return jsonify({'uygun': False})
    return jsonify({'uygun': True,
                    'bakim_eslesme': bool(_bakim_kodu(
                        cfg, request.args.get('makine'),
                        (request.args.get('lokasyon') or 'TK2').upper())),
                    'bakim_hazir': _bakim_hazir(cfg)})


@app.route('/api/bakim/makine_tazele', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def bakim_makine_tazele():
    """Bakım makine kataloğunu bakım sisteminden yeniler (panel düğmesi)."""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return jsonify({'hata': 'Bakım entegrasyonu yapılandırılmamış (API anahtarı yok)'}), 503
    sonuc, hata = _bakim_katalog_tazele(get_db(), cfg)
    if hata:
        return jsonify({'hata': hata}), 424
    return jsonify({'basarili': True, **sonuc})


def _bakim_katalog_tazele(conn, cfg):
    """GET /api/integrations/forge/machines → katalog. (sonuc, hata) döner.

    v0.9.8 sözleşmesi: {ok, count, machines:[{code,name,status,unit_path,...}]}.
    Halil Bey: "listede olmayan bir kodu Forge tarafında da kaldırın" →
    yanıtta bulunmayan kodlar SİLİNMEZ, durum='silindi' olur (eski kayıtlar
    o koda referans veriyor olabilir; adı görünmeye devam etsin). Başarısızlıkta
    katalog BOZULMAZ."""
    yol = (cfg.get('makine_listesi_yolu') or BAKIM_MAKINE_YOLU)
    kod, d = _bakim_get(cfg, yol, timeout=(3, 30))
    if kod == 0:
        return None, 'Bakım sistemine ulaşılamadı'
    if kod != 200:
        return None, f'Bakım sistemi HTTP {kod} döndü — makine listesi ucu/anahtar teyit edilmeli'
    liste = d if isinstance(d, list) else (d.get('machines') or d.get('data') or [])
    if not liste:
        return None, 'Bakım sistemi boş liste döndü — katalog korundu'
    gelen = {str(m.get('code') or m.get('kod') or '').strip().upper() for m in liste}
    gelen.discard('')
    onceki = {r['kod'] for r in conn.execute("SELECT kod FROM bakim_makineleri")}
    n = _bakim_katalog_yaz(conn, liste)
    silinen = sorted(onceki - gelen)
    if silinen:
        conn.executemany("UPDATE bakim_makineleri SET durum='silindi', "
                         "guncelleme_ts=datetime('now','localtime') WHERE kod=?",
                         [(k,) for k in silinen])
        conn.commit()
    pasif = sum(1 for m in liste if str(m.get('status') or '').lower() == 'pasif')
    print(f'[BAKIM] makine kataloğu tazelendi: {n} makine, {len(gelen - onceki)} yeni, '
          f'{pasif} pasif, {len(silinen)} listede yok')
    return {'makine': n, 'yeni': len(gelen - onceki), 'pasif': pasif,
            'silinen': len(silinen), 'uretildi': d.get('generated_at') if isinstance(d, dict) else None}, None


def bakim_katalog_job():
    """Günde bir (06:30) makine kataloğunu tazeler — Halil Bey: günde bir yeterli."""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return
    conn = db_connect()
    try:
        _sonuc, hata = _bakim_katalog_tazele(conn, cfg)
        if hata:
            print(f'[BAKIM] günlük katalog tazeleme başarısız: {hata}')
    except Exception as e:
        print(f'[BAKIM] günlük katalog tazeleme hatası: {e}')
    finally:
        conn.close()


@app.route('/api/bakim/deneme', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def bakim_deneme_durum():
    """test-1 deneme talebinin bakım tarafındaki durumu — talep AÇMAZ, yalnız
    okur. Bakım sisteminin döndürdüğü (sır içermeyen) alanlar olduğu gibi
    gösterilir: panelde 'talebi göremiyorum' sorusunun cevabı burada."""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return jsonify({'hata': 'Entegrasyon hazır değil — önce Bağlantı testi'}), 503
    kod, d = _bakim_get(cfg, f'{BAKIM_WORK_ORDER_YOLU}/test-1', timeout=(3, 10))
    if kod == 404:
        return jsonify({'var': False, 'mesaj': 'Bakım tarafında external_id test-1 ile talep YOK — henüz açılmamış'})
    if kod != 200 or not isinstance(d, dict):
        return jsonify({'hata': f'Durum okunamadı: HTTP {kod} {str(d)[:200]}'}), 424
    alanlar = {k: d.get(k) for k in ('id', 'code', 'work_order_no', 'status', 'priority', 'machine_code',
                                     'opened_at', 'work_started_at', 'wait_reason', 'finished_at',
                                     'closed_at', 'url')}
    return jsonify({'var': True, **alanlar,
                    'durum_etiketi': _bakim_durum_etiketi(d.get('status'), d.get('wait_reason'))})


@app.route('/api/bakim/deneme', methods=['POST'])
@panel_gerekli(izin='ariza-onay')
def bakim_deneme():
    """Devreye alma denemesi (Halil Bilgin sırası, adım 3-4): external_id
    "test-1", öncelik düşük, bir work-order açılır ve durumu hemen okunur.
    Bakım yöneticisi bu talebi tanıyıp reddeder; test kullanıcısını pasife
    alır. Aynı düğmeye ikinci basış duplicate:true döner → yalnız durum
    tazelenir, ikinci talep AÇILMAZ. Body: {makine_kodu?}"""
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return jsonify({'hata': 'Entegrasyon hazır değil — önce Bağlantı testi'}), 503
    d = request.get_json(silent=True) or {}
    conn = get_db()
    kod = str(d.get('makine_kodu') or '').strip().upper()
    if not kod:
        # Katalogdan gerçek bir aktif makine: talep bakımda düzgün görünsün
        r = conn.execute("SELECT kod FROM bakim_makineleri WHERE durum='aktif' "
                         "ORDER BY CASE WHEN kod='TKRK01' THEN 0 ELSE 1 END, kod LIMIT 1").fetchone()
        kod = r['kod'] if r else ''
    if not kod:
        return jsonify({'hata': 'Katalogda aktif makine yok — önce "Makine listesini tazele"'}), 400
    ku = g.panel_ku
    govde = {
        'machine_code': kod,
        'user': {'username': ku['kullanici_adi'], 'full_name': ku['ad_soyad'] or ku['kullanici_adi'],
                 'location': 'TK2', 'lang': 'tr'},
        'external_id': 'test-1',
        'title': 'Forge entegrasyon denemesi — lütfen REDDEDİN',
        'description': ('Cofle Forge (MES) ↔ bakım sistemi devreye alma denemesi. '
                        'Gerçek bir arıza DEĞİLDİR; bakım yöneticisi bu talebi reddedebilir.\n\n'
                        f'Gönderen: {ku["ad_soyad"] or ku["kullanici_adi"]} · '
                        f'{datetime.now().strftime("%Y-%m-%d %H:%M")}'),
        'priority': 'dusuk',
    }
    hedef = cfg['api_url'].rstrip('/') + ((cfg.get('work_order_yolu') or '').strip() or BAKIM_WORK_ORDER_YOLU)
    try:
        r = _bakim_post(hedef, cfg['api_anahtari'], govde)
        yanit = r.json() if r.status_code < 500 else {}
    except Exception as e:
        return jsonify({'hata': f'Bakım sistemine ulaşılamadı: {e!r}'}), 424
    if r.status_code != 200:
        aciklama = {400: 'eksik alan', 401: 'API anahtarı reddedildi',
                    403: 'kullanıcı pasif ya da makine lokasyon dışı',
                    404: 'makine bakım sisteminde bulunamadı'}.get(r.status_code, '')
        return jsonify({'hata': f'Bakım sistemi reddetti (HTTP {r.status_code}'
                                + (f' — {aciklama}' if aciklama else '') + ')',
                        'yanit': str(yanit)[:300]}), 424
    yanit = yanit or {}
    durum = _bakim_durum_sorgula(cfg, 'test-1') or {}
    print(f'[BAKIM] deneme talebi: {yanit.get("work_order_no") or yanit.get("code")} '
          f'dup={bool(yanit.get("duplicate"))} durum={durum.get("status")}')
    return jsonify({'basarili': True, 'makine_kodu': kod,
                    'talep_no': yanit.get('work_order_no') or yanit.get('code'),
                    'url': yanit.get('url'), 'duplicate': bool(yanit.get('duplicate')),
                    'acilis_durumu': yanit.get('status'),
                    'durum': durum.get('status'), 'durum_etiketi': _bakim_durum_etiketi(durum.get('status'), durum.get('wait_reason')),
                    'durum_sorgusu_calisti': bool(durum)})


@app.route('/api/bakim/ping', methods=['GET'])
@panel_gerekli(izin='ariza-onay')
def bakim_ping():
    """Anahtar + erişim testi: GET /api/integrations/forge/ping →
    {ok, system:'bakim', version}. Halil Bey'in devreye alma sırasının 1. adımı."""
    try:
        cfg = _bakim_config()
        if not cfg.get('api_url'):
            return jsonify({'hata': 'api_url tanımlı değil (bakim_config.json)'}), 503
        anahtar = str(cfg.get('api_anahtari') or '')
        if not anahtar:
            return jsonify({'hata': 'API anahtarı yok — sunucuda COFLE_BAKIM_API_KEY tanımlanmalı'}), 503
        # ANAHTAR BİÇİM TEŞHİSİ (2026-09-08 saha): kullanıcı komuttaki <anahtar>
        # yer tutucusunu parantezleriyle yazdı. Değerin KENDİSİ asla dönmez;
        # yalnız uzunluk ve tipik yazım hataları.
        bicim = []
        if anahtar[:1] in ('<', '"', "'") or anahtar[-1:] in ('>', '"', "'"):
            bicim.append('köşeli parantez/tırnak ile kaydedilmiş — parantezsiz yazın')
        if anahtar != anahtar.strip() or any(ch in anahtar for ch in ' \t\r\n'):
            bicim.append('boşluk/satır sonu içeriyor')
        teshis = {'anahtar_kaynagi': cfg.get('anahtar_kaynagi'), 'anahtar_uzunluk': len(anahtar),
                  'anahtar_bicim': '; '.join(bicim) or 'ok', 'etkin': bool(cfg.get('etkin'))}
        if bicim:
            return jsonify({'hata': 'Anahtar biçimi hatalı: ' + '; '.join(bicim), **teshis}), 400
        kod, d = _bakim_get(cfg, BAKIM_PING_YOLU, timeout=(3, 10))
        if kod == 0:
            return jsonify({'hata': 'Bakım sistemine ulaşılamadı (ağ/adres)', **teshis}), 424
        if kod == 401:
            return jsonify({'hata': 'API anahtarı reddedildi (401) — anahtar yanlış ya da yenilenmiş', **teshis}), 424
        if kod != 200 or not isinstance(d, dict) or not d.get('ok'):
            return jsonify({'hata': f'Beklenmeyen yanıt: HTTP {kod} {str(d)[:200]}', **teshis}), 424
        return jsonify({'basarili': True, 'system': d.get('system'), 'version': d.get('version'), **teshis})
    except Exception as e:
        # Panel "Bağlantı hatası" deyip sebebi yutmasın: her hata JSON döner.
        print(f'[BAKIM] ping hatası: {e!r}')
        return jsonify({'hata': f'Sunucu hatası: {e!r}'}), 500


@app.route('/api/bakim/handoff', methods=['POST'])
@operator_required
def bakim_handoff():
    """Bakım sistemine geçiş bileti alır. Body: {makine, durus_id?, durus_sebebi?,
    baslangic_ts?, donus_url?, dil?, hedef?}. Döner: {url} → istemci oraya yönlenir.

    hedef='otonom' (v1.9.3, 2026-10-19): aynı uç makinenin otonom bakım formunu
    (vardiya başı / vardiya sonu) açar; title/external_id/started_at gönderilmez.

    PIN ŞART (operator_required): bilet almak bakım tarafında hesap açtırabilen
    bir işlem — kimliksiz istek kabul edilmez (uç nokta internete açık)."""
    if not g.operator_adi:
        return jsonify({'hata': 'Operatör girişi gerekli — PIN ile giriş yapın'}), 401
    cfg = _bakim_config()
    if not _bakim_hazir(cfg):
        return jsonify({'hata': 'Bakım entegrasyonu bu sunucuda yapılandırılmamış'}), 503
    data = request.get_json(silent=True) or {}
    otonom = str(data.get('hedef') or '').strip().lower() == 'otonom'
    if otonom and not _otonom_ayar(cfg)['etkin']:
        return jsonify({'hata': 'Otonom bakım entegrasyonu bu sunucuda kapalı'}), 503
    makine = str(data.get('makine') or '').strip()
    lokasyon = (g.operator_lokasyon or request.args.get('lokasyon') or 'TK2').upper()
    conn = get_db()
    # Operatörün seçtiği kod (kesim/pres grupları) varsa doğrudan kullanılır.
    kod = str(data.get('bakim_kodu') or '').strip().upper() or         _bakim_kodu(cfg, makine, lokasyon, conn)
    if not kod:
        return jsonify({'hata': f'"{makine}" bakım sisteminde eşlenmemiş — '
                                f'amir makine ataması yapmalı'}), 404

    kullanici = {
        'username': _bakim_kullanici(conn, g.operator_adi, lokasyon),
        'full_name': g.operator_adi,
        'location': lokasyon,
        'lang': (str(data.get('dil') or 'tr').lower()
                 if str(data.get('dil') or 'tr').lower() in ('tr', 'en', 'it') else 'tr'),
    }
    govde = {'machine_code': kod, 'user': kullanici}

    if otonom:
        # Otonom bilette title/description/priority/started_at/external_id
        # kullanılmaz (v1.9.3 §1) — gönderilmez.
        govde['hedef'] = 'otonom'
    else:
        # Duruş bağlamı varsa gönder: external_id çift talebi önler, started_at
        # arıza süresini doğru başlatır, sebep forma başlık olur (kılavuz 4. bölüm).
        if data.get('durus_id'):
            govde['external_id'] = f'durus-{data["durus_id"]}'
        sebep = str(data.get('durus_sebebi') or '').strip()
        if sebep:
            govde['title'] = f'{makine} — {sebep}'[:120]
        bas_ts = str(data.get('baslangic_ts') or '').strip()
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}', bas_ts):
            govde['started_at'] = bas_ts.replace('T', ' ')[:19]
    donus = str(data.get('donus_url') or '').strip()
    if donus.startswith(('http://', 'https://')):
        govde['return_url'] = donus

    try:
        r = _bakim_post(cfg['api_url'].rstrip('/') + '/api/integrations/forge/handoff',
                        cfg['api_anahtari'], govde)
    except Exception as e:
        print(f'[BAKIM] handoff ulaşılamadı: {e}')
        return jsonify({'hata': 'Bakım sistemine ulaşılamadı — ağ/adres kontrolü gerekli'}), 424
    try:
        d = r.json() or {}
    except Exception:
        d = {}
    if r.status_code != 200:
        # Kılavuzdaki hata tablosu — operatöre anlaşılır Türkçe
        mesaj = {400: 'Bakım sistemi isteği reddetti (eksik alan)',
                 401: 'API anahtarı reddedildi — bakım yöneticisinden güncel anahtarı alın',
                 403: 'Bakım sistemi izin vermedi (kullanıcı pasif ya da makine lokasyon dışı)',
                 404: 'Makine kodu bakım sisteminde bulunamadı — eşlemeyi kontrol edin',
                 }.get(r.status_code, f'Bakım sistemi hatası (HTTP {r.status_code})')
        # Otonom bilette bakımın kendi Türkçe metni daha açıklayıcı ("Bu makine
        # otonom bakım listesinde değil", "… hattında form henüz açılmadı") —
        # 401 hariç (anahtar sorununu operatöre değil yönetime söyleriz).
        if otonom and r.status_code in (403, 404, 409) and d.get('error'):
            mesaj = str(d['error'])[:200]
        print(f'[BAKIM] handoff{" (otonom)" if otonom else ""} {r.status_code}: {d.get("error") or d}')
        return jsonify({'hata': mesaj}), 424
    print(f'[BAKIM] handoff{" (otonom)" if otonom else ""} OK: {g.operator_adi} → {kod} '
          f'({govde.get("external_id") or "duruşsuz"})')
    return jsonify({'url': d.get('url'), 'makine': (d.get('machine') or {}).get('name')})
