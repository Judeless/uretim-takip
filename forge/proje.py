# -*- coding: utf-8 -*-
"""Proje Takip."""
import json
import re
from datetime import date, datetime, timedelta

from flask import g, jsonify, request

from forge.cekirdek import app, get_db, panel_gerekli


# ═════════════════════════════════════════════════════════════════════════════
#  PROJE TAKİP (kullanıcı 2026-09-15 · v2 hiyerarşi aynı gün)
# ═════════════════════════════════════════════════════════════════════════════
# v1: proje → düz iş listesi. Kullanıcı: "şu anki tasarım karışık" → v2:
#   PROJE = ANA REFERANS (94.PBL.144). Kırılımlar:
#     ana         → ana referansın kendi prosesleri: montaj / kaplama-boya → sevk
#                   (+ montaj fikstürü, aparat)                          parca_id NULL
#     parca       → ALT REFERANSLAR (130.5606 …): prosesler (kesim/büküm, kaynak)
#                   + TAKIMLAR alt başlığı (büküm kalıbı, kaynak fikstürü, aparat)
#     tel         → TEL ÜRETİMİ referansları (tel üretimi prosesiyle)
#     satin_alma  → beklenen SATIN ALMA parçaları (adet, tedarikçi; tek takip satırı)
# Takip edilen her kalem bir proje_is satırı: sorumlu, talep termini, üretim/teslim
# termini, durum, not. Yetki: 'proje-yonetim' her şey; 'proje-takip' görür + KENDİ
# satırında yalnız üretim termini / durum (sunucu alan bazında uygular).
# NOTLAR (v3): projeyi gören herkes her satıra not yazar (proje_not, yazanın adıyla);
# kendi notunu yazan, hepsini yönetici siler.
PROJE_IS_TIPLERI = [
    ('kesim_bukum', 'Kesim / büküm', 'proses'),
    ('kaynak', 'Kaynak', 'proses'),
    ('montaj', 'Montaj', 'proses'),
    ('kaplama_boya', 'Kaplama / boya', 'proses'),
    ('sevk', 'Sevk', 'proses'),
    ('tel_uretim', 'Tel üretimi', 'proses'),
    ('bukum_kalibi', 'Büküm kalıbı', 'takim'),
    ('kaynak_fiksturu', 'Kaynak fikstürü', 'takim'),
    ('aparat', 'Aparat', 'takim'),
    ('fikstur', 'Montaj / kontrol fikstürü', 'takim'),
    ('satin_alma', 'Satın alma', 'satin_alma'),
    ('diger', 'Diğer', 'proses'),
]
PROJE_IS_TIP = {k: ad for k, ad, _ in PROJE_IS_TIPLERI}
PROJE_IS_GRUP = {k: gr for k, _, gr in PROJE_IS_TIPLERI}
_PROJE_TIP_SIRA = {k: i for i, (k, _, _) in enumerate(PROJE_IS_TIPLERI)}
_PROJE_GRUP_SIRA = {'proses': 0, 'takim': 1, 'satin_alma': 2}
PROJE_KATEGORI_TIPLER = {
    # ana referans: montaj ya da kaplama/boya, ardından doğrudan sevk (kullanıcı v3) —
    # kesim/kaynak alt referanslarda. TAKIMLAR (kalıp / fikstür / aparat) YALNIZ alt
    # referansın altında (kullanıcı v6: 'fikstürü iki yerden talep edebiliyorum').
    # Eski ana satırlar silinmez, görünmeye devam eder.
    'ana': ['montaj', 'kaplama_boya', 'sevk'],
    'parca': ['kesim_bukum', 'kaynak', 'diger', 'bukum_kalibi', 'kaynak_fiksturu', 'aparat'],
    'tel': ['tel_uretim', 'diger'],
    'satin_alma': ['satin_alma'],
}
PROJE_KALEM_KATEGORI = ('parca', 'tel', 'satin_alma')
_PROJE_KATEGORI_VARSAYILAN = {'tel': ['tel_uretim'], 'satin_alma': ['satin_alma']}
PROJE_IS_DURUM = ('bekliyor', 'devam', 'tamam', 'iptal')
PROJE_DURUM = ('aktif', 'beklemede', 'tamamlandi', 'iptal')
_PROJE_IS_ALANLAR = ('tip', 'aciklama', 'atanan_id', 'baslangic', 'talep_termin', 'uretim_termin', 'durum')
# sorumlunun değiştirebildikleri — kendi işinin planı (başlangıç → üretim termini) ve durumu;
# notlar ayrı uçta (v5: Gantt için başlangıç eklendi)
_PROJE_ATANAN_ALANLAR = ('baslangic', 'uretim_termin', 'durum')


def _proje_tarih(v):
    """'' ya da geçerli 'YYYY-MM-DD'. Geçersizse ValueError."""
    v = str(v or '').strip()
    if not v:
        return ''
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', v):
        raise ValueError(f'geçersiz tarih: {v}')
    datetime.strptime(v, '%Y-%m-%d')
    return v


def _proje_adet(v):
    if v in (None, ''):
        return None
    try:
        f = float(str(v).replace(',', '.'))
    except (TypeError, ValueError):
        raise ValueError(f'geçersiz adet: {v}')
    if f < 0:
        raise ValueError(f'geçersiz adet: {v}')
    return f


def _proje_yetki(ku):
    """(yönetici_mi, görebilir_mi)"""
    yon = bool(ku['admin'] or 'proje-yonetim' in ku['izinler'])
    return yon, bool(yon or 'proje-takip' in ku['izinler'])


def _proje_kisi_adlari(conn):
    return {r['id']: (r['ad_soyad'] or r['kullanici_adi'])
            for r in conn.execute("SELECT id, kullanici_adi, ad_soyad FROM panel_kullanicilari").fetchall()}


def _proje_atanabilir_mi(conn, uid):
    r = conn.execute("SELECT aktif FROM panel_kullanicilari WHERE id=?", (uid,)).fetchone()
    return bool(r and r['aktif'])


def _proje_atanan_coz(conn, v):
    """'' / None → None; aksi hâlde aktif kullanıcı id'si (değilse ValueError)."""
    if v in (None, '', 0, '0'):
        return None
    if not str(v).isdigit() or not _proje_atanabilir_mi(conn, int(v)):
        raise ValueError('Sorumlu kullanıcı bulunamadı ya da pasif')
    return int(v)


def _proje_gecmis_yaz(conn, proje_id, is_id, alan, eski, yeni, kim):
    if str(eski if eski is not None else '') == str(yeni if yeni is not None else ''):
        return
    conn.execute("INSERT INTO proje_gecmis (proje_id, is_id, alan, eski, yeni, kim) VALUES (?,?,?,?,?,?)",
                 (proje_id, is_id, alan, '' if eski is None else str(eski),
                  '' if yeni is None else str(yeni), kim))


def _proje_is_json(r, adlar, bugun):
    d = dict(r)
    d['tip_ad'] = PROJE_IS_TIP.get(d['tip'], d['tip'])
    d['grup'] = PROJE_IS_GRUP.get(d['tip'], 'proses')
    d['atanan_ad'] = adlar.get(d['atanan_id'], '') if d.get('atanan_id') else ''
    acik = d['durum'] not in ('tamam', 'iptal')
    # GECİKEN: talep termini geçti ve iş bitmedi. RİSK: sorumlunun verdiği
    # üretim/teslim termini talep edilenden SONRA — henüz gecikmedi ama gecikecek.
    d['geciken'] = bool(acik and d['talep_termin'] and d['talep_termin'] < bugun)
    d['risk'] = bool(acik and d['talep_termin'] and d['uretim_termin']
                     and d['uretim_termin'] > d['talep_termin'])
    return d


def _proje_is_sirala(liste):
    liste.sort(key=lambda d: (_PROJE_GRUP_SIRA.get(d['grup'], 9), _PROJE_TIP_SIRA.get(d['tip'], 99),
                              d.get('sira') or 0, d['id']))
    return liste


def _proje_notlar(conn, is_ids, ku, yon, adlar):
    """is_id → [not …] eskiden yeniye. sil: notu yazan kendisi ya da proje yöneticisi."""
    out = {}
    ids = [i for i in is_ids if i]
    for b in range(0, len(ids), 500):
        dilim = ids[b:b + 500]
        for r in conn.execute(f"SELECT * FROM proje_not WHERE is_id IN ({','.join('?' * len(dilim))}) "
                              "ORDER BY ts, id", dilim).fetchall():
            d = dict(r)
            d['kim_ad'] = (adlar.get(d['kim_id']) if d['kim_id'] else '') or d['kim'] or '—'
            d['sil'] = bool(yon or (d['kim_id'] and d['kim_id'] == ku['id']))
            out.setdefault(d['is_id'], []).append(d)
    return out


def _proje_seg(j):
    """İlerleme çubuğu parçası: tamam | geciken | devam | bekliyor (iptal çağırana kalır)."""
    if j['durum'] == 'tamam':
        return 'tamam'
    if j['geciken']:
        return 'geciken'
    return 'devam' if j['durum'] == 'devam' else 'bekliyor'


_PROJE_KAT_SIRA = {'parca': 0, 'tel': 1, 'satin_alma': 2}


def _proje_is_hiyerarsik(conn, proje_ids):
    """Projelerin takip satırları EKRANDAKİ sırayla: ana referans → alt referanslar →
    tel → satın alma (kalem sırası) → proses → takım."""
    ids = list(proje_ids)
    rows = conn.execute(
        f"SELECT i.*, pp.sira AS _psira, pp.kategori AS _pkat FROM proje_is i "
        f"LEFT JOIN proje_parca pp ON pp.id = i.parca_id "
        f"WHERE i.proje_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    return sorted(rows, key=lambda r: (
        r['proje_id'], 1 if r['parca_id'] else 0, _PROJE_KAT_SIRA.get(r['_pkat'], 3),
        r['_psira'] or 0, r['parca_id'] or 0,
        _PROJE_GRUP_SIRA.get(PROJE_IS_GRUP.get(r['tip'], 'proses'), 9), _PROJE_TIP_SIRA.get(r['tip'], 99), r['id']))


def _proje_kpi(conn, lok, bugun):
    """Üst şerit — AKTİF projelerin açık satırları (liste süzgecinden bağımsız):
    geciken (talep termini geçti) + en eski gecikme günü · 3 gün içinde termini dolan ·
    devam eden · sorumlusu yok."""
    sql = ("SELECT i.talep_termin, i.durum, i.atanan_id FROM proje_is i JOIN proje p ON p.id = i.proje_id "
           "WHERE p.durum='aktif' AND i.durum NOT IN ('tamam','iptal')")
    par = []
    if lok in ('TK1', 'TK2'):
        sql += " AND COALESCE(p.lokasyon,'TK2')=?"
        par.append(lok)
    b = date.fromisoformat(bugun)
    ufuk = (b + timedelta(days=3)).isoformat()
    k = {'geciken': 0, 'en_eski_gun': 0, 'riskli': 0, 'devam': 0, 'sorumsuz': 0}
    for r in conn.execute(sql, par).fetchall():
        tt = r['talep_termin'] or ''
        if tt and tt < bugun:
            k['geciken'] += 1
            try:
                k['en_eski_gun'] = max(k['en_eski_gun'], (b - date.fromisoformat(tt)).days)
            except ValueError:
                pass
        elif tt and tt <= ufuk:
            k['riskli'] += 1
        if r['durum'] == 'devam':
            k['devam'] += 1
        if not r['atanan_id']:
            k['sorumsuz'] += 1
    return k


def _proje_tipleri_coz(liste, kategori):
    """Tip listesini doğrular; bu kırılımda kullanılamayan tip → ValueError."""
    izinli = PROJE_KATEGORI_TIPLER.get(kategori, [])
    out = []
    for t in (liste or []):
        t = str(t or '').strip()
        if not t:
            continue
        if t not in PROJE_IS_TIP:
            raise ValueError(f'bilinmeyen iş tipi: {t}')
        if t not in izinli:
            raise ValueError(f"'{PROJE_IS_TIP[t]}' bu kırılımda kullanılamaz")
        if t not in out:
            out.append(t)
    return out


def _proje_kalem_coz(pc):
    """Gelen kalem sözlüğünü doğrular → dict | None (kodsuz satır atlanır)."""
    pc = pc or {}
    kat = str(pc.get('kategori') or 'parca').strip()
    if kat not in PROJE_KALEM_KATEGORI:
        raise ValueError(f'geçersiz kırılım: {kat}')
    kod = str(pc.get('kod') or pc.get('parca') or '').strip()
    if not kod:
        return None
    tipler = (['satin_alma'] if kat == 'satin_alma'
              else (_proje_tipleri_coz(pc.get('tipler'), kat) or list(_PROJE_KATEGORI_VARSAYILAN.get(kat, []))))
    return {'kategori': kat, 'kod': kod[:80], 'aciklama': str(pc.get('aciklama') or '').strip()[:300],
            'adet': _proje_adet(pc.get('adet')), 'tedarikci': str(pc.get('tedarikci') or '').strip()[:120],
            'tipler': tipler}


def _proje_kalem_ekle(conn, pid, k, kim, atanan=None, termin=''):
    """Kalemi ve takip satırlarını açar. Döner: (parca_id, [is_id...])."""
    sira = (conn.execute("SELECT COALESCE(MAX(sira),0) FROM proje_parca WHERE proje_id=?", (pid,)).fetchone()[0] or 0) + 1
    cur = conn.execute("INSERT INTO proje_parca (proje_id, kategori, kod, aciklama, adet, tedarikci, sira) "
                       "VALUES (?,?,?,?,?,?,?)",
                       (pid, k['kategori'], k['kod'], k['aciklama'], k['adet'], k['tedarikci'], sira))
    parca_id = cur.lastrowid
    ids = []
    for t in k['tipler']:
        cur = conn.execute("INSERT INTO proje_is (proje_id, parca_id, parca, tip, atanan_id, talep_termin, guncelleyen) "
                           "VALUES (?,?,?,?,?,?,?)", (pid, parca_id, k['kod'], t, atanan, termin, kim))
        ids.append(cur.lastrowid)
    return parca_id, ids


def _proje_yetki_gerekli(ku):
    yon, gor = _proje_yetki(ku)
    if not gor:
        return None, (jsonify({'hata': 'Bu sayfa için yetkiniz yok (proje-takip)'}), 403)
    return yon, None


@app.route('/api/proje', methods=['GET'])
@panel_gerekli()
def proje_liste():
    """?durum=aktif|geciken|beklemede|tamamlandi|iptal|tumu &q= &lokasyon=TK1|TK2
    Liste + her proje için takip özeti (toplam/tamam/devam/geciken/risk/en yakın talep,
    segmentler = ilerleme parçaları) + üst KPI şeridi. 'geciken' = aktif ve gecikeni olan."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    conn = get_db()
    durum = (request.args.get('durum') or 'aktif').strip()
    q = (request.args.get('q') or '').strip()
    lok = (request.args.get('lokasyon') or '').strip().upper()
    sql, par = "SELECT * FROM proje WHERE 1=1", []
    if durum == 'geciken':
        sql += " AND durum='aktif'"
    elif durum in PROJE_DURUM:
        sql += " AND durum=?"; par.append(durum)
    if lok in ('TK1', 'TK2'):
        sql += " AND COALESCE(lokasyon,'TK2')=?"; par.append(lok)
    if q:
        qn = q.replace(' ', '').upper()
        sql += (" AND (UPPER(REPLACE(referans_kodu,' ','')) LIKE ? OR UPPER(ad) LIKE ? OR UPPER(musteri) LIKE ? "
                "OR id IN (SELECT proje_id FROM proje_parca WHERE UPPER(REPLACE(kod,' ','')) LIKE ?))")
        par += [f'%{qn}%', f'%{q.upper()}%', f'%{q.upper()}%', f'%{qn}%']
    sql += " ORDER BY CASE WHEN COALESCE(talep_termin,'')='' THEN 1 ELSE 0 END, talep_termin, id DESC"
    projeler = [dict(r) for r in conn.execute(sql, par).fetchall()]
    ids = [p['id'] for p in projeler]
    bugun = date.today().isoformat()
    ozet = {i: {'toplam': 0, 'tamam': 0, 'devam': 0, 'geciken': 0, 'risk': 0, 'en_yakin': '',
                'benim_acik': 0, 'segmentler': [], 'plan_bas': '', 'plan_bit': ''} for i in ids}
    if ids:
        for t in _proje_is_hiyerarsik(conn, ids):
            o = ozet[t['proje_id']]
            if t['durum'] == 'iptal':
                continue
            o['toplam'] += 1
            j = _proje_is_json(t, {}, bugun)
            if t['durum'] == 'tamam':
                o['tamam'] += 1
            else:
                if t['talep_termin'] and (not o['en_yakin'] or t['talep_termin'] < o['en_yakin']):
                    o['en_yakin'] = t['talep_termin']
                if t['atanan_id'] == ku['id']:
                    o['benim_acik'] += 1
                if t['durum'] == 'devam':
                    o['devam'] += 1
            o['geciken'] += 1 if j['geciken'] else 0
            o['risk'] += 1 if j['risk'] else 0
            o['segmentler'].append(_proje_seg(j))
    if ids:
        # Gantt özet çubuğu (proje satırı, detay yüklenmeden): en erken / en geç plan tarihi
        for r in conn.execute(
                "SELECT proje_id, MIN(NULLIF(baslangic,'')) AS b1, MIN(NULLIF(uretim_termin,'')) AS b2, "
                "MIN(NULLIF(talep_termin,'')) AS b3, MAX(NULLIF(baslangic,'')) AS e1, "
                "MAX(NULLIF(uretim_termin,'')) AS e2, MAX(NULLIF(talep_termin,'')) AS e3 "
                f"FROM proje_is WHERE durum != 'iptal' AND proje_id IN ({','.join('?' * len(ids))}) "
                "GROUP BY proje_id", ids).fetchall():
            bas = [v for v in (r['b1'], r['b2'], r['b3']) if v]
            bit = [v for v in (r['e1'], r['e2'], r['e3']) if v]
            ozet[r['proje_id']]['plan_bas'] = min(bas) if bas else ''
            ozet[r['proje_id']]['plan_bit'] = max(bit) if bit else ''
    for p in projeler:
        o = ozet[p['id']]
        p.update(o)
        p['yuzde'] = round(100 * o['tamam'] / o['toplam']) if o['toplam'] else 0
    if durum == 'geciken':
        projeler = [p for p in projeler if p['geciken']]
    return jsonify({'projeler': projeler, 'yonetici': yon, 'benim_id': ku['id'], 'bugun': bugun,
                    'kpi': _proje_kpi(conn, lok, bugun),
                    'tipler': PROJE_IS_TIPLERI, 'kategori_tipler': PROJE_KATEGORI_TIPLER})


@app.route('/api/proje/<int:pid>', methods=['GET'])
@panel_gerekli()
def proje_detay(pid):
    """Proje + ana_isler (ana referans prosesleri) + parcalar (kırılım, kod, adet,
    tedarikçi, isler[]) + geçmiş."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    conn = get_db()
    p = conn.execute("SELECT * FROM proje WHERE id=?", (pid,)).fetchone()
    if not p:
        return jsonify({'hata': 'Proje bulunamadı'}), 404
    adlar = _proje_kisi_adlari(conn)
    bugun = date.today().isoformat()
    parcalar = [dict(r) for r in conn.execute(
        "SELECT * FROM proje_parca WHERE proje_id=? ORDER BY sira, id", (pid,)).fetchall()]
    kod = {pc['id']: pc['kod'] for pc in parcalar}
    ana, by = [], {}
    for r in conn.execute("SELECT * FROM proje_is WHERE proje_id=?", (pid,)).fetchall():
        d = _proje_is_json(r, adlar, bugun)
        if d.get('parca_id') and d['parca_id'] in kod:
            by.setdefault(d['parca_id'], []).append(d)
        else:
            ana.append(d)
    for pc in parcalar:
        pc['isler'] = _proje_is_sirala(by.get(pc['id'], []))
    tum_is = ana + [t for pc in parcalar for t in pc['isler']]
    notlar = _proje_notlar(conn, [t['id'] for t in tum_is], ku, yon, adlar)
    for t in tum_is:
        t['notlar_liste'] = notlar.get(t['id'], [])
    is_ad = {}
    for d in ana:
        is_ad[d['id']] = 'Ana referans · ' + d['tip_ad']
    for pc in parcalar:
        for d in pc['isler']:
            is_ad[d['id']] = pc['kod'] + ' · ' + d['tip_ad']
    gecmis = []
    for r in conn.execute("SELECT * FROM proje_gecmis WHERE proje_id=? ORDER BY id DESC LIMIT 100", (pid,)).fetchall():
        d = dict(r)
        d['is_ad'] = is_ad.get(d['is_id'], '') if d['is_id'] else ''
        gecmis.append(d)
    return jsonify({'proje': dict(p), 'ana_isler': _proje_is_sirala(ana), 'parcalar': parcalar,
                    'gecmis': gecmis, 'yonetici': yon, 'benim_id': ku['id'], 'bugun': bugun,
                    'tipler': PROJE_IS_TIPLERI, 'kategori_tipler': PROJE_KATEGORI_TIPLER})


@app.route('/api/proje', methods=['POST'])
@panel_gerekli(izin='proje-yonetim')
def proje_olustur():
    """Body: {referans_kodu*, ad, musteri, talep_termin, notlar, lokasyon,
    ana_tipler: [tip...], parcalar: [{kategori: parca|tel|satin_alma, kod, aciklama,
    adet, tedarikci, tipler: [tip...]}]}"""
    d = request.get_json(silent=True) or {}
    ref = str(d.get('referans_kodu') or '').strip()
    if not ref:
        return jsonify({'hata': 'Ana referans kodu zorunlu'}), 400
    try:
        termin = _proje_tarih(d.get('talep_termin'))
        ana = _proje_tipleri_coz(d.get('ana_tipler', d.get('genel_tipler')), 'ana')
        kalemler = [k for k in (_proje_kalem_coz(pc) for pc in (d.get('parcalar') or [])) if k]
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    lok = str(d.get('lokasyon') or request.args.get('lokasyon') or 'TK2').strip().upper()
    lok = lok if lok in ('TK1', 'TK2') else 'TK2'
    kim = g.panel_ku['kullanici_adi']
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO proje (referans_kodu, ad, musteri, lokasyon, talep_termin, notlar, olusturan) "
        "VALUES (?,?,?,?,?,?,?)",
        (ref[:60], str(d.get('ad') or '').strip()[:200], str(d.get('musteri') or '').strip()[:120],
         lok, termin, str(d.get('notlar') or '').strip()[:2000], kim))
    pid = cur.lastrowid
    for t in ana:
        conn.execute("INSERT INTO proje_is (proje_id, parca_id, parca, tip, guncelleyen) VALUES (?,?,?,?,?)",
                     (pid, None, '', t, kim))
    for k in kalemler:
        _proje_kalem_ekle(conn, pid, k, kim)
    _proje_gecmis_yaz(conn, pid, None, 'proje', '', f'oluşturuldu ({ref})', kim)
    conn.commit()
    return jsonify({'basarili': True, 'id': pid}), 201


@app.route('/api/proje/<int:pid>', methods=['PATCH'])
@panel_gerekli(izin='proje-yonetim')
def proje_guncelle(pid):
    d = request.get_json(silent=True) or {}
    conn = get_db()
    p = conn.execute("SELECT * FROM proje WHERE id=?", (pid,)).fetchone()
    if not p:
        return jsonify({'hata': 'Proje bulunamadı'}), 404
    yeni = {}
    try:
        for k in ('referans_kodu', 'ad', 'musteri', 'notlar'):
            if k in d:
                yeni[k] = str(d.get(k) or '').strip()
        if 'referans_kodu' in yeni and not yeni['referans_kodu']:
            return jsonify({'hata': 'Referans kodu boş olamaz'}), 400
        if 'talep_termin' in d:
            yeni['talep_termin'] = _proje_tarih(d.get('talep_termin'))
        if 'durum' in d:
            if d.get('durum') not in PROJE_DURUM:
                return jsonify({'hata': f'geçersiz durum: {d.get("durum")}'}), 400
            yeni['durum'] = d.get('durum')
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    if not yeni:
        return jsonify({'hata': 'değişecek alan yok'}), 400
    kim = g.panel_ku['kullanici_adi']
    for k in ('talep_termin', 'durum', 'referans_kodu'):
        if k in yeni:
            _proje_gecmis_yaz(conn, pid, None, 'proje_' + k, p[k], yeni[k], kim)
    conn.execute(f"UPDATE proje SET {', '.join(k + '=?' for k in yeni)}, "
                 f"updated_at=datetime('now','localtime') WHERE id=?", list(yeni.values()) + [pid])
    conn.commit()
    return jsonify({'basarili': True, 'proje': dict(conn.execute("SELECT * FROM proje WHERE id=?", (pid,)).fetchone())})


@app.route('/api/proje/<int:pid>', methods=['DELETE'])
@panel_gerekli(izin='proje-yonetim')
def proje_sil(pid):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM proje WHERE id=?", (pid,)).fetchone():
        return jsonify({'hata': 'Proje bulunamadı'}), 404
    conn.execute("DELETE FROM proje_gecmis WHERE proje_id=?", (pid,))
    conn.execute("DELETE FROM proje_is WHERE proje_id=?", (pid,))
    conn.execute("DELETE FROM proje_not WHERE proje_id=?", (pid,))
    conn.execute("DELETE FROM proje_parca WHERE proje_id=?", (pid,))
    conn.execute("DELETE FROM proje WHERE id=?", (pid,))
    conn.commit()
    return jsonify({'basarili': True})


@app.route('/api/proje/<int:pid>/parca', methods=['POST'])
@panel_gerekli(izin='proje-yonetim')
def proje_parca_ekle(pid):
    """Kalem ekle. Body: {kategori, kod, aciklama, adet, tedarikci, tipler,
    atanan_id, talep_termin} — sorumlu/talep termini açılan tüm satırlara yazılır."""
    d = request.get_json(silent=True) or {}
    conn = get_db()
    if not conn.execute("SELECT 1 FROM proje WHERE id=?", (pid,)).fetchone():
        return jsonify({'hata': 'Proje bulunamadı'}), 404
    try:
        k = _proje_kalem_coz(d)
        if not k:
            return jsonify({'hata': 'Kod zorunlu'}), 400
        atanan = _proje_atanan_coz(conn, d.get('atanan_id'))
        termin = _proje_tarih(d.get('talep_termin'))
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    kim = g.panel_ku['kullanici_adi']
    parca_id, ids = _proje_kalem_ekle(conn, pid, k, kim, atanan, termin)
    _proje_gecmis_yaz(conn, pid, None, 'kalem', '', f"{k['kod']} eklendi", kim)
    conn.execute("UPDATE proje SET updated_at=datetime('now','localtime') WHERE id=?", (pid,))
    conn.commit()
    return jsonify({'basarili': True, 'parca_id': parca_id, 'ids': ids}), 201


@app.route('/api/proje_parca/<int:kid>', methods=['PATCH'])
@panel_gerekli(izin='proje-yonetim')
def proje_parca_guncelle(kid):
    d = request.get_json(silent=True) or {}
    conn = get_db()
    r = conn.execute("SELECT * FROM proje_parca WHERE id=?", (kid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Kalem bulunamadı'}), 404
    yeni = {}
    try:
        if 'kod' in d:
            yeni['kod'] = str(d.get('kod') or '').strip()[:80]
            if not yeni['kod']:
                return jsonify({'hata': 'Kod boş olamaz'}), 400
        for k, n in (('aciklama', 300), ('tedarikci', 120)):
            if k in d:
                yeni[k] = str(d.get(k) or '').strip()[:n]
        if 'adet' in d:
            yeni['adet'] = _proje_adet(d.get('adet'))
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    if not yeni:
        return jsonify({'hata': 'değişecek alan yok'}), 400
    kim = g.panel_ku['kullanici_adi']
    if 'kod' in yeni:
        _proje_gecmis_yaz(conn, r['proje_id'], None, 'kalem_kodu', r['kod'], yeni['kod'], kim)
        conn.execute("UPDATE proje_is SET parca=? WHERE parca_id=?", (yeni['kod'], kid))
    conn.execute(f"UPDATE proje_parca SET {', '.join(k + '=?' for k in yeni)} WHERE id=?", list(yeni.values()) + [kid])
    conn.execute("UPDATE proje SET updated_at=datetime('now','localtime') WHERE id=?", (r['proje_id'],))
    conn.commit()
    return jsonify({'basarili': True})


@app.route('/api/proje_parca/<int:kid>', methods=['DELETE'])
@panel_gerekli(izin='proje-yonetim')
def proje_parca_sil(kid):
    conn = get_db()
    r = conn.execute("SELECT * FROM proje_parca WHERE id=?", (kid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Kalem bulunamadı'}), 404
    conn.execute("DELETE FROM proje_not WHERE is_id IN (SELECT id FROM proje_is WHERE parca_id=?)", (kid,))
    conn.execute("DELETE FROM proje_is WHERE parca_id=?", (kid,))
    conn.execute("DELETE FROM proje_parca WHERE id=?", (kid,))
    _proje_gecmis_yaz(conn, r['proje_id'], None, 'kalem', r['kod'], 'silindi', g.panel_ku['kullanici_adi'])
    conn.commit()
    return jsonify({'basarili': True})


@app.route('/api/proje/<int:pid>/is', methods=['POST'])
@panel_gerekli(izin='proje-yonetim')
def proje_is_ekle(pid):
    """Proses / takım ekle. Body: {parca_id (boş = ana referans), tipler: [tip...],
    aciklama, atanan_id, talep_termin}. Tip, kalemin kırılımına uygun olmalı."""
    d = request.get_json(silent=True) or {}
    conn = get_db()
    if not conn.execute("SELECT 1 FROM proje WHERE id=?", (pid,)).fetchone():
        return jsonify({'hata': 'Proje bulunamadı'}), 404
    parca_id = d.get('parca_id')
    parca_id = int(parca_id) if str(parca_id or '').isdigit() else None
    kat, kod = 'ana', ''
    if parca_id:
        pc = conn.execute("SELECT kategori, kod FROM proje_parca WHERE id=? AND proje_id=?", (parca_id, pid)).fetchone()
        if not pc:
            return jsonify({'hata': 'Kalem bu projede yok'}), 404
        kat, kod = pc['kategori'], pc['kod']
    try:
        tipler = _proje_tipleri_coz(d.get('tipler') or ([d.get('tip')] if d.get('tip') else []), kat)
        termin = _proje_tarih(d.get('talep_termin'))
        atanan = _proje_atanan_coz(conn, d.get('atanan_id'))
    except ValueError as e:
        return jsonify({'hata': str(e)}), 400
    if not tipler:
        return jsonify({'hata': 'En az bir proses / takım seçin'}), 400
    kim = g.panel_ku['kullanici_adi']
    ids = []
    for t in tipler:
        cur = conn.execute(
            "INSERT INTO proje_is (proje_id, parca_id, parca, tip, aciklama, atanan_id, talep_termin, guncelleyen) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (pid, parca_id, kod, t, str(d.get('aciklama') or '').strip()[:300], atanan, termin, kim))
        ids.append(cur.lastrowid)
        _proje_gecmis_yaz(conn, pid, cur.lastrowid, 'is', '', 'eklendi', kim)
    conn.execute("UPDATE proje SET updated_at=datetime('now','localtime') WHERE id=?", (pid,))
    conn.commit()
    return jsonify({'basarili': True, 'ids': ids}), 201


@app.route('/api/proje_is/<int:iid>', methods=['PATCH'])
@panel_gerekli()
def proje_is_guncelle(iid):
    """Yönetici her alanı; sorumlu (atanan) yalnız üretim termini / durum.
    Notlar ayrı uçta: POST /api/proje_is/<id>/not."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    d = request.get_json(silent=True) or {}
    conn = get_db()
    r = conn.execute("SELECT * FROM proje_is WHERE id=?", (iid,)).fetchone()
    if not r:
        return jsonify({'hata': 'İş bulunamadı'}), 404
    benim = (r['atanan_id'] == ku['id'])
    if not (yon or benim):
        return jsonify({'hata': 'Bu iş size atanmamış — yalnız proje yöneticisi değiştirebilir'}), 403
    gelen = {k: d[k] for k in _PROJE_IS_ALANLAR if k in d}
    if not gelen:
        return jsonify({'hata': 'değişecek alan yok'}), 400
    if not yon:
        yasak = [k for k in gelen if k not in _PROJE_ATANAN_ALANLAR]
        if yasak:
            return jsonify({'hata': 'Bu alanları yalnız proje yöneticisi değiştirebilir: ' + ', '.join(yasak)}), 403
    kat = 'ana'
    if r['parca_id']:
        pc = conn.execute("SELECT kategori FROM proje_parca WHERE id=?", (r['parca_id'],)).fetchone()
        kat = pc['kategori'] if pc else 'ana'
    yeni = {}
    try:
        for k, v in gelen.items():
            if k in ('baslangic', 'talep_termin', 'uretim_termin'):
                yeni[k] = _proje_tarih(v)
            elif k == 'durum':
                if v not in PROJE_IS_DURUM:
                    raise ValueError(f'geçersiz durum: {v}')
                yeni[k] = v
            elif k == 'tip':
                yeni[k] = _proje_tipleri_coz([v], kat)[0]
            elif k == 'atanan_id':
                yeni[k] = _proje_atanan_coz(conn, v)
            else:
                yeni[k] = str(v or '').strip()[:1000]
    except (ValueError, IndexError) as e:
        return jsonify({'hata': str(e) or 'geçersiz değer'}), 400
    # Gantt planı: başlangıç, bitişten (üretim termini) sonra olamaz
    _bas = yeni.get('baslangic', r['baslangic'] or '')
    _bit = yeni.get('uretim_termin', r['uretim_termin'] or '')
    if ('baslangic' in yeni or 'uretim_termin' in yeni) and _bas and _bit and _bas > _bit:
        return jsonify({'hata': 'Başlangıç, bitişten (üretim termini) sonra olamaz'}), 400
    if 'durum' in yeni and yeni['durum'] != r['durum']:
        yeni['tamam_ts'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S') if yeni['durum'] == 'tamam' else None
    kim = ku['kullanici_adi']
    adlar = _proje_kisi_adlari(conn)
    for k in ('atanan_id', 'baslangic', 'talep_termin', 'uretim_termin', 'durum', 'tip'):
        if k in yeni:
            if k == 'atanan_id':
                _proje_gecmis_yaz(conn, r['proje_id'], iid, 'sorumlu', adlar.get(r['atanan_id'], ''),
                                  adlar.get(yeni[k], ''), kim)
            else:
                _proje_gecmis_yaz(conn, r['proje_id'], iid, k, r[k], yeni[k], kim)
    yeni['guncelleyen'] = kim
    conn.execute(f"UPDATE proje_is SET {', '.join(k + '=?' for k in yeni)}, "
                 f"updated_at=datetime('now','localtime') WHERE id=?", list(yeni.values()) + [iid])
    conn.execute("UPDATE proje SET updated_at=datetime('now','localtime') WHERE id=?", (r['proje_id'],))
    conn.commit()
    r2 = conn.execute("SELECT * FROM proje_is WHERE id=?", (iid,)).fetchone()
    return jsonify({'basarili': True, 'is': _proje_is_json(r2, adlar, date.today().isoformat())})


@app.route('/api/proje_is/<int:iid>', methods=['DELETE'])
@panel_gerekli(izin='proje-yonetim')
def proje_is_sil(iid):
    conn = get_db()
    r = conn.execute("SELECT proje_id, parca, tip FROM proje_is WHERE id=?", (iid,)).fetchone()
    if not r:
        return jsonify({'hata': 'İş bulunamadı'}), 404
    conn.execute("DELETE FROM proje_not WHERE is_id=?", (iid,))
    conn.execute("DELETE FROM proje_is WHERE id=?", (iid,))
    _proje_gecmis_yaz(conn, r['proje_id'], None, 'is', (((r['parca'] + ' · ') if r['parca'] else 'Ana referans · ')
                      + PROJE_IS_TIP.get(r['tip'], r['tip'])), 'silindi', g.panel_ku['kullanici_adi'])
    conn.commit()
    return jsonify({'basarili': True})


@app.route('/api/proje_is/<int:iid>/not', methods=['POST'])
@panel_gerekli()
def proje_not_ekle(iid):
    """Satıra not ekler — projeyi görebilen HERKES (yazanın adıyla saklanır).
    Body: {metin}. Döner: satırın güncel not listesi."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    d = request.get_json(silent=True) or {}
    metin = str(d.get('metin') or '').strip()
    if not metin:
        return jsonify({'hata': 'Not boş olamaz'}), 400
    conn = get_db()
    r = conn.execute("SELECT proje_id FROM proje_is WHERE id=?", (iid,)).fetchone()
    if not r:
        return jsonify({'hata': 'İş bulunamadı'}), 404
    cur = conn.execute("INSERT INTO proje_not (proje_id, is_id, kim_id, kim, metin) VALUES (?,?,?,?,?)",
                       (r['proje_id'], iid, ku['id'], ku['kullanici_adi'], metin[:1000]))
    conn.execute("UPDATE proje SET updated_at=datetime('now','localtime') WHERE id=?", (r['proje_id'],))
    conn.commit()
    notlar = _proje_notlar(conn, [iid], ku, yon, _proje_kisi_adlari(conn)).get(iid, [])
    return jsonify({'basarili': True, 'id': cur.lastrowid, 'notlar': notlar}), 201


@app.route('/api/proje_not/<int:nid>', methods=['DELETE'])
@panel_gerekli()
def proje_not_sil(nid):
    """Notu yazan kendisi ya da proje yöneticisi siler."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    conn = get_db()
    r = conn.execute("SELECT * FROM proje_not WHERE id=?", (nid,)).fetchone()
    if not r:
        return jsonify({'hata': 'Not bulunamadı'}), 404
    if not (yon or (r['kim_id'] and r['kim_id'] == ku['id'])):
        return jsonify({'hata': 'Yalnız kendi notunuzu silebilirsiniz'}), 403
    conn.execute("DELETE FROM proje_not WHERE id=?", (nid,))
    conn.commit()
    notlar = _proje_notlar(conn, [r['is_id']], ku, yon, _proje_kisi_adlari(conn)).get(r['is_id'], [])
    return jsonify({'basarili': True, 'notlar': notlar})


@app.route('/api/proje/kisiler', methods=['GET'])
@panel_gerekli(izin='proje-yonetim')
def proje_kisiler():
    """Atanabilir kişiler: aktif ve proje izni olan panel kullanıcıları (admin dahil).
    İzni olmayana atanan kişi işi göremezdi — listeye alınmaz."""
    conn = get_db()
    out = []
    for r in conn.execute("SELECT id, kullanici_adi, ad_soyad, rol, izinler, aktif FROM panel_kullanicilari "
                          "WHERE aktif=1 ORDER BY COALESCE(NULLIF(ad_soyad,''), kullanici_adi)").fetchall():
        try:
            iz = json.loads(r['izinler'] or '[]')
        except Exception:
            iz = []
        if r['rol'] == 'admin' or 'proje-takip' in iz or 'proje-yonetim' in iz:
            out.append({'id': r['id'], 'ad': r['ad_soyad'] or r['kullanici_adi'],
                        'kullanici_adi': r['kullanici_adi']})
    return jsonify({'kisiler': out})


@app.route('/api/proje/benim', methods=['GET'])
@panel_gerekli()
def proje_benim():
    """Oturumdaki kullanıcıya atanmış işler (tüm tesisler; iptal hariç)."""
    ku = g.panel_ku
    yon, hata = _proje_yetki_gerekli(ku)
    if hata:
        return hata
    conn = get_db()
    adlar = _proje_kisi_adlari(conn)
    bugun = date.today().isoformat()
    out = []
    for r in conn.execute(
            "SELECT i.*, p.referans_kodu, p.ad AS proje_ad, p.talep_termin AS proje_termin, p.durum AS proje_durum, "
            "       pp.kod AS parca_kod, pp.kategori AS kategori "
            "FROM proje_is i JOIN proje p ON p.id = i.proje_id "
            "LEFT JOIN proje_parca pp ON pp.id = i.parca_id "
            "WHERE i.atanan_id=? AND i.durum != 'iptal' AND p.durum IN ('aktif','beklemede')", (ku['id'],)).fetchall():
        d = _proje_is_json(r, adlar, bugun)
        for k in ('referans_kodu', 'proje_ad', 'proje_termin', 'proje_durum', 'parca_kod'):
            d[k] = r[k]
        d['kategori'] = r['kategori'] or 'ana'
        out.append(d)
    out.sort(key=lambda d: (d['durum'] == 'tamam', d['talep_termin'] == '', d['talep_termin'], d['id']))
    notlar = _proje_notlar(conn, [d['id'] for d in out], ku, yon, adlar)
    for d in out:
        d['notlar_liste'] = notlar.get(d['id'], [])
    return jsonify({'isler': out, 'acik': sum(1 for d in out if d['durum'] != 'tamam')})
