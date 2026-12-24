# -*- coding: utf-8 -*-
"""Panel ayarları ve mail raporu alıcıları."""
import re as _re

from flask import jsonify, request

from forge.cekirdek import app, get_db, panel_gerekli, yazma_yetkisi


# ─────────────────────────────────────────────────────────────
# ANDON ROBOT AYARLARI API
# ─────────────────────────────────────────────────────────────

@app.route('/api/andon_robot_ayarlari', methods=['GET'])
def andon_robot_ayarlari_listesi():
    """?bolum= ve ?lokasyon= ile filtrele; parametresizse hepsi döner.
    NOT: TK1 hatları (Pull/...) ve TK2 montaj (M1-M12) aynı bolum='montaj' altında —
    lokasyon filtresi ikisini ayırır."""
    bolum = request.args.get('bolum', '').strip()
    lokasyon = request.args.get('lokasyon', '').strip()
    sql = "SELECT * FROM andon_robot_ayarlari WHERE 1=1"
    params = []
    if bolum:
        sql += " AND bolum=?"
        params.append(bolum)
    if lokasyon:
        sql += " AND COALESCE(lokasyon,'TK2')=?"
        params.append(lokasyon)
    sql += " ORDER BY bolum, sira"
    conn = get_db()
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/andon_robot_ayarlari', methods=['PATCH'])
@panel_gerekli(izin='andon-ayarlari')
def andon_robot_ayarlari_guncelle():
    """Toplu güncelleme: [{robot_no, bolum, goster, sira}, ...]
    Eski payload'larda bolum yoksa 'kaynak' varsayılır (geriye dönük uyumluluk)."""
    data = request.get_json() or []
    arg_lok = request.args.get('lokasyon')
    conn = get_db()
    for item in data:
        bolum = item.get('bolum') or 'kaynak'
        lokasyon = item.get('lokasyon') or arg_lok or 'TK2'
        conn.execute(
            "UPDATE andon_robot_ayarlari SET goster=?, sira=? WHERE robot_no=? AND bolum=? AND COALESCE(lokasyon,'TK2')=?",
            (int(item.get('goster', 1)), int(item.get('sira', 0)), item['robot_no'], bolum, lokasyon)
        )
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})
    
# genel_ayarlar'da GİZLİ değerler de durur (push özel anahtarı, yedek anahtarının özeti,
# ağ yolları). Andon ve ayar uçları oturumsuz okunduğu için yalnız görünüm ayarları
# (andon_*) dışarı verilir ve yazılır (2026-12-23: eskiden tablonun TAMAMI dönüyordu).
def _acik_ayarlar(conn):
    return {r['anahtar']: r['deger'] for r in
            conn.execute('SELECT anahtar, deger FROM genel_ayarlar').fetchall()
            if r['anahtar'].startswith('andon_')}


@app.route('/api/ayarlar', methods=['GET'])
def get_ayarlar():
    conn = get_db()
    ayarlar = _acik_ayarlar(conn)
    conn.close()
    return jsonify(ayarlar)

@app.route('/api/ayarlar', methods=['POST'])
@yazma_yetkisi(izin='andon-ayarlari')
def save_ayarlar():
    data = request.get_json() or {}
    conn = get_db()
    for k, v in data.items():
        if not str(k).startswith('andon_'):
            continue
        conn.execute('INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES (?, ?)', (k, str(v)))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


# ─────────────────────────────────────────────────────────────
# GÜNLÜK ÜRETİM RAPORU E-POSTASI — alıcı yönetimi + manuel gönderim
# SMTP bilgileri mail_config.json'da (gitignore); alıcılar mail_alicilari tablosunda.
# ─────────────────────────────────────────────────────────────
_EMAIL_RE = _re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


def _mail_uyari():
    """Fabrika Özeti bandı için: son GERÇEK rapor gönderimi başarısızsa uyarı.

    Yalnız kaynak='rapor' sayılır (test denemesi rozeti yönetir ama fabrika
    bandını tetiklemez); 'atlandi' (üretim yok / alıcı yok) arıza değildir."""
    try:
        import mail_raporu
        d = mail_raporu.son_gonderim_durumu()
        if d and d.get('kaynak') == 'rapor' and not d.get('basarili') and not d.get('atlandi'):
            return {'zaman': d.get('zaman') or '', 'mesaj': (d.get('mesaj') or '')[:220]}
    except Exception:
        pass
    return None


@app.route('/api/mail/durum', methods=['GET'])
@panel_gerekli(izin='raporlar')
def mail_durum():
    """Dashboard göstergesi: SMTP config durumu (şifre içermez) + aktif alıcı sayısı."""
    try:
        import mail_raporu
        d = mail_raporu.durum_ozeti()
        conn = get_db()
        d['alici_sayisi'] = conn.execute("SELECT COUNT(*) FROM mail_alicilari WHERE COALESCE(aktif,1)=1").fetchone()[0]
        conn.close()
        return jsonify(d)
    except Exception as e:
        return jsonify({'config_var': False, 'etkin': False, 'hata': str(e)})


def _mail_lokasyon_metni(deger):
    """İstemciden gelen tesis seçimini kanonik metne çevirir: 'TK1,TK2'.

    Boş/None → '' (= HEPSİ). Geçersiz değerler ATILIR: uydurma bir tesis adı
    kaydedilirse o alıcı hiçbir rapora eşleşmez ve sessizce mail almaz."""
    if deger is None:
        return ''
    if isinstance(deger, str):
        parcalar = deger.split(',')
    else:
        parcalar = list(deger)
    gecerli = []
    for p in parcalar:
        p = str(p or '').strip().upper()
        if p in ('TK1', 'TK2') and p not in gecerli:
            gecerli.append(p)
    # İkisi de seçiliyse '' (HEPSİ) yazmak da olurdu ama AÇIK yazmak daha iyi:
    # ileride üçüncü tesis eklenirse bu kişi otomatik ona da abone olmasın.
    return ','.join(gecerli)


@app.route('/api/mail/alicilar', methods=['GET'])
@panel_gerekli(izin='raporlar')
def mail_alicilar_listesi():
    conn = get_db()
    rows = conn.execute(
        "SELECT id, email, ad, COALESCE(aktif,1) as aktif, "
        "       COALESCE(lokasyonlar,'') as lokasyonlar, created_at "
        "FROM mail_alicilari ORDER BY email"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/mail/alicilar', methods=['POST'])
@panel_gerekli(izin='raporlar')
def mail_alici_ekle():
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    ad = (data.get('ad') or '').strip()
    if not email or not _EMAIL_RE.match(email):
        return jsonify({'hata': 'Geçerli bir e-posta adresi giriniz.'}), 400
    conn = get_db()
    try:
        # Tesis seçimi (kullanıcı 2026-08-26): boş bırakılırsa HER tesisin
        # raporu gider — kutucuk işaretlemeyi unutmak, raporun hiç gitmemesinden
        # iyidir. Panel yeni alıcıyı varsayılan olarak iki tesisle ekler.
        _lok = _mail_lokasyon_metni(data.get('lokasyonlar'))
        conn.execute("INSERT INTO mail_alicilari (email, ad, aktif, lokasyonlar) "
                     "VALUES (?, ?, 1, ?)", (email, ad, _lok))
        conn.commit()
    except Exception:
        conn.close()
        return jsonify({'hata': 'Bu e-posta zaten ekli.'}), 400
    conn.close()
    return jsonify({'basarili': True}), 201


@app.route('/api/mail/alicilar/<int:aid>', methods=['DELETE'])
@panel_gerekli(izin='raporlar')
def mail_alici_sil(aid):
    conn = get_db()
    conn.execute("DELETE FROM mail_alicilari WHERE id=?", (aid,))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/mail/alicilar/<int:aid>', methods=['PATCH'])
@panel_gerekli(izin='raporlar')
def mail_alici_guncelle(aid):
    """Alıcıyı günceller: aktif bayrağı ve/veya tesis seçimi (TK1/TK2).

    Alanlar AYRI AYRI opsiyonel: yalnız kutucuk değiştirildiğinde 'aktif'
    gönderilmiyor ve eskiden gövdede olmayan alan 0 sayılıp alıcı sessizce
    PASİFE düşerdi."""
    data = request.get_json() or {}
    conn = get_db()
    if 'lokasyonlar' in data:
        conn.execute("UPDATE mail_alicilari SET lokasyonlar=? WHERE id=?",
                     (_mail_lokasyon_metni(data.get('lokasyonlar')), aid))
    if 'aktif' in data:
        conn.execute("UPDATE mail_alicilari SET aktif=? WHERE id=?",
                     (1 if data.get('aktif') else 0, aid))
    conn.commit()
    conn.close()
    return jsonify({'basarili': True})


@app.route('/api/mail/gonder_simdi', methods=['POST'])
@panel_gerekli(izin='raporlar')
def mail_gonder_simdi():
    """Günlük raporu ŞİMDİ üretip aktif alıcılara gönderir (17:00'ı beklemeden test/manuel)."""
    data = request.get_json(silent=True) or {}
    tarih = data.get('tarih')  # opsiyonel YYYY-MM-DD; yoksa bugün
    try:
        import mail_raporu
        sonuc = mail_raporu.gunluk_mail_gonder(tarih=tarih)
        return jsonify(sonuc), (200 if sonuc.get('basarili') else 400)
    except Exception as e:
        return jsonify({'basarili': False, 'mesaj': str(e)}), 500


@app.route('/api/mail/test', methods=['POST'])
@panel_gerekli(izin='raporlar')
def mail_test_gonder():
    """Tek adrese test maili — SMTP kurulumunu doğrulamak için."""
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    if not email or not _EMAIL_RE.match(email):
        return jsonify({'basarili': False, 'mesaj': 'Geçerli bir e-posta adresi giriniz.'}), 400
    try:
        import mail_raporu
        sonuc = mail_raporu.test_gonder(email)
        return jsonify(sonuc), (200 if sonuc.get('basarili') else 400)
    except Exception as e:
        return jsonify({'basarili': False, 'mesaj': str(e)}), 500
