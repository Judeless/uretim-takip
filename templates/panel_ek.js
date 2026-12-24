        // ═══ HURDA ANALİZİ · KAYIT GEÇMİŞİ · İŞ TALİMATI · SİSTEM DURUMU (kullanıcı 2026-12-24) ═══
        // dashboard_v2.html ana script'ine include edilir (sayfaAc, panelFetch, esc, toast oradan).
        async function ekIste(url, opts) {
            var r = await panelFetch(url, opts);
            var d = await r.json();
            if (!r.ok || d.hata) throw new Error(d.hata || 'Yüklenemedi');
            return d;
        }
        function ekGonder(url, govde, yontem) {
            return ekIste(url, { method: yontem || 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(govde || {}) });
        }
        function ekDeger(id) { return (document.getElementById(id) || {}).value || ''; }
        function ekYaz(id, t) { var e = document.getElementById(id); if (e) e.textContent = t; }
        function ekTarih(id, gun) {
            var e = document.getElementById(id);
            if (e && !e.value) { var g = new Date(); g.setDate(g.getDate() - gun); e.value = isoTarih(g); }
        }
        function ekBolumler(id, tumu) {
            var sel = document.getElementById(id), onceki = sel.value;
            sel.innerHTML = (tumu ? '<option value="">Tüm bölümler</option>' : '') + lokBolumleri().map(function (b) {
                return '<option value="' + b + '">' + esc(bolumAdi(b)) + '</option>';
            }).join('');
            sel.value = (onceki && sel.querySelector('option[value="' + onceki + '"]')) ? onceki : (tumu ? '' : (lokBolumleri()[0] || ''));
        }

        // ── HURDA ANALİZİ ──
        var _ha = { sebepler: [] };
        function haSekmeAcildi() {
            ekTarih('ha-bas', 29); ekTarih('ha-bit', 0);
            ekBolumler('ha-bolum', true); ekBolumler('ha-ls-bolum', false);
            haYukle(); haListeYukle();
        }
        async function haYukle() {
            ekYaz('ha-durum', 'Yükleniyor…');
            try {
                var d = await ekIste('/api/hurda_analiz?tarih_bas=' + ekDeger('ha-bas') + '&tarih_bit=' + ekDeger('ha-bit') +
                    '&lokasyon=' + encodeURIComponent(aktifLokasyon) + '&bolum=' + encodeURIComponent(ekDeger('ha-bolum')));
                haCiz(d);
                ekYaz('ha-durum', d.ozet.uretim_kaydi + ' üretim kaydı');
            } catch (e) { toast(e.message, 'err'); ekYaz('ha-durum', ''); }
        }
        function haCubuk(liste, adi) {
            if (!liste.length) return '<div class="empty-state">Kayıt yok</div>';
            var enb = Math.max.apply(null, liste.map(function (x) { return x.hurda; })) || 1;
            return liste.slice(-31).map(function (x) {
                return '<div style="margin-bottom:10px"><div style="display:flex;justify-content:space-between;gap:10px;font-size:.82rem;margin-bottom:3px">' +
                    '<span style="font-weight:700;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(adi ? adi(x.ad) : x.ad) + '</span>' +
                    '<span style="color:var(--muted);white-space:nowrap">' + x.hurda + ' · %' + x.oran + '</span></div>' +
                    '<div style="height:7px;border-radius:4px;background:rgba(148,163,184,0.16);overflow:hidden"><div style="height:100%;width:' +
                    (x.hurda ? Math.max(2, Math.round(100 * x.hurda / enb)) : 0) + '%;background:var(--grad-violet)"></div></div></div>';
            }).join('');
        }
        function haCiz(d) {
            var o = d.ozet;
            ekYaz('ha-k-hurda', o.hurda.toLocaleString('tr-TR'));
            ekYaz('ha-k-hurda-sub', o.kayit + ' kayıtta');
            ekYaz('ha-k-oran', '%' + o.oran);
            ekYaz('ha-k-oran-sub', o.ok.toLocaleString('tr-TR') + ' sağlam parça');
            ekYaz('ha-k-sebepli', o.hurda ? '%' + Math.round(100 * o.sebepli / o.hurda) : '—');
            ekYaz('ha-k-sebepli-sub', o.sebepsiz ? o.sebepsiz + ' hurdanın sebebi girilmemiş' : ' ');
            ekYaz('ha-k-girmeyen', d.hurda_girmeyen.length);
            // Hiç hurda girilmemiş bölümde kalite %100 görünür — bu iyi haber değil, veri boşluğu
            ekYaz('ha-k-girmeyen-sub', d.hurda_girmeyen.map(function (x) { return bolumAdi(x.ad); }).join(', ') || ' ');
            document.getElementById('ha-pareto').innerHTML = d.sebepler.length ? d.sebepler.map(function (x) {
                var bos = x.kayit === null;
                return '<tr' + (bos ? ' style="opacity:.7"' : '') + '><td style="font-weight:700">' + esc(x.sebep) + '</td><td style="font-weight:700">' + x.adet + '</td>' +
                    '<td style="color:var(--muted)">' + (bos ? '—' : x.kayit) + '</td>' +
                    '<td><div style="display:flex;align-items:center;gap:8px"><div style="flex:1;height:7px;border-radius:4px;background:rgba(148,163,184,0.16);overflow:hidden">' +
                    '<div style="height:100%;width:' + Math.max(2, Math.round(x.pay)) + '%;background:' + (bos ? 'var(--lg-slate)' : 'linear-gradient(90deg,#ef4444,#f87171)') + '"></div></div>' +
                    '<span style="font-size:.76rem;color:var(--muted);width:46px;text-align:right">%' + x.pay + '</span></div></td>' +
                    '<td>%' + x.kumulatif + '</td><td style="font-size:.8rem;color:var(--muted)">' +
                    x.referans.map(function (r) { return esc(r.kod) + ' (' + r.adet + ')'; }).join(', ') + '</td></tr>';
            }).join('') : '<tr><td colspan="6"><div class="empty-state">Bu dönemde hurda girilmemiş.</div></td></tr>';
            document.getElementById('ha-referanslar').innerHTML = haCubuk(d.referanslar);
            document.getElementById('ha-hatlar').innerHTML = haCubuk(d.hatlar);
            document.getElementById('ha-bolumler').innerHTML = haCubuk(d.bolumler, bolumAdi);
            document.getElementById('ha-gunler').innerHTML = haCubuk(d.gunler);
        }
        async function haListeYukle() {
            try {
                var d = await ekIste('/api/hurda_sebebi?bolum=' + encodeURIComponent(ekDeger('ha-ls-bolum')) + '&lokasyon=' + encodeURIComponent(aktifLokasyon));
                _ha.sebepler = d.sebepler;
                ekYaz('ha-liste-bilgi', d.sebepler.filter(function (x) { return x.aktif; }).length + ' aktif');
                document.getElementById('ha-liste').innerHTML = d.sebepler.map(function (x, i) {
                    return '<button class="btn btn-ghost" style="padding:6px 12px;font-size:.8rem;' + (x.aktif ? '' : 'opacity:.45;text-decoration:line-through') +
                        '" title="' + (x.aktif ? 'Gizle' : 'Göster') + '" onclick="haGizle(' + i + ')">' + esc(x.sebep) + (x.kullanim ? ' · ' + x.kullanim : '') + '</button>';
                }).join('');
            } catch (e) { toast(e.message, 'err'); }
        }
        async function haSebepKaydet(sebep, aktif) {
            try {
                var d = await ekGonder('/api/hurda_sebebi', { bolum: ekDeger('ha-ls-bolum'), lokasyon: aktifLokasyon, sebep: sebep, aktif: aktif });
                toast(d.mesaj, 'ok');
                haListeYukle();
                return true;
            } catch (e) { toast(e.message, 'err'); return false; }
        }
        async function haEkle() {
            var s = ekDeger('ha-yeni').trim();
            if (!s) { toast('Hurda sebebi yazın', 'err'); return; }
            if (await haSebepKaydet(s, 1)) document.getElementById('ha-yeni').value = '';
        }
        function haGizle(i) { var x = _ha.sebepler[i]; if (x) haSebepKaydet(x.sebep, x.aktif ? 0 : 1); }

        // ── KAYIT GEÇMİŞİ ──
        var _kg = { sayfa: 1, zaman: null, sira: 0 };
        var KG_ISLEM = {
            ekle: ['Eklendi', 'var(--success)'], degistir: ['Değişti', 'var(--b-kaynak)'], sil: ['Silindi', 'var(--danger)'],
            kapat: ['Kapandı / açıldı', 'var(--lg-slate)'], geri_al: ['Geri alındı', 'var(--success)'], toplu: ['Toplu işlem', 'var(--b-kaynak)']
        };
        function kgSekmeAcildi() {
            ekTarih('kg-bas', 6); ekTarih('kg-bit', 0);
            ekBolumler('kg-bolum', true);
            kgYukle(1);
        }
        function kgAra() { clearTimeout(_kg.zaman); _kg.zaman = setTimeout(function () { kgYukle(1); }, 350); }
        async function kgYukle(sayfa) {
            _kg.sayfa = Math.max(1, sayfa || 1);
            var sira = ++_kg.sira;
            ekYaz('kg-durum', 'Yükleniyor…');
            try {
                var d = await ekIste('/api/kayit_gecmisi?bas=' + ekDeger('kg-bas') + '&bit=' + ekDeger('kg-bit') + '&islem=' + ekDeger('kg-islem') +
                    '&bolum=' + encodeURIComponent(ekDeger('kg-bolum')) + '&lokasyon=' + encodeURIComponent(aktifLokasyon) +
                    '&q=' + encodeURIComponent(ekDeger('kg-q')) + '&sayfa=' + _kg.sayfa);
                if (sira !== _kg.sira) return;          // arama yazılırken geç gelen eski yanıt
                ekYaz('kg-durum', d.toplam + ' kayıt');
                document.getElementById('kg-onceki').style.visibility = _kg.sayfa > 1 ? '' : 'hidden';
                document.getElementById('kg-sonraki').style.visibility = d.toplam > _kg.sayfa * d.sayfa_boyu ? '' : 'hidden';
                document.getElementById('kg-liste').innerHTML = d.kayitlar.length ? d.kayitlar.map(function (x) {
                    var i = KG_ISLEM[x.islem] || [x.islem, 'var(--muted)'];
                    var fark = x.fark.map(function (f) {
                        return '<div>' + esc(f.alan) + ': <span style="color:var(--muted);text-decoration:line-through">' + esc(f.eski || '—') + '</span> → <b>' + esc(f.yeni || '—') + '</b></div>';
                    }).join('');
                    var dugme = x.geri_alindi ? '<span style="font-size:.74rem;color:var(--success)">Geri alındı</span>'
                        : (x.alinabilir && panelAdmin()) ? '<button class="btn btn-ghost" style="padding:4px 10px;font-size:.76rem" onclick="kgGeriAl(' + x.id + ')">Geri al</button>' : '';
                    return '<tr><td>' + esc(String(x.ts).slice(0, 16)) + '</td><td>' + esc(x.kim) + '</td>' +
                        '<td><span style="color:' + i[1] + ';font-weight:700;font-size:.8rem">' + i[0] + '</span></td>' +
                        '<td><b>' + esc(x.tablo_ad) + '</b> ' + esc(x.ozet) + (x.vardiya_id ? '<div style="font-size:.74rem;color:var(--muted)">' + esc([x.vardiya_tarihi, x.hat, x.operator].filter(Boolean).join(' · ')) + '</div>' : '') + '</td>' +
                        '<td style="font-size:.82rem">' + fark + '</td><td>' + dugme + '</td></tr>';
                }).join('') : '<tr><td colspan="6"><div class="empty-state">Bu aralıkta değişiklik yok.</div></td></tr>';
            } catch (e) { if (sira === _kg.sira) { toast(e.message, 'err'); ekYaz('kg-durum', ''); } }
        }
        async function kgGeriAl(id) {
            if (!confirm('Silinen kayıt geri konsun mu?')) return;
            try { var d = await ekGonder('/api/kayit_gecmisi/' + id + '/geri_al'); toast(d.mesaj, 'ok'); kgYukle(_kg.sayfa); }
            catch (e) { toast(e.message, 'err'); }
        }

        // ── İŞ TALİMATI ──
        var _it = { zaman: null, ref: '' };
        function itSekmeAcildi() { itListe(); }
        function itAra() { clearTimeout(_it.zaman); _it.zaman = setTimeout(itListe, 300); }
        async function itListe() {
            try {
                var d = await ekIste('/api/is_talimati/liste?q=' + encodeURIComponent(ekDeger('it-ara')));
                ekYaz('it-sayi', d.talimatlar.length + ' referans');
                document.getElementById('it-liste').innerHTML = d.talimatlar.length ? d.talimatlar.map(function (x) {
                    return '<tr style="cursor:pointer" data-ref="' + esc(x.referans) + '" onclick="itAc(this.dataset.ref)"><td style="font-weight:700">' + esc(x.referans) + '</td><td>' + esc(x.uyari || '—') + '</td>' +
                        '<td>' + (x.dosya || '—') + '</td><td style="font-size:.78rem;color:var(--muted)">' + esc(String(x.updated_at).slice(0, 16)) + '</td></tr>';
                }).join('') : '<tr><td colspan="4"><div class="empty-state">Henüz talimat girilmemiş.</div></td></tr>';
            } catch (e) { toast(e.message, 'err'); }
        }
        async function itAc(ref) {
            ref = String(ref || '').replace(/\s+/g, '').toUpperCase();
            _it.ref = ref;
            document.getElementById('it-ref').value = ref;
            if (!ref) return;
            try {
                var d = await ekIste('/api/is_talimati?ref=' + encodeURIComponent(ref));
                if (_it.ref !== ref) return;
                document.getElementById('it-uyari').value = d.uyari;
                document.getElementById('it-metin').value = d.metin;
                ekYaz('it-bilgi', (d.fikstur.length ? 'Fikstür rafı: ' + d.fikstur.map(function (f) { return f.raf; }).join(', ') + '. ' : '') + (d.guncelleyen ? 'Son değiştiren: ' + d.guncelleyen : ''));
                document.getElementById('it-dosyalar').innerHTML = d.dosyalar.map(function (f) {
                    return '<div style="display:flex;gap:10px;align-items:center;padding:6px 0;border-bottom:1px solid var(--border)">' +
                        '<a href="/api/is_talimati/dosya/' + f.id + '" target="_blank" rel="noopener" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;font-weight:600">' + esc(f.ad) + '</a>' +
                        '<button class="btn btn-ghost" style="padding:3px 10px;font-size:.76rem;color:var(--danger)" onclick="itDosyaSil(' + f.id + ')">Sil</button></div>';
                }).join('');
            } catch (e) { toast(e.message, 'err'); }
        }
        async function itKaydet() {
            var ref = ekDeger('it-ref').trim();
            if (!ref) { toast('Referans yazın', 'err'); return; }
            try {
                var d = await ekGonder('/api/is_talimati', { referans: ref, uyari: ekDeger('it-uyari'), metin: ekDeger('it-metin') });
                toast(d.mesaj, 'ok'); itListe(); itAc(ref);
            } catch (e) { toast(e.message, 'err'); }
        }
        async function itYukle(inp) {
            var ref = ekDeger('it-ref').trim(), f = inp.files[0];
            inp.value = '';
            if (!f) return;
            if (!ref) { toast('Önce referans yazın', 'err'); return; }
            var fd = new FormData();
            fd.append('referans', ref); fd.append('dosya', f);
            try {
                var d = await ekIste('/api/is_talimati/dosya', { method: 'POST', body: fd });
                toast(d.mesaj, 'ok');
                // Yükleme, kaydedilmemiş uyarı/metni silmesin
                var u = ekDeger('it-uyari'), m = ekDeger('it-metin');
                await itAc(ref);
                document.getElementById('it-uyari').value = u; document.getElementById('it-metin').value = m;
                itListe();
            } catch (e) { toast(e.message, 'err'); }
        }
        async function itDosyaSil(id) {
            if (!confirm('Dosya silinsin mi?')) return;
            try { var d = await ekGonder('/api/is_talimati/dosya/' + id, {}, 'DELETE'); toast(d.mesaj, 'ok'); itAc(_it.ref); itListe(); }
            catch (e) { toast(e.message, 'err'); }
        }

        // ── SİSTEM DURUMU (yalnız yönetici) ──
        async function sdYukle() {
            try {
                var d = await ekIste('/api/sistem/durum'), y = d.yedek, s = y.son;
                var satir = function (t, renk) { return '<div style="padding:5px 0;color:' + (renk || 'inherit') + '">' + esc(t) + '</div>'; };
                document.getElementById('sd-yedek').innerHTML =
                    (!s ? satir('Henüz yedek alınmadı.', 'var(--muted)')
                        : s.hata ? satir('Son deneme başarısız (' + s.zaman + '): ' + s.hata, 'var(--danger)')
                        : satir('Son yedek: ' + s.zaman + ' · ' + s.boyut_mb + ' MB', 'var(--success)') +
                          (s.ikinci ? satir('İkinci kopya: ' + s.ikinci, 'var(--success)') : s.ikinci_hata ? satir('İkinci kopya gidemedi: ' + s.ikinci_hata, 'var(--danger)') : '')) +
                    satir('Her gece ' + y.saat + ' · ' + y.klasor, 'var(--muted)') +
                    (!y.ikinci_klasor ? satir('Yedek yalnız sunucunun kendi diskinde. Disk bozulursa yedek de gider; ikinci klasör yazın.', 'var(--danger)') : '');
                ekYaz('sd-yedek-ozet', y.liste.length + ' yedek');
                document.getElementById('sd-ikinci').value = y.ikinci_klasor;
                ekYaz('sd-yedek-liste', y.liste.slice(0, 10).map(function (x) { return x.gun + ' (' + x.mb + ' MB)'; }).join(' · '));
                var z = d.izleme, k = document.getElementById('sd-izleme');
                ekYaz('sd-izleme-ozet', z ? 'son kontrol ' + z.son.slice(0, 16) : '');
                if (!z) { k.innerHTML = satir('İzleme henüz çalışmadı. Sunucuda sunucu klasöründeki Saglik_Izle_Kur.bat bir kez çalıştırılmalı.', 'var(--danger)'); return; }
                k.innerHTML = (z.calisiyor ? '' : satir('İzleme 30 dakikadır çalışmıyor.', 'var(--danger)')) +
                    Object.keys(z.acik || {}).map(function (a) { return satir('✕ ' + a + ': ' + z.acik[a].neden, 'var(--danger)'); }).join('') +
                    (z.saglam || []).map(function (a) { return satir('✓ ' + a, 'var(--success)'); }).join('') +
                    (z.mail_hata ? satir('Uyarı maili gidemedi: ' + z.mail_hata, 'var(--danger)') : '') +
                    ((z.olaylar || []).length ? '<div style="margin-top:12px;font-weight:800;font-size:.8rem">Son olaylar</div>' + z.olaylar.slice(0, 15).map(function (o) { return satir(o.zaman.slice(0, 16) + ' · ' + o.metin, 'var(--muted)'); }).join('') : '');
            } catch (e) { toast(e.message, 'err'); }
        }
        async function sdYedekAl() {
            var b = document.getElementById('sd-al');
            b.textContent = 'Yedekleniyor…';
            try { var d = await ekGonder('/api/sistem/yedek_al'); toast(d.mesaj, 'ok'); } catch (e) { toast(e.message, 'err'); }
            b.textContent = 'Şimdi yedekle';
            sdYukle();
        }
        async function sdIkinciKaydet() {
            try { var d = await ekGonder('/api/sistem/yedek_ayar', { ikinci_klasor: ekDeger('sd-ikinci') }); toast(d.mesaj, 'ok'); sdYukle(); }
            catch (e) { toast(e.message, 'err'); }
        }

        // ── EKRAN İZİNLERİ (Andon Ayarları; yalnız yönetici) ──
        var _ei = { kapi: false, ekranlar: [] };
        var EI_SAYFA = { '/andon': 'Robot Kaynak', '/andon_montaj': 'Montaj', '/andon_metal': 'Metal Enjeksiyon', '/andon_tk1': 'TK1', '/andon_tv': 'Andon' };
        async function eiYukle() {
            var kart = document.getElementById('ei-kart');
            if (!kart || !panelAdmin()) return;
            kart.style.display = '';
            try { _ei = await ekIste('/api/ekran_izinleri'); } catch (e) { ekYaz('ei-durum', e.message); return; }
            var durum = document.getElementById('ei-durum');
            durum.textContent = _ei.kapi ? 'Şu an andonu yalnız onaylı ekranlar görüyor.' : 'Şu an adresi bilen herkes andonu görebiliyor.';
            durum.style.color = _ei.kapi ? 'var(--success)' : 'var(--danger)';
            var dugme = document.getElementById('ei-kapi');
            dugme.textContent = _ei.kapi ? 'Sınırlamayı kaldır' : 'Yalnız onaylı ekranlar görsün';
            dugme.className = _ei.kapi ? 'btn btn-outline' : 'btn btn-primary';
            document.getElementById('ei-liste').innerHTML = _ei.ekranlar.map(function (x) {
                return '<tr><td style="font-weight:800;font-size:1rem">' + esc(x.kod) + '</td><td>' + esc(EI_SAYFA[x.sayfa] || x.sayfa || 'Andon') + '</td>' +
                    '<td>' + esc(x.cihaz || '—') + (x.acan ? '<div style="font-size:.7rem;color:var(--muted)">' + esc(x.acan) + '</div>' : '') + '</td>' +
                    '<td>' + (x.ayni_ag ? '<span style="color:var(--success);font-weight:700">Sizinle aynı bağlantı</span>' : esc(x.ip)) + '</td>' +
                    '<td>' + (x.canli ? '<span style="color:var(--success);font-weight:700">Şu an açık</span>' : esc(String(x.son).slice(0, 16))) + '</td>' +
                    '<td>' + (x.onayli ? '<button class="btn btn-ghost" onclick="eiKaldir(' + x.id + ')">İzni kaldır</button>'
                                       : '<button class="btn btn-primary" onclick="eiOnayla(' + x.id + ')">Onayla</button>') + '</td></tr>';
            }).join('') || '<tr><td colspan="6"><div class="empty">Henüz ekran görünmedi. TV\'ler sayfayı yenileyince burada çıkar.</div></td></tr>';
        }
        async function eiYap(url, govde, yontem) {
            try { var d = await ekGonder(url, govde, yontem); toast(d.mesaj, 'ok'); } catch (e) { toast(e.message, 'err'); }
            eiYukle();
        }
        function eiOnayla(id) { eiYap('/api/ekran_izinleri/' + id + '/onayla'); }
        function eiKaldir(id) {
            if (confirm('Bu ekranın izni kaldırılsın mı?')) eiYap('/api/ekran_izinleri/' + id, {}, 'DELETE');
        }
        async function eiKapi() {
            await eiYukle();       // karar güncel listeyle verilsin
            var bekleyen = _ei.ekranlar.filter(function (x) { return !x.onayli && x.canli; }).length;
            if (_ei.kapi ? !confirm('Andon yeniden herkese açılsın mı?')
                : (bekleyen && !confirm('Onaylanmamış ' + bekleyen + ' ekran şu an açık. Devam ederseniz bu ekranlarda andon yerine kod görünür. Devam edilsin mi?'))) return;
            eiYap('/api/ekran_izinleri/kapi', { acik: !_ei.kapi });
        }
