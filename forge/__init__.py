# -*- coding: utf-8 -*-
"""Cofle Forge uçları (2026-12-24: app.py 22.600 satırdı, bölündü).

app.py yalnız başlatır: modülleri yükler, veritabanını hazırlar, zamanlanmış işleri kurar.
Bir modül kendinden ALTTAKİNİ import eder; karşılıklı import YASAK (döngü olur) — ikisinin
de kullandığı şey ortak bir alt modüle (cekirdek, zaman, hatlar, as400_ortak…) konur.

  kaynakhane    Fikstür, robot uyumu, robot programları, kaynak EOQ
  cekirdek      Flask uygulaması, oturum/PIN yetkisi, veritabanı bağlantısı, kısa önbellek — herkes bunu kullanır
  hatlar        Hat, makine, masa ve cihaz tanımları (tek kaynak)
  sayac         Sayaç: sinyalden adet, büküm/paket/kalıp göz çarpanı, otomatik mola
  zaman         Vardiya saati ve zaman damgası yardımcıları
  bildirim      Telefon bildirimi (push)
  sayfalar      HTML sayfaları: operatör, panel, andon, manifest, logo; eski adreslerin yönlendirmesi
  kapilar       İstek öncesi/sonrası kapılar: geliştirme kopyası, modül kapısı, yavaş istek ve istemci hata kaydı
  okuma         Okuma kapısı: internetten tanınmadan veri okunmaz; andon ekran izinleri
  sistem        Veri çekme anahtarı, gece veritabanı yedeği, Sistem Durumu sayfası
  panel         Panel girişi, oturum, kullanıcılar, erişim kaydı
  vardiya       Vardiya, üretim ve duruş kaydı, zaman çizelgesi, OEE uçları
  referans      Referans listesi, süreler, Ana Veri, Excel yükleme
  saha          Saha cihazları, test cihazları, sinyal analizi
  operatorler   Operatör listesi ve PIN girişi
  raporlar      Fabrika özeti, raporlar, analiz, arşiv
  durus         Duruş sebepleri ve duruş analizi
  kapasite      Kapasite ve Bölüm Kapasitesi sayfaları (hesap: kapasite.py, bolum_kapasite.py)
  satis_plani   Satış Planı uçları (hesap: satis_plani.py)
  tel_plani     Tel Planı ve Anaveri uçları (hesap: tel_plani.py)
  aylik_uretim  Haftalık/Aylık Üretim ve IK saat Excel'i uçları
  talep         Talep & Öneri sayfası
  ayarlar       Panel ayarları ve mail raporu alıcıları
  takip         Referans Takip ve haftalık pano
  andon         Andon verisi ve duyurusu
  as400_teyit   AS400 üretim teyidi: liste, gönderim, geçmiş
  as400_ortak   AS400 ortak: kilit, agent, ekran robotu, import modülü, hata sınıflama
  as400_import  AS400 import (RPR/CFI/COP) gönderimleri
  is_emri       Teyit sonrası iş emri düşme
  kaynak_plan   Kaynak/montaj/metal/TK1 tel planı ve bildirimleri
  kod_sorgu     Kod Sorgu, teknik resim ve Eksik Analizi uçları
  as400_oto     Otomatik teyit koşuları, mutabakat, transfer iptali
  oto_ayar      oto_config.json okuma/yazma ve teknik uyarı maili
  bakim         Bakım programı bağlantısı: ayar, katalog, eşleşme
  ariza         Arıza bildirimi, amir onayı, makine eşleştirme
  otonom        Otonom bakım: vardiya sonu özet ve kapanış kontrolü
  proje         Proje Takip
"""
