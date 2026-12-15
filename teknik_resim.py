# -*- coding: utf-8 -*-
"""TEKNİK RESİM (kullanıcı 2026-12-15) — Kod Sorgu'dan kodun teknik resmine bakmak.

"Ekteki resim dosyalarından teknik resim bakmam gerekebiliyor. Modüle teknik resim kontrolü
de ekleyelim." Resimler CAD paylaşımında, kod adıyla: \\\\192.168.1.17\\pccad\\CADAS400\\
Minuterie\\300\\10.300.1845.pdf, gruppi_completi\\10.300.2452G.pdf, Cavi\\94\\94.LTK.685.pdf …
(2026-12-15 ölçümü: 255 klasör, 54.377 dosya, %99 PDF; laptoptan tam tarama ~190 sn).

Her sorguda paylaşımı taramak yavaş olduğundan dosya adları YEREL DİZİNE (teknik_resim tablosu)
yazılır; arama dizinden, dosya yalnız açılırken paylaşımdan okunur. Dizin 20 saatten eskiyse
ilk sorguda arka planda kendiliğinden yenilenir (panelde '🔄 Dizini yenile' de var).
Kökler oto_config 'teknik_resim.kokler'den (sunucudaki servis hesabı paylaşımı farklı bir
yoldan görüyorsa panelden değiştirilir). Dosya YOLU istemciden alınmaz: yalnız dizindeki id."""
import ctypes
import getpass
import json
import os
import re
import sqlite3
import threading
import time
from ctypes import wintypes
from datetime import datetime

VARSAYILAN_KOKLER = (r'\\192.168.1.17\pccad\CADAS400',)
UZANTILAR = {'.pdf', '.tif', '.tiff', '.png', '.jpg', '.jpeg', '.dxf', '.dwg', '.plt'}
TARAYICIDA = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
MIME = dict(TARAYICIDA, **{'.tif': 'image/tiff', '.tiff': 'image/tiff'})
# Eski / arşiv kopyaları listede sona
ESKI = re.compile(r'(?i)(^|[\\/])(old|archivio|provvisori|vecchi[oa]?|obsolet[oie]?)([\\/ ._-]|$)')
META_ANAHTAR = 'teknik_resim_dizin'
YENILE_SAAT = 20
HATA_TEKRAR_DK = 10          # son tarama başarısızsa (paylaşıma girilemedi) bu kadar dakikada bir yeniden dener

# PAYLAŞIM KİMLİĞİ (2026-12-15): sunucuda cofle-app LocalSystem çalışır; CAD paylaşımı ise etki alanı
# hesabı ister (laptop Z:'yi 'coflenew\...' kayıtlı kimliğiyle açıyor) → servis 'Klasöre erişilemiyor'
# alıyordu. Kimliği kullanıcı sunucuda sunucu\CAD_Kimlik_Kaydet.bat ile BİR KEZ girer; dosyaya
# MAKİNE kapsamlı DPAPI ile şifreli yazılır (yalnız o sunucu çözer — laptopa kopyalansa işe yaramaz).
# Uygulama paylaşıma erişemeyince bu kimlikle WNetAddConnection2 yapar (sürücü harfi yok).
KIMLIK_DOSYA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'cad_kimlik.dat')


class _BLOB(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.c_void_p)]


class _NETRESOURCE(ctypes.Structure):
    _fields_ = [('dwScope', wintypes.DWORD), ('dwType', wintypes.DWORD), ('dwDisplayType', wintypes.DWORD),
                ('dwUsage', wintypes.DWORD), ('lpLocalName', wintypes.LPWSTR), ('lpRemoteName', wintypes.LPWSTR),
                ('lpComment', wintypes.LPWSTR), ('lpProvider', wintypes.LPWSTR)]


def _dpapi(veri, coz):
    """Makine kapsamlı DPAPI (CRYPTPROTECT_LOCAL_MACHINE): promanage'in şifrelediğini SYSTEM çözebilir."""
    c32 = ctypes.windll.crypt32
    k32 = ctypes.windll.kernel32
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    tampon = ctypes.create_string_buffer(veri, len(veri))
    gir = _BLOB(len(veri), ctypes.cast(tampon, ctypes.c_void_p))
    cik = _BLOB()
    if coz:
        ok = c32.CryptUnprotectData(ctypes.byref(gir), None, None, None, None, 0x1, ctypes.byref(cik))
    else:
        ok = c32.CryptProtectData(ctypes.byref(gir), 'cofle-cad', None, None, None, 0x1 | 0x4, ctypes.byref(cik))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(cik.pbData, cik.cbData)
    finally:
        k32.LocalFree(cik.pbData)


def kimlik_yaz(kullanici, sifre, yol=None):
    yol = yol or KIMLIK_DOSYA
    os.makedirs(os.path.dirname(yol), exist_ok=True)
    with open(yol, 'wb') as f:
        f.write(_dpapi(json.dumps({'k': kullanici, 's': sifre}).encode('utf-8'), False))


def kimlik_oku(yol=None):
    """(kullanici, sifre) ya da None (dosya yok / bu makinede çözülemiyor)."""
    yol = yol or KIMLIK_DOSYA
    try:
        with open(yol, 'rb') as f:
            d = json.loads(_dpapi(f.read(), True).decode('utf-8'))
        return d['k'], d['s']
    except (OSError, ValueError, KeyError):
        return None


def kimlik_kullanici():
    k = kimlik_oku()
    return k[0] if k else None


def paylasim(yol):
    """UNC yolun paylaşım kökü: \\\\host\\pay\\alt → \\\\host\\pay (UNC değilse None)."""
    p = str(yol or '').replace('/', '\\')
    if not p.startswith('\\\\'):
        return None
    parca = [x for x in p[2:].split('\\') if x]
    return '\\\\' + parca[0] + '\\' + parca[1] if len(parca) >= 2 else None


def ag_baglan(pay, kullanici, sifre):
    """WNetAddConnection2 (sürücü harfsiz). 0 = başarılı; değilse Windows hata kodu."""
    mpr = ctypes.WinDLL('mpr')
    f = mpr.WNetAddConnection2W
    f.argtypes = [ctypes.POINTER(_NETRESOURCE), wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
    f.restype = wintypes.DWORD
    nr = _NETRESOURCE()
    nr.dwType = 1                                   # RESOURCETYPE_DISK
    nr.lpRemoteName = pay
    rc = f(ctypes.byref(nr), sifre, kullanici, 0)
    if rc == 1219:                                  # aynı sunucuya başka kimlikle açık bağlantı → kapatıp yeniden
        mpr.WNetCancelConnection2W.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL]
        mpr.WNetCancelConnection2W(pay, 0, True)
        rc = f(ctypes.byref(nr), sifre, kullanici, 0)
    return rc


def erisim_tani(yol):
    """Neden açılamıyor: Windows'un hata metni (ör. 'Kullanıcı adı veya parola yanlış (1326)')."""
    try:
        os.listdir(yol)
        return ''
    except OSError as e:
        return f'{e.strerror} ({getattr(e, "winerror", None) or e.errno})'


def erisim_sagla(yol):
    """Klasör açılmıyorsa kayıtlı kimlikle paylaşıma bağlanmayı dener. (açık_mı, açıklama)."""
    if os.path.isdir(yol):
        return True, ''
    pay = paylasim(yol)
    k = kimlik_oku()
    if pay and k:
        rc = ag_baglan(pay, k[0], k[1])
        if rc == 0 and os.path.isdir(yol):
            return True, ''
        if rc:
            return False, f'{k[0]} ile bağlanılamadı: {ctypes.FormatError(rc).strip()} ({rc})'
    neden = erisim_tani(yol)
    if pay and not k:
        neden += ' · paylaşım kimliği kayıtlı değil — sunucuda sunucu\\CAD_Kimlik_Kaydet.bat'
    try:
        hesap = getpass.getuser()
    except Exception:
        hesap = '?'
    return False, f'{neden} · servis hesabı: {hesap}'

_durum = {'calisiyor': False, 'basladi': None, 'taranan': 0, 'kok': ''}
_kilit = threading.Lock()


def anahtar(ad):
    """Dosya adı → arama anahtarı: '10.130.007 .pdf' → '10.130.007', '93.00.882 (2).plt' → '93.00.882'."""
    kok = os.path.splitext(str(ad or ''))[0]
    kok = re.sub(r'\s*\(\d+\)\s*$', '', kok)
    return kok.upper().replace(' ', '')


def taban(kod):
    """Varyant harfleri / ekleri atılmış kod: 10.300.1845W → 10.300.1845, 10.300.6443A-SB → 10.300.6443."""
    m = re.match(r'^(.*\d)', str(kod or '').upper().replace(' ', ''))
    return m.group(1) if m else str(kod or '').upper()


def tablo_kur(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS teknik_resim (
        id INTEGER PRIMARY KEY, anahtar TEXT, ad TEXT, yol TEXT, klasor TEXT, uzanti TEXT,
        boyut INTEGER, mtime REAL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_teknik_resim_anahtar ON teknik_resim(anahtar)")


def meta(conn):
    try:
        r = conn.execute("SELECT deger FROM genel_ayarlar WHERE anahtar=?", (META_ANAHTAR,)).fetchone()
        return json.loads(r[0]) if r and r[0] else {}
    except Exception:
        return {}


def durum(conn):
    m = meta(conn)
    return {**m, 'calisiyor': _durum['calisiyor'], 'taranan': _durum['taranan'] if _durum['calisiyor'] else m.get('sayi', 0),
            'basladi': _durum['basladi']}


def _tara(kokler):
    """[(anahtar, ad, yol, klasor, uzanti, boyut, mtime)], [hata]. Klasör = köke göre göreli yol."""
    satirlar, hatalar = [], []
    for kok in kokler:
        acik, neden = erisim_sagla(kok)
        if not acik:
            hatalar.append(f'Klasöre erişilemiyor: {kok} — {neden}')
            continue
        _durum['kok'] = kok
        yigin = [kok]
        while yigin:
            d = yigin.pop()
            try:
                with os.scandir(d) as it:
                    for e in it:
                        try:
                            if e.is_dir(follow_symlinks=False):
                                yigin.append(e.path)
                                continue
                            uz = os.path.splitext(e.name)[1].lower()
                            if uz not in UZANTILAR:
                                continue
                            st = e.stat()
                            klasor = os.path.relpath(d, kok).replace('\\', '/')
                            satirlar.append((anahtar(e.name), e.name, e.path, '' if klasor == '.' else klasor,
                                             uz, int(st.st_size), float(st.st_mtime)))
                            _durum['taranan'] = len(satirlar)
                        except OSError:
                            continue
            except OSError as ex:
                hatalar.append(f'{d}: {ex}')
    return satirlar, hatalar


def yenile(db_yolu, kokler):
    """Dizini baştan kurar (aynı anda tek koşu). Tarama bitmeden eski dizin kullanılmaya devam eder;
    hiçbir kök okunamazsa eski dizin SİLİNMEZ."""
    if not _kilit.acquire(blocking=False):
        return False
    t0 = time.time()
    _durum.update(calisiyor=True, basladi=datetime.now().strftime('%Y-%m-%d %H:%M:%S'), taranan=0)
    try:
        kokler = [k for k in (kokler or VARSAYILAN_KOKLER) if str(k).strip()]
        satirlar, hatalar = _tara(kokler)
        conn = sqlite3.connect(db_yolu, timeout=60)
        try:
            tablo_kur(conn)
            if satirlar:                   # hiç dosya okunamadıysa (kök erişilemez) eski dizin kalır
                conn.execute("DELETE FROM teknik_resim")
                conn.executemany("INSERT INTO teknik_resim (anahtar, ad, yol, klasor, uzanti, boyut, mtime) "
                                 "VALUES (?,?,?,?,?,?,?)", satirlar)
            m = {'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'kokler': kokler,
                 'sayi': conn.execute("SELECT COUNT(*) FROM teknik_resim").fetchone()[0],
                 'sure_sn': round(time.time() - t0, 1), 'hata': ' · '.join(hatalar[:3]),
                 'basarili': bool(satirlar)}
            conn.execute("INSERT OR REPLACE INTO genel_ayarlar (anahtar, deger) VALUES (?, ?)",
                         (META_ANAHTAR, json.dumps(m, ensure_ascii=False)))
            conn.commit()
        finally:
            conn.close()
        return True
    finally:
        _durum.update(calisiyor=False)
        _kilit.release()


def arka_planda_yenile(db_yolu, kokler):
    if _durum['calisiyor']:
        return False
    threading.Thread(target=yenile, args=(db_yolu, kokler), daemon=True, name='teknik-resim-dizin').start()
    return True


def gerekirse_yenile(conn, db_yolu, kokler):
    """Dizin hiç yoksa ya da YENILE_SAAT'ten eskiyse (ya da kökler değiştiyse) arka planda yeniler."""
    m = meta(conn)
    try:
        yas = (datetime.now() - datetime.strptime(m.get('ts', ''), '%Y-%m-%d %H:%M:%S')).total_seconds() / 3600
    except ValueError:
        yas = None
    if yas is None or yas >= YENILE_SAAT or list(m.get('kokler') or []) != list(kokler):
        return arka_planda_yenile(db_yolu, kokler)
    if not m.get('basarili') and yas * 60 >= HATA_TEKRAR_DK:      # paylaşıma girilemediyse sık dene
        return arka_planda_yenile(db_yolu, kokler)
    return False


def _satir(r):
    yol_k = (r['klasor'] or '')
    return {'id': r['id'], 'ad': r['ad'], 'klasor': yol_k, 'uzanti': r['uzanti'], 'boyut': r['boyut'],
            'tarih': datetime.fromtimestamp(r['mtime']).strftime('%Y-%m-%d') if r['mtime'] else '',
            'tarayicida': r['uzanti'] in TARAYICIDA, 'eski': bool(ESKI.search(yol_k))}


def _sira(x):
    return (x['eski'], not x['tarayicida'], -(datetime.strptime(x['tarih'], '%Y-%m-%d').timestamp() if x['tarih'] else 0), x['ad'])


def ara(conn, kod, limit=30):
    """{'tam': [...], 'benzer': [...]} — tam = dosya adı kodun kendisi; benzer = aynı taban kodun
    varyantları (10.300.1845 / 1845A / 1845G …). Güncel klasör, tarayıcıda açılan, yeni dosya önce."""
    tablo_kur(conn)
    kod = str(kod or '').upper().replace(' ', '')
    if not kod:
        return {'tam': [], 'benzer': []}
    conn.row_factory = sqlite3.Row
    tam = [_satir(r) for r in conn.execute("SELECT * FROM teknik_resim WHERE anahtar=?", (kod,))]
    t = taban(kod)
    benzer = []
    for r in conn.execute("SELECT * FROM teknik_resim WHERE anahtar>=? AND anahtar<? AND anahtar<>? LIMIT 400",
                          (t, t + '\uffff', kod)):
        kalan = r['anahtar'][len(t):]
        # 10.300.184 tabanı 10.300.1845'i getirmesin: kalan rakam / nokta ile başlamamalı
        if kalan and (kalan[0].isdigit() or kalan[0] == '.'):
            continue
        benzer.append(_satir(r))
    return {'tam': sorted(tam, key=_sira)[:limit], 'benzer': sorted(benzer, key=lambda x: (x['ad'].upper(),) + _sira(x)[:2])[:limit]}


def resimli(conn, kodlar):
    """Tam adıyla resmi olan kodlar (alt parça listesinde 📐 işareti için)."""
    tablo_kur(conn)
    kodlar = sorted({str(k or '').upper().replace(' ', '') for k in kodlar if k})
    out = set()
    for i in range(0, len(kodlar), 400):
        grup = kodlar[i:i + 400]
        out.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT anahtar FROM teknik_resim WHERE anahtar IN ({','.join('?' * len(grup))})", grup))
    return out


def dosya(conn, rid, kokler):
    """(yol, ad, uzantı) — yalnız dizinde olan ve tanımlı köklerden birinin altındaki dosya."""
    tablo_kur(conn)
    r = conn.execute("SELECT yol, ad, uzanti FROM teknik_resim WHERE id=?", (int(rid),)).fetchone()
    if not r:
        return None
    yol = os.path.normpath(r[0])
    izinli = [os.path.normcase(os.path.normpath(k)).rstrip('\\/') + os.sep for k in (kokler or VARSAYILAN_KOKLER)]
    if not any(os.path.normcase(yol).startswith(k) for k in izinli):
        return None
    return yol, r[1], r[2]
