import sqlite3
import os

DB_PATH = os.path.join(os.path.dirname(__file__), 'uretim.db')


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def _migrate_composite_unique(c):
    """TK1/TK2 ayrı fabrika: aynı referans kodu / operatör adı iki lokasyonda
    legitimce var olabilmeli. Eski şema referans_kodu / ad'ı GLOBAL UNIQUE yapıyordu
    → çakışan kodlar tek lokasyona sıkışıyordu (INSERT OR IGNORE diğerini atlıyordu).
    Bu migration tabloları composite UNIQUE(.., lokasyon) ile yeniden kurar
    (robot_programlari rebuild paterni). Idempotent: sadece eski global UNIQUE varsa çalışır."""
    # referans_listesi → UNIQUE(referans_kodu, lokasyon)
    try:
        rl = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='referans_listesi'").fetchone()
        if rl and 'referans_kodu TEXT UNIQUE' in (rl[0] or ''):
            c.execute("DROP TABLE IF EXISTS _ref_eski")
            c.execute("ALTER TABLE referans_listesi RENAME TO _ref_eski")
            # TAZE DB SİGORTASI: init_db'deki bolum/lokasyon/kaynak-söktak ALTER'ları
            # CREATE'ten ÖNCE koştuğu için sıfırdan kurulan DB'de bu kolonlar henüz yok —
            # aşağıdaki INSERT..SELECT 'no such column' ile patlar ve satırlar _ref_eski'de
            # mahsur kalırdı. Eksik kolonları eski tabloya ekle (varsa sessizce geç).
            for _sql in (
                "ALTER TABLE _ref_eski ADD COLUMN bolum TEXT DEFAULT 'kaynak'",
                "ALTER TABLE _ref_eski ADD COLUMN kaynak_suresi_sn REAL DEFAULT 0",
                "ALTER TABLE _ref_eski ADD COLUMN soktak_suresi_sn REAL DEFAULT 0",
                "ALTER TABLE _ref_eski ADD COLUMN sure_teyit INTEGER DEFAULT 0",
                "ALTER TABLE _ref_eski ADD COLUMN sure_teyit_tarihi TEXT",
                "ALTER TABLE _ref_eski ADD COLUMN lokasyon TEXT DEFAULT 'TK2'",
            ):
                try:
                    c.execute(_sql)
                except Exception:
                    pass
            c.execute('''CREATE TABLE referans_listesi (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referans_kodu TEXT NOT NULL,
                aciklama TEXT DEFAULT '',
                hedef_cycle_time_sn REAL DEFAULT 0,
                bolum TEXT DEFAULT 'kaynak',
                kaynak_suresi_sn REAL DEFAULT 0,
                soktak_suresi_sn REAL DEFAULT 0,
                sure_teyit INTEGER DEFAULT 0,
                sure_teyit_tarihi TEXT,
                lokasyon TEXT DEFAULT 'TK2',
                UNIQUE(referans_kodu, lokasyon)
            )''')
            c.execute('''INSERT INTO referans_listesi
                (id, referans_kodu, aciklama, hedef_cycle_time_sn, bolum, kaynak_suresi_sn,
                 soktak_suresi_sn, sure_teyit, sure_teyit_tarihi, lokasyon)
                SELECT id, referans_kodu, aciklama, hedef_cycle_time_sn, COALESCE(bolum,'kaynak'),
                       COALESCE(kaynak_suresi_sn,0), COALESCE(soktak_suresi_sn,0),
                       COALESCE(sure_teyit,0), sure_teyit_tarihi, COALESCE(lokasyon,'TK2')
                FROM _ref_eski''')
            c.execute("DROP TABLE _ref_eski")
            print('[MIGRATION] referans_listesi -> UNIQUE(referans_kodu, lokasyon)')
    except Exception as e:
        print(f'[MIGRATION] referans_listesi hata: {e}')
    # operatorler → UNIQUE(ad, lokasyon)
    try:
        op = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='operatorler'").fetchone()
        if op and 'ad TEXT UNIQUE' in (op[0] or ''):
            c.execute("DROP TABLE IF EXISTS _op_eski")
            c.execute("ALTER TABLE operatorler RENAME TO _op_eski")
            # Taze DB sigortası (yukarıdaki _ref_eski notuyla aynı sebep)
            for _sql in (
                "ALTER TABLE _op_eski ADD COLUMN bolum TEXT DEFAULT 'kaynak'",
                "ALTER TABLE _op_eski ADD COLUMN pin TEXT DEFAULT '0000'",
                "ALTER TABLE _op_eski ADD COLUMN lokasyon TEXT DEFAULT 'TK2'",
            ):
                try:
                    c.execute(_sql)
                except Exception:
                    pass
            c.execute('''CREATE TABLE operatorler (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ad TEXT NOT NULL,
                bolum TEXT DEFAULT 'kaynak',
                pin TEXT DEFAULT '0000',
                lokasyon TEXT DEFAULT 'TK2',
                UNIQUE(ad, lokasyon)
            )''')
            c.execute('''INSERT INTO operatorler (id, ad, bolum, pin, lokasyon)
                SELECT id, ad, COALESCE(bolum,'kaynak'), COALESCE(pin,'0000'), COALESCE(lokasyon,'TK2')
                FROM _op_eski''')
            c.execute("DROP TABLE _op_eski")
            print('[MIGRATION] operatorler -> UNIQUE(ad, lokasyon)')
    except Exception as e:
        print(f'[MIGRATION] operatorler hata: {e}')


def _migrate_bolum_composite_unique(c):
    """Çoklu bölüm desteği: aynı operatör birden fazla bölümde çalışabilir (İbrahim Nak:
    metal + işleme) ve aynı referans kodu birden fazla bölümde farklı süreyle var olabilir
    (aynı parça lazer'de kesilir, pres'te bükülür, kaynak'ta kaynatılır — her operasyonun
    cycle'ı farklı). Eski UNIQUE(ad, lokasyon) / UNIQUE(referans_kodu, lokasyon) bunu
    engelliyordu: import aynı ismi ikinci bölüme SESSİZCE atlıyor, ortak kodlar bölümler
    arasında el değiştiriyordu. bolum anahtara eklenerek bölüm başına satır açılır.
    Idempotent: sadece eski 2'li composite UNIQUE varsa çalışır."""
    # referans_listesi → UNIQUE(referans_kodu, bolum, lokasyon)
    try:
        rl = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='referans_listesi'").fetchone()
        if rl and 'UNIQUE(referans_kodu, lokasyon)' in (rl[0] or ''):
            c.execute("DROP TABLE IF EXISTS _ref_eski2")
            c.execute("ALTER TABLE referans_listesi RENAME TO _ref_eski2")
            c.execute('''CREATE TABLE referans_listesi (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                referans_kodu TEXT NOT NULL,
                aciklama TEXT DEFAULT '',
                hedef_cycle_time_sn REAL DEFAULT 0,
                bolum TEXT DEFAULT 'kaynak',
                kaynak_suresi_sn REAL DEFAULT 0,
                soktak_suresi_sn REAL DEFAULT 0,
                sure_teyit INTEGER DEFAULT 0,
                sure_teyit_tarihi TEXT,
                lokasyon TEXT DEFAULT 'TK2',
                UNIQUE(referans_kodu, bolum, lokasyon)
            )''')
            c.execute('''INSERT INTO referans_listesi
                (id, referans_kodu, aciklama, hedef_cycle_time_sn, bolum, kaynak_suresi_sn,
                 soktak_suresi_sn, sure_teyit, sure_teyit_tarihi, lokasyon)
                SELECT id, referans_kodu, aciklama, hedef_cycle_time_sn, COALESCE(bolum,'kaynak'),
                       COALESCE(kaynak_suresi_sn,0), COALESCE(soktak_suresi_sn,0),
                       COALESCE(sure_teyit,0), sure_teyit_tarihi, COALESCE(lokasyon,'TK2')
                FROM _ref_eski2''')
            c.execute("DROP TABLE _ref_eski2")
            print('[MIGRATION] referans_listesi -> UNIQUE(referans_kodu, bolum, lokasyon)')
    except Exception as e:
        print(f'[MIGRATION] referans_listesi (bolum) hata: {e}')
    # operatorler → UNIQUE(ad, bolum, lokasyon)
    # NOT: aynı kişinin bölüm satırları TEK PIN paylaşır — import yeni bölüm satırını
    # mevcut satırın PIN'iyle açar, PIN güncelleme (app.py) tüm satırlara yazar.
    try:
        op = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='operatorler'").fetchone()
        if op and 'UNIQUE(ad, lokasyon)' in (op[0] or ''):
            c.execute("DROP TABLE IF EXISTS _op_eski2")
            c.execute("ALTER TABLE operatorler RENAME TO _op_eski2")
            c.execute('''CREATE TABLE operatorler (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ad TEXT NOT NULL,
                bolum TEXT DEFAULT 'kaynak',
                pin TEXT DEFAULT '0000',
                lokasyon TEXT DEFAULT 'TK2',
                UNIQUE(ad, bolum, lokasyon)
            )''')
            c.execute('''INSERT INTO operatorler (id, ad, bolum, pin, lokasyon)
                SELECT id, ad, COALESCE(bolum,'kaynak'), COALESCE(pin,'0000'), COALESCE(lokasyon,'TK2')
                FROM _op_eski2''')
            c.execute("DROP TABLE _op_eski2")
            print('[MIGRATION] operatorler -> UNIQUE(ad, bolum, lokasyon)')
    except Exception as e:
        print(f'[MIGRATION] operatorler (bolum) hata: {e}')


def init_db(_ikinci_tur=False):
    conn = get_db()
    c = conn.cursor()
    # KURULUM PROFİLİ (2026-10-02): Cofle'ye özgü tohumlar (demo referanslar, ABB/M1-M12/
    # 300T andon kartları, PIN'i 9999 olan 'Admin' operatörü) yalnız Cofle'de eklenir.
    # Bunlar her açılışta INSERT OR IGNORE ile tazeleniyor; markalı kurulumda silinseler
    # bile geri gelirlerdi. Profil yoksa (Cofle) _cofle=True → davranış aynı.
    import kurulum as _kur
    _cofle = _kur.cofle_mi()

    # Vardiyalar tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS vardiyalar (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tarih TEXT NOT NULL,
            vardiya_turu TEXT NOT NULL,
            robot_no TEXT NOT NULL,
            operator_adi TEXT NOT NULL,
            baslangic_saati TEXT NOT NULL,
            bitis_saati TEXT NOT NULL,
            toplam_sure_dk INTEGER NOT NULL,
            notlar TEXT DEFAULT '',
            durum TEXT DEFAULT 'aktif',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # durum kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE vardiyalar ADD COLUMN durum TEXT DEFAULT 'aktif'")
        c.execute("UPDATE vardiyalar SET durum='kapali' WHERE durum IS NULL")
    except Exception:
        pass  # Kolon zaten var

    # Uretim kayitlari tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS uretim_kayitlari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vardiya_id INTEGER NOT NULL,
            referans_kodu TEXT NOT NULL,
            ok_adet INTEGER NOT NULL DEFAULT 0,
            nok_adet INTEGER NOT NULL DEFAULT 0,
            tamir_adet INTEGER NOT NULL DEFAULT 0,
            hedef_adet INTEGER NOT NULL DEFAULT 0,
            cycle_time_sn REAL DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY (vardiya_id) REFERENCES vardiyalar(id) ON DELETE CASCADE
        )
    ''')

    # Duruslar tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS duruslar (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vardiya_id INTEGER NOT NULL,
            durus_sebebi TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            sure_dk INTEGER NOT NULL DEFAULT 0,
            baslangic_saati TEXT DEFAULT '',
            durus_tipi TEXT DEFAULT 'plansiz',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            FOREIGN KEY (vardiya_id) REFERENCES vardiyalar(id) ON DELETE CASCADE
        )
    ''')

    # durus_tipi kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE duruslar ADD COLUMN durus_tipi TEXT DEFAULT 'plansiz'")
    except Exception:
        pass  # Kolon zaten var

    # ── ZAMAN ÇİZELGESİ: DURUŞ BAŞLANGIÇ/BİTİŞ (kullanıcı 2026-08-21) ───────
    # "operatörlerin giriş yaptığı duruşları … başlangıç ve bitiş tarihlerini
    #  kayıt edelim … zaman çizelgesi üzerinde bar üzerinden görebilelim."
    #
    # NEDEN baslangic_saati YETMİYOR: o kolon 'HH:MM' METNİ ve kayıtların büyük
    # kısmında BOŞ (bkz. /api/sinyal_analiz'deki not). Tarih taşımadığı için
    # gece vardiyasında hangi güne ait olduğu da belirsiz. Zaman çizelgesi TAM
    # damga ister → 'YYYY-MM-DD HH:MM:SS' iki yeni kolon.
    # ESKİ KOLON KALIYOR: mobil ekran hâlâ onu yazıyor/okuyor ve geçmiş kayıtlar
    # ona dayanıyor. Yeni kolonlar ondan TÜRETİLİR (app._durus_ts_hesapla).
    for _sql in (
        "ALTER TABLE duruslar ADD COLUMN baslangic_ts TEXT",
        "ALTER TABLE duruslar ADD COLUMN bitis_ts TEXT",
    ):
        try:
            c.execute(_sql)
        except Exception:
            pass  # Kolon zaten var

    # ── ÜRETİM REFERANSI BAŞLANGIÇ/BİTİŞ (kullanıcı 2026-08-21) ─────────────
    # Aynı istek: "üretim referanslarını başlangıç ve bitiş tarihlerini kayıt
    # edelim". Mevcut kolonlar YETMİYOR:
    #   created_at         → satırın YAZILDIĞI an; toplu/geçmiş girişte üretimle
    #                        ilgisi yok ve hiç güncellenmez.
    #   sayac_baslangic_ts → YALNIZ otomatik sayaçlı kayıtlarda dolu (elle giren
    #                        hatların tamamı NULL).
    #   tamamlandi_ts      → operatörün "tamamlandı" İŞARETİ; işaretlemeden
    #                        başka referansa geçilirse hiç dolmaz.
    # baslangic_ts/bitis_ts BU KAYDIN üretim penceresidir: satır açılınca başlar,
    # aynı makinede yeni kayıt açılınca / tamamlandı işaretlenince / vardiya
    # kapanınca biter.
    for _sql in (
        "ALTER TABLE uretim_kayitlari ADD COLUMN baslangic_ts TEXT",
        "ALTER TABLE uretim_kayitlari ADD COLUMN bitis_ts TEXT",
    ):
        try:
            c.execute(_sql)
        except Exception:
            pass  # Kolon zaten var

    # ── GERİYE DÖNÜK DOLDURMA (idempotent: yalnız NULL satırlara dokunur) ───
    # Amaç: zaman çizelgesi ilk açıldığında GEÇMİŞ de dolu görünsün. Türetme
    # kuralları app._durus_ts_hesapla ile AYNI olmalı — burası SQL karşılığı.
    #   duruş, saat YAZILMIŞSA  : bas = vardiya.tarih + saat, bit = bas + süre
    #   duruş, saat YOKSA       : bit = created_at (girildiği an), bas = bit - süre
    #   üretim                  : bas = sayac_baslangic_ts ya da created_at
    #                             bit = tamamlandi_ts (yoksa NULL = hâlâ açık)
    # GECE VARDİYASI: saatli türetmede vardiya başlangıcından ÖNCEKİ saat ertesi
    # güne alınır (23:00'te açılan vardiyanın 01:00 duruşu ertesi gündedir).
    try:
        c.execute("""
            UPDATE duruslar SET
              baslangic_ts = (
                SELECT datetime(v.tarih || ' ' || substr(d2.baslangic_saati,1,5) || ':00',
                                CASE WHEN substr(d2.baslangic_saati,1,5) < substr(v.baslangic_saati,1,5)
                                     THEN '+1 day' ELSE '+0 day' END)
                FROM duruslar d2 JOIN vardiyalar v ON v.id = d2.vardiya_id
                WHERE d2.id = duruslar.id
              )
            WHERE baslangic_ts IS NULL
              AND COALESCE(baslangic_saati,'') <> ''
              AND length(baslangic_saati) >= 4
        """)
        c.execute("""
            UPDATE duruslar SET
              baslangic_ts = datetime(COALESCE(created_at, datetime('now','localtime')),
                                      '-' || CAST(COALESCE(sure_dk,0) AS TEXT) || ' minutes')
            WHERE baslangic_ts IS NULL
        """)
        c.execute("""
            UPDATE duruslar SET
              bitis_ts = datetime(baslangic_ts, '+' || CAST(COALESCE(sure_dk,0) AS TEXT) || ' minutes')
            WHERE bitis_ts IS NULL AND baslangic_ts IS NOT NULL
        """)
    except Exception as e:
        print(f'[MIGRATION] duruslar zaman damgasi doldurma hata: {e}')

    try:
        c.execute("""
            UPDATE uretim_kayitlari
               SET baslangic_ts = COALESCE(sayac_baslangic_ts, created_at)
             WHERE baslangic_ts IS NULL
        """)
        c.execute("""
            UPDATE uretim_kayitlari
               SET bitis_ts = tamamlandi_ts
             WHERE bitis_ts IS NULL AND tamamlandi_ts IS NOT NULL
        """)
        # KAPANMIŞ vardiyanın kayıtları vardiya bitişinde kapanır — app.vardiya_kapat
        # bundan sonra bunu kendisi yapıyor, burası GEÇMİŞE aynı kuralı uygular.
        # Yapılmazsa eski kayıtların hepsi 'hâlâ üretimde' görünür ve çizelgede
        # kesikli (açık) bar olarak günün sonuna kadar uzarlar.
        # AÇIK vardiyalar DIŞARIDA: onların kayıtları gerçekten sürüyor.
        c.execute("""
            UPDATE uretim_kayitlari SET bitis_ts = (
                SELECT datetime(v.tarih || ' ' || substr(v.bitis_saati,1,5) || ':00',
                                CASE WHEN substr(v.bitis_saati,1,5) < substr(v.baslangic_saati,1,5)
                                     THEN '+1 day' ELSE '+0 day' END)
                FROM vardiyalar v WHERE v.id = uretim_kayitlari.vardiya_id
            )
            WHERE bitis_ts IS NULL AND vardiya_id IN (
                SELECT id FROM vardiyalar
                 WHERE durum = 'kapali' AND COALESCE(bitis_saati,'') <> ''
                   AND length(bitis_saati) >= 4 AND length(COALESCE(baslangic_saati,'')) >= 4)
        """)
    except Exception as e:
        print(f'[MIGRATION] uretim zaman damgasi doldurma hata: {e}')

    # istasyon kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN istasyon INTEGER DEFAULT 0")
    except Exception:
        pass  # Kolon zaten var

    # launch_adet kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN launch_adet INTEGER DEFAULT 0")
    except Exception:
        pass  # Kolon zaten var

    # tamamlandi kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN tamamlandi INTEGER DEFAULT 0")
    except Exception:
        pass  # Kolon zaten var

    # ── PAKET (MONTAJ) ADEDİ (kullanıcı 2026-08-20) ─────────────────────────
    # TK1'de tel ürünleri 10'arlı montajlanıyor: operatör bir kez butona basıyor
    # ama sepete 10 adet giriyor. bukum_operasyon'un TERSİ — o BÖLER (N sinyal =
    # 1 parça), bu ÇARPAR (1 sinyal = N parça). AYRI KOLON bilinçli: aynı kolona
    # iki zıt anlam yüklemek ileride mutlaka yanlış bölmeye/çarpmaya yol açar.
    #   uretim_kayitlari.paket_adedi → O KAYIT için kullanılan çarpan
    #   referans_listesi.paket_adedi → referansın HATIRLANAN varsayılanı
    # ── AS400 DEPO KODLARI (kullanıcı 2026-08-25) ───────────────────────────
    # TK1 plastik enjeksiyonda HER ÜRÜNÜN deposu farklı: AS400 'MOVIMENTI DI
    # MAGAZZINO' ekranındaki Warehouse cd ve Counterpart War.cd ürün bazında
    # değişiyor. TK2'de ikisi de sabit 01D olduğu için cfi_gir.js'e gömülüydü.
    # Artık referans bazında tanımlanır; boşsa o referansa TEYİT VERİLMEZ
    # (kullanıcı kararı — yanlış depoya stok yazmak geç teyitten pahalı).
    for _sql in (
        "ALTER TABLE referans_listesi ADD COLUMN depo_kodu TEXT DEFAULT ''",
        "ALTER TABLE referans_listesi ADD COLUMN karsi_depo_kodu TEXT DEFAULT ''",
    ):
        try:
            c.execute(_sql)
        except Exception:
            pass

    # VARSAYILAN 01 / 01 (kullanıcı 2026-08-25: "default olarak iki depoyu da 01
    # ve 01 olarak tanımlayalım, ben değişecek kısımları değiştiririm").
    # YALNIZ TK1 PLASTİK ve YALNIZ BOŞ olanlar: dolu bir kod ASLA ezilmez.
    # Idempotent — her açılışta çalışır, yalnız yeni/boş satırlara dokunur.
    # NOT: bu, "depo kodu boşsa teyit verme" frenini zayıflatır (artık boş
    # kalmıyor). Kullanıcı bunu bilerek istedi; fren yerinde duruyor ve biri
    # alanı KASITLI temizlerse yine devreye girer.
    try:
        c.execute("UPDATE referans_listesi SET depo_kodu='01' "
                  "WHERE COALESCE(lokasyon,'TK2')='TK1' AND COALESCE(bolum,'kaynak')='plastik' "
                  "  AND COALESCE(depo_kodu,'')=''")
        c.execute("UPDATE referans_listesi SET karsi_depo_kodu='01' "
                  "WHERE COALESCE(lokasyon,'TK2')='TK1' AND COALESCE(bolum,'kaynak')='plastik' "
                  "  AND COALESCE(karsi_depo_kodu,'')=''")
    except Exception as e:
        print(f'[MIGRATION] TK1 plastik depo varsayilani hata: {e}')

    for _sql in (
        "ALTER TABLE uretim_kayitlari ADD COLUMN paket_adedi INTEGER DEFAULT 1",
        "ALTER TABLE referans_listesi ADD COLUMN paket_adedi INTEGER DEFAULT 1",
        # KALIP GOZ SAYISI (metal enjeksiyon, 2026-09-14): 1 baski = N parca.
        # Sayac carpani olarak uretim_kayitlari.paket_adedi'ne kopyalanir.
        "ALTER TABLE referans_listesi ADD COLUMN kalip_goz INTEGER DEFAULT 1",
    ):
        try:
            c.execute(_sql)
        except Exception:
            pass  # Kolon zaten var
    for _t in ('uretim_kayitlari', 'referans_listesi'):
        try:
            c.execute(f"UPDATE {_t} SET paket_adedi=1 "
                      f"WHERE paket_adedi IS NULL OR paket_adedi < 1")
        except Exception:
            pass

    # ── EOQ (kullanıcı 2026-08-19) ──────────────────────────────────────────
    # AS400'de (07/10/01 SITUAZIONE ARTICOLO) her ürün için tanımlı sipariş
    # miktarı. Kullanıcı: "kaynak referanslarında tanımlı EOQ'lar eski, hepsini
    # bir arada görüp güncellememiz gerek." Değer AS400'den okunur (eoq_kaynak
    # 'as400') ya da panelden elle girilir ('elle'); eoq_tarih son okuma anıdır
    # → hangi referansın bilgisi bayat, listede görünür.
    for _sql in (
        "ALTER TABLE referans_listesi ADD COLUMN eoq INTEGER",
        "ALTER TABLE referans_listesi ADD COLUMN eoq_tarih TEXT",
        "ALTER TABLE referans_listesi ADD COLUMN eoq_kaynak TEXT",
    ):
        try:
            c.execute(_sql)
        except Exception:
            pass  # Kolon zaten var

    # tamamlandi_ts (2026-08-18): operatör satırı "tamamlandı" işaretlediği AN.
    # ERKEN TEYİT bunu kullanır — işaretten N dakika sonra o referansın teyidi
    # otomatik gönderilir (kullanıcı: "bitirip başka referansa geçince 5 dk sonra").
    # Gecikme bilerek var: operatör adedi düzeltirse ya da işareti geri alırsa
    # gönderim daha yapılmamış olur. İşaret KALDIRILINCA NULL'a döner.
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN tamamlandi_ts TEXT")
    except Exception:
        pass  # Kolon zaten var

    # aciklama kolonu — operatör üretim kaydında not bırakabilir
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN aciklama TEXT DEFAULT ''")
    except Exception:
        pass  # Kolon zaten var

    # Sayaç entegrasyonu (2026-06): operatör yeni referans kaydı açınca sensör
    # sayacı o andan sıfırlanır. sayac_baslangic_ts = referansın üretime başlama
    # anı (pulse filtresi bu ts'den sonrasını sayar). sayac_otomatik=1 iken ok_adet
    # sensörden otomatik beslenir; operatör elle düzeltince 0 olur (donar).
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN sayac_baslangic_ts TEXT")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN sayac_otomatik INTEGER DEFAULT 0")
    except Exception:
        pass

    # ── SAYAÇ DEVİR ADEDİ (kullanıcı 2026-08-24) ────────────────────────────
    # Operatör bir referansı "tamamlandı" işaretleyip başka referansa geçiyor
    # (o an kayıt DONDURULUYOR: sayac_otomatik=0). Sonra o referansa GERİ DÖNÜP
    # işareti kaldırınca sayaç saymaya devam etmiyordu — çünkü kayıt donmuş
    # kalıyordu ve tekrar açmak onu çözmüyordu.
    #
    # Sayaç modeli ok_adet'i HER SENKRONDA baştan hesaplar (sayac_baslangic_ts'ten
    # şimdiye kadarki pulse). Bu yüzden "kaldığı yerden devam" için sadece
    # yeniden aktifleştirmek YETMEZ: yeni pencere sıfırdan sayar ve önceki adet
    # SİLİNİRDİ. sayac_devir_adet o ana kadar birikmiş adedi taşır:
    #     ok_adet = sayac_devir_adet + (yeni pencerede sayılan)
    # Devir PARÇA cinsindendir (bölen/çarpan UYGULANDIKTAN sonra eklenir).
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN sayac_devir_adet INTEGER DEFAULT 0")
    except Exception:
        pass

    # Test cihazı sayaç kaynağı (2026-06): operatör harici test cihazı (Cofle/wicow) ile
    # çalışıyorsa bu kolon o cihazın id'sini tutar. Dolu ise sayaç ESP32 pulse yerine
    # test_sonuclari'ndaki başarılı testlerden beslenir (bkz. cofle_test.py).
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN test_cihaz_id INTEGER")
    except Exception:
        pass

    # BÜKÜM OPERASYON SAYISI (2026-07-29) — Pres Abkant'a özel sayaç bölücüsü.
    # Bükümde bir parçaya SIRAYLA tüm büküm operasyonları uygulanır, sonra sıradaki
    # parçaya geçilir. Yani 3 operasyonlu bir referansta abkant 3 kez sinyal üretir
    # ama ortaya 1 parça çıkar → üretim teyidi 3. sinyaldir (ok_adet = pulse // 3).
    #
    # İKİ YERDE tutulur ve bu BİLİNÇLİDİR:
    #   referans_listesi.bukum_operasyon → referansın HATIRLANAN varsayılanı; Excel'e
    #     yazılır, sonraki üretimlerde operatöre hazır gelir, operatör değiştirebilir.
    #   uretim_kayitlari.bukum_operasyon → O KAYIT için fiilen kullanılan değer.
    #     Referansın varsayılanı sonradan değişirse geçmiş kayıtların adedi
    #     retroaktif olarak kaymasın diye kayda kopyalanır.
    # Varsayılan 1 = bölme yok = mevcut davranış (tüm eski kayıtlar/bölümler etkilenmez).
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN bukum_operasyon INTEGER DEFAULT 1")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN bukum_operasyon INTEGER DEFAULT 1")
    except Exception:
        pass
    # NULL'ları 1'e çek (ALTER ile eklenen kolon eski satırlarda NULL kalabilir;
    # bölme işlemi NULL görürse sayım çöker).
    for _t in ('uretim_kayitlari', 'referans_listesi'):
        try:
            c.execute(f"UPDATE {_t} SET bukum_operasyon=1 "
                      f"WHERE bukum_operasyon IS NULL OR bukum_operasyon < 1")
        except Exception:
            pass

    # bolum kolonu - vardiyalar tablosu (montaj/metal enjeksiyon desteği)
    try:
        c.execute("ALTER TABLE vardiyalar ADD COLUMN bolum TEXT DEFAULT 'kaynak'")
    except Exception:
        pass  # Kolon zaten var

    # bolum kolonu - referans_listesi tablosu
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN bolum TEXT DEFAULT 'kaynak'")
    except Exception:
        pass  # Kolon zaten var

    # bolum kolonu - operatorler tablosu
    try:
        c.execute("ALTER TABLE operatorler ADD COLUMN bolum TEXT DEFAULT 'kaynak'")
    except Exception:
        pass  # Kolon zaten var

    # Migration: 'metal_enjeksiyon' -> 'metal' (bölüm değerlerini standartlaştır)
    for tbl in ('vardiyalar', 'referans_listesi', 'operatorler'):
        try:
            c.execute(f"UPDATE {tbl} SET bolum='metal' WHERE bolum='metal_enjeksiyon'")
        except Exception:
            pass

    # bolum kolonu - referans_takip tablosu (Iş Yönetimi her bölüm için ayrı çalışsın)
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN bolum TEXT DEFAULT 'kaynak'")
    except Exception:
        pass  # Kolon zaten var

    # Legacy data: robot_no='MONTAJ' kayıtları montaj, robot_no='ME' kayıtları metal,
    # diğerleri (ABB*) kaynak. Sadece bolum alanı boşsa/NULL ise yansıt.
    try:
        c.execute("UPDATE referans_takip SET bolum='montaj' WHERE robot_no='MONTAJ' AND (bolum IS NULL OR bolum='' OR bolum='kaynak')")
        c.execute("UPDATE referans_takip SET bolum='metal' WHERE robot_no='ME' AND (bolum IS NULL OR bolum='' OR bolum='kaynak')")
    except Exception:
        pass

    # ── lokasyon kolonu (TK1/TK2 çok-tesis desteği) ──────────────────
    # Mevcut tüm veri default 'TK2' (mevcut fabrika). TK1 (yan tesis) verileri
    # lokasyon='TK1' ile eklenir. bolum paterninin aynısı; lokasyonsuz sorgu = TK2.
    # NOT: andon_robot_ayarlari'nın lokasyon ALTER'ı CREATE'inden SONRA (aşağıda).
    # sayac_olaylari/cihaz_kayitlari ATLANDI — sensör verisi pilot/pilot.db'de tutulur,
    # bu tablolar ana DB'de pratikte kullanılmıyor; lokasyon eşlemesi robot_no ile yapılır.
    for tbl in ('vardiyalar', 'referans_listesi', 'operatorler', 'referans_takip'):
        try:
            c.execute(f"ALTER TABLE {tbl} ADD COLUMN lokasyon TEXT DEFAULT 'TK2'")
        except Exception:
            pass  # Kolon zaten var
    # NOT: uniqueness artık _migrate_composite_unique + _migrate_bolum_composite_unique ile
    # operatorler=UNIQUE(ad, bolum, lokasyon), referans_listesi=UNIQUE(referans_kodu, bolum,
    # lokasyon) olarak rebuild edilir (aynı kişi/kod birden çok bölümde var olabilir).

    # oncelik kolonu — Montaj iş emirlerinde sıralama için (1, 2, 3 ...)
    # NULL = öncelik belirtilmemiş. Sadece montaj için anlamlı, diğer bölümler ignore eder.
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN oncelik INTEGER")
    except Exception:
        pass

    # tamir_adet kolonu yoksa ekle (mevcut DB icin migration)
    try:
        c.execute("ALTER TABLE uretim_kayitlari ADD COLUMN tamir_adet INTEGER DEFAULT 0")
    except Exception:
        pass  # Kolon zaten var


    # Referans listesi
    c.execute('''
        CREATE TABLE IF NOT EXISTS referans_listesi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT UNIQUE NOT NULL,
            aciklama TEXT DEFAULT '',
            hedef_cycle_time_sn REAL DEFAULT 0
        )
    ''')

    # Operatorler tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS operatorler (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ad TEXT UNIQUE NOT NULL,
            pin TEXT DEFAULT '0000'
        )
    ''')
    # Migration: mevcut DB'lerde pin kolonu yoksa ekle (default '0000')
    try:
        c.execute("ALTER TABLE operatorler ADD COLUMN pin TEXT DEFAULT '0000'")
    except Exception:
        pass

    # ── ARIZA BILDIRIMLERI (amir onayli akis — Gokhan Kucuk onerisi 2026-09-04) ──
    # Operator MES'te ariza bildirir; talep once uretim amirine duser, amir
    # sizgecten gecirip bakim sistemine gonderir ya da gerekcesiyle reddeder.
    # REDDEDILENLER DE BURADA KALIR: bakim programina hic dusmeyen bu kayitlar
    # operator egitim ihtiyacini gosteren veridir (Gokhan Bey'in istegi).
    c.execute('''
        CREATE TABLE IF NOT EXISTS ariza_bildirimleri (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            olusturma_ts TEXT NOT NULL,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT,
            makine TEXT NOT NULL,              -- Forge makine adi (bakim kodu eslemeyle bulunur)
            vardiya_id INTEGER,
            durus_id INTEGER,                  -- varsa duruş kaydi (external_id + baslangic icin)
            baslangic_ts TEXT,                 -- ariza baslangici
            operator_adi TEXT NOT NULL,
            aciklama TEXT NOT NULL,
            oncelik TEXT NOT NULL DEFAULT 'yuksek',   -- acil|yuksek|normal|dusuk
            durum TEXT NOT NULL DEFAULT 'bekliyor',   -- bekliyor|gonderildi|reddedildi
            amir TEXT,                         -- karari veren panel kullanicisi
            karar_ts TEXT,
            karar_notu TEXT,                   -- red sebebi / amir notu
            gonderim_yolu TEXT,                -- amir|acil (zaman_asimi 2026-09-18'de KALDIRILDI)
            bakim_talep_no TEXT,               -- bakim sisteminden donerse
            bakim_durum TEXT,                  -- ikinci faz: durum sorgulamasi
            bakim_durum_ts TEXT
        )
    ''')
    # AMİR HATIRLATMASI (kullanıcı 2026-09-18): süre aşımında bildirim artık bakıma
    # OTOMATİK GİTMEZ, amire hatırlatma push'u atılır. Damga olmadan 5 dakikada bir
    # çalışan iş her turda push atar ve amirleri bunaltırdı.
    # TEKNIK BIRIM (kullanici 2026-09-23): ariza her zaman bir MAKINEDE olmuyor
    # (bina elektrigi, hava hatti, teknik birim). Operator bakim uygulamasindaki
    # birimi secerse adi buraya yazilir; makine kodu bos kalir, atamayi amir yapar.
    for _kolon, _tip in (('hatirlatma_ts', 'TEXT'), ('hatirlatma_sayisi', 'INTEGER DEFAULT 0'),
                         ('bakim_birim', 'TEXT')):
        try:
            c.execute(f'ALTER TABLE ariza_bildirimleri ADD COLUMN {_kolon} {_tip}')
        except Exception:
            pass          # kolon zaten var

    for _sql in ("CREATE INDEX IF NOT EXISTS ix_ariza_durum ON ariza_bildirimleri(durum, lokasyon)",
                 "CREATE INDEX IF NOT EXISTS ix_ariza_ts ON ariza_bildirimleri(olusturma_ts)"):
        try:
            c.execute(_sql)
        except Exception:
            pass

    # ── BAKIM MAKINE KATALOGU (2026-09-07) ──────────────────────────────────
    # Bakim sistemindeki makinelerin yerel kopyasi: amir ve operator secim
    # listelerini bundan doldurur. API anahtari gelince periyodik tazelenir;
    # o zamana kadar elle alinan anlik goruntuyle calisir.
    c.execute('''
        CREATE TABLE IF NOT EXISTS bakim_makineleri (
            kod TEXT PRIMARY KEY,
            ad TEXT NOT NULL,
            birim TEXT,
            yol TEXT,
            durum TEXT DEFAULT 'aktif',
            lokasyon TEXT,                 -- yol'dan cikarilir (TK1/TK2)
            guncelleme_ts TEXT
        )
    ''')

    # ── FORGE MAKINESI -> BAKIM KODU KALICI ESLESME (2026-09-07) ────────────
    # Kullanici: "amir makine atamasini yapar, sonrasinda KALICI olarak o atama
    # tanimlanir ve operator ekraninda o makine icin tekrar kayit acilirken
    # tanimlanan makineyi gorur." Yani eslesme kullanildikca ogrenilir; config
    # dosyasi yalnizca baslangic tohumudur.
    c.execute('''
        CREATE TABLE IF NOT EXISTS bakim_makine_eslesme (
            forge_makine TEXT NOT NULL,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bakim_kodu TEXT NOT NULL,
            tanimlayan TEXT,
            tanim_ts TEXT,
            PRIMARY KEY (forge_makine, lokasyon)
        )
    ''')
    # 2026-12-16 (kullanıcı): "iveco masasını kaldır. öyle bir hat yok." — panelde bayat
    # kalan Iveco → TKMM01 satırı (Son Montaj 4'ün kartını paylaşıyordu). Iveco artık
    # app.KALDIRILAN_MAKINELER'de → panelde görünmez, elle kaldırılamazdı. Tekrar zararsız.
    # Aynı gün: kaldırılan 'Manuel Spiral Kesme' (tel_proses.TEL_GIZLI_HATLAR) → TKMK01 satırı da;
    # TKMK01'e yalnız 'Manuel Kesim' bağlı kalır.
    c.execute("DELETE FROM bakim_makine_eslesme WHERE lokasyon='TK1' "
              "AND lower(forge_makine) IN ('iveco', 'manuel spiral kesme')")

    # ── OTONOM BAKIM (Halil Bilgin v1.9.3/v1.9.4, 2026-10-19) ──────────────
    # Vardiya sonunda bakima giden uretim ozeti: anahtar bakim tarafinda da
    # makine + tarih + vardiya (yeniden gonderim GUNCELLER). Son yanittaki
    # form_bekleniyor / son burada tutulur: push tekrari ve kapanis kontrolu
    # bakimi her seferinde sorgulamadan okuyabilsin.
    c.execute('''
        CREATE TABLE IF NOT EXISTS otonom_uretim (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bakim_kodu TEXT NOT NULL,
            tarih TEXT NOT NULL,
            vardiya_no INTEGER NOT NULL DEFAULT 1,
            lokasyon TEXT,
            forge_makine TEXT,
            operatorler TEXT,              -- JSON: push alicilari (operator_adi)
            govde TEXT,                    -- gonderilen son ozet (JSON)
            durum TEXT,                    -- ok | hata
            http_kod INTEGER,
            hata TEXT,
            otonom INTEGER,
            form_bekleniyor INTEGER,
            son_dolu INTEGER,
            son_saat TEXT,
            kapanis INTEGER DEFAULT 0,     -- 1: vardiya kapandiktan sonra gonderildi
            gonderim_ts TEXT,
            deneme INTEGER DEFAULT 0,
            son_push_ts TEXT,
            push_sayisi INTEGER DEFAULT 0,
            UNIQUE (bakim_kodu, tarih, vardiya_no)
        )
    ''')
    # Form doldurulmadan vardiya kapatildiysa operatorun gerekcesi (kapanis
    # kipi 'gerekce'). Halil: "atlama varsa gerekce Forge'da saklanir."
    c.execute('''
        CREATE TABLE IF NOT EXISTS otonom_atlama (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            vardiya_id INTEGER,
            bakim_kodu TEXT,
            tarih TEXT,
            operator_adi TEXT,
            gerekce TEXT
        )
    ''')

    # Operator dogrudan bir BAKIM makinesi sectiyse kodu kayitta durur
    # (hidrolik pres hatti: bizim adlarimiz bakimdakiyle ortusmuyor).
    try:
        c.execute("ALTER TABLE ariza_bildirimleri ADD COLUMN bakim_kodu TEXT")
    except Exception:
        pass

    # Bakim tarafindaki 'beklemede' durumunun sebebi (malzeme|servis|bilgi) —
    # durum sorgulama ucundan (v0.9.8) gelir, operatore "Beklemede (malzeme)"
    # diye gosterilir.
    try:
        c.execute("ALTER TABLE ariza_bildirimleri ADD COLUMN bakim_bekleme_sebebi TEXT")
    except Exception:
        pass

    # Amir duzeltmesi izi (2026-09-07): operator yanlis makine secebilir ya da
    # aciklamayi eksik yazabilir; amir duzeltir. OPERATORUN ILK METNI KAYBOLMAZ
    # (orijinal_aciklama) — egitim ihtiyacini gosteren veri odur.
    for _kol, _tip in (('orijinal_aciklama', 'TEXT'), ('orijinal_makine', 'TEXT'),
                       ('duzenleyen', 'TEXT'), ('duzenleme_ts', 'TEXT')):
        try:
            c.execute(f"ALTER TABLE ariza_bildirimleri ADD COLUMN {_kol} {_tip}")
        except Exception:
            pass

    # Migration (2026-09-04, bakim sistemi entegrasyonu): sicil_no — bakim
    # tarafinda hesap anahtari olarak DEGISMEYEN kimlik. Ad-soyad degisse de
    # (evlilik, duzeltme) bakim hesabi ayni kalir. Bos birakilabilir; bossa
    # handoff ad-soyaddan uretilmis slug kullanir (bkz. app._bakim_kullanici).
    try:
        c.execute("ALTER TABLE operatorler ADD COLUMN sicil_no TEXT")
    except Exception:
        pass

    # Migration (2026-10-26, Aspanda): yemek molası grubu ('1' = 12:00–12:30, '2' = 12:30–13:00 —
    # saatler kurulum profilinde, kurulum.molalar). Boş = 1. grup. Kişi başı (tüm bölüm satırları).
    try:
        c.execute("ALTER TABLE operatorler ADD COLUMN yemek_grubu TEXT")
    except Exception:
        pass

    # Varsayilan referanslar
    referanslar = [
        ('REF-001', 'On Panel', 45),
        ('REF-002', 'Arka Panel', 38),
        ('REF-003', 'Yan Kapak', 52),
        ('REF-004', 'Taban Plakasi', 60),
        ('REF-005', 'Ust Kapak', 41),
    ]
    if _cofle:
        c.executemany(
            'INSERT OR IGNORE INTO referans_listesi (referans_kodu, aciklama, hedef_cycle_time_sn) VALUES (?,?,?)',
            referanslar
        )

    # Fikstür Adresleri Tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS fikstur_adresleri (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT UNIQUE NOT NULL,
            raf_adresi TEXT DEFAULT '',
            notlar TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # Referans Robot Uyumu Tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS referans_robot_uyumu (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT NOT NULL,
            robot_no TEXT NOT NULL,
            istasyon INTEGER NOT NULL,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # Robot Programlari Tablosu (coklu kayit destekli - UNIQUE kaldirildi)
    c.execute('''
        CREATE TABLE IF NOT EXISTS robot_programlari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            robot_no TEXT NOT NULL,
            istasyon INTEGER NOT NULL,
            referans_kodu TEXT DEFAULT '',
            guncelleyen TEXT DEFAULT '',
            guncelleme_tarihi TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # Eski UNIQUE kısıtlı tabloyu kontrol et ve gerekirse migrate et
    try:
        # Tablodaki indeksleri kontrol et
        c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='robot_programlari'")
        row = c.fetchone()
        if row and 'UNIQUE' in (row[0] or ''):
            # Eski tabloyu yedekle
            c.execute("ALTER TABLE robot_programlari RENAME TO robot_programlari_eski")
            # Yeni tabloyu oluştur (UNIQUE yok)
            c.execute('''
                CREATE TABLE robot_programlari (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    robot_no TEXT NOT NULL,
                    istasyon INTEGER NOT NULL,
                    referans_kodu TEXT DEFAULT '',
                    guncelleyen TEXT DEFAULT '',
                    guncelleme_tarihi TEXT DEFAULT (datetime('now', 'localtime'))
                )
            ''')
            # Eski verilerden sadece dolu/anlamli olanlari tası
            c.execute('''
                INSERT INTO robot_programlari (robot_no, istasyon, referans_kodu, guncelleyen, guncelleme_tarihi)
                SELECT robot_no, istasyon, referans_kodu, guncelleyen, guncelleme_tarihi
                FROM robot_programlari_eski
                WHERE referans_kodu != ''
            ''')
    except Exception as e:
        pass  # Tablo zaten yeni formatta

    # Robot İş Atamaları Tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS robot_is_atamalari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            robot_no TEXT NOT NULL,
            istasyon INTEGER NOT NULL DEFAULT 0,
            referans_kodu TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            atayan TEXT DEFAULT '',
            atama_tarihi TEXT DEFAULT (datetime('now', 'localtime')),
            durum TEXT DEFAULT 'bekliyor'
        )
    ''')

    # Referans Takip (Launch / İş Emri) Tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS referans_takip (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT NOT NULL,
            hedef_adet INTEGER NOT NULL DEFAULT 0,
            aciklama TEXT DEFAULT '',
            durum TEXT NOT NULL DEFAULT 'launch_alinacak',
            olusturan TEXT DEFAULT '',
            robot_no TEXT DEFAULT '',
            istasyon INTEGER DEFAULT 0,
            olusturma_tarihi TEXT DEFAULT (datetime('now', 'localtime')),
            guncelleme_tarihi TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    # Migration: mevcut DB'ye robot_no ve istasyon kolonları
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN robot_no TEXT DEFAULT ''")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN istasyon INTEGER DEFAULT 0")
    except Exception:
        pass
    # Migration: durum='uretimde'ye gectigi an — pilot sayac sifirlama referansi
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN uretime_baslama_ts TEXT")
    except Exception:
        pass
    # Migration (2026-07-16): depo notu — depocu kit hazirlarken durumu (eksik parca vb.)
    # yazar. aciklama'dan AYRI: aciklama = planlayicinin is tanimi; depo_notu = deponun notu.
    try:
        c.execute("ALTER TABLE referans_takip ADD COLUMN depo_notu TEXT DEFAULT ''")
    except Exception:
        pass

    # Andon Robot Ayarları Tablosu — bolum kolonu PRIMARY KEY'in parçası
    # (M1 hat'i hem montaj'da hem kaynak'ta görünmesin)
    c.execute('''
        CREATE TABLE IF NOT EXISTS andon_robot_ayarlari (
            robot_no TEXT NOT NULL,
            bolum TEXT NOT NULL DEFAULT 'kaynak',
            goster INTEGER NOT NULL DEFAULT 1,
            sira INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (robot_no, bolum)
        )
    ''')
    # Migration (2026-05-22): eski PK robot_no idi, yeni (robot_no, bolum) — bolum kolonu eklendi
    try:
        cols = [r[1] for r in c.execute("PRAGMA table_info(andon_robot_ayarlari)").fetchall()]
        if 'bolum' not in cols:
            c.execute("ALTER TABLE andon_robot_ayarlari ADD COLUMN bolum TEXT NOT NULL DEFAULT 'kaynak'")
    except Exception:
        pass
    # lokasyon kolonu — TK1/TK2 ayrımı. PK (robot_no, bolum) DEĞİŞMEZ (TK1 hat adları
    # M1-M12 ile çakışmaz); lokasyon sadece andon/dashboard filtresi içindir.
    try:
        c.execute("ALTER TABLE andon_robot_ayarlari ADD COLUMN lokasyon TEXT DEFAULT 'TK2'")
    except Exception:
        pass

    # Genel Ayarlar Tablosu
    c.execute('''
        CREATE TABLE IF NOT EXISTS genel_ayarlar (
            anahtar TEXT PRIMARY KEY,
            deger TEXT
        )
    ''')
    # Varsayılan ayarları ekle
    c.execute("INSERT OR IGNORE INTO genel_ayarlar (anahtar, deger) VALUES ('andon_font_size', '0.57')")

    if _cofle:
        # Varsayılan robot satırlarını ekle (mevcut değilse) — 3 bölüm için
        # KAYNAK: ABB1..ABB9 (ABB9 default gizli)
        # 2026-08-21: 'Punta Kaynak' eklendi (tek istasyonlu, sayaç modülü yok).
        # SONA eklenir — sıra numaraları andon dizilişidir, araya girmek mevcut
        # robotların yerini kaydırırdı.
        for i, rno in enumerate(['ABB1','ABB2','ABB3','ABB4','ABB5','ABB6','ABB7','ABB8','ABB9',
                                 'Punta Kaynak']):
            goster = 0 if rno == 'ABB9' else 1
            c.execute(
                'INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira) VALUES (?, ?, ?, ?)',
                (rno, 'kaynak', goster, i)
            )
        # MONTAJ: M1..M12 (default hepsi gizli — operatör vardiya açtığında dinamik gelir)
        for i, mno in enumerate([f'M{n}' for n in range(1, 13)]):
            c.execute(
                'INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira) VALUES (?, ?, ?, ?)',
                (mno, 'montaj', 1, i)
            )
        # METAL: 300T, 400T, 550T (hepsi default görünür)
        for i, mno in enumerate(['300T','400T','550T']):
            c.execute(
                'INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira) VALUES (?, ?, ?, ?)',
                (mno, 'metal', 1, i)
            )
        # TK1 (yan tesis) hatları — montaj mantığı, lokasyon='TK1'. PK (robot_no, bolum)
        # ile TK2 montaj M1-M12'den ayrı (farklı robot_no). Hepsi default görünür.
        for i, hat in enumerate(['Pull', 'Push-Pull', 'Iveco', 'LF-LFP']):
            c.execute(
                'INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira, lokasyon) VALUES (?, ?, ?, ?, ?)',
                (hat, 'montaj', 1, i, 'TK1')
            )
        # TK1 ANDONU MASA BAZLI (2026-10-08): montaj masaları + tel Son Montaj masaları.
        # Eski hat satırları (Pull …) geçmiş vardiyalar için kalır; sıraları masaların
        # ARKASINA alınır (sira < 10 koşulu → bir kez çalışır).
        for i, hat in enumerate(['MONTAJ - 1', 'MONTAJ - 2', 'MONTAJ - 3']):
            c.execute('INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira, lokasyon) '
                      'VALUES (?, ?, 1, ?, ?)', (hat, 'montaj', i, 'TK1'))
        for i, hat in enumerate(['Son Montaj 4', 'Son Montaj 5']):
            c.execute('INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira, lokasyon) '
                      'VALUES (?, ?, 1, ?, ?)', (hat, 'tel', i, 'TK1'))
        c.execute("UPDATE andon_robot_ayarlari SET sira = sira + 10 WHERE COALESCE(lokasyon,'TK2')='TK1' "
                  "AND bolum='montaj' AND robot_no IN ('Pull','Push-Pull','Iveco','LF-LFP') AND sira < 10")
    else:
        # Markalı kurulum: andon kartları profildeki makinelerden (bölüm sırasıyla)
        for _b, _liste in ((_kur.yukle().get('makineler') or {}).items()):
            for i, _mk in enumerate(_liste or []):
                c.execute('INSERT OR IGNORE INTO andon_robot_ayarlari (robot_no, bolum, goster, sira) '
                          'VALUES (?, ?, 1, ?)', (_mk, _b, i))

    # Fikstür Raf Tablosu (KAYNAKHANE FİKSTÜR RAF LİSTESİ.ods'tan gelir)
    c.execute('''
        CREATE TABLE IF NOT EXISTS fikstur_raf (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT NOT NULL,
            raf_no TEXT NOT NULL,
            guncelleme_tarihi TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_fikstur_ref ON fikstur_raf(referans_kodu)')
    except Exception:
        pass

    # Migration (2026-05-14): Süre teyit takibi (kaynak için).
    # Kullanıcı sahada her referansın gerçek kaynak/söktak süresini ölçüp
    # 'teyit ettim' diye işaretler. Teyitsiz referanslar andonda işaretli görünür.
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN sure_teyit INTEGER DEFAULT 0")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN sure_teyit_tarihi TEXT")
    except Exception:
        pass

    # Migration (2026-08-04): TEL ÜRETİMİ proses adımları (TK1, bolum='tel').
    # Bir tel referansı sırayla birden çok HATTAN geçer: halat kesme → yarı/tam
    # otomat → kapama → son montaj. Her adım AYRI hatta, AYRI operatör tarafından
    # kaydedilir; ama "üretildi" sayılacak olan yalnız SON adımdır (yoksa aynı 100
    # adet 4 kez sayılıp raporu 400 gösterirdi).
    # Son montaj HER üründE YOKTUR (fasona verilebilir ya da o telin prosesi
    # olmayabilir) → son adım referansa göre değişir ve TANIMDAN okunur.
    # Biçim: adım adları virgülle, ÜRETİM SIRASINDA ('Halat Kesme,Tam Otomatik,Kapama').
    # Son adım = listenin SONUNCU elemanı. Boş/NULL = tanımsız (tel dışı referanslar).
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN tel_adimlar TEXT DEFAULT ''")
    except Exception:
        pass

    # Migration (2026-05-14): Robot kaynakta cycle_time'ı kaynak+söktak olarak ayır.
    # İki istasyon paralel çalıştığı için pair cycle = max(K1,S2)+max(K2,S1)
    # formülü kullanılabilsin diye.
    # İlk geçişte mevcut cycle_time × 0.4 = kaynak, × 0.6 = söktak (sonradan
    # kullanıcı her referansı tek tek günceller).
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN kaynak_suresi_sn REAL DEFAULT 0")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE referans_listesi ADD COLUMN soktak_suresi_sn REAL DEFAULT 0")
    except Exception:
        pass
    # Sadece KAYNAK bölümü için ve henüz değer girilmemiş referanslar için doldur
    # (mevcut çalışan değerlere dokunma — idempotent)
    try:
        c.execute('''
            UPDATE referans_listesi
            SET kaynak_suresi_sn = ROUND(hedef_cycle_time_sn * 0.4, 1),
                soktak_suresi_sn = ROUND(hedef_cycle_time_sn * 0.6, 1)
            WHERE COALESCE(bolum, 'kaynak') = 'kaynak'
              AND hedef_cycle_time_sn > 0
              AND (kaynak_suresi_sn IS NULL OR kaynak_suresi_sn = 0)
              AND (soktak_suresi_sn IS NULL OR soktak_suresi_sn = 0)
        ''')
    except Exception as e:
        print(f'[migration] kaynak/söktak split atlandı: {e}')

    # Migration (2026-05-13): Süresi tanımsız referansların doğru bölüme atanması.
    # Eski kod operatör yeni bir referans girdiğinde bolum bilgisi olmadan INSERT
    # ediyordu → default 'kaynak'a düşüyordu. Şimdi vardiyanın bölümüne göre tag-le.
    # Sadece: (hedef_cycle_time = 0/NULL VE üretim kaydı olan VE bolum='kaynak') olanları
    # yeniden değerlendir; manuel tanımlanmış (cycle_time>0) referanslara dokunma.
    try:
        # İfade indeksi (2026-12-24): alt sorgu her referans için bütün üretim tablosunu
        # tarıyordu → her açılış 13-20 sn bekliyordu. Sonuç aynı, yalnız arama hızlı.
        c.execute("CREATE INDEX IF NOT EXISTS ix_uretim_ref_norm ON uretim_kayitlari (UPPER(REPLACE(referans_kodu,' ','')))")
        c.execute('''
            UPDATE referans_listesi
            SET bolum = (
                SELECT COALESCE(v.bolum, 'kaynak')
                FROM uretim_kayitlari u
                JOIN vardiyalar v ON v.id = u.vardiya_id
                WHERE UPPER(REPLACE(u.referans_kodu,' ','')) = UPPER(REPLACE(referans_listesi.referans_kodu,' ',''))
                GROUP BY v.bolum
                ORDER BY COUNT(*) DESC
                LIMIT 1
            )
            WHERE (hedef_cycle_time_sn IS NULL OR hedef_cycle_time_sn = 0)
              AND COALESCE(bolum, 'kaynak') = 'kaynak'
              AND EXISTS (
                  SELECT 1 FROM uretim_kayitlari u
                  JOIN vardiyalar v ON v.id = u.vardiya_id
                  WHERE UPPER(REPLACE(u.referans_kodu,' ','')) = UPPER(REPLACE(referans_listesi.referans_kodu,' ',''))
                    AND COALESCE(v.bolum, 'kaynak') != 'kaynak'
              )
              -- Hedef bölümde aynı kod zaten varsa retag ETME: UNIQUE(kod, bolum, lokasyon)
              -- ile çakışır ve tek UPDATE atomik olduğundan TÜM düzeltmeler iptal olurdu.
              AND NOT EXISTS (
                  SELECT 1 FROM referans_listesi r2
                  WHERE r2.id != referans_listesi.id
                    AND UPPER(REPLACE(r2.referans_kodu,' ','')) = UPPER(REPLACE(referans_listesi.referans_kodu,' ',''))
                    AND COALESCE(r2.lokasyon,'TK2') = COALESCE(referans_listesi.lokasyon,'TK2')
                    AND COALESCE(r2.bolum,'kaynak') = (
                        SELECT COALESCE(v.bolum, 'kaynak')
                        FROM uretim_kayitlari u
                        JOIN vardiyalar v ON v.id = u.vardiya_id
                        WHERE UPPER(REPLACE(u.referans_kodu,' ','')) = UPPER(REPLACE(referans_listesi.referans_kodu,' ',''))
                        GROUP BY v.bolum
                        ORDER BY COUNT(*) DESC
                        LIMIT 1
                    )
              )
        ''')
    except Exception as e:
        print(f'[migration] tanımsız referans bölüm düzeltmesi atlandı: {e}')

    # Migration (2026-05-13): Vardiya 'robotla_calisiyor' bayrağı
    # Metal enjeksiyonda makine + robot tam otomasyon modunda çalışabilir;
    # operatör vardiya sırasında bu modu açıp kapayabilir.
    try:
        c.execute("ALTER TABLE vardiyalar ADD COLUMN robotla_calisiyor INTEGER DEFAULT 0")
    except Exception:
        pass

    # Migration (2026-06-11): Otomatik mola takip bitmask'ı.
    # Çay 09:00(1)/13:00(2)/15:00(4) 10dk + Yemek 11:00(8) 30dk planlı duruş olarak
    # bir kez otomatik işlenir (aynı türden tek kayıtta birikir); hangi molanın
    # işlendiği bit bit burada tutulur (operatör kaydı silse de tekrar eklenmez).
    try:
        c.execute("ALTER TABLE vardiyalar ADD COLUMN cay_molasi_bayrak INTEGER DEFAULT 0")
    except Exception:
        pass

    # Migration (2026-06-12): Web Push abonelikleri — operatör telefonuna bildirim.
    # Operatör mobilde PIN ile giriş yapınca tarayıcı push aboneliği buraya yazılır;
    # launch/referans eklendiğinde ilgili operatörlerin cihazlarına bildirim gönderilir.
    c.execute('''
        CREATE TABLE IF NOT EXISTS push_abonelikler (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            operator_adi TEXT NOT NULL,
            endpoint TEXT NOT NULL UNIQUE,
            p256dh TEXT NOT NULL,
            auth TEXT NOT NULL,
            olusturma TEXT DEFAULT (datetime('now','localtime'))
        )
    ''')

    # Migration (2026-05-13): Metal enjeksiyondaki "500T" makinesinin gerçek adı "550T"
    # Tüm robot_no=='500T' kayıtları güncellenir. Tek seferlik, idempotent (ikinci çalıştırmada hiçbir şey yapmaz).
    try:
        for tablo in ('vardiyalar', 'referans_takip', 'andon_robot_ayarlari',
                      'sayac_olaylari', 'cihaz_kayitlari', 'robot_programlari'):
            try:
                c.execute(f"UPDATE {tablo} SET robot_no='550T' WHERE robot_no='500T'")
            except Exception:
                pass  # Tablo yoksa veya kolonsuzsa sessizce geç
    except Exception:
        pass

    # ─────────────────────────────────────────────────────────────
    # SAYAÇ OLAYLARI (ESP32 / PLC / sahadan gelen üretim pulse'ları)
    # Her pulse bir satır — vardiya_id ile ilişkilendirilir.
    # idempotency_key cihazın kendisinden gelir (device_id + sayac_no);
    # ağ titremesinde tekrar gelse bile UNIQUE constraint çift sayım önler.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS sayac_olaylari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT DEFAULT (datetime('now', 'localtime')),
            bolum TEXT NOT NULL DEFAULT 'kaynak',
            robot_no TEXT NOT NULL,
            istasyon INTEGER NOT NULL DEFAULT 0,
            cihaz_id TEXT DEFAULT '',
            kaynak_tip TEXT DEFAULT 'robot_io',
            idempotency_key TEXT NOT NULL,
            vardiya_id INTEGER,
            FOREIGN KEY (vardiya_id) REFERENCES vardiyalar(id) ON DELETE SET NULL
        )
    ''')
    # Idempotency: aynı key iki kere gelirse INSERT'ler reddedilir
    try:
        c.execute('CREATE UNIQUE INDEX IF NOT EXISTS idx_sayac_idempotency ON sayac_olaylari(idempotency_key)')
    except Exception:
        pass
    # Hızlı sorgular için ek indexler (canlı counter — vardiya bazlı)
    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_sayac_vardiya ON sayac_olaylari(vardiya_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_sayac_robot ON sayac_olaylari(bolum, robot_no, istasyon, ts)')
    except Exception:
        pass

    # ─────────────────────────────────────────────────────────────
    # CİHAZ KAYITLARI (ESP32 heartbeat — son görülme + sağlık)
    # Andon'da "ABB1 sinyal yok 12 dk" uyarısı için kullanılır.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS cihaz_kayitlari (
            cihaz_id TEXT PRIMARY KEY,
            bolum TEXT DEFAULT '',
            robot_no TEXT DEFAULT '',
            firmware_ver TEXT DEFAULT '',
            ip_adresi TEXT DEFAULT '',
            mac_adresi TEXT DEFAULT '',
            son_heartbeat TEXT DEFAULT (datetime('now', 'localtime')),
            son_sinyal TEXT,
            toplam_sinyal INTEGER DEFAULT 0,
            buffer_kuyruk INTEGER DEFAULT 0,
            uptime_sn INTEGER DEFAULT 0,
            notlar TEXT DEFAULT ''
        )
    ''')

    # ─────────────────────────────────────────────────────────────
    # MAIL ALICILARI — günlük üretim raporu e-posta alıcı listesi
    # (dashboard'dan yönetilir; SMTP bilgileri mail_config.json'da — DB'de değil)
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS mail_alicilari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            ad TEXT DEFAULT '',
            aktif INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # ── ALICI BAŞINA TESİS SEÇİMİ (kullanıcı 2026-08-26) ──
    # "Mail gönderilecek kişilere TK1 ve TK2 kutucukları olsun, kişi bazlı
    #  hangi fabrika raporları gönderilecek onu seçebileyim."
    # Virgüllü liste ('TK1,TK2'). BOŞ = HEPSİ: eski kayıtlar ve yeni eklenen
    # alıcılar sessizce rapor almayı kesmesin — kutucuk işaretlemeyi unutmak
    # raporun hiç gitmemesinden iyidir.
    try:
        c.execute("ALTER TABLE mail_alicilari ADD COLUMN lokasyonlar TEXT DEFAULT ''")
    except Exception:
        pass

    # ── Composite UNIQUE migration (TK1/TK2 tam ayrışma) ──
    _migrate_composite_unique(c)
    # ── Bölüm-composite UNIQUE migration (çoklu bölüm: işleme/lazer/pres genişlemesi) ──
    _migrate_bolum_composite_unique(c)

    # ── Yönetici kullanıcı (Admin, PIN 9999) — her iki tesiste ──
    # Bu adla PIN girişi yapan mobilde TÜM vardiyalara erişir (app.py ADMIN_ADI).
    # INSERT OR IGNORE: PIN panelden değiştirilmişse ezilmez. Migration'dan SONRA
    # (UNIQUE(ad,lokasyon) aktifken) çalışmalı ki iki lokasyon kaydı da eklenebilsin.
    # Markalı kurulumda bilinen PIN'li Admin AÇILMAZ — kurulum_hazirla.py rastgele PIN'le açar.
    for _lok in (('TK2', 'TK1') if _cofle else ()):
        try:
            c.execute("INSERT OR IGNORE INTO operatorler (ad, bolum, pin, lokasyon) VALUES ('Admin', 'montaj', '9999', ?)", (_lok,))
        except Exception:
            pass

    # ─────────────────────────────────────────────────────────────
    # TEST SONUÇLARI (Cofle/wicow harici test cihazı entegrasyonu)
    # cofle_test.py poller'ı API'den çeker. Bir test cihazı = sayaç kaynağı:
    # başarılı test (result 'PASSED…') = 1 pulse. test_id = API'nin benzersiz id'si
    # (poller bununla dedup eder). Sayaç: referans başlangıcından beri basarili=1 say.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS test_sonuclari (
            test_id INTEGER PRIMARY KEY,
            cihaz_id INTEGER NOT NULL,
            cihaz_adi TEXT DEFAULT '',
            referans_kodu TEXT DEFAULT '',
            referans_norm TEXT DEFAULT '',
            sonuc TEXT DEFAULT '',
            basarili INTEGER DEFAULT 0,
            ts_epoch INTEGER DEFAULT 0,
            operator TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    try:
        c.execute('CREATE INDEX IF NOT EXISTS idx_test_sonuc_say ON test_sonuclari(cihaz_id, referans_norm, basarili, ts_epoch)')
    except Exception:
        pass

    # ─────────────────────────────────────────────────────────────
    # PANEL KULLANICILARI (Dashboard/yönetici paneli giriş + yetki)
    # Şifreler HASH'li saklanır (werkzeug). rol='admin' → tüm sayfalar +
    # kullanıcı yönetimi. rol='kullanici' → yalnız izinler listesindeki
    # sayfalar. izinler = JSON dizi, sayfa anahtarları (data-sayfa değerleri):
    #   ozet, bolum, kayitlar, is-yonetimi, fikstur, referanslar,
    #   operatorler, saha-cihazlari, sinyal-analizi, andon-ayarlari, raporlar
    # sifre_gecici=1 → kullanıcı ilk girişte şifresini değiştirmeye zorlanır.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS panel_kullanicilari (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kullanici_adi TEXT NOT NULL UNIQUE,
            ad_soyad TEXT DEFAULT '',
            sifre_hash TEXT NOT NULL,
            rol TEXT DEFAULT 'kullanici',
            izinler TEXT DEFAULT '[]',
            aktif INTEGER DEFAULT 1,
            sifre_gecici INTEGER DEFAULT 0,
            son_giris TEXT,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    # ─────────────────────────────────────────────────────────────
    # AS400 TEYIT GONDERIM GUNLUGU — robotun ERP'ye yazdigi her teyit.
    # Mukerrer korumasi: ayni (uretim_tarihi, launch) icin sonuc='ok' kayit
    # varsa ikinci gonderim reddedilir (zorla bayragi haric).
    # teyitli_once/sonra: gonderim oncesi/sonrasi BPROF0.Q0QTRI (bagimsiz dogrulama).
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS as400_teyit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uretim_tarihi TEXT NOT NULL,
            yil TEXT NOT NULL,
            launch_no TEXT NOT NULL,
            referans TEXT DEFAULT '',
            article TEXT DEFAULT '',
            adet REAL NOT NULL,
            bayrak TEXT DEFAULT 'A',
            sonuc TEXT NOT NULL,
            mesaj TEXT DEFAULT '',
            teyitli_once REAL,
            teyitli_sonra REAL,
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # ─────────────────────────────────────────────────────────────
    # AS400 IMPORT KAYDI (2026-09-09): COFLEFORGE.BMMAF0I üzerinden yazılan her
    # hareket (CFI/COP) yapısal olarak burada — as400_teyit_log'daki serbest
    # metin mesajdan ayrı. Amaç: İtalya IT'ye "bunlara teyit verdik, kontrol
    # eder misiniz" listesi (hareket no + MGSTE2 anahtarı + adet) ve Excel.
    # bildirildi: liste İtalya'ya gönderildi işareti (ertesi gün tekrar çıkmasın).
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS as400_import_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            uretim_tarihi TEXT DEFAULT '',
            causal TEXT NOT NULL,
            article TEXT NOT NULL,
            referans TEXT DEFAULT '',
            adet REAL NOT NULL,
            wh TEXT DEFAULT '',
            cp TEXT DEFAULT '',
            kutuphane TEXT DEFAULT '',
            hareket_no TEXT DEFAULT '',
            anahtar TEXT DEFAULT '',
            rrn INTEGER,
            durum TEXT DEFAULT '',
            sonuc TEXT NOT NULL,
            mesaj TEXT DEFAULT '',
            olusturan TEXT DEFAULT '',
            bildirildi INTEGER DEFAULT 0
        )
    ''')
    # db_kullanici (2026-09-09): satiri BMMAF0I'ye YAZAN AS400 profili (COFLEFORGE /
    # EMREDTK). Kullanici "bu teyitleri COFLEFORGE ile mi verdik?" diye sordu;
    # ekrandaki 'Utente Import' IT programidir, bizim ODBC profilimizi gostermez.
    try:
        c.execute("ALTER TABLE as400_import_log ADD COLUMN db_kullanici TEXT DEFAULT ''")
    except Exception:
        pass

    # ─────────────────────────────────────────────────────────────
    # PROJE TAKİP (kullanıcı 2026-09-15): referans bazlı proje → iş satırları
    # (parça + iş tipi: sac üretimi, büküm kalıbı, kaynak fikstürü, satın alma,
    # aparat, fikstür, kaynak, montaj). Yönetici kişi atar + talep termini girer,
    # atanan kişi üretim termini + durum girer. Termin/atama/durum değişiklikleri
    # proje_gecmis'e yazılır (termin kaymaları izlenebilsin).
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS proje (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referans_kodu TEXT NOT NULL,
            ad TEXT DEFAULT '',
            musteri TEXT DEFAULT '',
            lokasyon TEXT DEFAULT 'TK2',
            talep_termin TEXT DEFAULT '',
            durum TEXT DEFAULT 'aktif',
            notlar TEXT DEFAULT '',
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS proje_is (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proje_id INTEGER NOT NULL REFERENCES proje(id) ON DELETE CASCADE,
            parca TEXT DEFAULT '',
            tip TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            atanan_id INTEGER,
            talep_termin TEXT DEFAULT '',
            uretim_termin TEXT DEFAULT '',
            durum TEXT DEFAULT 'bekliyor',
            tamam_ts TEXT,
            notlar TEXT DEFAULT '',
            sira INTEGER DEFAULT 0,
            guncelleyen TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS proje_gecmis (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proje_id INTEGER NOT NULL,
            is_id INTEGER,
            alan TEXT NOT NULL,
            eski TEXT DEFAULT '',
            yeni TEXT DEFAULT '',
            kim TEXT DEFAULT '',
            ts TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    for _sql in ("CREATE INDEX IF NOT EXISTS idx_proje_is_proje ON proje_is(proje_id)",
                 "CREATE INDEX IF NOT EXISTS idx_proje_is_atanan ON proje_is(atanan_id)",
                 "CREATE INDEX IF NOT EXISTS idx_proje_gecmis_proje ON proje_gecmis(proje_id)"):
        c.execute(_sql)

    # PROJE v2 HİYERARŞİ (kullanıcı 2026-09-15, aynı gün): proje = ANA REFERANS;
    # altında kalemler (proje_parca): 'parca' = alt referans (130.5606 …; prosesleri
    # + takımları alt başlık), 'tel' = tel üretimi referansı, 'satin_alma' = beklenen
    # satın alma parçası (adet, tedarikçi). proje_is.parca_id NULL = ana referansın
    # kendi prosesi. proje_is.parca metni v1'den kalır (okunabilirlik), karar parca_id'de.
    c.execute("""
        CREATE TABLE IF NOT EXISTS proje_parca (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proje_id INTEGER NOT NULL REFERENCES proje(id) ON DELETE CASCADE,
            kategori TEXT NOT NULL DEFAULT 'parca',
            kod TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            adet REAL,
            tedarikci TEXT DEFAULT '',
            sira INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_proje_parca_proje ON proje_parca(proje_id)")
    try:
        c.execute("ALTER TABLE proje_is ADD COLUMN parca_id INTEGER")
    except Exception:
        pass
    # v1 → v2 GEÇİŞ: parça metni dolu ama parca_id boş satırlar kalem olur;
    # 'sac_uretim' → 'kesim_bukum' (kullanıcı: kesim/büküm tek proses).
    try:
        eski = c.execute("SELECT id, proje_id, parca, tip FROM proje_is "
                         "WHERE COALESCE(parca,'') <> '' AND parca_id IS NULL").fetchall()
        for r in eski:
            is_id, pid, kod, tip = r[0], r[1], r[2], r[3]
            kat = 'satin_alma' if tip == 'satin_alma' else 'parca'
            var = c.execute("SELECT id FROM proje_parca WHERE proje_id=? AND kategori=? AND kod=?",
                            (pid, kat, kod)).fetchone()
            if var:
                parca_id = var[0]
            else:
                c.execute("INSERT INTO proje_parca (proje_id, kategori, kod) VALUES (?,?,?)", (pid, kat, kod))
                parca_id = c.lastrowid
            c.execute("UPDATE proje_is SET parca_id=? WHERE id=?", (parca_id, is_id))
        c.execute("UPDATE proje_is SET tip='kesim_bukum' WHERE tip='sac_uretim'")
    except Exception as _e:
        print(f'[MIGRATION] proje v2 gecisi hata: {_e}')

    # PROJE NOTLARI (kullanıcı 2026-09-15 · v3): her takip satırına FARKLI KİŞİLER not
    # yazar, yazanın adı görünür. Eski tek metin alanı proje_is.notlar → ilk not olur
    # (yazan = satırı son güncelleyen) ve alan boşaltılır — tekrar çalışmada çoğalmaz.
    c.execute("""
        CREATE TABLE IF NOT EXISTS proje_not (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proje_id INTEGER NOT NULL,
            is_id INTEGER NOT NULL,
            kim_id INTEGER,
            kim TEXT DEFAULT '',
            metin TEXT NOT NULL,
            ts TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_proje_not_is ON proje_not(is_id)")
    try:
        for r in c.execute("SELECT id, proje_id, notlar, guncelleyen, updated_at FROM proje_is "
                           "WHERE TRIM(COALESCE(notlar,'')) <> ''").fetchall():
            kim = r[3] or ''
            u = c.execute("SELECT id FROM panel_kullanicilari WHERE kullanici_adi=?", (kim,)).fetchone() if kim else None
            c.execute("INSERT INTO proje_not (proje_id, is_id, kim_id, kim, metin, ts) "
                      "VALUES (?,?,?,?,?,COALESCE(?, datetime('now','localtime')))",
                      (r[1], r[0], u[0] if u else None, kim, r[2].strip(), r[4]))
            c.execute("UPDATE proje_is SET notlar='' WHERE id=?", (r[0],))
    except Exception as _e:
        print(f'[MIGRATION] proje notlari gecisi hata: {_e}')

    # ── KAPASİTE MODÜLÜ (kullanıcı 2026-09-17) ──────────────────────────────
    # "TK1 ve TK2 kapasite hesabı modülü oluşturalım. Önce bütün referansları AS400'den
    #  çekip P olan kodları ayıralım (P üretim, A fason), sonra bölümlere ayıracağız."
    # kapasite_urun      : AS400 BARTF0 anlık kopyası (P/A ayrımı burada)
    # kapasite_rota      : AS400 BSPEF1 rotası — hangi kaynakta kaç saniye
    # kapasite_urun_bolum: rotadan TÜRETİLEN (kod, bölüm, saniye) — listeleme bunu süzer
    # kapasite_kaynak    : ERP kaynağı (risorsa) → bizim bölüm eşlemesi (panelden düzenlenir)
    # Atama/süre AYRI TUTULMAZ: referans_listesi'ne yazılır, OEE ile tek tanım kalır.
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_urun (
            kod TEXT PRIMARY KEY,
            aciklama TEXT DEFAULT '',
            prov TEXT DEFAULT '',          -- P = üretim, A = satın alma/fason
            iptal INTEGER DEFAULT 0,       -- AS400 A0ARAN='A'
            tip TEXT DEFAULT '',           -- A0TART (F/S/C/M)
            urun_hatti TEXT DEFAULT '',    -- A0LNPR
            guncel INTEGER DEFAULT 1,      -- son senkronda ERP'de görüldü mü
            senk_at TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_rota (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kod TEXT NOT NULL,
            surum TEXT DEFAULT '',         -- ERP Y1LIAG ('' = temel sürüm)
            faz INTEGER DEFAULT 0,
            sira INTEGER DEFAULT 0,
            kaynak_kod TEXT NOT NULL,      -- ERP risorsa (WELDING, LASERCUT, NROPE…)
            um TEXT DEFAULT '',
            miktar REAL DEFAULT 0,
            sure_sn REAL DEFAULT 0,        -- saniyeye çevrilmiş birim süre
            hazirlik_sn REAL DEFAULT 0,
            kisi INTEGER DEFAULT 1,
            UNIQUE (kod, surum, faz, sira, kaynak_kod)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS ix_kapasite_rota_kod ON kapasite_rota (kod)")
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_urun_bolum (
            kod TEXT NOT NULL,
            bolum TEXT NOT NULL,
            sure_sn REAL DEFAULT 0,
            PRIMARY KEY (kod, bolum)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS ix_kapasite_ub_bolum ON kapasite_urun_bolum (bolum)")
    # AÇIK ÜRETİM İHTİYACI (OPR) — AS400 XPRO90 (kullanıcı 2026-09-17):
    # "OPR'si yani üretim ihtiyacı oluşmuş referanslara bakacağız." Kapasite yükü
    # BURADAN gelir; havuzdaki diğer 27 bin kod planlamayı ilgilendirmez.
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_talep (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kod TEXT NOT NULL,
            durum TEXT DEFAULT '',        -- 10 OPR, 40/45/50 acik launch
            emir_no TEXT DEFAULT '',
            adet REAL DEFAULT 0,
            teyit REAL DEFAULT 0,
            kalan REAL DEFAULT 0,         -- adet - teyit (uretilecek olan)
            bitis TEXT DEFAULT '',        -- termin (ERP "fine produzione"), YYYY-MM-DD
            baslangic TEXT DEFAULT '',
            senk_at TEXT
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS ix_kapasite_talep_kod ON kapasite_talep (kod)")
    # KAPASİTE SÜRELERİ (kullanıcı 2026-09-17): üretim müdürünün Excel'inden gelen
    # süreler BURAYA yazılır, referans_listesi'ne DEĞİL — "mevcut Forge'daki sürelerin
    # üzerine bir şey yazmayalım, sadece kapasite hesabı için geçerli olsun".
    # OEE ve üretim kayıtları Forge süresini kullanmaya devam eder; kapasite planı
    # önce buraya bakar (yoksa Forge, o da yoksa ERP rota süresi).
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_sure (
            kod TEXT NOT NULL,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            sure_sn REAL NOT NULL DEFAULT 0,
            kaynak TEXT DEFAULT 'excel',
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT,
            PRIMARY KEY (kod, lokasyon, bolum)
        )
    """)
    # BÖLÜM KAPASİTE PARAMETRELERİ (kullanıcı 2026-09-17: "makine/hat, vardiya, vardiya
    # saati, verimlilik kısmı düzenlenebilir olmalı"). Haftalık kapasite =
    #   makine × vardiya × vardiya_saat × gun × verimlilik
    # verimlilik: elle girilen % ya da oee_kullan=1 ise o bölümün GERÇEKLEŞEN OEE'si
    # (son 4 hafta) — teorik kapasite gerçeği süslüyor, ölçtüğümüz OEE elimizde.
    # ÜRETİM MÜDÜRÜ EXCEL'İNDEN ÇALIŞMA SAATİ (kullanıcı 2026-09-17):
    # "Kapasite Kullanım Oranı 2026.xlsx" · Çalışma Saati sayfası kişi bazlı aylık
    # saatleri tutar (NÖS + %90/%95/%100 mesai). Bölüm toplamı = o bölümün gerçek
    # kapasitesi; onların raporunda payda budur (Performans = teorik süre / çalışma saati).
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_calisma_saati (
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            ay INTEGER NOT NULL DEFAULT 0,
            saat REAL NOT NULL DEFAULT 0,
            kisi INTEGER NOT NULL DEFAULT 0,
            kaynak TEXT DEFAULT 'excel',
            updated_at TEXT,
            PRIMARY KEY (lokasyon, bolum, ay)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_parametre (
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            makine REAL NOT NULL DEFAULT 1,
            vardiya REAL NOT NULL DEFAULT 2,
            vardiya_saat REAL NOT NULL DEFAULT 7.5,
            gun REAL NOT NULL DEFAULT 5,
            verimlilik REAL NOT NULL DEFAULT 75,
            oee_kullan INTEGER NOT NULL DEFAULT 0,
            haftalik_saat_elle REAL NOT NULL DEFAULT 0,   -- >0: formül yerine DOĞRUDAN bu saat
            not_metni TEXT DEFAULT '',
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT,
            PRIMARY KEY (lokasyon, bolum)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_kaynak (
            kaynak_kod TEXT PRIMARY KEY,
            aciklama TEXT DEFAULT '',
            reparto TEXT DEFAULT '',
            reparto_ad TEXT DEFAULT '',
            bolum TEXT DEFAULT '',         -- '' = kapasiteye sayılmaz (dış işlem/malzeme)
            iptal INTEGER DEFAULT 0,
            elle INTEGER DEFAULT 0,        -- kullanıcı atadıysa senkron EZMEZ
            updated_at TEXT
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_senk (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tarih TEXT, kullanici TEXT DEFAULT '',
            urun INTEGER DEFAULT 0, uretim INTEGER DEFAULT 0, fason INTEGER DEFAULT 0,
            rota INTEGER DEFAULT 0, kaynak INTEGER DEFAULT 0
        )
    """)
    for _kolon, _tip in (('haftalik_saat_elle', 'REAL NOT NULL DEFAULT 0'),):
        try:
            c.execute(f'ALTER TABLE kapasite_parametre ADD COLUMN {_kolon} {_tip}')
        except Exception:
            pass          # kolon zaten var

    # ERP kodu ↔ referans eşlemesi büyük harf + boşluksuz yapılır (kapasite._ESLES).
    # İFADE İNDEKSİ: bu olmadan her kapasite sorgusu 7 bin referans satırını tarar.
    try:
        c.execute("CREATE INDEX IF NOT EXISTS ix_ref_norm ON referans_listesi "
                  "(UPPER(REPLACE(referans_kodu,' ','')))")
    except Exception as e:
        print(f'[db] ix_ref_norm olusturulamadi: {e}')

    # ANA TABLO İNDEKSLERİ (2026-12-23): üretim/duruş kayıtları her OEE hesabında vardiya
    # numarasıyla aranıyor ve indeks olmadığı için tablonun TAMAMI taranıyordu.
    for _sql in ("CREATE INDEX IF NOT EXISTS ix_uretim_vardiya ON uretim_kayitlari(vardiya_id)",
                 "CREATE INDEX IF NOT EXISTS ix_durus_vardiya ON duruslar(vardiya_id)",
                 "CREATE INDEX IF NOT EXISTS ix_vardiya_tarih ON vardiyalar(tarih)"):
        try:
            c.execute(_sql)
        except Exception as e:
            print(f'[db] indeks olusturulamadi: {e}')

    # HAFTALIK ÖNEMLİ REFERANSLAR (kullanıcı 2026-10-08, TK2 montaj): "eksik malzemesi
    # gelecek ürünlerin gününe göre hangi gün üreteceğimizi gün gün not alayım; eksiği
    # gelecek parça için de mekanizma için not düşebileyim" — kağıtta tutulan haftalık
    # pano. tarih = planlanan üretim günü; durum bekliyor | tamam (kağıtta üstü çizili).
    c.execute('''
        CREATE TABLE IF NOT EXISTS haftalik_plan (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tarih TEXT NOT NULL,
            referans_kodu TEXT NOT NULL,
            adet INTEGER,
            eksik_parca TEXT DEFAULT '',
            notu TEXT DEFAULT '',
            durum TEXT NOT NULL DEFAULT 'bekliyor',
            sira INTEGER DEFAULT 0,
            bolum TEXT NOT NULL DEFAULT 'montaj',
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            olusturan TEXT DEFAULT '',
            guncelleyen TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS ix_haftalik_plan ON haftalik_plan(bolum, lokasyon, tarih)')
    # kolon (kullanıcı 2026-12-01): '' = gün kartı · 'italya' = o haftanın İtalya sütunu
    # ("çarşamba günlerinin yanına bir sütun; haftalık İtalya için üretilecek kodlar").
    # İtalya kartında tarih = haftanın PAZARTESİSİ (hafta anahtarı).
    try:
        c.execute("ALTER TABLE haftalik_plan ADD COLUMN kolon TEXT DEFAULT ''")
    except Exception:
        pass

    # PANEL ERİŞİM KAYDI (kullanıcı 2026-12-01): "sadece benim görebileceğim bir log
    # sayfası; hangi kullanıcının ne zaman girip dashboard'da neye baktığını göreyim".
    # olay: giris | giris_hata | cikis | acilis (panel açıldı/yenilendi) | sayfa | gizli
    # (sekme arka plana gitti — yalnız süre hesabı için). baslik = o anki üst şerit
    # (ör. 'TK2 ▸ Montaj ▸ İş Yönetimi'). sekme = tarayıcı sekmesi kimliği (süre hesabı).
    # Andon ekran izinleri (2026-12-24, forge/okuma.py): ekranın çerezinin yalnız ÖZETİ durur.
    c.execute('''
        CREATE TABLE IF NOT EXISTS ekran_izinleri (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ozet TEXT NOT NULL UNIQUE,
            kod TEXT NOT NULL,
            sayfa TEXT DEFAULT '',
            durum TEXT NOT NULL DEFAULT 'bekliyor',
            acan TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            cihaz TEXT DEFAULT '',
            ilk TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            son TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            onaylayan TEXT DEFAULT '',
            onay_ts TEXT DEFAULT ''
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS panel_erisim_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
            kullanici_id INTEGER,
            kullanici_adi TEXT DEFAULT '',
            olay TEXT NOT NULL,
            sayfa TEXT DEFAULT '',
            baslik TEXT DEFAULT '',
            sekme TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            cihaz TEXT DEFAULT ''
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS ix_panel_erisim_ts ON panel_erisim_log(ts)')

    # BÖLÜM KAPASİTESİ (kullanıcı 2026-10-21): bölüm başına elle girilen kişi / günlük saat /
    # verim (boş = Ana Veri 'Aylık NçS' varsayılanı). Anahtar 'TK2|kaynak', 'TK1|tel' …
    c.execute("""
        CREATE TABLE IF NOT EXISTS bolum_kapasite_ayar (
            anahtar TEXT PRIMARY KEY,
            kisi REAL,
            gunluk_saat REAL,
            verim REAL,
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
    """)

    # 2026-10-22: istasyon uyumu (kaynak çift istasyon) · kapasite birimi kişi/makine · kurulu makine
    for _kol in ('uyum REAL', 'birim TEXT', 'kurulu REAL'):
        try:
            c.execute(f'ALTER TABLE bolum_kapasite_ayar ADD COLUMN {_kol}')
        except Exception:
            pass

    # Haftanın çalışma günü elle (anahtar = pazartesi tarihi); yoksa hafta içi − tatil − arife
    c.execute("""
        CREATE TABLE IF NOT EXISTS kapasite_hafta_gun (
            hafta TEXT PRIMARY KEY,
            gun REAL NOT NULL,
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        )
    """)

    # TALEP & ÖNERİ (kullanıcı 2026-10-20): panel kullanıcıları programla ilgili hata /
    # değişiklik / yeni istek yazar; durumunu ve yanıtını yalnız yönetici girer.
    # durum: yeni · inceleniyor · yapildi · reddedildi
    c.execute("""
        CREATE TABLE IF NOT EXISTS panel_talepleri (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tur TEXT NOT NULL DEFAULT 'istek',
            oncelik TEXT NOT NULL DEFAULT 'normal',
            sayfa TEXT DEFAULT '',
            baslik TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            durum TEXT NOT NULL DEFAULT 'yeni',
            yanit TEXT DEFAULT '',
            olusturan TEXT DEFAULT '',
            olusturan_ad TEXT DEFAULT '',
            guncelleyen TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            updated_at TEXT DEFAULT ''
        )
    """)

    # DURUŞ SEBEBİ — PANELDEN (kullanıcı 2026-09-16): "robot kaynak için ekstra bir
    # duruş tanımlamak istiyorum, her seferinde Excel'e yazıp oradan güncellemek zor
    # oluyor." Sebepler Excel sayfalarından okunuyordu (Duruş Listesi); buraya eklenen
    # sebep o listeye KARIŞIR. aktif=0 → aynı adlı Excel sebebini GİZLER (Excel'e
    # dokunmadan kaldırma). Excel ana kaynak olarak kalır; bu tablo onu tamamlar.
    c.execute("""
        CREATE TABLE IF NOT EXISTS durus_sebebi (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            sebep TEXT NOT NULL,
            tip TEXT NOT NULL DEFAULT 'plansiz',
            aktif INTEGER NOT NULL DEFAULT 1,
            sira INTEGER DEFAULT 0,
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE (lokasyon, bolum, sebep)
        )
    """)

    # HAT / MAKİNE CYCLE SÜRESİ (kullanıcı 2026-09-16): süre REFERANSA değil MAKİNEYE
    # ait olabilir — tel üretiminde bir ürünün süresi hangi hatta işlendiğine bağlıdır
    # (Kapama 102 sn, Otomatik Pres 12 sn…). Referansın kendi süresi yoksa OEE bu
    # tabloya düşer → yeni ürün eklendiğinde süre tanımı gerekmez, eksik süre kalmaz.
    # Anahtar: (lokasyon, bolum, istasyon, hat)
    #   · istasyon>0  : makinesi ÜRETİM KAYDINDA seçilen bölümler (tel/plastik/pres/TK1 montaj)
    #   · hat dolu    : makinesi VARDİYADA seçilen bölümler (kaynak/TK2 montaj) — vardiya.robot_no
    #   · ikisi de boş: bölüm geneli varsayılan
    c.execute("""
        CREATE TABLE IF NOT EXISTS hat_cycle_time (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lokasyon TEXT NOT NULL DEFAULT 'TK2',
            bolum TEXT NOT NULL,
            istasyon INTEGER NOT NULL DEFAULT 0,
            hat TEXT NOT NULL DEFAULT '',
            cycle_time_sn REAL NOT NULL DEFAULT 0,
            guncelleyen TEXT DEFAULT '',
            updated_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE (lokasyon, bolum, istasyon, hat)
        )
    """)

    # PROJE v5 (kullanıcı 2026-09-15 · MS Project görünümü): planlanan BAŞLANGIÇ.
    # Gantt çubuğu başlangıç → üretim termini (yoksa talep termini); boşsa tek günlük taslak.
    try:
        c.execute("ALTER TABLE proje_is ADD COLUMN baslangic TEXT DEFAULT ''")
    except Exception:
        pass

    # ─────────────────────────────────────────────────────────────
    # AS400 teyit ekranı İŞARETLERİ (2026-07-20). İki kapsam:
    #  - kapsam='kalici': referans bazında SÜREKLİ 'gerek_yok' (örn 6343a ara ürün)
    #    → launch_esle bu referansları teyit dışı bırakır (her gün otomatik gizli).
    #  - kapsam='gun'   : o üretim gününe özel 'kontrol' (kullanıcı elle gözden geçirdi).
    # referans: normalize (UPPER + boşluksuz) saklanır. uretim_tarihi kalıcıda ''.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS as400_teyit_isaret (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kapsam TEXT NOT NULL DEFAULT 'gun',
            uretim_tarihi TEXT DEFAULT '',
            bolum TEXT DEFAULT '',
            referans TEXT NOT NULL,
            durum TEXT NOT NULL,
            aciklama TEXT DEFAULT '',
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime')),
            UNIQUE(kapsam, uretim_tarihi, bolum, referans)
        )
    ''')

    # ─────────────────────────────────────────────────────────────
    # KAYNAK PLANI (2026-07-31). Planlama her hafta bir "Kaynak ihtiyaçları"
    # dosyası çıkarıyor; referanslar öncelik sırasına dizili. Launch talimatı
    # için her kod AS400'de 07>10>01 ile açılıp 1. seviye alt parçaların
    # 01D/CF2 stoğu elle kontrol ediliyordu (230 satır).
    # Plan buraya alınır, ERP'den hesaplanır ve HAFTA BOYUNCA takip edilir:
    #   - not          : kullanıcının o referansa yazdığı serbest not (kalıcı)
    #   - uretilebilir : son ölçümde min(01D+CF2 / birim miktar)
    #   - onceki_*     : bir önceki ölçüm → "stoğa bir şey geldi mi?" farkı
    # Yenilemede plan satırı KORUNUR (not kaybolmasın), yalnız ölçüm güncellenir.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS kaynak_plan (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kaynak_kod TEXT NOT NULL UNIQUE,
            sira INTEGER DEFAULT 0,
            urun TEXT DEFAULT '',
            acik_launch REAL DEFAULT 0,
            gereken REAL DEFAULT 0,
            kontrol6 INTEGER,
            gun_stok REAL DEFAULT 0,
            bakiye REAL DEFAULT 0,
            toplam_stok REAL DEFAULT 0,
            plan_stok REAL,
            ref_depolar TEXT DEFAULT '',
            en_eski_opr TEXT DEFAULT '',
            opr_sayisi INTEGER DEFAULT 0,
            gecikmis REAL DEFAULT 0,
            stok_ggi REAL DEFAULT 0,
            iht_2h REAL DEFAULT 0,
            iht_6h REAL DEFAULT 0,
            plan_dosya TEXT DEFAULT '',
            plan_yuklendi TEXT DEFAULT '',
            uretilebilir INTEGER,
            kisitlayan TEXT DEFAULT '',
            kisit_stok REAL DEFAULT 0,
            parca_sayisi INTEGER DEFAULT 0,
            durum TEXT DEFAULT '',
            karar TEXT DEFAULT '',
            agac_farki TEXT DEFAULT '',
            eksi_var INTEGER DEFAULT 0,
            olculdu TEXT DEFAULT '',
            onceki_uretilebilir INTEGER,
            onceki_olculdu TEXT DEFAULT '',
            aciklama TEXT DEFAULT '',
            not_guncelleyen TEXT DEFAULT '',
            not_guncellendi TEXT DEFAULT '',
            aktif INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS ix_kaynak_plan_sira ON kaynak_plan(aktif, sira)')
    # Alt parça kırılımı — "hangi parça kısıtlıyor, stoğu ne" ekranda görünsün.
    # Her yenilemede o kodun satırları silinip yeniden yazılır.
    c.execute('''
        CREATE TABLE IF NOT EXISTS kaynak_plan_parca (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kaynak_kod TEXT NOT NULL,
            alt_kod TEXT NOT NULL,
            birim REAL DEFAULT 0,
            um TEXT DEFAULT '',
            stok_01d REAL DEFAULT 0,
            stok_cf2 REAL DEFAULT 0,
            stok_sayilan REAL DEFAULT 0,
            kapasite INTEGER,
            eksi_bakiye INTEGER DEFAULT 0,
            diger_depolar TEXT DEFAULT '',
            onceki_stok REAL,
            olculdu TEXT DEFAULT ''
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS ix_kaynak_plan_parca_kod ON kaynak_plan_parca(kaynak_kod)')

    # kaynak_plan SÜTUN MIGRATION'I (2026-07-31).
    # İhtiyaç ölçütü iki kez değişti (Launch sütunu → 6 haftalık açık →
    # BO−BV−stok) ve sütun listesi büyüdü. CREATE TABLE IF NOT EXISTS MEVCUT
    # tabloyu güncellemez: ilk sürümden kalan kurulumlarda yeni sütunlar
    # oluşmuyor ve plan yükleme "table kaynak_plan has no column named
    # acik_launch" ile patlıyordu (canlıda görüldü). Eksik olanları ekle —
    # idempotent, veri kaybı yok. Eski 'launch_ihtiyac' sütunu varsa durur,
    # artık okunmuyor.
    for _kol, _tip in (
        ('acik_launch', 'REAL DEFAULT 0'),   # BV — üretime alınan
        ('gereken', 'REAL DEFAULT 0'),       # BO − BV − stok
        ('kontrol6', 'INTEGER'),
        ('gun_stok', 'REAL DEFAULT 0'),
        ('toplam_stok', 'REAL DEFAULT 0'),   # BQ
        ('iht_6h', 'REAL DEFAULT 0'),        # BO
        ('bakiye', 'REAL DEFAULT 0'),
        ('iht_2h', 'REAL DEFAULT 0'),
        ('plan_stok', 'REAL'),               # plan dosyasindaki stok (kiyas icin)
        ('ref_depolar', "TEXT DEFAULT ''"),  # referansin ERP depo kirilimi
        ('en_eski_opr', "TEXT DEFAULT ''"),  # aciliyet: en eski OPR teslim tarihi
        ('opr_sayisi', 'INTEGER DEFAULT 0'),
        ('gecikmis', 'REAL DEFAULT 0'),      # teslim tarihi gecmis OPR adedi
        ('stok_ggi', 'REAL DEFAULT 0'),      # ERP ekranindaki G GI (01D+MDT)
        # ONCELIK + LAUNCH (kullanici 2026-09-30)
        ('oncelik_puan', 'REAL DEFAULT 0'),  # acik adet x gun agirligi (tarih+adet)
        ('gecikme_gun', 'INTEGER'),          # stokla kapanmayan en eski emrin gecikmesi
        ('launch_adet', 'REAL DEFAULT 0'),   # durum 40/45/50 emirlerin kalan adedi
        ('launch_sayisi', 'INTEGER DEFAULT 0'),
        ('launch_ozet', "TEXT DEFAULT ''"),  # '40x2 · 45x1'
        ('emir_gereken', 'REAL DEFAULT 0'),  # gereken - launch alinan = ACILACAK emir
    ):
        try:
            c.execute(f'ALTER TABLE kaynak_plan ADD COLUMN {_kol} {_tip}')
            print(f'[MIGRATION] kaynak_plan.{_kol} eklendi')
        except Exception:
            pass                              # zaten var
    for _kol, _tip in (('onceki_stok', 'REAL'), ('diger_depolar', "TEXT DEFAULT ''")):
        try:
            c.execute(f'ALTER TABLE kaynak_plan_parca ADD COLUMN {_kol} {_tip}')
            print(f'[MIGRATION] kaynak_plan_parca.{_kol} eklendi')
        except Exception:
            pass

    # ── KAYNAK PLANI BILDIRIMLERI (kullanici 2026-09-30) ────────────────────
    # "Degisim kisminda artis olan referanslar icin bildirim alip uretim icin
    #  emir olusturmam gerekiyor." Her olay bir SATIR: malzemesi gelen ve hala
    # emir acilmasi gereken referans. Push/mail kacirilsa bile panelde bekler;
    # 'emir actim' ile ya da ERP'de launch gorulunce KENDILIGINDEN kapanir.
    c.execute('''
        CREATE TABLE IF NOT EXISTS kaynak_plan_bildirim (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            olusturma_ts TEXT NOT NULL,
            guncelleme_ts TEXT,
            kaynak_kod TEXT NOT NULL,
            tur TEXT NOT NULL DEFAULT 'malzeme_geldi',
            onceki_uretilebilir INTEGER,
            uretilebilir INTEGER,
            artis INTEGER,
            gereken REAL,
            emir_gereken REAL,
            launch_adet REAL,
            oncelik_puan REAL,
            en_eski_opr TEXT,
            durum TEXT NOT NULL DEFAULT 'acik',   -- acik | kapandi
            kapanma_ts TEXT,
            kapatan TEXT,
            kapanma_sebebi TEXT,                 -- elle | launch_alindi | ihtiyac_kalmadi | malzeme_kalmadi
            bildirildi_ts TEXT                   -- push/mail gonderildigi an
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS ix_kp_bildirim ON kaynak_plan_bildirim(durum, kaynak_kod)')

    # ── MONTAJ PLANI — TK2 (kullanici 2026-09-30) ───────────────────────────
    # Kaynak planinin esi: AYNI motor (app.py KP_PROFILLER), AYRI tablolar.
    # Neden ayri: kaynak_plan.kaynak_kod UNIQUE; iki bolumu tek tabloda tutmak
    # canli tabloyu yeniden kurmayi gerektirirdi. Kolon adlari bilerek ayni
    # ('kaynak_kod' burada montaj kodudur) — kod paylasimi icin.
    # METAL ENJEKSIYON PLANI — TK2 (kullanici 2026-10-01): montajla AYNI sema,
    # ayri tablolar. Iki plan tek dongude: ileride eklenen kolon ikisine de gelsin.
    # (ix_mp_bildirim montajin eski indeks adi — degistirilirse ikinci indeks olusur)
    # TEL URETIMI — TK1 (kullanici 2026-12-08): yine ayni sema, ayri tablolar.
    for _p, _bix in (('montaj_plan', 'ix_mp_bildirim'), ('metal_plan', 'ix_metal_plan_bildirim'),
                     ('tk1tel_plan', 'ix_tk1tel_plan_bildirim')):
        c.execute(f'''
            CREATE TABLE IF NOT EXISTS {_p} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kaynak_kod TEXT NOT NULL UNIQUE,
                sira INTEGER DEFAULT 0,
                urun TEXT DEFAULT '',
                acik_launch REAL DEFAULT 0,
                gereken REAL DEFAULT 0,
                kontrol6 INTEGER,
                gun_stok REAL DEFAULT 0,
                bakiye REAL DEFAULT 0,
                toplam_stok REAL DEFAULT 0,
                plan_stok REAL,
                ref_depolar TEXT DEFAULT '',
                en_eski_opr TEXT DEFAULT '',
                opr_sayisi INTEGER DEFAULT 0,
                gecikmis REAL DEFAULT 0,
                stok_ggi REAL DEFAULT 0,
                iht_2h REAL DEFAULT 0,
                iht_6h REAL DEFAULT 0,
                plan_dosya TEXT DEFAULT '',
                plan_yuklendi TEXT DEFAULT '',
                uretilebilir INTEGER,
                kisitlayan TEXT DEFAULT '',
                kisit_stok REAL DEFAULT 0,
                parca_sayisi INTEGER DEFAULT 0,
                durum TEXT DEFAULT '',
                karar TEXT DEFAULT '',
                agac_farki TEXT DEFAULT '',
                eksi_var INTEGER DEFAULT 0,
                olculdu TEXT DEFAULT '',
                onceki_uretilebilir INTEGER,
                onceki_olculdu TEXT DEFAULT '',
                aciklama TEXT DEFAULT '',
                not_guncelleyen TEXT DEFAULT '',
                not_guncellendi TEXT DEFAULT '',
                aktif INTEGER DEFAULT 1,
                oncelik_puan REAL DEFAULT 0,
                gecikme_gun INTEGER,
                launch_adet REAL DEFAULT 0,
                launch_sayisi INTEGER DEFAULT 0,
                launch_ozet TEXT DEFAULT '',
                emir_gereken REAL DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now', 'localtime'))
            )
        ''')
        c.execute(f'CREATE INDEX IF NOT EXISTS ix_{_p}_sira ON {_p}(aktif, sira)')
        c.execute(f'''
            CREATE TABLE IF NOT EXISTS {_p}_parca (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kaynak_kod TEXT NOT NULL,
                alt_kod TEXT NOT NULL,
                birim REAL DEFAULT 0,
                um TEXT DEFAULT '',
                stok_01d REAL DEFAULT 0,
                stok_cf2 REAL DEFAULT 0,
                stok_sayilan REAL DEFAULT 0,
                kapasite INTEGER,
                eksi_bakiye INTEGER DEFAULT 0,
                diger_depolar TEXT DEFAULT '',
                onceki_stok REAL,
                olculdu TEXT DEFAULT ''
            )
        ''')
        c.execute(f'CREATE INDEX IF NOT EXISTS ix_{_p}_parca_kod ON {_p}_parca(kaynak_kod)')
        c.execute(f'''
            CREATE TABLE IF NOT EXISTS {_p}_bildirim (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                olusturma_ts TEXT NOT NULL,
                guncelleme_ts TEXT,
                kaynak_kod TEXT NOT NULL,
                tur TEXT NOT NULL DEFAULT 'malzeme_geldi',
                onceki_uretilebilir INTEGER,
                uretilebilir INTEGER,
                artis INTEGER,
                gereken REAL,
                emir_gereken REAL,
                launch_adet REAL,
                oncelik_puan REAL,
                en_eski_opr TEXT,
                durum TEXT NOT NULL DEFAULT 'acik',
                kapanma_ts TEXT,
                kapatan TEXT,
                kapanma_sebebi TEXT,
                bildirildi_ts TEXT
            )
        ''')
        c.execute(f'CREATE INDEX IF NOT EXISTS {_bix} ON {_p}_bildirim(durum, kaynak_kod)')
    # HAYALI (fictitious) acilim izi: parca hangi seviyeden, hangi hayali dugumun
    # altindan geldi; 'hayali'=1 ise acilamadi ve kisit sayilmadi.
    # UST KOD izi (2026-10-01): plana alt kod girdiyse (kaynak: 10.300.4534 →
    # 4534W; metal: isleme kodu 10.300.1369 → dokum kodu 1369W) panel satirda
    # Forge'daki ust kodu gosterir — kullanici kodu tanisin.
    for _tablo in ('kaynak_plan', 'montaj_plan', 'metal_plan', 'tk1tel_plan'):
        try:
            c.execute(f"ALTER TABLE {_tablo} ADD COLUMN ust_kod TEXT DEFAULT ''")
        except Exception:
            pass                              # zaten var
        # MRP SONRASI CFI (kullanici 2026-10-13): son sali MRP'sinden sonra CFI ile girilen
        # uretim — durum-10 OPR'den dusulen adet (panelde ihtiyac hucresinde gorunur)
        try:
            c.execute(f"ALTER TABLE {_tablo} ADD COLUMN mrp_cfi REAL DEFAULT 0")
        except Exception:
            pass
    # METAL PLANI MAKINE ATAMASI (kullanici 2026-10-01): panodaki surukle-birak
    # atamasi plan satirinda durur — liste AS400'den yeniden kurulsa da kaybolmaz.
    # plan_adet NULL = gereken kadar.
    for _kol, _tip in (('makine', "TEXT DEFAULT ''"), ('makine_sira', 'INTEGER'),
                       ('plan_adet', 'REAL'), ('atama_guncelleyen', "TEXT DEFAULT ''"),
                       ('atama_guncellendi', "TEXT DEFAULT ''")):
        try:
            c.execute(f'ALTER TABLE metal_plan ADD COLUMN {_kol} {_tip}')
        except Exception:
            pass                              # zaten var
    # STOK URETIMI (kullanici 2026-10-01): ihtiyaci olmayan kod panodaki 'Tum kodlar'
    # bolmesinden secilip makineye konabilir. Boyle satir aktif=0 kalir (plan
    # listesine girmez), stok_uretim=1 ile panoda gorunur.
    try:
        c.execute('ALTER TABLE metal_plan ADD COLUMN stok_uretim INTEGER DEFAULT 0')
    except Exception:
        pass
    # PANEL YUKLEME TANISI (kullanici 2026-10-02: "veri yuklenmiyor, kapatip acmam
    # gerekiyor"). Istemci: yeniden denemeyle kurtarilan / hic yuklenemeyen istekler.
    # Sunucu: 5 sn'den uzun suren /api istekleri. Ikisi birlikte nedenin sunucu mu
    # (yavas) ag mi (Cloudflare/yeniden baslatma) oldugunu gosterir.
    c.execute('''
        CREATE TABLE IF NOT EXISTS istemci_hata_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT DEFAULT (datetime('now', 'localtime')),
            kullanici TEXT DEFAULT '',
            erisim TEXT DEFAULT '',
            yol TEXT DEFAULT '',
            durum INTEGER DEFAULT 0,
            hata TEXT DEFAULT '',
            sure_ms INTEGER DEFAULT 0,
            deneme INTEGER DEFAULT 0,
            sayfa TEXT DEFAULT '',
            istemci_zaman TEXT DEFAULT ''
        )
    ''')
    try:
        # sunucuya ulaşılamazken tarayıcıda bekleyen bildirimin ASIL oluştuğu an
        c.execute("ALTER TABLE istemci_hata_log ADD COLUMN istemci_zaman TEXT DEFAULT ''")
    except Exception:
        pass
    c.execute('''
        CREATE TABLE IF NOT EXISTS yavas_istek_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT DEFAULT (datetime('now', 'localtime')),
            yontem TEXT DEFAULT '',
            yol TEXT DEFAULT '',
            sure_sn REAL DEFAULT 0,
            durum INTEGER DEFAULT 0,
            erisim TEXT DEFAULT ''
        )
    ''')
    # PLANIN TUM KOD KUMESI — AS400'den kurulumda yazilir (OPR'si olmayanlar dahil)
    c.execute('''
        CREATE TABLE IF NOT EXISTS kp_kod_kumesi (
            plan TEXT NOT NULL,
            kod TEXT NOT NULL,
            ust_kod TEXT DEFAULT '',
            stok_ggi REAL DEFAULT 0,
            depolar TEXT DEFAULT '',
            guncellendi TEXT DEFAULT '',
            PRIMARY KEY (plan, kod)
        )
    ''')
    for _tablo in ('kaynak_plan_parca', 'montaj_plan_parca', 'metal_plan_parca', 'tk1tel_plan_parca'):
        for _kol, _tip in (('seviye', 'INTEGER DEFAULT 1'), ('yol', "TEXT DEFAULT ''"),
                           ('hayali', 'INTEGER DEFAULT 0'),
                           # kisit disi parca (etiket/sarf): stogu kontrol edilmez
                           ('muaf', 'INTEGER DEFAULT 0')):
            try:
                c.execute(f'ALTER TABLE {_tablo} ADD COLUMN {_kol} {_tip}')
            except Exception:
                pass                          # zaten var

    # ─────────────────────────────────────────────────────────────
    # AS400 TRANSFER İPTAL log'u (2026-07-27). TK1 hayali stok transferleri
    # (TA 02→01) robotla iptal edilir (07>01 + satır başı 2 + Shift+F4).
    # kayit = AS400 kayıt no (MGANRE-MGNURE, örn '26-245458'), satir = MGPRRE.
    # sonuc: ok | hata | atlandi. Doğrulama: iptal sonrası BMMAF0'da kayıt
    # aranır — silinmişse (fiziksel silme) 'ok'.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS as400_transfer_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kayit TEXT NOT NULL,
            satir INTEGER DEFAULT 0,
            article TEXT DEFAULT '',
            adet REAL DEFAULT 0,
            hareket_tarihi TEXT DEFAULT '',
            sonuc TEXT NOT NULL,
            mesaj TEXT DEFAULT '',
            olusturan TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # ─────────────────────────────────────────────────────────────
    # AS400 OTOMATİK KOŞU raporları (2026-07-27). Zamanlanmış işler:
    #  16:45 transfer iptali (tur='transfer'), 17:10 tüm teyit kuyruğu (tur='teyit').
    # detay = JSON: {'sonuclar': [...], 'sabah_kontrol': [...]} — dashboard
    # "Sabah Kontrol" paneli buradan okur. ok/hata/atlandi/kontrol = hızlı sayaçlar.
    # ─────────────────────────────────────────────────────────────
    c.execute('''
        CREATE TABLE IF NOT EXISTS as400_oto_kosu (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tur TEXT NOT NULL,
            ozet TEXT DEFAULT '',
            detay TEXT DEFAULT '',
            ok INTEGER DEFAULT 0,
            hata INTEGER DEFAULT 0,
            atlandi INTEGER DEFAULT 0,
            kontrol INTEGER DEFAULT 0,
            created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    ''')

    # Ayrı dosyalardaki modüllerin tabloları (2026-12-24)
    import hurda as _h, is_talimati as _it, kayit_gecmisi as _kg
    for _m in (_h, _it, _kg):
        _m.tablo_kur(c)

    # KURULUM PROFİLİ: bilinen şifreli yönetici YALNIZ Cofle'de açılır. Markalı
    # kurulumun (internete açık yeni sunucu) yöneticisini kurulum_hazirla.py
    # rastgele şifreyle oluşturur.
    import kurulum as _kur
    if _kur.yukle().get('varsayilan_yonetici', True):
        # Seed: ilk admin (emre.dogutekin). Geçici şifre 'cofle1234' — ilk girişte
        # değiştirilir. INSERT OR IGNORE: şifre/izin panelden değiştirilmişse ezilmez.
        try:
            from werkzeug.security import generate_password_hash
            c.execute(
                "INSERT OR IGNORE INTO panel_kullanicilari (kullanici_adi, ad_soyad, sifre_hash, rol, izinler, aktif, sifre_gecici) "
                "VALUES (?, ?, ?, 'admin', '[]', 1, 1)",
                ('emre.dogutekin', 'Emre Doğutekin', generate_password_hash('cofle1234'))
            )
        except Exception as _seed_err:
            print('Panel admin seed hatası:', _seed_err)

    conn.commit()
    # SIFIRDAN KURULAN VERİTABANI (2026-10-02, markalı kurulum denemesinde bulundu):
    # referans_listesi / uretim_kayitlari kolon eklemelerinin (kalip_goz, paket_adedi,
    # eoq, depo_kodu…) bir kısmı tablo OLUŞTURULMADAN ÖNCE çalışıyor; boş veritabanında
    # sessizce boşa düşüyorlardı. Mevcut veritabanında hepsi zaten var → bu dal hiç
    # çalışmaz. Yeni veritabanında ikinci tur eksik kolonları tamamlar.
    eksik = 'kalip_goz' not in {r[1] for r in c.execute('PRAGMA table_info(referans_listesi)')}
    conn.close()
    if eksik and not _ikinci_tur:
        init_db(_ikinci_tur=True)



if __name__ == '__main__':
    init_db()
    print("Veritabani hazir:", DB_PATH)
