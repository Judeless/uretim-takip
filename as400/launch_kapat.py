# -*- coding: utf-8 -*-
"""AÇIK LAUNCH TEMİZLİĞİ — 0 adet + S ile toplu kapatma (kullanıcı 2026-12-25).

"sistemdeki açık launchları tekrar çek. 15 adetten az launchları 0 adet ve S ile kapatalım,
ayrıca 12. aydan önce alınmış olan launchları da 0 adet ve S ile kapatalım"

SUNUCUDA, promanage (RDP) oturumunda çalışır: sunucu\\Launch_Kapat.bat
  1) Açık launch'ları AS400'den TAZE okur (durum 40, ana depo 01D/MT2 = TK2) ve listeyi
     ekrana + tarayıcıya basar. Buraya kadar AS400'e hiçbir şey yazılmaz.
  Kapatma EKRAN ROBOTUYLA yapılır (teyit_gir.js … 0 S SIFIR, Session B): BPRCF0I tablosu 0 adedi
  '04E-Incorrect qty' ile reddediyor (2026-12-25, 26-162523). Launch başına ~40 sn.
  2) Onay yazılırsa ÖNCE TEK launch kapatılır ve BPROF0'dan doğrulanır; tutmazsa durur.
  3) İkinci onayla kalanlar tek tek kapatılır; her biri yazmadan hemen önce yeniden okunur.

KURALLAR
  KALAN (launch adedi − teyitli) < 15  VEYA  launch tarihi (Q0LPD) < 01.12.2026.
  TK1 (01/02), fason (02M) ve diğer depolar KAPSAM DIŞI: sayısı yazılır, dokunulmaz.
  DİKKAT = son 3 günde Forge'da üretilmiş ve o kodun açık kalacak BAŞKA launch'ı yok (kapanınca
  akşam teyidi launch bulamaz) ya da hiç teyit almamış yeni küçük launch. Kullanıcı bunları hariç tutmayı seçebilir.

Bütün satırlar ve sonuçlar uretim.db › as400_launch_kapat tablosuna yazılır."""
import html
import io
import os
import re
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta

AS = os.path.dirname(os.path.abspath(__file__))
KOK = os.path.dirname(AS)
for _p in (AS, KOK):
    if _p not in sys.path:
        sys.path.insert(0, _p)

SEMA = 'TKC0301F'
DB = os.path.join(KOK, 'uretim.db')
GELISTIRME = os.path.join(KOK, 'data', 'GELISTIRME_KOPYASI.json')
KALAN_SINIRI = 15
TARIH_SINIRI = date(2026, 12, 1)
TK2_DEPO = ('01D', 'MT2')
URETIM_GUN = 3
_TR = str.maketrans('"£$§°', 'ÜÖİŞÇ')          # EBCDIC(1026) → ODBC bozulması
TABLO = '''CREATE TABLE IF NOT EXISTS as400_launch_kapat (
    id INTEGER PRIMARY KEY AUTOINCREMENT, calisma TEXT NOT NULL, emir TEXT NOT NULL,
    kod TEXT, aciklama TEXT, depo TEXT, launch_tarihi TEXT, adet REAL, teyitli REAL, kalan REAL,
    neden TEXT, dikkat TEXT, sonuc TEXT DEFAULT '', mesaj TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')))'''


def _t(v):
    return '' if v is None else str(v).strip()


def _f(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _gun4(d, ad):
    try:
        v = [int(_f(d.get(f'{ad}{i}'))) for i in (1, 2, 3, 4)]
        return date(v[0] * 100 + v[1], v[2], v[3]) if v[2] and v[3] else None
    except (TypeError, ValueError):
        return None


def acik_launchlar(cn):
    """Durum 40 launch'lar. XPRO90 = yalnız AÇIK emirler görünümü; launch tarihi BPROF0'da."""
    cur = cn.cursor()
    cur.execute(f"SELECT Q0RED1, Q0RED2, Q0RENU FROM {SEMA}.XPRO90 WHERE Q0AVAN IN ('40')")
    acik = {tuple(int(_f(x)) for x in r) for r in cur.fetchall()}
    cur.execute(f"SELECT p.*, a.A0ARDS AS URUN_TANIMI FROM {SEMA}.BPROF0 p "
                f"LEFT JOIN {SEMA}.BARTF0 a ON a.A0ARTI = p.Q0ARTI WHERE p.Q0AVAN IN ('40')")
    adlar = [c[0].strip().upper() for c in cur.description]
    out = {}
    for r in cur.fetchall():
        d = dict(zip(adlar, r))
        k = tuple(int(_f(d.get(x))) for x in ('Q0RED1', 'Q0RED2', 'Q0RENU'))
        if k not in acik:
            continue
        adet, teyitli = _f(d.get('Q0QTOR')), _f(d.get('Q0QTRI'))
        out[k] = {'anahtar': k, 'emir': f'{k[1]:02d}-{k[2]}', 'kod': _t(d.get('Q0ARTI')),
                  'aciklama': _t(d.get('URUN_TANIMI')).translate(_TR), 'depo': _t(d.get('Q0MGPR')).upper(),
                  'launch': _gun4(d, 'Q0LPD'), 'plan': _gun4(d, 'Q0IPD'),
                  'adet': adet, 'teyitli': teyitli, 'kalan': max(0.0, adet - teyitli)}
    return list(out.values())


def son_uretim(db=DB, gun=URETIM_GUN, bugun=None):
    """{birleştirme anahtarı: son üretim günü} — son `gun` günde Forge'da üretilen TK2 kodları."""
    import launch_esle as le
    bas = ((bugun or date.today()) - timedelta(days=gun)).isoformat()
    c = sqlite3.connect(db, timeout=30)
    try:
        out = {}
        for ref, t in c.execute(
                "SELECT u.referans_kodu, MAX(v.tarih) FROM uretim_kayitlari u JOIN vardiyalar v ON v.id=u.vardiya_id "
                "WHERE v.tarih >= ? AND COALESCE(v.lokasyon,'TK2')='TK2' AND COALESCE(u.referans_kodu,'')<>'' "
                "GROUP BY u.referans_kodu", (bas,)):
            k = le.birlestirme_anahtari(le.bosluk_nokta(ref))
            out[k] = max(out.get(k, ''), t)
        return out
    finally:
        c.close()


def sec(launchlar, uretilen, kalan_siniri=KALAN_SINIRI, tarih_siniri=TARIH_SINIRI):
    """(kapatılacaklar, kapsam dışı depo sayıları). Her adaya 'neden' ve 'dikkat' yazar."""
    import launch_esle as le
    aday, disi, kalacak = [], {}, set()
    for l in launchlar:
        if l['depo'] not in TK2_DEPO:
            disi[l['depo'] or '(boş)'] = disi.get(l['depo'] or '(boş)', 0) + 1
            continue
        neden = []
        if l['kalan'] < kalan_siniri:
            neden.append(f'kalan {kalan_siniri} adetten az')
        eski = bool(l['launch'] and l['launch'] < tarih_siniri)
        if eski:
            neden.append(f'{tarih_siniri:%d.%m.%Y} öncesi launch')
        if not neden:
            kalacak.add(le.birlestirme_anahtari(l['kod']))
            continue
        aday.append({**l, 'neden': ' + '.join(neden), 'eski': eski})
    for l in aday:
        k, dikkat = le.birlestirme_anahtari(l['kod']), []
        if k in uretilen and k not in kalacak:
            t = uretilen[k]
            dikkat.append(f'üretimde (son {t[8:10]}.{t[5:7]}), başka açık launch yok')
        if not l['eski'] and l['teyitli'] <= 0:
            dikkat.append('yeni, hiç teyit almamış')
        l['dikkat'] = ' · '.join(dikkat)
    aday.sort(key=lambda l: (bool(l['dikkat']), l['kod'], l['emir']))
    return aday, disi


def deneme_sirasi(aday, hatali):
    """Önce adedi tamam olanlar; daha önce kapatılırken hata alanlar en sona."""
    return sorted(aday, key=lambda l: (l['emir'] in hatali, l['kalan'] > 0))


def durum_oku(cn, k):
    """BPROF0'dan (durum, teyitli) — kapatma öncesi ve sonrası bağımsız okuma."""
    r = cn.cursor().execute(f'SELECT Q0AVAN, Q0QTRI FROM {SEMA}.BPROF0 '
                            'WHERE Q0RED1=? AND Q0RED2=? AND Q0RENU=?', k).fetchone()
    return (_t(r[0]), _f(r[1])) if r else (None, None)


def kapat_tek(l, oku, yaz, bekle=time.sleep):
    """Bir launch'ı kapatır → (sonuc, mesaj). sonuc: kapandi | atlandi | hata."""
    durum, teyitli = oku(l['anahtar'])
    if durum != '40':
        return 'atlandi', f'artık açık değil (durum {durum})'
    if abs(teyitli - l['teyitli']) > 0.001:
        return 'atlandi', f"liste çekildikten sonra teyit girilmiş ({l['teyitli']:g} → {teyitli:g})"
    r = yaz(l)
    for _ in range(6 if r.get('ok') else 2):               # robot hata dese de kapanmış olabilir: ERP'ye bak
        durum, sonra = oku(l['anahtar'])
        if durum == '70':
            break
        bekle(2)
    if durum != '70':
        return 'hata', f"kapanmadı (durum {durum}) · {r.get('mesaj') or '-'}"
    if abs(sonra - teyitli) > 0.001:
        return 'hata', f"kapandı ama teyitli adet değişti ({teyitli:g} → {sonra:g}) · ERP'yi kontrol edin"
    return 'kapandi', f'0 adet S · teyitli {sonra:g}'


def robot_sonucu(cikti, hata):
    """teyit_gir.js çıktısı → {'ok', 'mesaj'}."""
    satir = [x.strip() for x in (cikti or '').splitlines() if x.strip()]
    if not hata and 'SONUC=OK' in satir:
        return {'ok': True, 'mesaj': ''}
    return {'ok': False, 'mesaj': hata or next((x for x in satir if x.startswith('HATA')), satir[-1] if satir else 'robot çıktı vermedi')}


def son_ekran(no, klasor=None):
    """Robotun o launch için kaydettiği son ekran dökümü (hata anındaki görüntü)."""
    klasor = klasor or os.path.join(AS, 'teyit_loglari')
    try:
        ad = max(x for x in os.listdir(klasor) if x.endswith(f'_{no}.txt'))
        with open(os.path.join(klasor, ad), encoding='cp1254', errors='replace') as f:
            t = f.read()
        return f'{ad}\n' + t[t.rindex('---------- EKRAN ['):].strip()
    except (OSError, ValueError):
        return ''


def hepsini_kapat(aday, oku, yaz, kaydet, bekle=time.sleep, yaz_ekran=print, ardisik_hata=3):
    """Sırayla kapatır; art arda `ardisik_hata` hatada durur. → {sonuc: sayı}"""
    say, ust = {}, 0
    for i, l in enumerate(aday, 1):
        try:
            sonuc, mesaj = kapat_tek(l, oku, yaz, bekle)
        except Exception as e:
            sonuc, mesaj = 'hata', repr(e)
        kaydet(l, sonuc, mesaj)
        say[sonuc] = say.get(sonuc, 0) + 1
        yaz_ekran(f"  {i:>3}/{len(aday)}  {l['emir']:<11} {l['kod']:<20} {sonuc.upper():<8} {mesaj}")
        ust = ust + 1 if sonuc == 'hata' else 0
        if ust >= ardisik_hata:
            yaz_ekran(f'  DURDURULDU: art arda {ust} hata.')
            break
    return say


def _tr(d):
    return f'{d:%d.%m.%Y}' if d else '-'


def html_yaz(aday, disi, toplam, yol):
    e = html.escape
    satir = ''.join(
        f"<tr class='{'d' if l['dikkat'] else ''}'><td>{i}</td><td>{e(l['kod'])}</td><td>{e(l['aciklama'])}</td>"
        f"<td>{l['emir']}</td><td>{_tr(l['launch'])}</td><td class=n>{l['adet']:g}</td><td class=n>{l['teyitli']:g}</td>"
        f"<td class=n><b>{l['kalan']:g}</b></td><td>{e(l['neden'])}</td><td>{e(l['dikkat'])}</td></tr>"
        for i, l in enumerate(aday, 1))
    with open(yol, 'w', encoding='utf-8') as f:
        f.write(f"""<!doctype html><meta charset=utf-8><title>Kapatılacak launchlar</title>
<style>body{{font:14px Segoe UI,Arial;margin:24px}}table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}}
th{{background:#3b2f6b;color:#fff;position:sticky;top:0}}.n{{text-align:right}}.d{{background:#fde8e8}}</style>
<h2>Kapatılacak TK2 launchları: {len(aday)}</h2>
<p>AS400'den {datetime.now():%d.%m.%Y %H:%M}'de okundu. TK2'de {toplam} açık launch var. Kapsam dışı depolar: {e(', '.join(f'{k}: {v}' for k, v in sorted(disi.items())) or '-')}.
Kırmızı satırlar DİKKAT listesidir.</p>
<table><tr><th>#<th>Kod<th>Açıklama<th>Launch<th>Launch tarihi<th>Adet<th>Teyitli<th>Kalan<th>Neden<th>Dikkat</tr>{satir}</table>""")


def _sor(metin):
    print(metin, end=' ', flush=True)
    return (sys.stdin.readline() or '').strip().upper().replace('İ', 'I')


def main():
    if os.path.exists(GELISTIRME):
        print('Bu makine geliştirme kopyası. Aracı SUNUCUDA, promanage oturumunda çalıştırın.')
        return
    import as400_config as CFG
    import forge.as400_ortak as FO
    print('AÇIK LAUNCH TEMİZLİĞİ (TK2)\n')
    cn = CFG.baglan(timeout=30)
    print(f'AS400 bağlantısı tamam (profil {CFG.DB_KULLANICI}). Açık launchlar okunuyor...')
    hepsi = acik_launchlar(cn)
    aday, disi = sec(hepsi, son_uretim())
    tk2 = sum(1 for l in hepsi if l['depo'] in TK2_DEPO)
    calisma = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    db = sqlite3.connect(DB, timeout=30)
    db.execute(TABLO)
    for l in aday:
        l['id'] = db.execute(
            'INSERT INTO as400_launch_kapat (calisma, emir, kod, aciklama, depo, launch_tarihi, adet, teyitli, kalan, neden, dikkat) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?)', (calisma, l['emir'], l['kod'], l['aciklama'], l['depo'],
                                             l['launch'].isoformat() if l['launch'] else '', l['adet'], l['teyitli'],
                                             l['kalan'], l['neden'], l['dikkat'])).lastrowid
    db.commit()

    def kaydet(l, sonuc, mesaj):
        db.execute('UPDATE as400_launch_kapat SET sonuc=?, mesaj=? WHERE id=?', (sonuc, mesaj, l['id']))
        db.commit()

    dik = [l for l in aday if l['dikkat']]
    for l in aday:
        print(f"  {l['kod']:<20} {l['emir']:<11} {_tr(l['launch']):<11} adet {l['adet']:>6g}  kalan {l['kalan']:>6g}  "
              f"{l['neden']}{'   !! ' + l['dikkat'] if l['dikkat'] else ''}")
    print(f'\nTK2 açık launch: {tk2}   Kapatılacak: {len(aday)}   Bunların DİKKAT listesinde olanı: {len(dik)}')
    print('Kapsam dışı (dokunulmaz): ' + (', '.join(f'{k}: {v}' for k, v in sorted(disi.items())) or '-'))
    masa = os.path.join(os.path.expanduser('~'), 'Desktop')
    yol = os.path.join(masa if os.path.isdir(masa) else KOK, f'Kapatilacak_Launchlar_{datetime.now():%Y%m%d_%H%M}.html')
    try:
        html_yaz(aday, disi, tk2, yol)
        print(f'Liste: {yol}')
        os.startfile(yol)
    except Exception as e:
        print(f'(Liste dosyası açılamadı: {e})')
    if not aday:
        return

    print('\nBuraya kadar AS400\'e HİÇBİR ŞEY yazılmadı. Kapatma geri alınamaz (ERP\'de elle açılır).')
    print(f'  1 = {len(aday) - len(dik)} launch kapat (DİKKAT listesi hariç)')
    print(f'  2 = {len(aday)} launch\'ın hepsini kapat')
    print('  Enter = vazgeç')
    c = _sor('Seçiminiz:')
    if c not in ('1', '2'):
        print('Vazgeçildi, hiçbir launch kapatılmadı.')
        return
    is_ = [l for l in aday if c == '2' or not l['dikkat']]
    haric = {x for x in re.findall(r'\d{4,7}', _sor('Hariç tutulacak launch numaraları (yoksa Enter):'))}
    is_ = [l for l in is_ if str(l['anahtar'][2]) not in haric]
    if not is_:
        print('Kapatılacak launch kalmadı.')
        return
    # Deneme: adedi zaten tamam ve daha önce hata almamış bir launch (hatalıda yarım satır kalmış olabilir)
    is_ = deneme_sirasi(is_, {r[0] for r in db.execute("SELECT emir FROM as400_launch_kapat WHERE sonuc='hata'")})
    if _sor(f"{len(is_)} launch 0 adet + S ile kapatılacak. Onay için KAPAT yazın:") != 'KAPAT':
        print('Vazgeçildi, hiçbir launch kapatılmadı.')
        return

    def oku(k):
        return durum_oku(cn, k)

    def yaz(l):
        return robot_sonucu(*FO._as400_robot_calistir(
            'teyit_gir.js', [f"{l['anahtar'][1]:02d}", l['anahtar'][2], l['kod'], 0, 'S', 'SIFIR'], 150))

    print("\nEkran robotu (PCOMM Session B) kontrol ediliyor, 3 dakikaya kadar sürebilir...")
    hazir, mesaj = FO._as400_oturum_hazirla()
    print(f'  {mesaj}')
    if hazir not in ('OK', 'ZATEN'):
        print("  Session B hazır görünmüyor. PCOMM B'de elle giriş yapıp ana menüye gelin.")
        if _sor('  B ana menüdeyse DEVAM yazın:') != 'DEVAM':
            print('Vazgeçildi, hiçbir launch kapatılmadı.')
            return

    print('\nÖnce tek launch deneniyor...')
    ilk = hepsini_kapat(is_[:1], oku, yaz, kaydet)
    if not ilk.get('kapandi'):
        print('\nRobotun gördüğü son ekran:\n' + (son_ekran(is_[0]['anahtar'][2]) or '(kayıt yok)'))
        print('\nDeneme launch\'ı kapanmadı; diğerlerine DOKUNULMADI. Bu pencerenin resmini gönderin.')
        return
    if len(is_) > 1:
        print(f"İsterseniz AS400'den {is_[0]['emir']} launch'ına bakın (B ekranını kullanmadan).")
        print(f"Kalanlar yaklaşık {round((len(is_) - 1) * 42 / 60)} dakika sürer. Bu sırada Session B'ye dokunmayın; "
              "16:45'teki transfer iptalinden önce bitmesi iyi olur.")
        if _sor(f'Kalan {len(is_) - 1} launch için DEVAM yazın:') != 'DEVAM':
            print('Durduruldu; yalnız deneme launch\'ı kapatıldı.')
            return
        say = hepsini_kapat(is_[1:], oku, yaz, kaydet)
        say['kapandi'] = say.get('kapandi', 0) + 1
    else:
        say = ilk
    print(f"\nBİTTİ: {say.get('kapandi', 0)} kapandı, {say.get('atlandi', 0)} atlandı, {say.get('hata', 0)} hata.")


if __name__ == '__main__':
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace', line_buffering=True)
    try:
        main()
    except Exception as e:
        print(f'\nHATA: {e!r}')
        import as400_config as _C
        if _C.kimlik_hatasi_mi(e):
            print('  -> KİMLİK HATASI: tekrar denemeyin (profil kilitlenir).')
        sys.exit(1)
