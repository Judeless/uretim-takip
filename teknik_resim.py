# -*- coding: utf-8 -*-
"""TEKNİK RESİM (kullanıcı 2026-12-15) — Kod Sorgu'dan kodun teknik resmine bakmak.

"Ekteki resim dosyalarından teknik resim bakmam gerekebiliyor. Modüle teknik resim kontrolü
de ekleyelim." Resimler CAD paylaşımında, kod adıyla: \\\\192.168.1.17\\pccad\\CADAS400\\
Minuterie\\300\\10.300.1845.pdf, Cavi\\94\\94.LTK\\94.LTK.526.pdf …

HEDEFLİ ARAMA (kullanıcı 2026-12-15: "LTK'lı kodun resmini LTK klasöründe arasın … her kod
sorgusunda bütün klasörü baştan taramasın"): kodun klasörü KURALDAN bulunur — CAD programındaki
klasör listesi gibi (94.LTK.* → Cavi/94/94.LTK, 10.300.* → Minuterie/300, 10.801.3200 →
Minuterie/801/32) — ve YALNIZ o klasörlerde Windows'a '{kod}*' deseniyle sorulur; süzmeyi paylaşım
sunucusu yapar, klasör listelenmez (ölçüm: 130-200'ü listelemek 30 sn, desenle sormak 0,2-0,8 sn).
Sonuç 10 dk önbellekte. Bulunan dosyalar teknik_resim tablosuna yazılır (görüntüleme id ile).

TÜM ARŞİV DİZİNİ (yedek): 54 bin dosyanın tamamı yalnız yönetici isteyince taranır (sorgu
asla tetiklemez); kuralın bilmediği klasörlerdeki resimler ve kod öneki → klasör öğrenmesi için.
Dosya YOLU istemciden alınmaz: yalnız tablodaki id."""
import ctypes
import getpass
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from ctypes import wintypes
from datetime import datetime

VARSAYILAN_KOKLER = (r'\\192.168.1.17\pccad\CADAS400',)
UZANTILAR = {'.pdf', '.tif', '.tiff', '.png', '.jpg', '.jpeg', '.dxf', '.dwg', '.plt'}
TARAYICIDA = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg'}
MIME = dict(TARAYICIDA, **{'.tif': 'image/tiff', '.tiff': 'image/tiff'})
# Eski / arşiv kopyaları listede sona
ESKI = re.compile(r'(?i)(^|[\\/])(old|archivio|provvisori|vecchi[oa]?|obsolet[oie]?)([\\/ ._-]|$)')
META_ANAHTAR = 'teknik_resim_dizin'
CANLI_TTL = 600              # aynı klasör + desen 10 dk önbellekten (F5=Yeniden ara atlar)
KLASOR_TTL = 6 * 3600        # 'klasör yok' ve Minuterie alt klasör listesi önbelleği
# Kuralın genel kalıba uymayan önekleri (2026-12-15 dizininden: TUBI FRENO = 92.BH …)
OZEL_KLASOR = {
    '92.BH': ('TUBI FRENO', 'UNBRANDED BRAKE HOSES'),
    '92.BC': ('Pinze freno',),
    '92.LG': ('LEVE CAMBIO',),
    '92.EB': ('EPB AM',),
    '94.KIT': ('Kit',), '10.KIT': ('Kit',),
    '10.K00': ('Minuterie/CKM',),
    '93.JD': ('Cavi/93.JD.PROVVISORI',),
}
CAVI_AILELERI = ('91', '92', '93', '94', '95', '99')
ELEKTRONIK = {'CON', 'RES', 'PCB', 'PCBA', 'TRM', 'CAP'}       # → Minuterie/Electronic Parts
MINUTERIE_VARSAYILAN = ('10.010.000', '100-120', '1000-2000', '130-200', '300', '3000-5000', '6000',
                        '701', '702', '703', '704', '801', '802', '803', '804', 'BTN', 'CBL', 'CKM',
                        'DTC-DTN', 'EPB', 'SNR', 'TK')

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
    # yol tekil: canlı aramada bulunan dosya ile tam tarama aynı satırı günceller → id SABİT kalır
    # (açık ekrandaki id başka dosyaya dönmesin)
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_teknik_resim_yol ON teknik_resim(yol)")
    except sqlite3.IntegrityError:
        conn.execute("DELETE FROM teknik_resim WHERE id NOT IN (SELECT MIN(id) FROM teknik_resim GROUP BY yol)")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_teknik_resim_yol ON teknik_resim(yol)")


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


# ══ HEDEFLİ (CANLI) ARAMA ══════════════════════════════════════════════════════
_k32 = None
_GECERSIZ = wintypes.HANDLE(-1).value
_havuz = ThreadPoolExecutor(max_workers=8, thread_name_prefix='teknik-resim')
_onbellek = {}               # (klasör yolu küçük harf, desen) → (ts, rc, [(ad, boyut, mtime)])
_yok = {}                    # klasör yolu küçük harf → ts (klasör yok)
_alt = {}                    # klasör yolu küçük harf → (ts, [alt klasör adı])
_kok_ok = {}                 # kök → ts (erişim doğrulandı)
_ucusta = {}                 # (klasör, desen) → Future (aynı soru iki kez gitmesin)
_ucus_kilit = threading.Lock()


def _kernel32():
    global _k32
    if _k32 is None:
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.FindFirstFileExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.WIN32_FIND_DATAW),
                                       ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.FindFirstFileExW.restype = wintypes.HANDLE
        k.FindNextFileW.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.WIN32_FIND_DATAW)]
        k.FindNextFileW.restype = wintypes.BOOL
        k.FindClose.argtypes = [wintypes.HANDLE]
        _k32 = k
    return _k32


def desen_ara(klasor, desen):
    """(rc, [(ad, boyut, mtime)]) — FindFirstFileEx: '*' süzmesini paylaşım sunucusu yapar, klasörün
    tamamı gelmez. rc: 0 bulundu · 2 eşleşen yok · 3 klasör yok · diğer = Windows hatası (erişim …)."""
    k = _kernel32()
    fd = wintypes.WIN32_FIND_DATAW()
    # FindExInfoBasic (kısa ad yok) + FIND_FIRST_EX_LARGE_FETCH
    h = k.FindFirstFileExW(os.path.join(klasor, desen), 1, ctypes.byref(fd), 0, None, 2)
    if h is None or h == _GECERSIZ:
        return ctypes.get_last_error(), []
    out = []
    try:
        while True:
            if not fd.dwFileAttributes & 0x10:                       # klasörleri atla
                ft = (fd.ftLastWriteTime.dwHighDateTime << 32) | fd.ftLastWriteTime.dwLowDateTime
                out.append((fd.cFileName, (fd.nFileSizeHigh << 32) | fd.nFileSizeLow,
                            ft / 1e7 - 11644473600 if ft else 0.0))
            if not k.FindNextFileW(h, ctypes.byref(fd)):
                break
    finally:
        k.FindClose(h)
    return 0, out


def _sor(yol, desen):
    rc, liste = desen_ara(yol, desen)
    simdi = time.time()
    if rc == 18:                                                     # ERROR_NO_MORE_FILES
        rc = 2
    if rc == 3:
        _yok[yol.lower()] = simdi
    if rc in (0, 2, 3):                                              # erişim hataları önbelleğe girmez
        _onbellek[(yol.lower(), desen)] = (simdi, rc, liste)
    return rc, liste


def _gonder(yol, desen, zorla):
    """Klasör + desen sorusu (Future). Önbellekte varsa hemen; aynı soru yoldaysa onu bekler."""
    a = (yol.lower(), desen)
    with _ucus_kilit:
        if not zorla:
            simdi = time.time()
            y = _yok.get(a[0])
            o = _onbellek.get(a)
            if (y and simdi - y < KLASOR_TTL) or (o and simdi - o[0] < CANLI_TTL):
                f = Future()
                f.set_result((3, []) if (y and simdi - y < KLASOR_TTL) else (o[1], o[2]))
                return f
        f = _ucusta.get(a)
        if f is None:
            f = _havuz.submit(_sor, yol, desen)
            _ucusta[a] = f
            f.add_done_callback(lambda _f, a=a: _ucusta.pop(a, None))
        return f


def _kok_hazir(kok):
    t = _kok_ok.get(kok)
    if t and time.time() - t < 300:
        return True, ''
    acik, neden = erisim_sagla(kok)
    if acik:
        _kok_ok[kok] = time.time()
    return acik, neden


def _minuterie_adlari(kok):
    """Minuterie alt klasörleri (yalnız klasör içerir → listelemesi hızlı); 6 saat önbellek."""
    yol = os.path.join(kok, 'Minuterie')
    o = _alt.get(yol.lower())
    if o and time.time() - o[0] < KLASOR_TTL:
        return o[1]
    try:
        with os.scandir(yol) as it:
            adlar = sorted(e.name for e in it if e.is_dir(follow_symlinks=False))
    except OSError:
        return list(MINUTERIE_VARSAYILAN)
    _alt[yol.lower()] = (time.time(), adlar)
    return adlar


def _minuterie_eslesen(b, adlar):
    """10.{b}.* hangi Minuterie klasöründe: 300 → '300', 130/150/200 → '130-200', 001 → '1000-2000'
    (baştaki 0 = bin: 003 → 3000-5000), 010 → '10.010.000', DTC → 'DTC-DTN', TK0501 → 'TK'."""
    b = b.upper()
    if b in ELEKTRONIK:
        return ['Electronic Parts']
    sayi = None
    if b.isdigit():
        sayi = int(b) * 1000 if (len(b) == 3 and b[0] == '0') else int(b)
    out = []
    for ad in adlar:
        u = ad.upper()
        parca = u.split('-')
        if u.startswith('10.' + b + '.') or b in parca:
            out.append(ad)
        elif sayi and len(parca) <= 2 and all(p.isdigit() for p in parca) and int(parca[0]) <= sayi <= int(parca[-1]):
            out.append(ad)
        elif not b.isdigit() and u.isalpha() and b.startswith(u) and b[len(u):].isdigit():
            out.append(ad)
    return out


def hedef_klasorler(kod, minuterie=None, arsiv=True):
    """Kodun resminin bulunacağı klasörler (köke göre, '/' ayraçlı), öncelik sırasıyla.
    94.LTK.526 → Cavi/94/94.LTK, Cavi/94 (+ Old/94) · 10.801.3200 → Minuterie/801/32, Minuterie/801,
    gruppi_completi (+ Minuterie/801/OLD, Old/Minuterie, Old/Gruppi)."""
    p = str(kod or '').upper().replace(' ', '').split('.')
    if len(p) < 2 or not p[0] or not p[1]:
        return []
    a, b, c = p[0], p[1], (p[2] if len(p) > 2 else '')
    out = list(OZEL_KLASOR.get(f'{a}.{b}', ()))
    eski = []
    if a == '10':
        for ad in _minuterie_eslesen(b, minuterie or MINUTERIE_VARSAYILAN):
            if ad.isdigit() and c[:2].isdigit():
                out.append(f'Minuterie/{ad}/{c[:2]}')             # 801/32 gibi alt bölüm (yoksa 6 saat sorulmaz)
            out.append(f'Minuterie/{ad}')
            eski.append(f'Minuterie/{ad}/OLD')
        out.append('gruppi_completi')
        eski += ['Old/Minuterie', 'Old/Gruppi']
    elif a in CAVI_AILELERI:
        out += [f'Cavi/{a}/{a}.{b}', f'Cavi/{a}']
        eski.append(f'Old/{a}')
    if arsiv:
        out += eski
    tekil = []
    for k in out:
        if k not in tekil:
            tekil.append(k)
    return tekil


def ogrenilmis_klasorler(conn, kod, en_fazla=3):
    """Dizinde (tam tarama ya da önceki canlı aramalar) bu önekin resimleri en çok hangi klasörde."""
    p = str(kod or '').upper().split('.')
    if len(p) < 2:
        return []
    on = p[0] + '.' + p[1] + '.'
    try:
        rows = conn.execute("SELECT klasor, COUNT(*) FROM teknik_resim WHERE anahtar>=? AND anahtar<? "
                            "GROUP BY klasor ORDER BY 2 DESC LIMIT 8", (on, on + '￿')).fetchall()
    except sqlite3.Error:
        return []
    return [r[0] for r in rows if r[0] and r[1] >= 2 and not ESKI.search(r[0])][:en_fazla]


def _canli_is(kodlar, kokler, arsiv, zorla, ek, sonuc):
    """Her kod için klasörlerine '{taban}*' sorusu (paralel). sonuc[kod] = {satirlar, klasorler, hata}."""
    hatalar_kok = []
    isler = []                                       # (kod, kok, rel, Future)
    for kok in (kokler or VARSAYILAN_KOKLER):
        acik, neden = _kok_hazir(kok)
        if not acik:
            hatalar_kok.append(f'Klasöre erişilemiyor: {kok} — {neden}')
            continue
        mn = None
        for kod in kodlar:
            t = taban(kod)
            if not t or re.search(r'[\\/:*?"<>|]', t) or '..' in t:
                continue
            if kod.startswith('10.') and mn is None:
                mn = _minuterie_adlari(kok)
            hedef = hedef_klasorler(kod, mn, arsiv)
            hedef += [k for k in (ek.get(kod) or ()) if k not in hedef]
            for rel in hedef:
                isler.append((kod, kok, rel, _gonder(os.path.join(kok, *rel.split('/')), t + '*', zorla)))
    yeni = {kod: {'satirlar': [], 'klasorler': [], 'aranan': [], 'hata': []} for kod in kodlar}
    for kod, kok, rel, f in isler:
        try:
            rc, liste = f.result(timeout=60)
        except Exception as ex:
            yeni[kod]['hata'].append(f'{rel}: {ex}')
            continue
        if rc == 3:
            continue
        yeni[kod]['klasorler'].append(rel)
        if rc not in (0, 2):
            yeni[kod]['hata'].append(f'{rel}: {ctypes.FormatError(rc).strip()} ({rc})')
            _kok_ok.pop(kok, None)                   # bağlantı düşmüş olabilir → sonra yeniden bağlan
            continue
        yol_k = os.path.join(kok, *rel.split('/'))
        yeni[kod]['aranan'].append(yol_k)
        for ad, boyut, mtime in liste:
            uz = os.path.splitext(ad)[1].lower()
            if uz in UZANTILAR:
                yeni[kod]['satirlar'].append((anahtar(ad), ad, os.path.join(yol_k, ad), rel, uz, int(boyut), float(mtime)))
    for kod, v in yeni.items():
        sonuc[kod] = {'satirlar': v['satirlar'], 'klasorler': v['klasorler'], 'aranan': v['aranan'],
                      'hata': ' · '.join(hatalar_kok + v['hata'][:3])}


def canli_bul(kodlar, kokler=None, arsiv=True, zorla=False, ek=None, butce=25):
    """{kod: {satirlar, klasorler, hata}}. butce sn içinde bitmeyen sorular arka planda sürer ve
    önbelleği doldurur (bir sonraki açılışta hazır); o kodlar 'hata: zaman aşımı' ile döner."""
    kodlar = [str(k or '').upper().replace(' ', '') for k in kodlar if k]
    sonuc = {}
    th = threading.Thread(target=_canli_is, args=(kodlar, kokler, arsiv, zorla, ek or {}, sonuc),
                          daemon=True, name='teknik-resim-ara')
    th.start()
    th.join(butce)
    out = dict(sonuc)
    for kod in kodlar:
        if kod not in out:
            out[kod] = {'satirlar': [], 'klasorler': [], 'aranan': [], 'zaman_asimi': True,
                        'hata': 'CAD klasörü geç yanıt verdi — F5 ile yeniden deneyin'}
    return out


def on_isit(kod, kokler=None):
    """Ana sorgu AS400'ü beklerken kodun klasörlerine sorar (sonuç önbelleğe; beklenmez)."""
    kod = str(kod or '').upper().replace(' ', '')
    if kod:
        threading.Thread(target=_canli_is, args=([kod], kokler, True, False, {}, {}),
                         daemon=True, name='teknik-resim-on').start()


def _kaydet(conn, satirlar, aranan=()):
    """Canlı bulunanları tabloya yazar (id için). aranan = [(klasör yolu, taban)] başarıyla sorulan
    klasörler: orada artık OLMAYAN eski satırlar silinir (dosya kaldırıldıysa listede kalmasın)."""
    degisti = False
    for s in satirlar:
        r = conn.execute("SELECT id, ad, boyut, mtime FROM teknik_resim WHERE yol=?", (s[2],)).fetchone()
        if r is None:
            conn.execute("INSERT INTO teknik_resim (anahtar, ad, yol, klasor, uzanti, boyut, mtime) VALUES (?,?,?,?,?,?,?)", s)
            degisti = True
        elif (r[1], r[2], r[3]) != (s[1], s[5], s[6]):
            conn.execute("UPDATE teknik_resim SET anahtar=?, ad=?, klasor=?, uzanti=?, boyut=?, mtime=? WHERE id=?",
                         (s[0], s[1], s[3], s[4], s[5], s[6], r[0]))
            degisti = True
    bulunan = {s[2] for s in satirlar}
    for yol_k, t in aranan:
        on = yol_k.rstrip('\\') + '\\'
        for rid, yol in conn.execute("SELECT id, yol FROM teknik_resim WHERE anahtar>=? AND anahtar<? AND substr(yol, 1, ?)=?",
                                     (t, t + '￿', len(on), on)).fetchall():
            if yol not in bulunan and '\\' not in yol[len(on):]:
                conn.execute("DELETE FROM teknik_resim WHERE id=?", (rid,))
                degisti = True
    if degisti:
        conn.commit()


def _canli_uygula(conn, sonuc):
    tum, aranan = [], []
    for kod, v in sonuc.items():
        tum += v['satirlar']
        aranan += [(y, taban(kod)) for y in v.get('aranan') or ()]
    # bir hata / zaman aşımı varsa silme yapılmaz (eksik cevap 'dosya kaldırıldı' sanılmasın)
    _kaydet(conn, tum, [] if any(v['hata'] for v in sonuc.values()) else aranan)


# ══ TÜM ARŞİV DİZİNİ (yalnız yönetici isteyince) ═══════════════════════════════
def _tara(kokler):
    """[(anahtar, ad, yol, klasor, uzanti, boyut, mtime)], [hata], [okunamayan klasör]."""
    satirlar, hatalar, okunamayan = [], [], []
    for kok in kokler:
        acik, neden = erisim_sagla(kok)
        if not acik:
            hatalar.append(f'Klasöre erişilemiyor: {kok} — {neden}')
            okunamayan.append(kok)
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
                okunamayan.append(d)
    return satirlar, hatalar, okunamayan


def yenile(db_yolu, kokler):
    """Tüm arşivi tarar (aynı anda tek koşu). Satırlar yola göre güncellenir (id sabit); taramada
    görülmeyen satır yalnız okunabilen klasörlerdeyse silinir; hiçbir kök okunamazsa dizin kalır."""
    if not _kilit.acquire(blocking=False):
        return False
    t0 = time.time()
    _durum.update(calisiyor=True, basladi=datetime.now().strftime('%Y-%m-%d %H:%M:%S'), taranan=0)
    try:
        kokler = [k for k in (kokler or VARSAYILAN_KOKLER) if str(k).strip()]
        satirlar, hatalar, okunamayan = _tara(kokler)
        conn = sqlite3.connect(db_yolu, timeout=60)
        try:
            tablo_kur(conn)
            if satirlar:
                conn.executemany(
                    "INSERT INTO teknik_resim (anahtar, ad, yol, klasor, uzanti, boyut, mtime) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(yol) DO UPDATE SET anahtar=excluded.anahtar, ad=excluded.ad, klasor=excluded.klasor, "
                    "uzanti=excluded.uzanti, boyut=excluded.boyut, mtime=excluded.mtime", satirlar)
                gorulen = {s[2] for s in satirlar}
                engel = tuple(o.rstrip('\\') + '\\' for o in okunamayan)
                sil = [(rid,) for rid, yol in conn.execute("SELECT id, yol FROM teknik_resim")
                       if yol not in gorulen and not yol.startswith(engel)]
                conn.executemany("DELETE FROM teknik_resim WHERE id=?", sil)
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


# ══ ARAMA / SUNUM ══════════════════════════════════════════════════════════════
def _satir(r):
    yol_k = (r['klasor'] or '')
    return {'id': r['id'], 'ad': r['ad'], 'klasor': yol_k, 'uzanti': r['uzanti'], 'boyut': r['boyut'],
            'tarih': datetime.fromtimestamp(r['mtime']).strftime('%Y-%m-%d') if r['mtime'] else '',
            'tarayicida': r['uzanti'] in TARAYICIDA, 'eski': bool(ESKI.search(yol_k))}


def _sira(x):
    return (x['eski'], not x['tarayicida'], -(datetime.strptime(x['tarih'], '%Y-%m-%d').timestamp() if x['tarih'] else 0), x['ad'])


def _tablodan(conn, kod, limit):
    conn.row_factory = sqlite3.Row
    tam = [_satir(r) for r in conn.execute("SELECT * FROM teknik_resim WHERE anahtar=?", (kod,))]
    t = taban(kod)
    benzer = []
    for r in conn.execute("SELECT * FROM teknik_resim WHERE anahtar>=? AND anahtar<? AND anahtar<>? LIMIT 400",
                          (t, t + '￿', kod)):
        kalan = r['anahtar'][len(t):]
        # 10.300.184 tabanı 10.300.1845'i getirmesin: kalan rakam / nokta ile başlamamalı
        if kalan and (kalan[0].isdigit() or kalan[0] == '.'):
            continue
        benzer.append(_satir(r))
    return {'tam': sorted(tam, key=_sira)[:limit], 'benzer': sorted(benzer, key=lambda x: (x['ad'].upper(),) + _sira(x)[:2])[:limit]}


def ara(conn, kod, kokler=None, zorla=False, butce=25, limit=30):
    """{'tam', 'benzer', 'klasorler', 'hata'} — önce kodun klasörlerinde canlı arar (kural + dizinden
    öğrenilen klasörler), bulunanları tabloya yazar; sonuç tablodan (tam arşiv dizini de dahil).
    tam = dosya adı kodun kendisi; benzer = aynı taban kodun varyantları (1845 / 1845A / 1845G …)."""
    tablo_kur(conn)
    kod = str(kod or '').upper().replace(' ', '')
    if not kod:
        return {'tam': [], 'benzer': [], 'klasorler': [], 'hata': ''}
    # kuralın bilmediği önek (20.*, 07.* …) → tam arşiv dizininden öğrenilen klasörlerde sor
    ek = [] if hedef_klasorler(kod, arsiv=False) else ogrenilmis_klasorler(conn, kod)
    c = canli_bul([kod], kokler, arsiv=True, zorla=zorla, ek={kod: ek}, butce=butce)
    _canli_uygula(conn, c)
    sonuc = _tablodan(conn, kod, limit)
    sonuc.update(klasorler=c[kod]['klasorler'], hata=c[kod]['hata'])
    return sonuc


def resimli(conn, kodlar):
    """Tam adıyla resmi olan kodlar — yalnız tablodan (paylaşıma gidilmez)."""
    tablo_kur(conn)
    kodlar = sorted({str(k or '').upper().replace(' ', '') for k in kodlar if k})
    out = set()
    for i in range(0, len(kodlar), 400):
        grup = kodlar[i:i + 400]
        out.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT anahtar FROM teknik_resim WHERE anahtar IN ({','.join('?' * len(grup))})", grup))
    return out


def canli_resimli(conn, kodlar, kokler=None, butce=12):
    """Alt parçaların resmi var mı — her parçanın kendi klasöründe canlı (arşiv klasörleri hariç)."""
    tablo_kur(conn)
    kodlar = sorted({str(k or '').upper().replace(' ', '') for k in kodlar if k})
    if kodlar:
        _canli_uygula(conn, canli_bul(kodlar, kokler, arsiv=False, butce=butce))
    return resimli(conn, kodlar)


def dosya(conn, rid, kokler):
    """(yol, ad, uzantı) — yalnız tabloda olan ve tanımlı köklerden birinin altındaki dosya."""
    tablo_kur(conn)
    r = conn.execute("SELECT yol, ad, uzanti FROM teknik_resim WHERE id=?", (int(rid),)).fetchone()
    if not r:
        return None
    yol = os.path.normpath(r[0])
    izinli = [os.path.normcase(os.path.normpath(k)).rstrip('\\/') + os.sep for k in (kokler or VARSAYILAN_KOKLER)]
    if not any(os.path.normcase(yol).startswith(k) for k in izinli):
        return None
    return yol, r[1], r[2]
