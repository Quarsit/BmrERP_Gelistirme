# BmrERP Türk Mevzuatı Uyumluluk Denetimi Raporu

- **Denetim Tarihi:** 26.12.2026
- **Denetim Kapsamı:** `core/`, `modules/`, `templates/`, `scripts/` katmanlarındaki ORM modelleri (`models.py`), iş kuralları (`services.py`), HTTP uçları (`routes.py`) ve basılı belge şablonları
- **Denetim Yöntemi:** Salt-okunur (read-only) statik kod, veri şeması, hesaplama motoru ve iş akışı denetimi (hiçbir kaynak kod dosyasında değişiklik yapılmamıştır)
- **İncelenen Mevzuat Başlıkları:**
  1. **213 Sayılı Vergi Usul Kanunu (VUK)**
  2. **Muhasebe Sistemi Uygulama Genel Tebliği — Tek Düzen Hesap Planı (TDHP)**
  3. **3065 Sayılı Katma Değer Vergisi (KDV) Kanunu & KDV Genel Uygulama Tebliği (KDVGUT)**
  4. **GİB e-Belge Mevzuatı (VUK 509 Sıra No.lu Genel Tebliğ & UBL-TR 2.1)**
  5. **6102 Sayılı Türk Ticaret Kanunu (TTK) & 5941 Sayılı Çek Kanunu**

---

## Yönetici Özeti ve Bulgu Dağılımı

BmrERP, doğal taş ve ihracat odaklı operasyonel ERP katmanında **finansal hassasiyet (`Decimal` / `ROUND_HALF_UP`)**, **TCMB XML kur entegrasyonu**, **atomik veritabanı transaction yönetimi**, **ihraç kayıtlı (`3065/11-1c`) 90+90 gün takibi**, **alış faturası bazlı yüklenilen KDV tavan kontrolü** ve **SHA-256 doğrulamalı yedekleme** açısından güçlü bir mühendislik temeline sahiptir.

Bununla birlikte sistemin **resmi muhasebe / mali müşavir entegrasyonu**, **GİB e-Belge (e-Fatura / e-Arşiv / e-İrsaliye) hazırlığı**, **iptal edilen resmi belgelerin fiziksel silinmesinin engellenmesi** ve **çoklu firma (`FRM-001` / `FRM-002`) ana veri izolasyonu** alanlarında canlıya geçiş öncesi kapatılması gereken kritik mevzuat boşlukları tespit edilmiştir.

| Mevzuat Başlığı | Genel Olgunluk | Kritik Bulgu | Orta Bulgu | Düşük Bulgu | Öne Çıkan Temel Risk |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **1. Vergi Usul Kanunu (VUK)** | Kısmen Uyumlu | 3 | 3 | 1 | İptal durumundaki resmi faturanın ve eklerinin fiziksel silinebilmesi; sevk irsaliyesi 7 gün kuralı ve 5–10 yıl saklama politikası |
| **2. Tek Düzen Hesap Planı (TDHP)** | Eksik (Operasyonel Ön Muhasebe Düzeyi) | 2 | 2 | 1 | Hesap planı kodu (`100`–`780`), yevmiye fişi kırılımı ve mali müşavir aktarım adaptörünün bulunmaması; `120`/`320` ile `159`/`340` avansların tek bakiyede netleşmesi |
| **3. KDV Kanunu** | Güçlü İhracat Çekirdeği / Eksik Yurtiçi İstisnalar | 2 | 2 | 1 | Satış faturasında tevkifat, satır bazlı KDV oranı ve istisna kodunun olmaması; kur farkı ve iade/reklamasyon akışlarında KDV dönem kilidi bypass'ı |
| **4. e-Belge (e-Fatura / e-Arşiv / e-İrsaliye)** | Hazır Değil (Şema Genişletmesi Gerekli) | 2 | 2 | 1 | `UUID/ETTN`, `ProfileID` (Senaryo), 16 haneli GİB fatura seri/sıra formatı, VKN/TCKN algoritmik doğrulaması ve e-İrsaliye sevk saati/şoför TCKN eksikleri |
| **5. Türk Ticaret Kanunu (TTK)** | Kısmen Uyumlu | 1 | 3 | 1 | `Cariler`/`Urunler` kartlarında ve belge tekillik kısıtlarında (`unique=True`) firmalar arası izolasyon sızıntısı; konsinye mülkiyet devri ve mutabakat ispat gücü |
| **TOPLAM** | — | **10** | **12** | **5** | — |

---

## 1. Vergi Usul Kanunu (VUK)

### 1.1. Uyumlu Olanlar
- **Kesin Parasal ve Kur Hassasiyeti (`Decimal` + `ROUND_HALF_UP`):** Tüm parasal alanlar `Numeric(15, 2)` / `Numeric(14, 2)` ve döviz kurları `Numeric(12, 4)` olarak tanımlanmış; `float` veri tipi açıkça reddedilmiştir (`core/accounting.py:parse_money`, `parse_fx_rate`, `calculate_tax_breakdown`; `core/models.py`).
- **Onaylı Faturalarda Doğrudan Değiştirilemezlik (Immutability):** Durumu `ONAYLANDI` olan satış faturaları ile `ONAYLANDI` / `ODENDI` durumundaki gelen faturalar üzerinde güncelleme yapılması servis katmanında engellenmiştir (`modules/fatura/services.py:update_sales_invoice` satır 656; `modules/gelen_fatura/services.py:update_gelen_fatura` satır 554).
- **Gerekçeli İptal, Ters Bakiye Etkisi ve Credit Note / İade Mimarisi:**
  - Satış faturası, alış faturası ve tahsilat/ödeme iptallerinde en az 5 karakterlik iptal gerekçesi zorunludur (`modules/fatura/services.py:cancel_sales_invoice` satır 1164; `modules/gelen_fatura/services.py:cancel_gelen_fatura` satır 743; `modules/cari/services.py:cancel_cari_payment` satır 1076).
  - İptal işleminde `CariHareketleri` satırı silinmez; `aktif = False`, `durum = "İPTAL"`, `iptal_gerekcesi` ve `iptal_tarihi` alanlarıyla saklanarak `CariFirmaBakiyeleri` ters yönde güncellenir (`core/accounting.py:cancel_cari_hareket_entry`).
  - Fatura sonrası kalite/fiyat indirimleri için `Reklamasyonlar` (`Credit Note`), fiili mal iadeleri için `SatisIadeleri` (`IADE_GIRIS` stok hareketiyle) kullanılarak geçmiş fatura tutarı bozulmadan ters kayıt üretilir (`modules/reklamasyon/services.py:approve_reklamasyon`, `create_satis_iadesi`).
- **Atomik Denetim İzi (`DenetimKayitlari`):** `core/audit.py:log_audit` çağrıları çağıran servisin veritabanı transaction'ı içinde (`session.flush()`) çalışır; `kullanici_id`, `kullanici_adi`, `firma_id`, `tablo_adi`, `kayit_id`, `islem_tipi`, `onceki_ozet`, `sonraki_ozet` ve `gerekce` alanlarını atomik olarak kaydeder.
- **Geçmiş Tarihli Kasa/Banka Çıkışlarında Gün Sonu Bakiye Doğrulaması:** Geçmiş tarihli ödeme veya virman girildiğinde yalnızca güncel bakiye değil, işlem tarihinden bugüne kadarki tüm ara gün sonu bakiyeleri taranarak Kasa negatif bakiyesi ve Banka KMH aşımı engellenir (`core/kmh_gecmis.py:validate_gecmis_tarihli_cikis`).
- **TCMB Kur Motoru ve Tatil/Hafta Sonu Geriye Dönük Kur Seçimi:** `core/tcmb.py:sync_tcmb_rates_for_date` ve `get_tcmb_rate_for_date` TCMB `today.xml` / tarihsel XML servisinden `ForexBuying` ve `ForexSelling` değerlerini 4 ondalık hassasiyetle çeker; resmi tatil ve hafta sonlarında VUK tebliğlerine uygun biçimde **en fazla 10 gün geriye** giderek son ilan edilen kuru bulur, ileri tarihli kur çekmez ve kur bulunamadığında sessizce `1.0000` değerine düşmez. İhracat satış faturalarında (`SATIS_IHRACAT`) ve GÇB kapanışında zorunlu olarak TCMB **Döviz Alış (`alis`)** kuru kullanılır (`modules/fatura/services.py:_resolve_fatura_kur` satır 183; `core/gcb.py:resolve_gcb_kapanis_kuru` satır 149).
- **Yedek Bütünlüğü (SHA-256) ve Şifreli Bulut Aktarımı (GPG / rclone):** `core/backup.py:create_database_backup` her `pg_dump` ve belge arşivi (`.tar.gz`) için `.sha256` yan dosyası üretir; `restore_database_backup` geri yükleme öncesi SHA-256 doğrulamasını zorunlu tutar (`require_sha256=True`) ve zorunlu `pre_restore` güvenlik yedeği alır. Bulut aktarımında GPG (`AES256` simetrik veya RSA açık anahtar) fail-closed modda çalışır (`core/backup.py:encrypt_file_with_gpg`, `upload_file_to_cloud`).

### 1.2. Eksik / Riskli Bulgular

1. **`[Kritik]` İptal Edilmiş Resmi Faturaların ve Belge Eklerinin Fiziksel Olarak Silinebilmesi (`Hard Delete`)**
   - **Tespit:** `modules/fatura/services.py:delete_sales_invoice` (satır 1224–1255) ve `modules/gelen_fatura/services.py:delete_gelen_fatura` (satır 837–863) fonksiyonları, faturanın durumu `("TASLAK", "İPTAL")` olduğunda KDV dönemi açıksa `session.delete(fatura)` ile kaydı veritabanından kalıcı olarak silmekte, ayrıca `BelgeEkleri` tablosundaki PDF/görsel dosyaları diskten (`unlink`) kaldırmaktadır.
   - **Mevzuat Riski:** Daha önce `ONAYLANDI` durumuna geçerek resmi belge/müteselsil sıra numarası almış ve sonrasında `İPTAL` edilmiş bir faturanın veritabanından ve diskten silinmesi **VUK md. 227 (belge düzeni), md. 231/1 (müteselsil sıra numarası takibi) ve md. 253 (5 yıl saklama mecburiyeti)** hükümlerine aykırıdır; denetimde atlayan sıra numaralarının izah edilememesine yol açar.

2. **`[Kritik]` Yedek Saklama Süresinin Varsayılan 30 Gün Olması ve 10 Yıllık Arşiv Katmanının Bulunmaması**
   - **Tespit:** `core/config.py:74` ve `core/backup.py:DEFAULT_RETENTION_DAYS` (satır 124) varsayılan saklama süresini `30` gün olarak belirlemekte, `scripts/auto_backup.py` her gece 30 günü aşan yerel yedekleri otomatik silmektedir. Ayrıca `_parse_retention_days` (satır 129) üst sınırı `3650` günle sınırlamakta, yerel diskteki yedekler şifresiz tutulmakta (GPG yalnızca bulut yüklemesi sırasında geçici dosyaya uygulanmaktadır) ve yıl sonu değiştirilemez (WORM / Object Lock) arşiv katmanı bulunmamaktadır.
   - **Mevzuat Riski:** **VUK md. 253** uyarınca defter ve belgelerin **5 yıl**, **TTK md. 82** uyarınca **10 yıl** (ve devreden/iade KDV varsa zamanaşımı uzadığından daha uzun süre) bütünlüğü bozulmadan saklanması zorunludur.

3. **`[Kritik]` Sevk İrsaliyesi — Fatura 7 Gün Kuralı, İleri Tarih Kısıtı ve Sevk Sonrası İptal/İade Akışı Eksikliği**
   - **Tespit:**
     - `modules/fatura/services.py:create_sales_invoice` ve `create_draft_invoice_from_shipment` içinde **VUK md. 231/5** uyarınca malın sevk tarihinden (`Sevkiyatlar.sevkiyat_tarihi`) itibaren **azami 7 gün içinde** (ve ay geçişlerinde ay sonunu aşmadan) fatura düzenlenmesi kuralını denetleyen bir kontrol yoktur.
     - Fatura tarihinde ileri tarih (`fatura_tarihi > date.today()`) engeli bulunmamaktadır.
     - `modules/sevkiyat/services.py:cancel_shipment` (satır 558) yalnızca `HAZIRLANIYOR` durumundaki sevkiyatı iptal edebilmekte; `SEVK_EDILDI` durumuna geçmiş ancak alıcıya ulaşmadan dönen veya hatalı sevk edilen sevkiyatlar için ters stok hareketli resmi irsaliye iptal akışı bulunmamaktadır.

4. **`[Orta]` Manuel Cari / Kasa-Banka Kayıtlarında Yerinde Güncelleme (`In-Place Update`) ve Doğrudan Bakiye Ezme**
   - **Tespit:** `modules/cari/services.py:update_cari_hareket_full` (satır 792) onaylı/aktif manuel `CariHareketleri` ve bağlı `KasaBankaHareketleri` kayıtlarının tarih, tutar, kur ve cari alanlarını ters kayıt (storno) üretmek yerine doğrudan aynı satır üzerinde değiştirmektedir. Ayrıca `modules/master_data/services.py:update_kasa_banka` (satır 766) hesap kartı düzenlenirken `instance.guncel_bakiye = guncel_bakiye` atamasıyla hareket kaydı olmadan bakiye ezilmesine açık kapı bırakmaktadır.
   - **Mevzuat Riski:** VUK md. 217–219 uyarınca muhasebe kayıtlarında eski rakam okunmayacak şekilde kazıntı/silinti yapılamaz; düzeltmeler ters kayıt (storno/mahsup) ile yapılmalıdır.

5. **`[Orta]` Dönem Sonu Kur Değerlemesinde TCMB Döviz Satış Kuru Varsayılanı**
   - **Tespit:** `core/tcmb.py:get_tcmb_rate_for_date` (satır 440) fonksiyonunda varsayılan parametre `kur_turu="satis"` olarak tanımlıdır. Bu nedenle `modules/cari/services.py:calculate_kur_farki` (satır 2495, `yontem="ACIK_BAKIYE"`) dönem sonu açık cari bakiye değerlemesinde TCMB **Döviz Satış** kurunu kullanmaktadır.
   - **Mevzuat Riski:** **VUK md. 280** ve Hazine ve Maliye Bakanlığı dönem sonu değerleme tebliğleri uyarınca yabancı para cinsinden alacak ve borçların değerlemesinde TCMB **Döviz Alış** (efektif kasalarda **Efektif Alış**) kuru esas alınır.

6. **`[Orta]` Denetim İzinde (`DenetimKayitlari`) Değiştirilemezlik Koruması ve İstek Bağlamı Eksikliği**
   - **Tespit:** `core/models.py:DenetimKayitlari` (satır 1422) tablosunda zaman damgası timezone içermeyen `datetime.now` ile üretilmekte, istemci IP adresi / User-Agent (`IstekIzi` korelasyonu) tutulmamakta ve veritabanı seviyesinde `UPDATE`/`DELETE` engelleyici trigger veya zincirleme özet (hash-chain) bulunmamaktadır.

7. **`[Düşük]` Basılı Dövizli Yurtiçi Faturada TL Karşılıkların (`Matrah / KDV / Genel Toplam`) Gösterilmemesi**
   - **Tespit:** `modules/fatura/templates/fatura/fatura_print.html` (satır 193–195, 275–296) dövizli düzenlenen faturalarda üst bilgide yalnızca `kur` değerini basmakta, kalem/alt toplam tablosunda **TL karşılığı KDV ve Genel Toplam** tutarlarını yazdırmamaktadır.
   - **Mevzuat Riski:** **VUK md. 215/2-a** uyarınca yurt içi müşterilere yabancı para birimiyle düzenlenen faturalarda Türk parası karşılığının (özellikle KDV tutarı TL karşılığının) belge üzerinde gösterilmesi zorunludur.

### 1.3. Önerilen İyileştirmeler
- `delete_sales_invoice` ve `delete_gelen_fatura` içinde yalnızca **hiç onaylanmamış (`TASLAK` ve resmi sıra no almamış)** kayıtların silinmesine izin verilmeli; `İPTAL` durumundaki faturalar ve `BelgeEkleri` dosyaları için fiziksel silme tamamen kapatılmalıdır.
- `Sevkiyatlar.sevkiyat_tarihi` ile `Faturalar.fatura_tarihi` arasında `> 7 gün` veya **ay taşması** varsa sistem uyarı/blokaj üretmeli; ileri tarihli fatura onayı engellenmelidir.
- `calculate_kur_farki` açık bakiye değerlemesinde varsayılan kur tipi `kur_turu="alis"` olarak güncellenmeli; `KasaBanka` nakit döviz kasaları için `EfektifBuying` desteği eklenmelidir.
- `update_kasa_banka` içinde hareket görmüş hesapların `guncel_bakiye` alanı salt-okunur yapılmalı; açılış farkları yalnızca `ACILIS_BAKIYESI` hareketiyle işlenmelidir.
- Yerel ve bulut yedekleme mimarisinde **günlük (30–90 gün)** rotasyondan bağımsız, **aylık/yıllık GPG şifreli 10 yıllık (3650+ gün, WORM/Object Lock destekli)** saklama politikası tanımlanmalıdır.

---

## 2. Tek Düzen Hesap Planı (TDHP)

### 2.1. Mevcut İşlem Tiplerinin TDHP Eşleştirilebilirlik Matrisi

BmrERP'de genel muhasebe (`Yevmiye Fişi`) tablosu bulunmamakla birlikte, mevcut işlem alt tipleri aşağıdaki TDHP hesap kodlarıyla deterministik olarak eşleştirilebilecek semantik ayrıma sahiptir:

| BmrERP Modülü / Tablo | İşlem Tipi / Alt Tipi | Hedef TDHP Hesap Kodları | Mevcut Eşleşme Durumu |
| :--- | :--- | :--- | :--- |
| `KasaBankaHareketleri` | `Kasa` Tahsilat / Tediye | `100 Kasa` (Alt kırılım: TRY / USD / EUR) | Uygun (Hesap kodu alanı eksik) |
| `KasaBankaHareketleri` | `Banka` Pozitif Bakiye / KMH Kullanımı | `102 Bankalar` / `300 Banka Kredileri (KMH)` | **Riskli** (`102` ve `300` tek `guncel_bakiye` alanında birleşik) |
| `CekSenetler` | `MUSTERI_CEKI` (`PORTFOYDE` / `TAHSILDE` / `CIRO`) | `101 Alınan Çekler` (`101.01` Portföy, `101.02` Tahsil) | Uygun (Şüpheli alacak `128` ayrımı eksik) |
| `CekSenetler` | `FIRMA_CEKI` / `BORC_SENEDI` | `103 Verilen Çekler ve Ödeme Emirleri` / `321 Borç Senetleri` | Uygun (`cek` vs `senet` alt hesap ayrımı gerekli) |
| `Faturalar` | `SATIS_YURTICI` | `120 Alıcılar` (B) / `600 Yurtiçi Satışlar` (A) + `391 Hesaplanan KDV` (A) | Uygun |
| `Faturalar` | `SATIS_IHRACAT` (`3065/11-1a`) | `120 Alıcılar` (B) / `601 Yurtdışı Satışlar` (A) | Uygun |
| `Faturalar` | `SATIS_IHRAC_KAYITLI` (`3065/11-1c`) | `120` (`ara_toplam`) + `192 Diğer KDV (Tecil Edilebilir)` (B) / `600` + `391` (A); GÇB kapanışında `392`/`136` terkin-iade kaydı | **Kısmi** (`192`/`136` muhasebe fiş kırılımı yok) |
| `SatisIadeleri` / `Reklamasyonlar` | `IADE_SATIS` / `REKLAMASYON_KREDI` | `610 Satıştan İadeler` / `611 Satış İskontoları` + `191 Satış İade KDV` (B) / `120` (A) | **Riskli** (İade/reklamasyon kaydında KDV ayrımı yok) |
| `CariHareketleri` | `AVANS_TAHSILATI` / `AVANS_ODEMESI` | `340 Alınan Sipariş Avansları` / `159 Verilen Sipariş Avansları` | **Riskli** (`CariFirmaBakiyeleri` içinde `120`/`320` ile netleştiriliyor) |
| `GelenFaturalar` | `ALIS_HAMMADDE` / `FASON` / `NAKLIYE` / `GENEL` | `150 İlk Madde ve Malzeme` / `153 Ticari Mallar` / `730 GÜG` / `760` / `770` + `191 İndirilecek KDV` (B) / `320 Satıcılar` + `360 Sorumlu Sıfatıyla Ödenecek KDV (KDV-2)` (A) | Kısmi (`GIDER_TIPLERI` var, TDHP hesap eşleme tablosu yok) |
| `KdvIadeDosyalari` / `core/kdv.py` | Devreden KDV / KDV İade Alacağı | `190 Devreden KDV` / `136 Vergi Dairesinden Alacaklar` | Kısmi (Analitik özet var, mahsup fişi yok) |
| `CariHareketleri` / `Faturalar` | `KUR_FARKI_BORC` / `KUR_FARKI_ALACAK` | `646 Kambiyo Kârları` / `656 Kambiyo Zararları` (+ faturalı ise `191`/`391`) | **Riskli** (`KARSI_KESER` akışında `191` KDV tutarı ayrı tutulmuyor) |
| `SabitGiderler` | `KREDI` / `MAAS` / `VERGI` / `KIRA` | `300`/`400` + `780 Finansman Giderleri`; `770` + `335` + `360` + `361` | **Eksik** (Anapara/faiz ve brüt ücret/vergi/SGK kırılımı yok) |

### 2.2. Uyumlu Olanlar
- **Zengin İşlem Alt Tipi Taksonomisi:** `core/accounting.py:CARI_ISLEM_ALT_TIPI_DEFS` (satır 434–471) tahsilat, ödeme, sipariş avansı (`AVANS_TAHSILATI` / `AVANS_ODEMESI`), satış/alış faturası, fason faturası, satış/alış iadesi, reklamasyon kredisi, alınan/verilen çek, kur farkı ve vade farkı işlemlerini ayrı kodlarla sınıflandırır.
- **Alış/Gider Kategorizasyonu ve Stok Maliyet Dağıtımı:** `modules/gelen_fatura/models.py:GIDER_TIPLERI` (`ALIS_HAMMADDE`, `FASON`, `NAKLIYE`, `GUMRUK_IHRACAT`, `ENERJI_BAKIM`, `GENEL`) ve `modules/stok/models.py:MALIYET_TURLERI` (`StokMaliyetKalemleri`) doğal taş maliyet muhasebesi (`150`/`151`/`152`/`730`) için sağlam bir alt yapı sunar.
- **KMH Kullanım Tutarının Hesaplanması:** `core/models.py:KasaBanka.check_and_withdraw` (satır 1244) çekilen tutarın ne kadarının mevduattan (`nakit_kullanilan` -> `102`), ne kadarının KMH kredisinden (`kmh_kullanilan` -> `300`) karşılandığını kuruş hassasiyetiyle hesaplar.

### 2.3. Eksik / Riskli Bulgular

1. **`[Kritik]` Hesap Planı Kodu (`muhasebe_kodu`), Yevmiye Fişi Şeması ve Mali Müşavir Dışa Aktarım Adaptörünün Bulunmaması**
   - **Tespit:** `Cariler`, `KasaBanka`, `Urunler`, `Faturalar`, `GelenFaturalar`, `CekSenetler` ve `SabitGiderler` tablolarının hiçbirinde TDHP alt hesap kodu (ör. `120.01.0042`, `601.01.001`, `102.01.003`) alanı yoktur. Sistemde çift taraflı yevmiye fişi (`Mahsup`, `Tahsil`, `Tediye`) üreten bir muhasebeleştirme katmanı veya Luca / Logo / Mikro / Zirve / e-Defter uyumlu CSV/XML/JSON fiş aktarım servisi bulunmamaktadır (mevcut `core/reporting.py:send_table_export` çıktıları insan okumasına yönelik biçimlendirilmiş tablo raporlarıdır).
   - **Etki:** Mali müşavirin tüm fatura, tahsilat, çek ve kur farkı kayıtlarını muhasebe programına elle yeniden girmesi gerekir; insan hatası ve mutabakat farkı riski yüksektir.

2. **`[Kritik]` Avansların (`159`/`340`) Cari Bakiyede (`120`/`320`) ve KMH Kredisinin (`300`) Banka Mevduatında (`102`) Tek Havuzda Netleştirilmesi**
   - **Tespit:**
     - `AVANS_TAHSILATI` ve `AVANS_ODEMESI` kayıtları doğrudan `CariFirmaBakiyeleri` tablosundaki tek bakiyeyi güncellemektedir (`core/accounting.py:create_cari_hareket_entry`). Bilanço tarihinde henüz faturası kesilmemiş sipariş avansları ile faturalı ticari alacak/borçlar birbirinden ayrılamamaktadır.
     - `KasaBanka.guncel_bakiye` negatif olduğunda `300 Banka Kredileri (KMH)` pasif karakterli bir borç hesabı olmasına rağmen `102 Bankalar` aktif hesabı altında eksi bakiye olarak görünmekte; `check_and_withdraw` fonksiyonunun hesapladığı `kmh_kullanilan` kırılımı `KasaBankaHareketleri` tablosunda kalıcı sütun olarak saklanmamaktadır.
   - **Mevzuat Riski:** MSUGT (Tek Düzen Muhasebe Sistemi) bilanço ilkeleri uyarınca aktif ve pasif hesaplar (`102` ile `300`, `120` ile `340`, `159` ile `320`) mahsup edilerek tek kalemde gösterilemez.

3. **`[Orta]` Cari Ekranından Girilen Alış/İade/Kur Farkı Kayıtlarında ve Sabit Giderlerde KDV / Faiz / Vergi Kırılımı Eksikliği**
   - **Tespit:**
     - `CariHareketleri` tablosunda `matrah`, `kdv_orani`, `kdv_tutari` sütunları yoktur. Cari modülünden doğrudan `ALIS_FATURASI`, `IADE_SATIS`, `IADE_ALIS` veya karşı tarafın kestiği kur farkı (`execute_kur_farki_islem` -> `KARSI_KESER`, `modules/cari/services.py:3032`) girildiğinde yalnızca brüt tutar kaydedilmekte, `191`/`391` KDV ayrımı kaybolmaktadır.
     - `SabitGiderler` (`core/models.py:2166`) kredi taksitlerinde anapara (`300`/`400`) ile faiz/BSMV (`780`) ayrımını; personel ödemelerinde brüt ücret (`770`/`720`), net ücret (`335`), gelir/damga vergisi (`360`) ve SGK primi (`361`) kırılımını tutmamaktadır.

4. **`[Orta]` Dövizli Hareketlerde Kalıcı TL Tutar (`tl_borc` / `tl_alacak`) Sütunlarının Tutulmaması**
   - **Tespit:** `CariHareketleri`, `Faturalar` ve `GelenFaturalar` tablolarında döviz tutarı ve `kur` saklanmakta, TL karşılıkları raporlama anında `doviz_tutar * kur` çarpımıyla dinamik hesaplanmaktadır.
   - **Mevzuat Riski:** Satır bazlı yuvarlama (`ROUND_HALF_UP`) ile belge toplamı çarpımı arasındaki `0,01 TRY` kuruş farkları yevmiye fişinde Borç = Alacak dengesini bozar.

5. **`[Düşük]` Hizmet / Nakliye / Sigorta Satış Gelirlerinin `600`/`601` Altında Ürün Satışından Ayrıştırılmaması**
   - **Tespit:** `FaturaKalemleri` (`modules/fatura/models.py:138`) satırlarında mal satışı ile navlun/sigorta yansıtma veya hizmet kalemini ayıran bir `kalem_tipi` (`MAL` / `HIZMET` / `NAVLUN`) alanı bulunmamaktadır.

### 2.4. Önerilen İyileştirmeler
- Ana kartlara (`Cariler`, `KasaBanka`, `Urunler`) ve işlem şablonlarına parametrik `tdhp_hesap_kodu` alanı ile merkezi bir `MuhasebeEslestirmeKurallari` tablosu eklenmelidir.
- Her onaylı finansal işlemden (`Faturalar`, `GelenFaturalar`, `CariHareketleri`, `KasaBankaHareketleri`, `CekSenetHareketleri`) Borç = Alacak kontrolü yapan sanal veya kalıcı **`YevmiyeFisi` / `YevmiyeSatiri` dışa aktarım servisi** (Excel/CSV/XML — Luca/Logo/Mikro şablonlu) geliştirilmelidir.
- `CariFirmaBakiyeleri` veya raporlama katmanında `faturali_bakiye` (`120`/`320`) ile `avans_bakiyesi` (`159`/`340`) ayrıştırılmalı; `KasaBankaHareketleri` üzerine `kmh_kullanilan_tutar` alanı eklenmelidir.
- Tüm dövizli hareket ve fatura tablolarına işlem anında yuvarlanmış kalıcı `tl_matrah`, `tl_kdv_tutari` ve `tl_genel_toplam` (`tl_borc` / `tl_alacak`) sütunları eklenmelidir.

---

## 3. KDV Kanunu

### 3.1. Uyumlu Olanlar
- **Doğrudan İhracat (`3065/11-1a`) ve İhraç Kayıtlı Teslim (`3065/11-1c`) Hesaplama Motoru:**
  - `SATIS_IHRACAT` tipinde KDV oranı `%0` zorlanır ve TCMB Döviz Alış kuru uygulanır (`modules/fatura/services.py:508–510`).
  - `SATIS_IHRAC_KAYITLI` tipinde KDV hesaplanır (`kdv_tutari = ara_toplam * kdv_orani`), ancak `genel_toplam = ara_toplam` olarak kurgulanarak KDV'nin alıcıdan tahsil edilmemesi (tecil-terkin mekanizması) doğru biçimde sağlanır (`modules/fatura/services.py:511–512`, `modules/siparis/models.py:292–305`).
- **İhraç Kayıtlı Satışlarda 90 + 90 Gün Yasal Süre Takibi:** `core/gcb.py:compute_ihrac_kayitli_sure_bilgisi` (satır 213–315) KDV Kanunu md. 11/1-c hükmüne birebir uygun olarak **fatura tarihini izleyen 3. takvim ayının son gününü** yasal süre sonu olarak hesaplar; vergi dairesinden alınan `+90 gün` ek süreyi (`ihrac_kayitli_ek_sure`) destekler, GÇB `fiili_ihrac_tarihi` girildiğinde dosyayı kapatır ve `30 / 15 / 7` gün kala otomatik uyarı üretir (`core/kdv.py:list_ihrac_kayitli_uyarilar`).
- **Yüklenilen KDV Tavan Kontrolü ve GÇB/Alış Faturası İzolasyonu:**
  - `core/kdv.py:create_yuklenilen_kdv_kalemi` (satır 1246–1266), bir `GelenFaturalar` kaydından farklı dönemlere veya farklı GÇB'lere dağıtılan toplam yüklenilen KDV'nin, ilgili alış faturasının toplam TL KDV tutarını (`max_fatura_kdv_try`) **1 kuruş dahi aşmasını engeller**.
  - Yüklenilen KDV'de kullanılmış bir alış faturasının iptal edilmesi, silinmesi veya KDV tutarının dağıtılan tutarın altına düşürülmesi servis katmanında bloklanır (`modules/gelen_fatura/services.py:570–581, 752, 832`).
- **Otomatik KDV Dönem Kilidi (`Ayın 29'u`) ve Yetki Korumalı Kilit Açma Denetim İzi:**
  - `core/config.py:78` (`OTOMATIK_KDV_KILIT_GUNU = 29`) ve `core/kdv.py:_resolve_effective_kdv_lock_state` (satır 105–125), beyanname günü sonrasında (ayın 29'undan itibaren bir önceki ayı, 2 ay ve daha eski tüm dönemleri her zaman) otomatik kilitler.
  - İstisnai olarak kilidin açılması (`kilidi_acildi = True`) yalnızca `ADMIN`, `YÖNETİCİ` veya `MUHASEBE` rollerine açıktır (`require_kdv_kilidi_manager`) ve `DenetimKayitlari` tablosuna `KDV_DONEM_KILIDI_AC` kaydı düşer (`core/kdv.py:449–464`).

### 3.2. Eksik / Riskli Bulgular

1. **`[Kritik]` Satış Faturalarında KDV Tevkifatı, Satır Bazlı KDV Oranı ve KDV İstisna Kodu Alanlarının Bulunmaması**
   - **Tespit:**
     - `Siparisler` modelinde `kdv_istisna_durumu = "TEVKIFATLI"` ve `tevkifat_orani` desteklenmesine (`modules/siparis/models.py:69, 308–339`) ve `GelenFaturalar` modelinde `tevkifat_orani` / `tevkifat_tutari` bulunmasına rağmen, **`Faturalar` ve `FaturaKalemleri` (`modules/fatura/models.py`) tablolarında `tevkifat_orani`, `tevkifat_tutari`, `tevkifat_kodu`, `istisna_kodu` (ör. `301`, `302`, `351`) ve satır bazlı `kdv_orani` alanları yoktur!**
     - Daha kritiği, `modules/fatura/services.py:create_draft_invoice_from_shipment` (satır 920–926) tevkifatlı veya KDV muaf bir siparişten fatura taslağı üretirken sessizce düz `SATIS_YURTICI` (%20 tam KDV) faturasına dönüştürmektedir.
     - Ayrıca `fatura_print.html` çıktısında `3065/11-1c` ihraç kayıtlı faturalar için KDVGUT (II/A-8.3) uyarınca zorunlu olan *"3065 sayılı KDV Kanununun (11/1-c) maddesi hükümlerine göre, ihraç edilmek şartıyla teslim edildiğinden, KDV tahsil edilmemiştir."* yasal şerhi yer almamaktadır.

2. **`[Kritik]` KDV Dönem Kilidinin (`assert_kdv_donemi_acik`) Kur Farkı Faturaları, Satış İadeleri, Reklamasyonlar ve Yüklenilen KDV İşlemlerinde Atlanması**
   - **Tespit:**
     1. `core/inventory.py:create_kur_farki_sales_invoice_core` (satır 2852) doğrudan `ONAYLANDI` durumunda satış faturası oluştururken `assert_kdv_donemi_acik` kontrolünü **çağırmamaktadır**; kilitli geçmiş bir KDV dönemine kur farkı faturası kesilebilmektedir.
     2. `modules/cari/services.py:execute_kur_farki_islem` içinde kur farkı aleyhte olduğunda (`KARSI_KESER`, satır 3032) `GelenFaturalar` kaydı oluşturulmadan yalnızca `CariHareketleri` satırı yazıldığı için, hesaplanan `kdv_try` tutarı `calculate_monthly_kdv_summary` içindeki **`indirilecek_kdv` toplamına hiç girmemektedir**.
     3. `SatisIadeleri` (`modules/reklamasyon/services.py:create_satis_iadesi`, satır 544) ve `Reklamasyonlar` tablolarında `kdv_orani` / `kdv_tutari` alanları yoktur, KDV dönem kilidi kontrol edilmemekte ve yurtiçi satış iadelerinin KDV'si (**KDV Kanunu md. 35**) aylık KDV özetindeki `indirilecek_kdv` hesabına yansımamaktadır.
     4. `core/kdv.py:create_yuklenilen_kdv_kalemi` (satır 1175) ve `delete_yuklenilen_kdv_kalemi` (satır 1308) kilitli bir KDV döneminin yüklenilen KDV listesini dönem kilidi kontrolü olmadan değiştirebilmekte; ayrıca `set_kdv_donem_kilidi(kilitli=False)` çağrısında boş `aciklama` ile kilit açılabilmektedir.

3. **`[Orta]` Kur Farkı KDV Hesabında KDV Dahil Tutar Üzerinden Hariç (%20 Ek) KDV Hesaplama Riski ve İhraç Kayıtlı Kur Farkı İstisnası**
   - **Tespit:**
     - `modules/cari/services.py:calculate_kur_farki` (satır 2483, 2554) açık bakiye veya fatura eşleştirmesinde kur farkını KDV dahil `genel_toplam` üzerinden hesaplamakta, ancak varsayılan parametreyi `kdv_modu="HARIC"` olarak almaktadır. Kullanıcı elle `DAHIL` seçmezse, zaten %20 KDV içeren kur farkı tutarının üzerine bir kez daha %20 KDV eklenmektedir (**KDV Kanunu md. 24/c** uyarınca bedelin tahsil edildiği tarihteki toplam kur farkı KDV dahil iç yüzde ile ayrıştırılmalıdır).
     - Aynı fonksiyonda yurtiçi yerleşik müşteriye kesilmiş **İhraç Kayıtlı (`3065/11-1c`)** faturaların kur farkında, müşteri `TR` kodlu olduğu için (`_is_domestic_cari == True`) kaynak faturanın ihraç kayıtlı rejimi kontrol edilmeden doğrudan %20 KDV uygulanmaktadır (KDVGUT II/A-8.9 lehte/aleyhte kur farkı terkin kuralları göz ardı edilmektedir).

4. **`[Orta]` Gelen Tevkifatlı Faturalarda Yüklenilen KDV Tavanı ve GİB İVDB Yüklenilen KDV Liste Sütunları**
   - **Tespit:**
     - `GelenFaturalar` üzerinde tevkifat olduğunda satıcıya ödenen KDV (`kdv_tutari - tevkifat_tutari`) ile alıcının KDV-2 beyannamesiyle beyan edip KDV-1'de indirdiği `tevkifat_tutari` farklı hukuki koşullara tabidir (KDVGUT I/C-2.1.5: KDV-2 tahakkuk/ödeme kontrolü). `YuklenilenKdvKalemleri` bu ayrımı doğrulamamaktadır.
     - `modules/finans/routes.py:kdv_iade_export` (satır 930–939) GİB İnternet Vergi Dairesi (İVDB) standart Yüklenilen KDV Excel şablonundaki zorunlu sütunları (`Satıcının VKN/TCKN`, `Fatura Seri-Sıra No`, `Mal/Hizmet Cinsi`, `Miktar`, `Bünyeye Giren Mal/Hizmet Matrahı`, `İhracat Matrahına Göre Azami İade Oranı [%20] Tavan Kontrolü`) içermemektedir.

5. **`[Düşük]` İhraç Kayıtlı Satışlarda Süresinde İhraç Edilemeyen Faturalar İçin Cezalı/Gecikme Zammı İzleme Durumu**
   - **Tespit:** 90+90 günlük sürede GÇB ile kapanmayan `SATIS_IHRAC_KAYITLI` faturalar uyarı listesinde `SURESI_ASILDI` olarak gösterilmekte, ancak tecil edilen KDV'nin vergi dairesine ödenmesi ve alıcıya rücu faturası/dekontu kesilmesi için özel bir kapanış/rücu iş akışı bulunmamaktadır.

### 3.3. Önerilen İyileştirmeler
- `Faturalar` ve `FaturaKalemleri` modellerine satır bazlı `kdv_orani`, `tevkifat_kodu`, `tevkifat_orani`, `tevkifat_tutari` ve `kdv_istisna_kodu` alanları eklenmeli; `create_draft_invoice_from_shipment` sipariş üzerindeki tevkifat/istisna bilgilerini birebir faturaya taşımalıdır.
- `fatura_print.html` şablonuna `SATIS_IHRAC_KAYITLI` (`3065/11-1c`), `SATIS_IHRACAT` (`3065/11-1a`) ve tevkifatlı faturalar için zorunlu yasal istisna/tevkifat şerhleri otomatik basılacak şekilde eklenmelidir.
- `create_kur_farki_sales_invoice_core`, `create_satis_iadesi`, `approve_reklamasyon`, `create_yuklenilen_kdv_kalemi` ve `delete_yuklenilen_kdv_kalemi` fonksiyonlarının tamamına `assert_kdv_donemi_acik` kontrolü eklenmeli; dönem kilidi açılırken en az 10 karakterlik zorunlu gerekçe şartı getirilmelidir.
- Karşı tarafın kestiği kur farkı faturaları (`KARSI_KESER`) otomatik olarak `GelenFaturalar` tablosu üzerinden geçirilmeli ve `calculate_kur_farki` fonksiyonunda varsayılan mod `kdv_modu="DAHIL"` yapılarak kaynak faturanın `fatura_tipi` (`SATIS_IHRAC_KAYITLI` / `SATIS_IHRACAT`) dikkate alınmalıdır.

---

## 4. e-Belge (e-Fatura / e-Arşiv / e-İrsaliye)

### 4.1. Uyumlu Olanlar
- **Temel Ticari ve Dış Ticaret Referans Alanları:**
  - `Firmalar` ve `Cariler` üzerinde `vergi_no`, `vergi_dairesi`, ISO 3166-1 alpha-2 `ulke_kodu` (`Ulkeler` referans tablosu) alanları mevcuttur (`core/models.py:217, 505`).
  - İhracat belgeleri için kritik olan `gtip_kodu`, `TeslimSekilleri` (Incoterms: `FOB`, `CIF`, `EXW` vb.), `OdemeSekilleri`, `yukleme_limani`, `varis_limani`, `konteyner_no`, `muhur_no`, banka `iban` ve `swift_kodu` ile `GcbKayitlari` (`gcb_no`, `tescil_tarihi`, `fiili_ihrac_tarihi`) veri modelinde yer almaktadır (`modules/fatura/models.py`, `modules/sevkiyat/models.py`, `core/models.py`).

### 4.2. Eksik / Riskli Bulgular

1. **`[Kritik]` UBL-TR 2.1 Zorunlu Zarf / Belge Kimlik Alanlarının (`UUID/ETTN`, `Senaryo`, `16 Haneli GİB Belge No`, `PK/GB Etiketi`) Bulunmaması**
   - **Tespit:**
     - `Faturalar`, `GelenFaturalar` ve `Sevkiyatlar` tablolarında 36 karakterlik **`ettn` / `uuid`** (RFC 4122 GUID) alanı yoktur.
     - UBL-TR `cbc:ProfileID` (**Senaryo**: `TEMELFATURA`, `TICARIFATURA`, `IHRACAT`, `EARSIVFATURA`, `KAMU`) ve `cbc:InvoiceTypeCode` (`SATIS`, `IADE`, `TEVKIFAT`, `ISTISNA`, `IHRACKAYITLI`, `OZELMATRAH`) ayrımları mevcut değildir.
     - Mevcut otomatik fatura numarası formatı `{KISA}-FTR-{YYMMDD}{NN}` (ör. `BMR-FTR-26122501`, `modules/fatura/services.py:_generate_fatura_no` satır 159) tire (`-`) içermekte ve günlük sıfırlanmaktadır. GİB e-Fatura / e-Arşiv XSD şeması **tam 16 karakterli alfanümerik `3 Hane Seri + 4 Hane Yıl + 9 Hane Müteselsil Sıra`** (`^[A-Z0-9]{3}20[0-9]{2}[0-9]{9}$`, ör. `BMR2026000000001`) formatını zorunlu kılar; mevcut numaralar entegratör API'sinden XSD hatasıyla döner.
     - `Cariler` ve `Firmalar` üzerinde **`e_fatura_mukellefi_mi`**, **`gib_gb_etiketi` (`urn:mail:...`)**, **`gib_pk_etiketi`**, **`e_arsiv_gonderim_tipi` (`ELEKTRONIK` / `KAGIT`)** ve entegratör durum takibi (`gib_durum_kodu`, `zarf_uuid`) alanları yoktur.

2. **`[Kritik]` VKN (10 Hane) / TCKN (11 Hane + Kişi Ad/Soyad) Algoritmik Doğrulaması ve Yapısal Adres Eksikliği**
   - **Tespit:**
     - `Cariler.vergi_no` ve `Firmalar.vergi_no` `String(32)` nullable tanımlıdır ve `modules/master_data/services.py` içinde hiçbir uzunluk veya checksum doğrulaması yapılmamaktadır (hatta `tr_upper_opt` ile serbest metin kabul edilmektedir).
     - Gerçek kişi mükelleflerde (11 haneli TCKN) UBL-TR `cac:AccountingCustomerParty/cac:Party/cac:Person` altında **`FirstName` (Ad)** ve **`FamilyName` (Soyad)** alanlarının ayrı gönderilmesi zorunludur; `Cariler` tablosunda yalnızca tekil `unvan` alanı vardır. Yurtdışı müşteriler için GİB standart yabancı VKN (`2222222222` / `11111111111`) üretim kuralı da tanımlı değildir.
     - **`Cariler` tablosunda açık sokak/cadde adresi (`adres`), `ilce` ve `posta_kodu` sütunları hiç bulunmamaktadır** (`core/models.py:505` üzerinde yalnızca `sehir` ve `ulke` vardır); UBL-TR `cac:PostalAddress` zorunlu şema doğrulamasından geçemez.

3. **`[Orta]` GİB İhracat e-Faturası (`ProfileID=IHRACAT`) ve UN/ECE Birim Kodu Eşleştirmesi Eksikleri**
   - **Tespit:**
     - Ticaret Bakanlığı (GTB) tek pencere entegrasyonlu **İhracat e-Faturası**nda her fatura satırında (`cac:InvoiceLine`) **12 haneli GTİP kodu**, **kap cinsi (`PackageTypeCode`)**, **kap adedi**, **teslim şekli (`Incoterms`)** ve **gönderim şekli (`TransportModeCode`: Deniz `1`, Karayolu `3`, Hava `4`)** zorunludur. Mevcut sistemde `FaturaKalemleri` üzerinde `gtip_kodu`, `kap_cinsi`, `kap_adedi` yoktur ve `core/gcb.py:ONERILEN_GTIP_KODLARI` yalnızca 6 haneli HS kodları (`6802.21`) içermektedir (ayrıca `fatura_print.html:228` üzerinde GTİP girilmemişse sabit `6802.21 / 2515.12` basılmaktadır).
     - Ölçü birimleri veritabanında `"M2"`, `"M3"`, `"TON"`, `"ADET"` olarak tutulmakta, UBL-TR **UN/ECE Recommendation 20** uluslararası birim kodları (`MTK`, `MTQ`, `TNE`, `C62` / `NIU`) karşılıkları bulunmamaktadır.

4. **`[Orta]` e-İrsaliye (`DespatchAdvice`) Zorunlu Sevk Saati, Taşıyıcı VKN ve Yapısal Şoför TCKN Eksikliği**
   - **Tespit:** `Sevkiyatlar` (`modules/sevkiyat/models.py:39`) tablosunda `sevkiyat_tarihi`, `irsaliye_no`, `arac_plaka` ve tek bir serbest metin `sofor_bilgisi` alanı vardır. GİB e-İrsaliye şemasında zorunlu olan **`fiili_sevk_saati` (`DespatchTime`)**, şoför **`ad`**, **`soyad`**, **11 haneli `sofor_tckn`** (veya nakliye firması **`tasiyici_vkn` + `tasiyici_unvan`**), **`dorse_plaka`** ve yapısal **`teslimat_adresi` (`ilce`, `sehir`, `ulke`)** alanları eksiktir.

5. **`[Düşük]` Gelen e-Fatura (`TICARIFATURA`) 8 Günlük Kabul / Red Süresi Takibi**
   - **Tespit:** `GelenFaturalar` modülü manuel veri girişi üzerine kuruludur; UBL-TR XML içe aktarma (import) ve TTK md. 21/2 ile e-Fatura kılavuzu kapsamındaki **8 günlük Ticari e-Fatura Kabul/Red** yanıt süresi takibi bulunmamaktadır.

### 4.3. Önerilen İyileştirmeler
- `Cariler` tablosuna `adres`, `ilce`, `posta_kodu`, `kisi_ad`, `kisi_soyad`, `e_fatura_mukellefi`, `pk_etiketi`, `mersis_no` sütunları eklenmeli; `TR` uyruklu carilerde 10 haneli VKN / 11 haneli TCKN modüler aritmetik doğrulaması devreye alınmalıdır.
- `Faturalar` ve `Sevkiyatlar` tablolarına `ettn_uuid` (`uuid4`), `ubl_senaryo`, `ubl_fatura_tipi`, `gib_belge_no` (16 hane seri+yıl+sıra sayacı) ve `gib_durum` alanları; `FaturaKalemleri` tablosuna ise `gtip_kodu` (12 hane), `kap_cinsi`, `kap_adedi` ve UN/ECE birim dönüşüm haritası (`core/ubl_constants.py`) eklenmelidir.
- `Sevkiyatlar` modeline `fiili_sevk_saati`, `dorse_plaka`, `sofor_ad`, `sofor_soyad`, `sofor_tckn`, `tasiyici_vkn`, `tasiyici_unvan` ve yapısal sevk adresi alanları eklenmelidir; `fatura_print.html:228` üzerindeki sabit `6802.21 / 2515.12` fallback kaldırılmalıdır.

---

## 5. Türk Ticaret Kanunu (TTK)

### 5.1. Uyumlu Olanlar
- **Açık Firma Seçimi ve Oturum İzolasyonu (`FRM-001` / `FRM-002`):**
  - `core/auth.py:551–553` kullanıcının tek firmada yetkisi olsa dahi otomatik firma seçimi yapmaz; kullanıcıyı açıkça aktif firma seçmeye zorlar.
  - `KullaniciFirmaYetkileri` ile kullanıcı rolleri ve modül/kart yetkileri firma bazında ayrı tanımlanır; yetki veya şifre değiştiğinde `oturum_surum` artırılarak açık oturumlar anında düşürülür (`core/auth.py:500–519`).
  - `CariFirmaBakiyeleri` tablosu cari bakiyeleri `(firma_id, cari_id, para_birimi)` bazında izole eder; detay ve yazma uçlarında `verify_record_company` ile çapraz firma erişimi `404` ile engellenir.
- **Görev ve Veri Gizliliği Kontrolleri (Maliyet & İndirim Koruması):** `core/auth.py` üzerindeki `stok_maliyet` yetkisi depo/operasyon rollerinden birim maliyetleri gizler; `reklamasyon_indirim_onay` bayrağı ise sevkiyat biriminin reklamasyon/indirim onaylamasını kesin olarak engeller.
- **Çek Koçanı, Zayi Yaprak, Ciro ve Karşılıksız Çek Zinciri:**
  - `CekKocanlari` ve `CekKocanZayileri` (`core/models.py:1680, 1744`) banka çek defteri yapraklarını seri/aralık bazında izler ve iptal/zayi yaprakları gerekçesiyle kayıt altına alır.
  - `modules/ceksenet/services.py:mark_cek_senet_bounced` (satır 1215–1341), ciro edilmiş bir müşteri çeki karşılıksız çıktığında hem müşteriyi yeniden borçlandırır hem de çekin ciro edildiği tedarikçiyi aynı atomik transaction içinde yeniden alacaklandırır.
- **Çift Dilli (`TR` / `EN`) Ticari Belgeler ve Güvenli Belge Ekleri Arşivi:** Hesap ekstresi (`ekstre_print.html`), Commercial Invoice, Packing List ve Credit Note çıktıları çift dilli üretilebilmekte; ıslak imzalı belge/GÇB/dekont taramaları magic-byte doğrulamalı `BelgeEkleri` arşivinde (`core/attachments.py`) saklanmaktadır.

### 5.2. Eksik / Riskli Bulgular

1. **`[Kritik]` Çoklu Firma (`FRM-001` / `FRM-002`) Ana Veri Sızıntısı ve Global `unique=True` Belge Numarası Çakışmaları**
   - **Tespit:**
     - `Cariler` ve `Urunler` modellerinde `firma_id` alanı `nullable=True` bırakılmış olup `modules/master_data/services.py:list_cariler` (satır 56) ve `list_urunler` (satır 356) aktif `firma_id` filtresi uygulamamaktadır. Bu nedenle `FRM-002` firmasındaki `master_data:yazma` yetkili bir kullanıcı `FRM-001`'in müşteri listesini görebilmekte, cari unvan/vergi no/aktiflik durumunu değiştirebilmektedir. Benzer şekilde `CariKisiler` ve `CariTemaslar` sorguları `firma_id IS NULL` kayıtlarını tüm firmalara açmakta (`modules/cari/services.py:1493, 1504`), `DenetimKayitlari` ise `firma_id IS NULL` loglarını herhangi bir firmanın yöneticisine göstermektedir (`core/audit.py:129`).
     - `Siparisler` ve `GcbKayitlari` doğru biçimde `UniqueConstraint("firma_id", ...)` kullanırken; **`Faturalar.fatura_no`, `Sevkiyatlar.sevkiyat_no`, `CekSenetler.portfoy_no`, `Reklamasyonlar.reklamasyon_no`, `SatisIadeleri.iade_no`, `KonsinyeKayitlari.konsinye_no`, `KasaBanka.hesap_kodu`, `Depolar.depo_kodu` ve `StokLotlari.lot_no` global `unique=True` tanımlıdır**. Üstelik `CN-2026-0001`, `IADE-2026-0001` ve `KNS-2026-0001` sayaçlarında firma kısa kodu öneki de bulunmadığından iki ayrı tüzel kişilik (`FRM-001` ve `FRM-002`) aynı veritabanında birbirinin sıra numarasını tüketmekte veya `IntegrityError` riski taşımaktadır.
   - **Mevzuat Riski:** **TTK md. 64** uyarınca her tacirin (her ayrı tüzel kişiliğin) ticari defter, belge sırası ve müşteri ticari sırları birbirinden tam izole olmak zorundadır.

2. **`[Orta]` Kıymetli Evrak (Çek/Senet — TTK md. 776–823 & 5941 Sayılı Çek Kanunu) Alan ve Tahsil Kuru Eksikleri**
   - **Tespit:**
     - **3. Kişi Ciro Çekleri (Asıl Keşideci Bilgisi):** Müşterinin kendi çeki yerine müşterisinden ciro yoluyla aldığı bir çeki firmamıza vermesi halinde `CekSenetler` (`core/models.py:1512`) yalnızca çeki bize veren carinin kimliğini (`kesideci_cari_id`) tutmakta; **5941 sayılı Çek Kanunu** uyarınca zorunlu olan **asıl keşideci unvanı, asıl keşideci VKN/TCKN, MERSİS/karekod no, keşide yeri ve avalist** bilgilerini saklamamaktadır.
     - **Kısmi Ödeme / Banka Sorumluluk Tutarı & Hukuki Takip:** Karşılıksız çekte muhatap bankanın kanuni garanti ödemesi (`banka sorumluluk tutarı`), kısmi tahsilat, `PROTESTO_EDILDI`, `ICRA_TAKIBINDE` (`128 Şüpheli Ticari Alacaklar` / `129 Karşılık`) ve bankaya `TEMINATTA` / `ISKONTODA` statüleri bulunmamaktadır.
     - **Dövizli Çek Tahsilinde Kur Farkı Kaybı:** `modules/ceksenet/services.py:settle_cek_senet` (satır 1041) dövizli bir çek TRY banka hesabına tahsil edilirken tahsil gününün kuru yerine çekin ilk alındığı gündeki `cek.uygulanan_kur` değerini kullanmakta ve aradaki `646`/`656` kambiyo kâr/zararını hesaplamamaktadır.

3. **`[Orta]` Konsinye (`KonsinyeKayitlari`) İş Akışında Mülkiyet/Stok Ayrımı ve Mutabakat Belgelerinin Hukuki İspat Gücü**
   - **Tespit:**
     - **Konsinye Mülkiyet Çelişkisi:** TTK ve TBK uyarınca konsinye teslimde malın mülkiyeti konsinyatöre (satıcıya) aittir; sevk yalnızca **Konsinye Sevk İrsaliyesi** ile yapılır, stok "Müşterideki Konsinye Stok (`157` / Konsinye Depo)" statüsünde izlenir ve satış faturası yalnızca konsinye mal üçüncü kişiye satıldığında (satıştan itibaren 7 gün içinde) kesilir. Mevcut `KonsinyeKayitlari` (`modules/reklamasyon/services.py:837`) ise stok lotlarını özel bir konsinye deposuna taşımamakta, hatta `kaynak_fatura_id` bağlanarak oluşturulduğunda satış faturası ve cari borç çoktan doğmuş olmaktadır (bu durum hukuken konsinye değil vadeli/açık hesap satıştır). Ayrıca satılamayan konsinye malın iade alınması akışı yoktur ve `delete_konsinye_satisi` (satır 1219) satış bildirimi satırını fiziksel olarak silmektedir.
     - **Cari Mutabakat İspat Gücü (TTK md. 94 & HMK md. 199–206):** Cari ekstre çıktısı (`ekstre_print.html`) mevcut olmakla birlikte, dönem sonu bakiyesini dondurup SHA-256 özeti, tekil doğrulama kodu, karşı taraf onay zaman damgası / IP / e-posta veya KEP/e-İmza kanıtıyla saklayan resmi bir **Cari Bakiye & BA/BS Mutabakat Mektubu** modülü bulunmamaktadır.

4. **`[Orta]` Fatura ve Ödeme Onaylarında Görevler Ayrılığı (`Maker-Checker` / Çift İmza) Eksikliği**
   - **Tespit:** `finans:yazma` yetkisine sahip tek bir kullanıcı kendi oluşturduğu faturayı kendisi onaylayabilmekte (`fatura_approve`, `gelen_fatura_approve`) ve üst limit kontrolü olmaksızın ödeme/tahsilat (`record_cari_payment`) çıkabilmektedir.

5. **`[Düşük]` Basılı Ticari Belgelerde TTK md. 39/2 Zorunlu Tacir Künyesi Alanlarının Eksikliği**
   - **Tespit:** **TTK md. 39/2** uyarınca sermaye şirketlerinin düzenlediği tüm ticari mektup ve faturalarda `MERSİS numarası`, `Ticaret Sicil Müdürlüğü / Sicil No` ve (internet sitesi yükümlülüğü varsa) `tescilli internet sitesi adresi` gösterilmelidir. `Firmalar` (`core/models.py:217`) tablosunda ve `fatura_print.html` / `ekstre_print.html` şablonlarında bu alanlar bulunmamaktadır.

### 5.3. Önerilen İyileştirmeler
- Belge ve kart tekillik kısıtlarının tamamı (`Faturalar`, `Sevkiyatlar`, `CekSenetler`, `Reklamasyonlar`, `SatisIadeleri`, `KonsinyeKayitlari`, `KasaBanka`, `Depolar`, `StokLotlari`) `UniqueConstraint("firma_id", "<kod_alani>")` yapısına çekilmeli; `Cariler` ve `Urunler` için ya `firma_id` zorunlu yapılmalı ya da `CariFirmaYetkileri` ara tablosuyla firmalar arası müşteri listesi görünürlüğü sınırlandırılmalıdır.
- `CekSenetler` tablosuna `asil_kesideci_unvan`, `asil_kesideci_vkn`, `keside_yeri`, `karekod_no`, `kismi_tahsil_tutari` alanları ile `TEMINATTA`, `PROTESTO_EDILDI`, `TAKIPTE` statüleri eklenmeli; `settle_cek_senet` tahsil tarihindeki kur üzerinden kambiyo farkı üretmelidir.
- Konsinye modülü `Konsinye Sevk İrsaliyesi -> Konsinye Depo Stok Transferi -> Satış Bildirimi Geldiğinde Otomatik Fatura Taslağı` veya `Konsinyeden İade` akışına kavuşturulmalı; `Firmalar` modeline `mersis_no`, `ticaret_sicil_no`, `web_sitesi` eklenerek tüm baskı şablonlarına yansıtılmalıdır.
- Dönem sonu için zaman damgalı ve PDF/ek kanıt eklenebilir `CariMutabakatlar` tablosu ve mutabakat mektubu şablonu eklenmelidir.

---

## Önceliklendirilmiş Canlıya Geçiş Öncesi / Sonrası Aksiyon Listesi

### Faz 1 — Canlıya Geçiş Öncesi Zorunlu Aksiyonlar (`Kritik` Mevzuat ve Veri Bütünlüğü Blokajları)

| Öncelik | Aksiyon Başlığı | İlgili Mevzuat | Hedef Dosya / Katman |
| :---: | :--- | :---: | :--- |
| **P0-1** | **İptal edilmiş (`İPTAL`) resmi faturaların ve `BelgeEkleri` dosyalarının fiziksel silinmesini (`Hard Delete`) kapat;** silmeye yalnızca hiç onaylanmamış `TASLAK` kayıtlarda izin ver. | VUK md. 227, 231, 253 | `modules/fatura/services.py:delete_sales_invoice`, `modules/gelen_fatura/services.py:delete_gelen_fatura` |
| **P0-2** | **Çoklu firma (`FRM-001` / `FRM-002`) izolasyonunu tamamla:** Belge numaralarındaki global `unique=True` kısıtlarını `(firma_id, belge_no)` bileşik tekilliğine çevir, `CN`/`IADE`/`KNS` sayaçlarına firma kısa kodu ekle ve `Cariler`/`Urunler`/`CariKisiler` sorgularında firma görünürlük sızıntısını kapat. | TTK md. 64 | `core/models.py`, `modules/fatura/models.py`, `modules/sevkiyat/models.py`, `modules/master_data/services.py` |
| **P0-3** | **KDV dönem kilidi (`assert_kdv_donemi_acik`) kaçaklarını kapat:** Kur farkı faturası (`create_kur_farki_sales_invoice_core`), satış iadesi, reklamasyon onayı ve yüklenilen KDV ekleme/silme servislerine dönem kilidi kontrolü ile kilit açmada zorunlu gerekçe şartı ekle. | KDV Kanunu md. 41, VUK | `core/inventory.py`, `core/kdv.py`, `modules/reklamasyon/services.py` |
| **P0-4** | **Satış faturalarına KDV tevkifatı, satır bazlı KDV oranı, istisna kodu ve basılı `3065/11-1c` şerhi + dövizli faturada TL karşılık gösterimini ekle;** siparişten faturaya tevkifat aktarım kaybını düzelt ve `fatura_print.html` sabit GTİP fallback'ini kaldır. | KDV Kanunu md. 9, 11/1-c; VUK md. 215 | `modules/fatura/models.py`, `modules/fatura/services.py`, `modules/fatura/templates/fatura/fatura_print.html` |
| **P0-5** | **Kur farkı ve dönem sonu değerleme hesaplamalarını düzelt:** Açık bakiye dönem sonu değerlemesinde TCMB `alis` kurunu, yurtiçi kur farkı KDV hesabında varsayılan `DAHIL` (iç yüzde) modunu ve karşı taraf kur farkında (`KARSI_KESER`) `GelenFaturalar` (`191 İndirilecek KDV`) entegrasyonunu devreye al. | VUK md. 280, KDV Kanunu md. 24/c | `modules/cari/services.py:calculate_kur_farki`, `execute_kur_farki_islem` |
| **P0-6** | **Sevk irsaliyesi — fatura 7 gün / ay sonu kontrolünü ve ileri tarihli fatura yasağını ekle;** `KasaBanka` düzenleme ekranından hareket kayıtsız bakiye ezilmesini kapat. | VUK md. 219, 231/5 | `modules/fatura/services.py`, `modules/master_data/services.py` |
| **P0-7** | **10 yıllık (TTK) / 5 yıllık (VUK) şifreli arşiv yedek politikasını ayarla:** 30 günlük operasyonel rotasyonun yanına aylık/yıllık silinemez, GPG şifreli uzun süreli saklama katmanı ekle. | VUK md. 253, TTK md. 82 | `core/backup.py`, `scripts/auto_backup.py`, `core/config.py` |

### Faz 2 — Canlıya Geçiş Sonrası İlk 30–60 Gün (`Orta` Öncelikli Mali Müşavir & Operasyon İyileştirmeleri)

| Öncelik | Aksiyon Başlığı | İlgili Mevzuat | Hedef Dosya / Katman |
| :---: | :--- | :---: | :--- |
| **P1-1** | **TDHP Hesap Kodu eşleştirme tablosu ve Mali Müşavir Yevmiye Fişi Dışa Aktarım (Excel/CSV/XML) modülünü kur;** tüm dövizli tablolara kalıcı `tl_matrah` / `tl_kdv` / `tl_toplam` alanları ekle. | MSUGT / TDHP, VUK md. 215 | `core/accounting.py`, `modules/finans/` |
| **P1-2** | **Avansları (`159`/`340`) faturalı cari bakiyeden (`120`/`320`) ve KMH borcunu (`300`) banka mevduatından (`102`) raporlama ve fiş bazında ayrıştır.** | MSUGT Bilanço İlkeleri | `core/models.py`, `core/accounting.py` |
| **P1-3** | **Satış İadeleri (`610`) ve Reklamasyonlarda (`611`) KDV kırılımını (`191`) tut** ve aylık KDV özetine dahil et; manuel cari/banka hareketlerinde yerinde güncelleme yerine ters kayıt (`storno`) zorunluluğu getir. | KDV Kanunu md. 35, VUK md. 217 | `modules/reklamasyon/services.py`, `modules/cari/services.py` |
| **P1-4** | **GİB İVDB standart Yüklenilen KDV Excel şablonunu** (satıcı VKN, fatura seri/sıra, bünyeye giren miktar/matrah, %20 azami iade tavan kontrolü) `kdv_iade_export` çıktısına ekle. | KDVGUT İade Listeleri | `core/kdv.py`, `modules/finans/routes.py` |
| **P1-5** | **Çek/Senet modülünü 5941 Çek Kanunu'na tam uyumlu hale getir:** Asıl keşideci unvan/VKN, keşide yeri, karekod, kısmi ödeme/banka sorumluluk tutarı ve tahsil kur farkı (`646`/`656`) kaydını ekle. | TTK md. 780, 5941 Çek K. | `core/models.py:CekSenetler`, `modules/ceksenet/services.py` |
| **P1-6** | **Konsinye stok/mülkiyet akışını ve resmi Cari Mutabakat Mektubu modülünü** (dönem sonu hash + onay kanıtı) devreye al. | TTK md. 94, TBK | `modules/reklamasyon/services.py`, `modules/cari/` |

### Faz 3 — e-Belge / e-Defter Entegrasyon Fazı (`Orta` / `Düşük` Yapısal Geliştirmeler)

| Öncelik | Aksiyon Başlığı | İlgili Mevzuat | Hedef Dosya / Katman |
| :---: | :--- | :---: | :--- |
| **P2-1** | **UBL-TR 2.1 şema alanlarını tamamla:** `Cariler` yapısal adres (`adres`, `ilce`, `posta_kodu`), VKN (10) / TCKN (11 + ad/soyad) doğrulaması, `PK/GB` etiketleri, `ETTN/UUID`, `ProfileID` (`TEMELFATURA`/`TICARIFATURA`/`IHRACAT`/`EARSIVFATURA`) ve 16 haneli GİB fatura seri/sıra üreteci. | VUK 509 Sıra No.lu Tebliğ | `core/models.py`, `modules/fatura/models.py`, `modules/master_data/services.py` |
| **P2-2** | **GİB İhracat e-Faturası (GTB) ve e-İrsaliye alanlarını tamamla:** Kalem bazında 12 haneli GTİP, kap cinsi/adedi, UN/ECE birim kodları (`MTK`, `MTQ`, `TNE`, `C62`), e-İrsaliye fiili sevk saati, dorse plakası, taşıyıcı VKN ve şoför TCKN/ad/soyad. | VUK 509 & GTB Kılavuzu | `modules/fatura/models.py`, `modules/sevkiyat/models.py` |
| **P2-3** | **Kurumsal iç kontrol ve TTK künye iyileştirmeleri:** Fatura/ödeme onaylarında tutar eşikli `Maker-Checker` (çift onay), `DenetimKayitlari` için append-only DB trigger + UTC/IP kaydı ve tüm baskı şablonlarına TTK md. 39/2 (`MERSİS`, `Ticaret Sicil No`, `Web Sitesi`) eklenmesi. | TTK md. 39/2, İç Kontrol | `core/models.py:Firmalar`, `core/audit.py`, baskı şablonları |
