# BmrERP (MermerERP) Kapsamlı Operasyon ve Finans Kullanıcı Kılavuzu

Bu kılavuz; doğal taş ve mermer işletmelerinin **ocak/blok tedarikinden kendi fabrikasında veya fason tesiste kesime, plaka/ebatlı stok ve rezervasyon yönetiminden yurt içi, doğrudan ihracat (`SATIS_IHRACAT`), ihraç kayıtlı (`SATIS_IHRAC_KAYITLI` — 3065/11-1c) ve konsinye satışlara, GÇB intaç ve KDV iadesinden kasa/banka, KMH, çek/senet, nakit akışı ve şifreli yedeklemeye** kadar tüm iş süreçlerini adım adım uygulamanız için hazırlanmıştır.

> **Önemli Not:** Bu dokümanda yer alan tüm menü isimleri, URL adresleri, buton metinleri, durum rozetleri ve sistem uyarı mesajları BmrERP ekranlarındaki gerçek karşılıklarıyla birebir aynıdır.

---

## İçindekiler

1. [Hızlı Başlangıç & Roller (RBAC)](#1-hızlı-başlangıç--roller-rbac)
   - [1.1. Sisteme Giriş ve İlk Şifre Değişimi](#11-sisteme-giriş-ve-ilk-şifre-değişimi)
   - [1.2. Çok Firmalı Yapı ve Firma İzolasyonu (`FRM-001` / `FRM-002`)](#12-çok-firmalı-yapı-ve-firma-izolasyonu-frm-001--frm-002)
   - [1.3. Üst Çubuk (Shell Bar), Klavye Kısayolları ve Genel Arama](#13-üst-çubuk-shell-bar-klavye-kısayolları-ve-genel-arama)
   - [1.4. Veri Giriş Kolaylıkları ve Mükerrer Kayıt Kalkanı](#14-veri-giriş-kolaylıkları-ve-mükerrer-kayıt-kalkanı)
   - [1.5. Roller ve Yetki Matrisi (RBAC): Kim Neyi Görür, Neyi Yapamaz?](#15-roller-ve-yetki-matrisi-rbac-kim-neyi-görür-neyi-yapamaz)
2. [Temel Tanımlar & Açılış Hazırlığı](#2-temel-tanımlar--açılış-hazırlığı)
   - [2.1. Merkezi Parametreler (Taş Cinsi, Yüzey, KDV, Tevkifat, Liman, GTİP)](#21-merkezi-parametreler-taş-cinsi-yüzey-kdv-tevkifat-liman-gtip)
   - [2.2. Cari Kart Açma (Yurtdışı Alıcı, Yurtiçi Müşteri, Ocak, Fason, Lojistik)](#22-cari-kart-açma-yurtdışı-alıcı-yurtiçi-müşteri-ocak-fason-lojistik)
   - [2.3. Depo ve Saha Tanımları](#23-depo-ve-saha-tanımları)
   - [2.4. Kasa & Banka Hesapları (KMH Limitli TL Hesap, Döviz Kasaları, Negatif Bakiye Koruması)](#24-kasa--banka-hesapları-kmh-limitli-tl-hesap-döviz-kasaları-negatif-bakiye-koruması)
   - [2.5. TCMB Döviz Kurları Senkronizasyonu](#25-tcmb-döviz-kurları-senkronizasyonu)
3. [Stok, Üretim & Fason Kesim Senaryoları](#3-stok-üretim--fason-kesim-senaryoları)
   - [3.1. Ham Blok Alımı (`m³` / `ton`) ve Giydirilmiş Maliyet (Landed Cost) Girişi](#31-ham-blok-alımı-m³--ton-ve-giydirilmiş-maliyet-landed-cost-girişi)
   - [3.2. Kendi Fabrikamızda veya Fason Tesiste Blok Kesimi → Tekil Plaka (`Bundle`) Üretimi ve Fire/Verim Hesabı](#32-kendi-fabrikamızda-veya-fason-tesiste-blok-kesimi--tekil-plaka-bundle-üretimi-ve-fireverim-hesabı)
   - [3.3. Ebatlı (`EBATLI` / Cut-to-Size) Kasa Girişi ve Saha Fire Düşümü](#33-ebatlı-ebatli--cut-to-size-kasa-girişi-ve-saha-fire-düşümü)
   - [3.4. Tekil Plaka Rezervasyonu ve Depolar Arası Stok Transferi](#34-tekil-plaka-rezervasyonu-ve-depolar-arası-stok-transferi)
4. [Satış, Proforma, Sevkiyat & Fatura Akışları](#4-satış-proforma-sevkiyat--fatura-akışları)
   - [4.1. Yurtiçi TL Satış (KDV'li Standart Süreç)](#41-yurtiçi-tl-satış-kdvli-standart-süreç)
   - [4.2. Yurtiçi Dövizli Satış (Manuel Kur Seçimi ve Tahsilat Sonrası Kur Farkı Faturası)](#42-yurtiçi-dövizli-satış-manuel-kur-seçimi-ve-tahsilat-sonrası-kur-farkı-faturası)
   - [4.3. Doğrudan İhracat (`SATIS_IHRACAT`) Uçtan Uca Süreci](#43-doğrudan-ihracat-satis_ihracat-uçtan-uca-süreci)
   - [4.4. İhraç Kayıtlı Satış (`SATIS_IHRAC_KAYITLI` — 3065/11-1c) ve 90+90 Gün Takibi](#44-ihraç-kayıtlı-satış-satis_ihrac_kayitli--306511-1c-ve-9090-gün-takibi)
5. [İstisnai & Kritik Sektör Senaryoları (Adım Adım İşlem Sırası)](#5-istisnai--kritik-sektör-senaryoları-adım-adım-işlem-sırası)
   - [5.1. Konsinye Satış, Kısmi Kesin Satış Mutabakatı ve Kalan Konsinye Takibi](#51-konsinye-satış-kısmi-kesin-satış-mutabakatı-ve-kalan-konsinye-takibi)
   - [5.2. Kapanmış Satışın Kalite Sorunu Nedeniyle Konsinyeye Çevrilip Paranın Başka Siparişe Kaydırılması](#52-kapanmış-satışın-kalite-sorunu-nedeniyle-konsinyeye-çevrilip-paranın-başka-siparişe-kaydırılması)
   - [5.3. Reklamasyon / Kırık Kredisi (`CN-...`) & Satıştan İade (`IADE-...`)](#53-reklamasyon--kırık-kredisi-cn----satıştan-iade-iade-)
   - [5.4. Avans Tahsilatı, Sipariş/Fatura Mahsubu ve Avans İadesi](#54-avans-tahsilatı-siparişfatura-mahsubu-ve-avans-iadesi)
6. [GÇB Takibi, KDV İadesi & Dönem Kilidi](#6-gçb-takibi-kdv-iadesi--dönem-kilidi)
   - [6.1. GÇB Detayından Fatura/Sevkiyat Bağlama ve İntaç Kapanışı](#61-gçb-detayından-faturasevkiyat-bağlama-ve-intaç-kapanışı)
   - [6.2. Yüklenilen KDV Dağıtımı (Tek Alış Faturasını Birden Fazla GÇB'ye Bölüştürme)](#62-yüklenilen-kdv-dağıtımı-tek-alış-faturasını-birden-fazla-gçbye-bölüştürme)
   - [6.3. KDV Dönem Kilidi (`OTOMATIK_KDV_KILIT_GUNU = 29`, Otomatik/Manuel Kilit ve Geçici Açma)](#63-kdv-dönem-kilidi-otomatik_kdv_kilit_gunu--29-otomatikmanuel-kilit-ve-geçici-açma)
7. [Finans, Kasa/Banka, Çek/Senet & Kredi](#7-finans-kasabanka-çeksenet--kredi)
   - [7.1. Tahsilat, Ödeme, KMH Kullanımı ve Bakiye Mutabakatı](#71-tahsilat-ödeme-kmh-kullanımı-ve-bakiye-mutabakatı)
   - [7.2. Çek Koçanı, Müşteri Çeki / Verilen Çek ve Vade Uyarıları](#72-çek-koçanı-müşteri-çeki--verilen-çek-ve-vade-uyarıları)
   - [7.3. Ticari Banka Kredisi, Sabit Giderler ve Nakit Akışı Planı](#73-ticari-banka-kredisi-sabit-giderler-ve-nakit-akışı-planı)
8. [Yedekleme, Sistem Sağlığı & Sık Karşılaşılan Hatalar](#8-yedekleme-sistem-sağlığı--sık-karşılaşılan-hatalar)
   - [8.1. Sistem Sağlığı (`/sistem/saglik`) Mutabakat Kontrolleri](#81-sistem-sağlığı-sistemsaglik-mutabakat-kontrolleri)
   - [8.2. Yedekleme & Felaket Kurtarma (`GPG Simetrik (AES-256)`, SHA-256, `rclone`)](#82-yedekleme--felaket-kurtarma-gpg-simetrik-aes-256-sha-256-rclone)
   - [8.3. Sık Karşılaşılan Hatalar ve Çözüm Rehberi](#83-sık-karşılaşılan-hatalar-ve-çözüm-rehberi)

---

## 1. Hızlı Başlangıç & Roller (RBAC)

### 1.1. Sisteme Giriş ve İlk Şifre Değişimi

1. Tarayıcınızdan **`/auth/login`** adresini açın.
2. **Kullanıcı Adı** ve **Şifre** alanlarını doldurup **`Giriş Yap`** butonuna tıklayın.
   - *Güvenlik Koruması:* Art arda çok sayıda hatalı şifre girilirse sistem geçici kilitleme uygular ve `"Çok fazla başarısız giriş denemesi. Hesap girişi ... dakika süreyle geçici olarak kilitlendi."` uyarısını gösterir.
3. **İlk Giriş Şifre Değişimi:** İlk kurulumdaki varsayılan yönetici hesabı (`ADMIN` / başlangıç şifresi `123456`) veya şifre değişimi zorunlu işaretlenmiş hesaplar giriş yaptığında otomatik olarak **`/auth/sifre-degistir`** ekranına yönlendirilir ve `"İlk giriş: güvenliğiniz için başlangıç şifrenizi değiştirmeniz zorunludur."` uyarısı gösterilir.
   - Mevcut şifrenizi ve yeni şifrenizi girip **`Şifreyi Güncelle`** butonuna basın.
   - Normal çalışma sırasında istediğiniz zaman sağ üstteki kullanıcı baş harfi rozetine (avatar) tıklayarak **`/auth/sifre-degistir`** ekranına ulaşabilirsiniz.

### 1.2. Çok Firmalı Yapı ve Firma İzolasyonu (`FRM-001` / `FRM-002`)

BmrERP çok firmalı (**Multi-Company**) mimariyle çalışır. Örneğin grup bünyesinde **`FRM-001`** (kısa kod: `BMR` / `MRM`) ve **`FRM-002`** (kısa kod: `EGE`) olmak üzere iki ayrı şirket tanımlı olabilir.

1. Giriş yaptıktan sonra (tek bir firmaya yetkiniz olsa dahi yanlış şirkete kayıt girilmesini önlemek için) her zaman **`Çalışma Firması Seçiniz`** (**`/auth/firma-sec`**) ekranı açılır.
2. İşlem yapacağınız firmayı seçip **`Seçili Firma ile Devam Et →`** butonuna tıklayın.
3. **Firma İzolasyonu Ne Anlama Gelir?**
   - Stok lotları, depolar, üretim emirleri, proforma/siparişler, sevkiyatlar, satış ve gelen faturalar, GÇB kayıtları, KDV dönem kilitleri, kasa/banka hesapları ve çek/senet portföyü **yalnızca seçili aktif firmaya (`firma_id`) özeldir**. `FRM-001` seçiliyken `FRM-002`'nin faturaları, kasaları veya stokları listelenmez ve birbirine bağlanamaz.
   - **Cari Kartlar ve Bakiyeler:** Cari rehberi grup genelinde ortak tanımlanabilir ancak **cari borç/alacak bakiyeleri ve ekstreler her firma ve her döviz cinsi için tamamen ayrı tutulur** (`CariFirmaBakiyeleri`). Aynı müşterinin `FRM-001`'deki USD bakiyesi ile `FRM-002`'deki USD bakiyesi birbirine karışmaz.
   - **Belge Numaralandırma Öneki:** Her firmanın tanımlı şirket kısaltması (`kisa_kod`, ör. `BMR` veya `EGE`) üretilen tüm resmi ve iç belgelere otomatik önek olur (`BMR-FTR-26122401`, `BMR-KSM-26122401`, `EGE-CEK-26122401` vb.).
4. **Firma Değiştirme:** Çalışırken başka bir firmaya geçmek için üst çubuğun (Shell Bar) sağ tarafındaki **Aktif Firma Rozetine** (firma unvanının yazdığı kutucuk) tıklayarak **`/auth/firma-sec`** ekranına dönebilirsiniz.

### 1.3. Üst Çubuk (Shell Bar), Klavye Kısayolları ve Genel Arama

Ana Sayfa (**`/`** — Fiori Launchpad), yetkinize göre **6 Ana Hub** kartından oluşur:
- **MUHASEBE & FİNANS** (`/hub/muhasebe-finans`)
- **ÜRETİM & STOK YÖNETİMİ** (`/hub/uretim-stok`)
- **PAZARLAMA & SATIŞ** (`/hub/pazarlama-satis`)
- **SEVKİYAT** (`/hub/sevkiyat`)
- **YÖNETİM PANOSU** (`/hub/yonetim-panosu`)
- **ADMIN PANOSU** (`/hub/admin-panosu`)

Her ekranın en üstündeki sabit **Shell Bar** üzerinde şu araçlar yer alır:
- **`← Geri Esc`**: Bir önceki ekrana veya bulunduğunuz modülün ana listesine döner.
- **Modül Geçiş Menüsü**: Aktif Hub başlığına tıklayarak aynı departmandaki diğer ekranlara geçebilirsiniz.
- **`Tüm İşlemler`**: Tıklandığında tüm yetkili olduğunuz modülleri tek panelde açar; içindeki `"İşlem veya modül ara (ör. konsinye, çek, fatura)..."` kutusuna yazarak ekranları anında süzebilirsiniz.
- **Modül İçi Hızlı Geçiş Sekmeleri**: Liste ve detay ekranlarının hemen üstünde ilgili iş ailesinin sekmeleri (ör. `Proforma & Siparişler | Sevkiyat & Konteyner | İhracat Operasyon & Evrak | GÇB Takip & İntaç | Satış Faturaları`) yer alır.
- **Genel Arama (`/search`)**: Üst çubuğun ortasındaki `"Cari, sipariş/proforma veya kasa/banka ara..."` kutusuna cari kodu/unvanı, vergi numarası, sipariş/proforma no, fatura no, stok/blok/lot kodu veya kasa/banka adı yazıp `Enter`'a bastığınızda **`Global Arama Sonuçları`** (**`/search?q=...`**) sayfası açılır. Sonuçlar yalnızca aktif firmanız ve okuma yetkiniz dahilinde listelenir.

#### Klavye Kısayolları

| Tuş | İşlevi |
| :--- | :--- |
| **`/`** | Herhangi bir form kutusunda değilken basıldığında doğrudan üst çubuktaki **Genel Arama** kutusuna odaklanır ve metni seçer. |
| **`Esc`** | **Akıllı 4 kademeli geri/kapatma:**<br>1. Açık açılır menü veya `Tüm İşlemler` paneli varsa onu kapatır.<br>2. Açık bir modal pencere (ör. Hızlı Liman, Cari Hareket) varsa sayfadan çıkmadan modalı kapatır.<br>3. İmleç bir form alanında (`input`, `textarea`, `select`) ise alandan çıkar (`blur`).<br>4. Odak serbestse üst çubuktaki **`← Geri`** butonunu çalıştırıp önceki sayfaya döner. |
| **`Enter`** | Liste ekranlarındaki filtre çubuklarında bekleme süresini atlayıp filtreyi anında uygular. |

### 1.4. Veri Giriş Kolaylıkları ve Mükerrer Kayıt Kalkanı

- **Otomatik Türkçe BÜYÜK HARF:** E-posta, şifre ve URL alanları dışındaki tüm metin kutuları siz yazarken otomatik olarak Türkçe kurallarına uygun büyük harfe (`i → İ`, `ı → I`) çevrilir.
- **Sayısal Alanlarda `0,00` Kolaylığı:** Tutar, miktar, fiyat ve kur kutularına tıkladığınızda içeride `0` veya `0,00` yazıyorsa sistem metnin tamamını otomatik seçer; silmekle uğraşmadan doğrudan rakamı yazabilirsiniz. Ondalık ayraç olarak virgül (`,`) kullanılır (ör. `1.250,50` veya `1250,50`).
- **Otomatik Liste Filtreleme (Auto-Filter):** Liste ekranlarındaki açılır kutu ve tarih filtreleri seçildiği anda, arama kutuları ise yazmayı bıraktıktan `350 ms` sonra imleç odağını kaybetmeden listeyi otomatik günceller.
- **Çift Tıklama / Yinelenen İstek Kalkanı:** Kritik finans ve stok formlarında kaydet butonuna art arda çift tıklansa veya ağ gecikmesiyle form tekrar gönderilse bile sistem ikinci isteği durdurur ve `"Bu işlem daha önce gönderildi; mükerrer kayıt oluşmaması için tekrar işlenmedi. Sonucu ilgili listeden kontrol ediniz."` uyarısıyla çift kayıt oluşmasını önler.

### 1.5. Roller ve Yetki Matrisi (RBAC): Kim Neyi Görür, Neyi Yapamaz?

Kullanıcı hesapları ve yetkileri **Admin Panosu > Kullanıcı & Yetki Yönetimi** (**`/auth/kullanicilar`** → **`+ Yeni Kullanıcı`** `/auth/kullanicilar/yeni`) ekranından yönetilir.

Sistemde yetkilendirme **Birim / Departman**, **Firma Bazlı Rol Şablonu** (`YÖNETİCİ`, `MUHASEBE`, `OPERASYON`, `DEPO`, `İZLEYİCİ`), **Genel İşlem Yetkisi** (`Tam Yetki` / `Salt Okunur`) ve **Ana Hub & Alt Kart Erişim Matrisi** birleşimiyle çalışır. Bir kullanıcının şifresi veya yetkisi değiştirildiğinde güvenlik gereği açık oturumu otomatik düşürülür (`"Hesap bilgileriniz veya yetkileriniz güncellendiği için oturumunuz sonlandırıldı. Lütfen yeniden giriş yapınız."`).

| Rol / Profil | Sistemdeki Birim & Rol Karşılığı | Görebildiği Ekranlar ve Yapabildiği İşlemler | Göremediği Ekranlar / Yapamadığı İşlemler |
| :--- | :--- | :--- | :--- |
| **`YONETICI`** *(Yönetici / Sistem Yöneticisi)* | Birim: `ADMIN` veya `YONETIM`<br>Rol: **`YÖNETİCİ`**<br>Bayrak: `Sistem Yöneticisi` | • 6 Ana Hub ve tüm alt kartlara tam okuma/yazma erişimi.<br>• Firma tanımlama (`/auth/firmalar`), kullanıcı ve yetki matrisi yönetimi (`/auth/kullanicilar`), SMTP e-posta ayarları (`/admin/eposta-ayarlari`).<br>• Yedekleme & geri yükleme (`/admin/yedekleme`), Sistem Sağlığı (`/sistem/saglik`), Denetim Kayıtları (`/sistem/denetim-kayitlari`).<br>• Stok maliyetlerini görme/düzenleme, gerekçeli stok silme, KDV dönem kilidi açma/kapama, reklamasyon onaylama ve iş ortaklıkları (`/ortaklik`). | Kısıtlama yoktur (tüm kilitli işlemler denetim izine kaydedilir). |
| **`MUHASEBE`** *(Muhasebe & Finans)* | Birim: `MUHASEBE_FINANS`<br>Rol: **`MUHASEBE`** | • **Muhasebe & Finans** ve **Yönetim Panosu** kartları.<br>• Cari kartlar, cari hareketler, kur farkı faturalandırma (`/cari/kur-farki`), satış faturaları (`/fatura/`), gelen faturalar (`/gelen-faturalar/`).<br>• Tahsilat/ödeme (`/finans/hareketler`), kasa/banka ve KMH tanımları (`/master-data/kasa-banka`), çek/senet ve koçanlar (`/ceksenet/`), sabit giderler, nakit planı ve nakit akışı.<br>• GÇB takibi (`/gcb/`), KDV İade & **KDV Dönem Kilidi açma/kilitleme** (`/kdv-iade`).<br>• **Stok Maliyetleri & Gider Dökümü** (`/stok/maliyet-dokumu`) ve **Kârlılık Analizi** (`/rapor/karlilik`) ekranlarında alış/maliyet fiyatlarını görme ve düzenleme.<br>• Stok, sipariş ve sevkiyatları okuma (kontrol amaçlı). | • **Admin Panosu**'na (kullanıcı/yetki, yedekleme, sistem sağlığı, denetim kayıtları) giremez.<br>• Üretim kesim emri açamaz/tamamlayamaz, stok lotu silemez.<br>• *Not:* Credit Note doğrudan onayı için kullanıcı kartında **`Reklamasyon / İndirim Onay Yetkisi`** kutucuğu işaretli olmalıdır; aksi halde kayıt `Onay Bekliyor` olarak açılır. |
| **`PAZARLAMA`** *(Pazarlama, Satış & İhracat)* | Birim: `PAZARLAMA_SATIS`<br>Rol: **`OPERASYON`** | • **Pazarlama & Satış** Hub'ı (`Sipariş & Proforma` `/siparis/`, `CRM Formu` `/pazarlama/crm`, `Müşteri Kartları`), taş/yüzey/teslim şekli/liman/GTİP tanımları.<br>• Tekil plaka ve lot stoğunu görme, proforma/sipariş üzerinde **plaka & bundle rezerve etme**, revizyon oluşturma.<br>• Sevkiyat & Konteyner (`/sevkiyat/`), İhracat Operasyon & Evrak (`/sevkiyat/ihracat-operasyon`), Packing List ve GÇB takibi.<br>• Reklamasyon talebi açabilir (onay yetkisi yoksa `Yönetici / Yetkili Onayı Bekliyor` durumunda kaydolur). | • **Stok alış fiyatlarını, giydirilmiş birim maliyetleri (`stok_maliyet`) ve Kârlılık Analizi'ni göremez.**<br>• Kasa/banka bakiyelerini göremez, tahsilat/ödeme, çek/senet veya fatura onayı/KDV dönem kilidi işlemi yapamaz.<br>• Stok lotu silemez ve Admin Panosu'na erişemez. |
| **`DEPO`** *(Depo, Üretim & Sevkiyat)* | Birim: `URETIM_STOK` veya `SEVKIYAT`<br>Rol: **`DEPO`** | • **Üretim & Stok Yönetimi** ve **Sevkiyat** Hub'ları.<br>• Tekil ve Excel ile toplu stok girişi (`/stok/lotlar/yeni`, `/stok/excel-import`), barkod/lot etiketi yazdırma, saha fire düşümü.<br>• Depo tanımları (`/stok/depolar`) ve depolar arası stok transferi (`/stok/hareketler/yeni`).<br>• Blok kesim ve fason üretim emri açma ve çıkan tekil plakaları kaydetme (`/uretim/`).<br>• Konteyner/tır sevkiyat yüklemesi ve irsaliye/çeki listesi hazırlama (`/sevkiyat/`). | • **Stok alış/birim maliyet tutarlarını ve finansal tabloları göremez** (stok ekranlarında maliyet sütunları gizlenir).<br>• Fatura kesemez, cari bakiye/ekstre, kasa/banka ve KDV ekranlarına giremez.<br>• Stok lotu kalıcı silemez (`stok_silme` yalnızca Yöneticidedir).<br>• Birimi `SEVKIYAT` olan kullanıcılar **`/reklamasyon/`** modülüne tamamen kapalıdır. |
| **`SALT_OKUNUR`** *(İzleyici / Denetçi)* | Genel İşlem Yetkisi: **`Salt Okunur: Sadece Görüntüleme`** (`SALT_OKUNUR`)<br>Rol: **`İZLEYİCİ`** | • Yetki verilen Hub ve listeleri (cari, stok miktarı, sipariş, sevkiyat, fatura listeleri vb.) yalnızca **görüntüleyebilir** ve rapor inceleyebilir. | • Hiçbir modülde yeni kayıt ekleyemez, düzenleyemez, onaylayamaz veya iptal/silme yapamaz (`403` yetki engeli döner).<br>• Özel olarak açılmadıkça **Stok Maliyetleri**, **Kârlılık Analizi**, **İş Ortaklıkları** ve **Admin Panosu**'nu göremez. |

---

## 2. Temel Tanımlar & Açılış Hazırlığı

Canlı operasyona başlamadan önce aşağıdaki sırayla temel parametrelerin, depoların, kasa/bankaların, döviz kurlarının ve cari kartların hazır olduğundan emin olun.

### 2.1. Merkezi Parametreler (Taş Cinsi, Yüzey, KDV, Tevkifat, Liman, GTİP)

**Menü Yolu:** `Ana Sayfa` → `YÖNETİM PANOSU` (`/hub/yonetim-panosu`) → İlgili Tanım Kartı (veya doğrudan **`/tanimlamalar/`**)

`/tanimlamalar/` ekranındaki sekmelerden sistem genelinde kullanılan seçim listelerini yönetebilirsiniz:
1. **Taş Cinsleri (`/tanimlamalar/?tab=tas-cinsleri`):** Taş adını (ör. `AFYON BEYAZ MERMER`, `DENİZLİ KLASİK TRAVERTEN`) ve **`Özgül Ağırlık (ton/m³)`** değerini (ör. mermer için `2,70` – `2,72`, traverten için `2,48` – `2,52`) girip **`+ Taş Cinsi Ekle`** butonuna basın. *Özgül ağırlık, blok ve plaka girişlerinde hacimden otomatik tonaj/kg hesabı için kritik öneme sahiptir.*
2. **Yüzey İşlemleri (`/tanimlamalar/?tab=yuzey-islemleri`):** `HAM`, `HONLU`, `CİLALI`, `KUMLAMALI`, `FIRÇALI`, `PATLATMA`, `ESKİTME` gibi yüzey işlemlerini **`+ Yüzey İşlemi Ekle`** ile ekleyin.
3. **KDV Oranları (`?tab=kdv`) ve Tevkifat Oranları (`?tab=tevkifat`):** `%20`, `%10`, `%1`, `%0` KDV oranları ile `2/10`, `5/10`, `7/10`, `9/10` gibi tevkifat kesirleri hazır gelir; gerektiğinde yeni oran ekleyebilirsiniz.
4. **Teslim Şekilleri (`?tab=teslim-sekilleri`) ve Ödeme Şekilleri (`?tab=odeme-sekilleri`):** `FOB`, `CIF`, `CFR`, `EXW`, `DDP`, `FCA` Incoterms tanımları ve `CAD - VESAİK MUKABİLİ`, `PEŞİN`, `AKREDİTİF (L/C)`, `VADELİ` ödeme şekilleri yönetilir.
5. **Limanlar (`?tab=limanlar`):** Yükleme limanları (**POL**, ör. `İzmir Aliağa Nemport`, `Mersin Uluslararası Limanı`) ve varış/boşaltma limanları (**POD**, ör. `Port of Houston`, `Port of Montreal`) ülke bilgisiyle tanımlanır. *(Sipariş, sevkiyat ve fatura formlarının içindeyken de sayfa yenilemeden **`+ Yeni Liman Ekle`** → **`Kaydet ve Seç`** penceresiyle anında yeni liman ekleyebilirsiniz.)*
6. **GTİP / HS Kodları (`?tab=gtip-kodlari`):** Ekran açıldığında **`Önerilen 5 değeri ekle`** butonuna tıklayarak doğal taş sektörünün standart gümrük kodlarını (`2515.11` Ham mermer blok, `2515.12` Kesilmiş mermer blok/levha, `6802.21` İşlenmiş mermer/traverten, `6802.91` Diğer işlenmiş mermer, `6802.93` İşlenmiş granit) tek tıkla yükleyebilirsiniz.
7. **Şirket Kısaltmaları (`?tab=firma-kisaltmalari`):** Aktif firmanızın belge numaralarında kullanılacak 3–10 karakterlik kısaltmasını (ör. `BMR`, `MRM`) güncelleyip **`Kısaltmayı Kaydet`** butonuna basın.

### 2.2. Cari Kart Açma (Yurtdışı Alıcı, Yurtiçi Müşteri, Ocak, Fason, Lojistik)

**Menü Yolu:** `Ana Sayfa` → `MUHASEBE & FİNANS` → `Cari Kartları` (**`/master-data/cariler`**) → **`+ Yeni Cari Kartı`** (**`/master-data/cariler/yeni`**)
*(Pazarlama ekibi doğrudan `PAZARLAMA & SATIŞ` → **`+ Yeni Müşteri Kartı`** `/master-data/cariler/yeni?sadece_musteri=1` kısayolunu da kullanabilir.)*

Bir cari karta aynı anda **birden fazla rol** (`MÜŞTERİ`, `ÜRETİCİ`, `TEDARİKÇİ`, `DİĞER`) işaretlenebilir. Sektördeki 5 temel iş ortağı tipini şu şekilde açın:

| İş Ortağı Senaryosu | İşaretlenecek Rol(ler) | Ülke & Para Birimi | Püf Noktası |
| :--- | :--- | :--- | :--- |
| **1. Yurtdışı Alıcı (İhracat Müşterisi)** | `MÜŞTERİ` | İlgili ülke (ör. `ABD`, `KANADA`) • `USD` veya `EUR` | Ülke Türkiye dışında seçildiğinde proforma, commercial invoice, packing list, credit note ve e-posta şablonları otomatik **İngilizce (`EN`)** dilini varsayılan alır. |
| **2. Yurtiçi Müşteri / Aracı İhracatçı** | `MÜŞTERİ` | `TÜRKİYE` • `TRY` (veya döviz endeksli çalışılıyorsa `USD`/`EUR`) | Vergi Dairesi ve Vergi No alanlarını eksiksiz doldurun. Aracı ihracatçılara hem KDV'li hem `3065/11-1c` İhraç Kayıtlı fatura kesilebilir. |
| **3. Ocak İşletmesi / Blok Tedarikçisi** | `ÜRETİCİ` + `TEDARİKÇİ` | `TÜRKİYE` • `TRY` veya `USD` | `ÜRETİCİ` rolü işaretlendiğinde ham blok stok giriş formundaki **Üretici / Ocak** seçim listesinde en üstte gelir. |
| **4. Fason Kesim & Cila Fabrikası** | `TEDARİKÇİ` | `TÜRKİYE` • `TRY` | Üretim modülünde fason kesim emri açarken **Fason Atölye / Cari** listesinde öncelikli listelenir. |
| **5. Nakliye, Gümrükleme & Liman Firması** | `TEDARİKÇİ` | `TÜRKİYE` • `TRY` veya `USD` | Gelen Faturalar (`/gelen-faturalar/yeni`) ve Stok Landed Cost (`+ Maliyet Ekle`) ekranlarında nakliye/gümrük tedarikçisi olarak seçilir. |

Bilgileri girdikten sonra alt çubuktaki **`Cari Kartını Kaydet`** butonuna tıklayın. Cari kaydedildikten sonra **`Detay`** (**`/cari/<id>`**) ekranından **`+ Kişi`** ile yetkili kişileri ve **`+ Temas Kaydet`** ile müşteri görüşme notlarını ekleyebilirsiniz.

### 2.3. Depo ve Saha Tanımları

**Menü Yolu:** `Ana Sayfa` → `SEVKİYAT` → `Depo & Sahalar` (**`/stok/depolar`**) → **`+ Yeni Depo Tanımı`** (**`/stok/depolar/yeni`**)

Doğal taş akışını sahada doğru izlemek için 4 depo tipinden uygun olanları tanımlayıp **`Depoyu Kaydet`** butonuna basın:
- **`Merkez Depo`**: Fabrika merkez stok, plaka ve ebatlı kasa sahası (ör. `DEP-MRK-01`).
- **`Ocak Sahası`**: Henüz fabrikaya çekilmemiş ham blokların beklediği ocak sahası (ilgili ocak carisine bağlanabilir).
- **`Fason Atölye`**: Fason kesim/cila fabrikasındaki emanet blok ve plaka sahamız (fason fabrika carisine bağlanabilir).
- **`Liman/Serbest Bölge`**: Liman geçici depolama sahası, serbest bölge veya yurt dışı konsinye/showroom takip deposu.

### 2.4. Kasa & Banka Hesapları (KMH Limitli TL Hesap, Döviz Kasaları, Negatif Bakiye Koruması)

**Menü Yolu:** `Ana Sayfa` → `YÖNETİM PANOSU` (veya `MUHASEBE & FİNANS`) → `Kasa / Banka Tanımları` (**`/master-data/kasa-banka`**) → **`+ Yeni Hesap Tanımı`** (**`/master-data/kasa-banka/yeni`**)

1. **Nakit Kasalar (`Hesap Tipi: Kasa`):**
   - Merkez TL Kasası (`TRY`) ve Döviz Kasaları (`USD`, `EUR`) ayrı ayrı tanımlanır.
   - **Sert Muhasebe Kuralı:** `Kasa` tipindeki hesaplara **KMH limiti tanımlanamaz** (formda KMH alanı otomatik gizlenir) ve kasa bakiyesi **asla sıfırın altına (`0,00` altına) düşemez**. Kasada yeterli nakit yokken ödeme çıkışı denendiğinde sistem işlemi engeller.
2. **Banka Hesapları (`Hesap Tipi: Banka`):**
   - `Hesap Tipi` olarak **`Banka`** seçildiğinde **Banka, Şube, Hesap No, IBAN, SWIFT Kodu, Hesap Sahibi**, **`Çek Kullanımı Var`** ve **`KMH Limiti`** alanları açılır.
   - Proforma ve ihracat faturalarının altında müşteriye IBAN/SWIFT bilgisinin otomatik basılması için ihracat USD/EUR banka hesaplarınızda IBAN ve SWIFT alanlarını mutlaka doldurun.
   - Kendi çek karnenizi kullandığınız ticari banka hesabında **`Çek Kullanımı Var`** kutucuğunu işaretleyin (Çek Koçanı tanımlarken bu hesaplar listelenir).
   - **KMH Limitli TL Hesap:** Bankanızın tanımladığı Kredili Mevduat Hesabı (ek hesap) limitini (ör. `500.000,00`) **`KMH Limiti`** alanına girin. Sistem anlık olarak **`Kullanılabilir Limit = Güncel Bakiye + KMH Limiti`** tutarını hesaplar. Hesap bakiyesi sıfırın altına (eksiye) inebilir ancak `-KMH Limiti` sınırını tek kuruş dahi aşamaz.
3. **`Hesabı Kaydet`** butonuna tıklayın.

> **En İyi Uygulama (Sistem Sağlığı Mutabakatı İçin Açılış Bakiyesi İpucu):** Yeni kasa veya banka kartı açarken kart üzerindeki başlangıç bakiyesini `0,00` bırakıp, dönem başı mevcut paranızı **Muhasebe & Finans > Nakit Plan Kalemleri** (**`/finans/nakit-plan`**) ekranından `Nakit Girişi` olarak ekleyip **`Gerçekleşti`** butonuyla hesaba işleyin. Böylece hem açılış paranızın resmi bir hareket kaydı oluşur hem de **`/sistem/saglik`** ekranındaki *"Kasa/Banka bakiye ↔ hareket toplamı"* kontrolü `0,00` farkla tam mutabık kalır.

### 2.5. TCMB Döviz Kurları Senkronizasyonu

**Menü Yolu:** `Ana Sayfa` → `MUHASEBE & FİNANS` → `TCMB Döviz Kurları` (**`/master-data/doviz-kurlari`**)

- BmrERP açılışta ve arka planda `01.01.2019` tarihinden bugüne kadar yayımlanmış tüm TCMB `USD` ve `EUR` **Döviz Alış** ve **Döviz Satış** kurlarını **4 ondalık hane (`0,0001`)** hassasiyetinde senkronize eder; hafta sonu ve resmi tatil günlerini otomatik önbelleğe alır.
- Gün içinde anlık kur güncellemesi için sağ üstteki **`TCMB Senkronize Et`** butonuna tıklayın.
- Özel bir tarih için kur girmek veya düzeltmek gerekirse **`+ Manuel Kur Girişi`** (**`/master-data/doviz-kurlari/yeni`**) → **`Döviz Kurunu Kaydet`** adımlarını kullanabilirsiniz.

---

## 3. Stok, Üretim & Fason Kesim Senaryoları

### 3.1. Ham Blok Alımı (`m³` / `ton`) ve Giydirilmiş Maliyet (Landed Cost) Girişi

#### Adım 1: Ham Blok Stok Girişi
1. **`ÜRETİM & STOK YÖNETİMİ`** → `Stok & Lot Yönetimi` (**`/stok/lotlar`**) → **`+ Yeni Stok Girişi`** (**`/stok/lotlar/yeni`**) ekranını açın.
2. **1. Stok Kategorisi Seçimi** bölümünden **`BLOK`** kartını seçin.
3. **2. Üretici, Taş Cinsi ve Kimlik Bilgileri** bölümünde:
   - **Depo**: Bloğun indiği depoyu (ör. `Merkez Depo`, `Ocak Sahası` veya doğrudan fason fabrikaya indiyse `Fason Atölye`) seçin.
   - **Üretici / Ocak**: Ocak tedarikçi carisini seçin.
   - **Taş Cinsi**: Listeden taş cinsini seçin (taşın özgül ağırlığı `ton/m³` alanına otomatik gelir).
   - **Blok No**: Tekil ocak/saha blok numarasını (ör. `BLK-TRV-201`), **Menşei**, **Seleksiyon** ve **GTİP Kodu** (`2515.11`) alanlarını girin.
4. **3. BLOK Ölçüleri, Tonaj ve Otomatik Hacim (`m³`)** bölümünde:
   - **`Boy (cm)`**, **`Yükseklik (cm)`** ve **`Genişlik / En (cm)`** ölçülerini girin. Sistem net hacmi (`m³`) ve özgül ağırlığa göre teorik tonajı otomatik hesaplar; kantar fişinizdeki gerçek tonajı **`Tonaj (ton)`** alanına yazabilirsiniz.
   - **Fiyatlandırma Birimi** (`TON` veya `M3`), **Alış Tipi** (`YURT İÇİ (KDV'Lİ)`, `İTHALAT`, `İHRAÇ KAYITLI`, `İSTİSNA / MUAF`), **Alış Birim Fiyatı**, **Para Birimi** ve **Fatura Durumu**nu seçin:
     - *Önemli:* Tedarikçinin resmi KDV'li/tevkifatlı faturasını ayrıca **Gelen Faturalar** (`/gelen-faturalar/yeni`) modülünden onaylayacaksanız, mükerrer cari alacak oluşmaması için stok girişinde Fatura Durumunu **`FATURASIZ - MAL GELDİ, FATURA BEKLENİYOR`** seçin; böylece malın alış maliyeti bloğun Landed Cost tablosuna işlenir, resmi fatura geldiğinde ise Gelen Faturalar üzerinden cariye işlenir.
5. **`Stoğa Kaydet`** butonuna tıklayın. *(Çok sayıda blok, plaka veya ebatlı kasayı tek seferde yüklemek için `/stok/lotlar` ekranındaki **`Excel'den İçe Aktar`** butonunu kullanarak 4 adımlı Excel sihirbazıyla toplu giriş yapabilirsiniz.)*

#### Adım 2: Nakliye ve Ek Giderlerin (Landed Cost) Bloğa Yedirilmesi
Ocaktan fabrikaya lowbed nakliyesi, vinç veya gümrük/liman masraflarını bloğun giydirilmiş maliyetine eklemek için:
1. **`/stok/lotlar`** listesinden ilgili bloğun **`Detay`** (**`/stok/lot/<id>`**) sayfasına girin (veya listede birden fazla bloğu kutucuklarla seçip üstteki **`+ Maliyet Ekle`** butonuna basın).
2. **`+ Maliyet Ekle`** penceresinde:
   - **Maliyet Türü**: `Nakliye (Ocak-Fabrika)` (`NAKLIYE`), `Gümrük/Liman Masrafı` (`GUMRUK_LIMAN`), `Fason İmalat/Cila` (`FASON_KESIM`), `Diğer Vergiler` veya `Diğer` seçin.
   - Tedarikçi cariyi (opsiyonel — seçilirse tedarikçi carisine otomatik alacak hareketi de yazar), belge numarasını, tutarı, para birimini ve KDV oranını (`KDV Dahil` / hariç) girip **`Maliyeti Kaydet`** butonuna tıklayın.
3. Tüm fatura bazlı maliyet belgelerini tek merkezden kontrol etmek veya tutar revizyonunda lotlara yeniden dağıtmak için **`Stok Maliyetleri & Gider Dökümü`** (**`/stok/maliyet-dokumu`**) ekranındaki **`Belgeyi Düzenle`** → **`Kaydet ve Lotlara Yeniden Dağıt`** özelliğini kullanabilirsiniz.

### 3.2. Kendi Fabrikamızda veya Fason Tesiste Blok Kesimi → Tekil Plaka (`Bundle`) Üretimi ve Fire/Verim Hesabı

#### Adım 1: Kesim Emri Açma (`KESİMDE`)
1. **`ÜRETİM & STOK YÖNETİMİ`** → `Üretim & Fason İmalat` (**`/uretim/`**) → **`+ Yeni Kesim Emri`** (**`/uretim/yeni`**) ekranını açın (veya doğrudan blok detay sayfasındaki **`Kesime Ver`** butonuna tıklayın).
2. **Kaynak Blok** seçin (ve belirli bir müşteri siparişi için kesiliyorsa opsiyonel **Sipariş** bağlantısını seçin).
3. **Üretim Tipi**ni belirleyin:
   - Kendi katrak/एसटी tesisinizde kesilecekse: **`Kendi Tesisimiz`** (`KENDI_TESIS`) → Kaynak bloğun durumu otomatik **`Kesimde`** olur.
   - Dışarıdaki fason fabrikada kesilecekse: **`Fason İmalat / Cila`** (`FASON`) ve **Fason Atölye / Cari** seçin → Kaynak bloğun durumu otomatik **`Fason Kesimde`** olur.
4. Kesim bittiğinde plakaların gireceği **Hedef Depo**, **Hedef Kalınlık (cm)** (ör. `2,00` veya `3,00`), **Hedef Yüzey İşlemi** (ör. `HONLU`, `CİLALI`), **Plaka Başlangıç No** (varsayılan `1`) ve biliniyorsa **Hariç Tutulacak Plaka No'ları** alanlarını doldurup **`Kesim Emrini Aç`** butonuna basın. Emir **`KESİMDE`** durumuyla açılır.

#### Adım 2: Kesimi Tamamlama, Tekil Plaka Üretimi, Fire ve Maliyet Dağıtımı
1. Kesim tamamlandığında **`/uretim/`** listesinden ilgili emrin **`Tamamla / Detay`** (**`/uretim/<id>`**) ekranına girin.
2. Çıkan plaka ölçülerini iki yoldan biriyle girin:
   - **Manuel Grup Girişi:** **`+ Ölçü Grubu Ekle`** butonuyla çıkan ölçü gruplarını (ör. 1. Grup: `285 × 170 × 2,00 cm` — `16 Adet`; 2. Grup: `285 × 166 × 2,00 cm` — `12 Adet`) girin.
   - **Excel Kesim Listesi:** Fason atölyeden gelen plaka ölçüm föyünü **`Excel'den Kesim Listesi Yükle`** butonuyla açılan 4 adımlı sihirbazdan yükleyin.
3. Kesim sırasında tamamen dağılan/iskartaya ayrılan ara plakalar varsa **`Hariç Tutulacak Plaka No'ları`** kutusuna virgülle yazın (ör. `6, 15`). Sistem `BLK-TRV-201-01`, `02`... şeklinde tekil plaka kodlarını üretirken `06` ve `15` numaralarını otomatik atlar!
4. Fason kesim ise fason işçilik tutarını, para birimini, KDV oranını ve fatura numarasını girebilirsiniz *(fason faturasını tevkifatlı olarak `Gelen Faturalar` modülünden girecekseniz fason tutarını burada boş/`0` bırakabilirsiniz)*.
5. **`Kesimi Tamamla & Plakaları Üret`** butonuna tıkladığınızda sistem tek atomik işlemde:
   - Her bir plakayı hedef depoda **tekil stok lotu** (`PLAKA`) olarak açar ve kaynak bloğa soy ağacı (`Kaynak Zinciri`) ile bağlar.
   - Kaynak bloğun durumunu **`Tükendi (Kesildi)`** yapar.
   - **Fire Oranı (%) Hesabı:** Bloğun net hacmi (`m³`) ile üretilen salim plakaların toplam net hacmini karşılaştırarak `Fire Oranı (%) = ((Giren Blok m³ - Çıkan Net Plaka m³) / Giren Blok m³) × 100` formülüyle fire yüzdesini `Decimal` hassasiyetinde emre kaydeder.
   - **Giydirilmiş Birim Maliyet Dağıtımı:** `Kaynak Bloğun Toplam Landed Cost (USD) + Fason KDV Hariç Net Maliyet (USD)` toplamını yalnızca **net çıkan salim `m²`** üzerine dağıtarak her plakanın gerçek `USD/m²` maliyetini hesaplar (fire maliyeti otomatik olarak salim plakalara yedirilir).
   - Üretilen plakalara saha demet/bandıl numarası (**`Bundle No`**, ör. `BND-TRV-01`) stok düzenleme ekranından veya sipariş rezervasyon seçicisinden atanabilir.

### 3.3. Ebatlı (`EBATLI` / Cut-to-Size) Kasa Girişi ve Saha Fire Düşümü

- **Ebatlı Kasa Girişi:** **`/stok/lotlar/yeni`** ekranında **`EBATLI`** kategorisini seçin. **Kaynak** olarak **`ÜRETİM`** (veya dış alımsa `SATIN ALMA`) seçip **Kasa No** (ör. `KSA-EXP-101`), ölçü (`Boy × Yükseklik × Kalınlık cm`, ör. `60 × 60 × 2,00`), **`Kasa Adedi`** ve **`Kasa İçi Adet`** girin. Sistem toplam parça adedini, toplam `m²`'yi ve taşın özgül ağırlığına göre brüt/net `kg` ağırlığını otomatik hesaplar; **`Stoğa Kaydet`** ile kaydedin.
- **Saha Kırık / Fire Düşümü:** Depoda bekleyen bir plaka veya ebatlı kasada sonradan kırık, çatlak, numune kesimi veya sayım eksiği oluşursa stoktan sessizce silinmez; **`/stok/lot/<id>`** detay ekranındaki **`Fire / Kırık / Sayım Farkı Düş`** butonuna basılır, gerekçe (`Kırık`, `Çatlak`, `Sayım Eksiği`, `Numune Kesimi`) ve düşülecek miktar girilip **`Fire Düşümünü Onayla`** tıklanır. Sistem `FIRE` tipi stok hareketi ve denetim izi oluşturur.

### 3.4. Tekil Plaka Rezervasyonu ve Depolar Arası Stok Transferi

- **Tekil Plaka & Bundle Rezervasyonu:** Proforma veya Kesin Sipariş formunda (**`/siparis/yeni`**) **`Stoktan Plaka & Bundle Seç`** butonuna tıkladığınızda yalnızca **`Stokta`** durumundaki serbest plakalar/lotlar listelenir. İstediğiniz plakaları seçip **`Bundle No`** atayarak **`Uygula`** dediğinizde ve belgeyi **`ONAYLANDI`** (veya `ÜRETİMDE`, `SEVKİYATA HAZIR`) durumunda kaydettiğinizde seçilen tüm plakaların durumu otomatik **`Rezerve`** olur. Rezerve plakalar başka bir müşteriye satılamaz, silinemez ve sevkiyat dışındaki çıkışlara kapatılır. Sipariş iptal edilirse plakalar otomatik **`Stokta`** durumuna geri döner.
- **Depolar Arası Stok Transferi:** Merkez fabrikadaki blokları fason atölyeye veya plakaları/kasaları liman sahasına taşımak için:
  1. **`ÜRETİM & STOK YÖNETİMİ`** → `Stok Hareketleri & Transfer` (**`/stok/hareketler`**) → **`+ Yeni Hareket / Transfer`** (**`/stok/hareketler/yeni`**) ekranını açın.
  2. **Hareket Tipi** olarak **`Depolar Arası Transfer`** (veya fasona gidiyorsa **`Fasona Gönderim`**) seçin, **İşlem Tarihi** ve **Hedef Depo / Fason Atölye** alanlarını belirleyin.
  3. **2. Çoklu Stok Seçici** tablosundan taşıyacağınız blok, plaka ve ebatlı kasaları işaretleyip **`+ Seçilenleri Sevkiyat Listesine Ekle`** butonuna basın (aynı transfer fişinde farklı kategorileri birleştirebilirsiniz).
  4. Alt çubuktaki **`Sevkiyatı / Hareketi Kaydet`** butonuna tıklayın. Seçilen tüm lotların deposu tek atomik işlemle güncellenir ve ortak sevkiyat referans numarası altında hareket geçmişine yazılır.

---

## 4. Satış, Proforma, Sevkiyat & Fatura Akışları

### 4.1. Yurtiçi TL Satış (KDV'li Standart Süreç)

1. **Sipariş Açma (`/siparis/yeni`):**
   - `PAZARLAMA & SATIŞ` → **`+ Yeni Sipariş`** ekranına gidin.
   - **Belge Tipi**: `KESİN SİPARİŞ`, **Durum**: `ONAYLANDI`, **Müşteri**: Yurtiçi müşteri carisi, **Para Birimi**: `TRY`.
   - **Satış Türü**: **`YURT İÇİ — KDV'Lİ`** (`YURT_ICI_KDVLI`), **KDV Oranı**: `%20` (tevkifatlı satışsa Satış Türü `YURT İÇİ — TEVKİFATLI KDV` ve tevkifat kesri seçilir).
   - Kalemleri ekleyip (stoktan lot rezerve ederek veya ölçü girerek) **`Proforma / Siparişi Kaydet`** butonuna tıklayın.
2. **Karayolu Sevkiyatı (`/sevkiyat/yeni`):**
   - Sipariş detay ekranındaki (**`/siparis/<id>`**) **`+ Sevkiyat / Konteyner Oluştur`** butonuna tıklayın.
   - **Taşıma Tipi**: **`Tır / Kamyon (Karayolu)`** (`TIR_KAMYON`), **İrsaliye No**, **Araç Plaka** ve **Şoför Bilgisi** girin; yüklenecek rezerve lotları işaretleyip **`Sevkiyatı Kaydet (Hazırlanıyor)`** butonuna basın.
   - Araç sahadan çıkarken sevkiyat detay ekranındaki (**`/sevkiyat/<id>`**) **`Sevkiyatı Onayla (Sevk Et)`** butonuna tıklayın (`İrsaliye (TR)` butonuyla sevk irsaliyesini yazdırabilirsiniz).
3. **KDV'li TL Satış Faturası (`/fatura/yeni`):**
   - Sevkiyat detayındaki **`+ Satış Faturası Kes`** butonuna tıklayın (veya `MUHASEBE & FİNANS` → **`+ Yeni Satış Faturası`** `/fatura/yeni` ekranından ilgili sevkiyatı seçin).
   - **Fatura Tipi**: **`Yurt İçi Satış Faturası (KDV'li)`** (`SATIS_YURTICI`), **Para Birimi**: `TRY`, **KDV Oranı**: `%20` kontrol edip **`Taslak Faturayı Kaydet`** butonuna basın.
   - Fatura detay ekranında (**`/fatura/<id>`**) son kontrolü yapıp **`Faturayı Onayla (Cariye İşle)`** butonuna tıklayın. Müşteri carisine KDV dahil genel toplam `BORÇ` olarak işlenir.

### 4.2. Yurtiçi Dövizli Satış (Manuel Kur Seçimi ve Tahsilat Sonrası Kur Farkı Faturası)

Yurt içi projelerde sözleşmenin `USD` veya `EUR` bazlı yapıldığı ve tahsilat tarihinde kur değişimi nedeniyle **Kur Farkı Faturası** kesilmesi gereken durumlarda:

1. **Manuel / Sözleşme Kurlu Fatura Kesimi (`/fatura/yeni`):**
   - **Fatura Tipi**: **`Yurt İçi Satış Faturası (KDV'li)`** (`SATIS_YURTICI`).
   - **Para Birimi**: `USD` (veya `EUR`), **KDV Oranı**: `%20`.
   - **Kur Türü ve Manuel Kur:** Sistem varsayılan olarak fatura tarihindeki TCMB `Döviz Satış` (`satis`) kurunu getirir; dilerseniz `Döviz Alış` (`alis`) seçebilir veya müşteriyle anlaştığınız özel kuru **`Kur`** kutusuna 4 ondalık hane olarak (ör. `38,4500`) elle yazabilirsiniz.
   - **`Kur Farkına Tabi`** kutucuğunun işaretli olduğundan emin olun, satırları ekleyip **`Taslak Faturayı Kaydet`** ve ardından **`Faturayı Onayla (Cariye İşle)`** butonuna basın. *(Not: Kur farkı muafiyeti olan özel anlaşmalarda `Kur Farkına Tabi` işaretini kaldırırsanız bu fatura kur farkı hesaplamalarına dahil edilmez.)*
2. **Tahsilat Girişi (`/finans/yeni` veya Cari `+ Hareket Ekle`):**
   - Müşteri ilerleyen bir tarihte ödeme yaptığında (kur örneğin `39,2300` olduğunda), **`/finans/yeni`** veya Cari Detay **`+ Hareket Ekle`** ekranından **Kapatılacak Belge / Fatura** olarak bu faturayı seçip tahsilatı kaydedin (özel kur uygulanıyorsa `Sözleşme Kuru` kutucuğunu işaretleyip kuru girebilirsiniz).
3. **Otomatik Kur Farkı Hesaplama ve Faturalandırma (`/cari/kur-farki`):**
   - **`MUHASEBE & FİNANS`** → `Cari Kartları` → ilgili müşterinin **`Detay`** (**`/cari/<id>`**) ekranındaki **`Kur Farkı`** butonuna (veya üst sekmedeki **`Kur Farkı Hesapla`** `/cari/kur-farki` sekmesine) tıklayın.
   - **Döviz**: `USD`, **Hesaplama Yöntemi**: **`Kapanan / Eşleşen Tahsilat & Ödemeler (Fatura Kuru vs. Ödeme Kuru)`** (`KAPANAN`) *(dönem sonu açık bakiye değerlemesi yapıyorsanız `Dönem Sonu Açık Bakiye Değerlemesi` seçilir)*, **KDV Oranı**: `%20` (`KDV Hariç` veya `KDV Dahil`) seçip **`Kur Farkı Hesapla`** butonuna basın.
   - Sistem fatura kuru (`38,4500`) ile tahsilat kuru (`39,2300`) arasındaki farkı eşleşen döviz tutarıyla çarparak kuruşu kuruşuna TL kur farkı satırlarını listeler:
     - **Lehte Kur Farkı (Kur Yükseldi — Biz Fatura Keseriz):** Sağ alttaki **`Kur Farkı Faturası Oluştur`** butonuna tıklayın. Sistem otomatik olarak `KUR_FARKI` (`Kur Farkı Faturası`) tipinde TL satış faturasını oluşturur, onaylar, cariye işler ve ilgili tahsilat satırlarını `kur_farki_islendi = True` olarak işaretleyerek mükerrer faturalamayı engeller!
     - **Aleyhte Kur Farkı (Kur Düştü — Karşı Taraf Fatura Kesti):** Sağ alttaki **`Kur Farkı Alacak Kaydını İşle`** butonuna tıklayarak müşterinin kur farkı alacağını (`KUR_FARKI_ALACAK`) cariye işleyin.

### 4.3. Doğrudan İhracat (`SATIS_IHRACAT`) Uçtan Uca Süreci

Yurt dışı alıcıya yapılan doğrudan ihracatta **Proforma → Plaka/Bundle Rezervasyon → Konteyner/BL/Packing List → TCMB Alış Kur Kilitli İhracat Faturası → GÇB İntaç Kapanışı ve Kur Farkı** zinciri şu sırayla yürütülür:

1. **Proforma Oluşturma ve Rezervasyon (`/siparis/yeni?belge_tipi=PROFORMA`):**
   - `PAZARLAMA & SATIŞ` → **`+ Yeni Proforma`** ekranını açın.
   - **Belge Tipi**: `PROFORMA`, **Durum**: `ONAYLANDI` (müşteri henüz onaylamadıysa `TASLAK` bırakabilirsiniz; `ONAYLANDI` seçildiğinde plakalar rezerve edilir), **Müşteri**: Yurtdışı alıcı, **Para Birimi**: `USD` veya `EUR`.
   - **Satış Türü**: **`İHRACAT (KDV İSTİSNASI — %0)`** (`IHRACAT`) — KDV otomatik `%0` olur.
   - **Teslim Şekli** (`FOB`, `CIF`, `CFR` vb.), **Ödeme Şekli** (`CAD - VESAİK MUKABİLİ`, `PEŞİN`, `AKREDİTİF (L/C)`), **Yükleme Limanı (POL)**, **Varış Limanı (POD)**, **GTİP Kodu** (ör. `6802.21`) ve proformaya basılacak **Banka Hesabı**nı seçin.
   - Kalem satırında **`Stoktan Plaka & Bundle Seç`** butonuna tıklayın; gönderilecek tekil plakaları işaretleyip **`Bundle No`** (ör. `BND-EXP-01`, `BND-EXP-02`) atayın ve **`Uygula`** → **`Proforma / Siparişi Kaydet`** butonuna basın.
   - Proforma detay ekranından (**`/siparis/<id>`**) **`Print Proforma (EN)`**, **`Packing List (EN)`**, **`Proforma + Packing List (EN)`** çıktılarını alabilir veya **`E-Posta Gönder`** ile doğrudan İngilizce şablonla müşteriye gönderebilirsiniz.
   - Müşteri kesin onayı verdiğinde detay ekranındaki **`Kesin Siparişe Dönüştür`** butonuna tıklayın (fiyat/miktar değişikliği gerekirse geçmişi bozmadan **`Revizyon Oluştur`** butonuyla yeni revizyon açabilirsiniz).
2. **Konteyner Yükleme, BL ve Çeki Listesi (`/sevkiyat/yeni`):**
   - Kesin sipariş detayından **`+ Sevkiyat / Konteyner Oluştur`** butonuna basın.
   - **Taşıma Tipi**: **`Konteyner (Denizyolu / İhracat)`** (`KONTEYNER`).
   - **Konteyner No** (ör. `MSCU8492014`), **Mühür No** (`Seal No`), **Konşimento (BL) No**, **Gemi Adı**, **Sefer No**, **Hat / Acente**, **ETD Tarihi** (tahmini kalkış), **ETA Tarihi** (tahmini varış) ve **`Free Time Bitiş`** tarihini girin.
     - *Demuraj Koruması:* `Free Time Bitiş` tarihine **5 gün veya daha az** kalan açık sevkiyatlar Ana Sayfa ve İhracat Operasyon kartında otomatik **`Free Time Riski`** uyarısı üretir!
   - Yüklenecek plakaları/kasaları onaylayıp **`Sevkiyatı Kaydet (Hazırlanıyor)`** ve konteyner mühürlendiğinde **`Sevkiyatı Onayla (Sevk Et)`** butonuna tıklayın.
   - Sevkiyat detayından (**`/sevkiyat/<id>`**) **`Packing List`**, **`Packing List PDF`**, **`Loading List (EN)`** çıktılarını alabilir, **`+ Evrak Yükle`** ile konşimento/fümigasyon/dolaşım belgelerini dijital arşive yükleyebilir ve tüm açık ihracat dosyalarını **`İhracat Operasyon & Evrak`** (**`/sevkiyat/ihracat-operasyon`**) ekranından takip edebilirsiniz.
3. **`TCMB Döviz Alış` Kur Kilidiyle İhracat Faturası Kesimi (`/fatura/yeni`):**
   - Sevkiyat detayındaki **`+ Satış Faturası Kes`** butonuna tıklayın.
   - **Fatura Tipi** olarak **`İhracat Satış Faturası (%0 KDV)`** (`SATIS_IHRACAT`) seçildiği anda:
     - KDV alanı otomatik gizlenir ve `%0,00` (`İhracat İstisnası`) olarak uygulanır.
     - **Kur Kilidi:** Vergi mevzuatı gereği kur türü otomatik **`TCMB Döviz Alış`** (`alis`) kuruna kilitlenir ve **Kur** kutusu salt-okunur (`readOnly`) hale gelir (manuel müdahale veya Döviz Satış kuru seçimi sistem tarafından reddedilir; bağlı GÇB zaten kapanmışsa doğrudan GÇB'nin `fiili_ihrac_tarihi` TCMB Döviz Alış kuru, henüz kapanmamışsa fatura tarihinin TCMB Döviz Alış kuru dondurulur).
   - **`Taslak Faturayı Kaydet`** → **`Faturayı Onayla (Cariye İşle)`** butonuna tıklayın. Detay ekranındaki **`Commercial Invoice`** veya **`Fatura (EN)`** butonuyla İngilizce ticari faturayı yazdırın.
4. **GÇB Bağlantısı ve `fiili_ihrac_tarihi` (İntaç) Kapanış Kuru & Fark Hesabı (`/gcb/`):**
   - **`SEVKİYAT`** veya **`MUHASEBE & FİNANS`** → `GÇB Takip & İntaç` (**`/gcb/`**) → **`+ Yeni GÇB Kaydı`** (**`/gcb/yeni`**) ekranından gümrük beyanname numarasını (`gcb_no`), **Tescil Tarihi**ni, gümrük idaresini, teslim şeklini ve döviz cinsini girip **`GÇB Kaydını Oluştur`** butonuna basın (`Durum: Tescil Edildi`).
   - GÇB detay ekranında (**`/gcb/<id>`**) **`+ Fatura Bağla`** ile ihracat faturanızı ve **`+ Sevkiyat Bağla`** ile konteyner sevkiyatınızı beyannameye bağlayın.
   - Gemi Türkiye gümrük bölgesinden çıkıp beyanname kapandığında (intaç), GÇB detay ekranındaki **`Fiili İhraç (Kapanış / İntaç) Kaydet`** kartına **`Fiili İhraç Tarihi`** (`fiili_ihrac_tarihi`) değerini girip **`GÇB'yi Kapat & TCMB Alış Kurunu Dondur`** butonuna tıklayın.
   - **Sonuç:** Sistem, `fiili_ihrac_tarihi` günündeki **TCMB Döviz Alış** kurunu beyannamenin **`Kapanış Kuru`** olarak dondurur, GÇB durumunu **`Kapandı (İntaç)`** yapar ve fatura kesim kuru ile GÇB kapanış kuru arasındaki **TL Matrah Kur Farkını** (orijinal döviz faturasını ve müşteri döviz borcunu bozmadan) hem GÇB detayında hem de **`/kdv-iade`** ekranındaki *İhracat & İhraç Kayıtlı Faturalar — Bağlı GÇB ve TL Matrah Dökümü* tablosunda otomatik hesaplayıp gösterir.

### 4.4. İhraç Kayıtlı Satış (`SATIS_IHRAC_KAYITLI` — 3065/11-1c) ve 90+90 Gün Takibi

İmalatçı sıfatıyla Türkiye'deki aracı ihracatçı firmaya **3065 sayılı KDV Kanunu 11/1-c** kapsamında KDV tahsil etmeden (tecil-terkinli) yapılan satışlarda:

1. **Sipariş ve Sevkiyat:** Sipariş formunda (**`/siparis/yeni`**) Satış Türünü **`YURT İÇİ — İHRAÇ KAYITLI (3065/11-1c)`** (`IHRAC_KAYITLI`) ve KDV Oranını `%20` seçin; sevkiyatı standart şekilde tamamlayın.
2. **İhraç Kayıtlı Fatura Kesimi (`/fatura/yeni`):**
   - **Fatura Tipi**: **`İhraç Kayıtlı Satış Faturası (3065/11-1c)`** (`SATIS_IHRAC_KAYITLI`) seçin.
   - Sistem `%20` KDV tutarını hesaplayıp faturada **Tecil KDV** olarak gösterir ancak **alıcıdan tahsil etmez** (`Genel Toplam = Ara Toplam`). **`Faturayı Onayla (Cariye İşle)`** dediğinizde aracı ihracatçı carisine yalnızca KDV'siz mal bedeli borç yazılır.
3. **90 Günlük Yasal Süre Sayacı ve `≤15 Gün` Kritik Uyarı Rozetleri:**
   - Fatura onaylandığı anda sistem, **fatura tarihini takip eden 3. takvim ayının son gününü** yasal ihracat son tarihi olarak hesaplar ve geri sayımı başlatır.
   - Henüz GÇB ile kapanmamış ihraç kayıtlı faturalar kalan gün sayısına göre hem Ana Sayfa Launchpad üst uyarı kartında (`KDV İade & Süre Takibi` butonuyla) hem **`/kdv-iade`** ekranındaki **`İhraç Kayıtlı (3065/11-1c) 90+90 Gün Süre Uyarıları`** tablosunda hem de fatura detayında otomatik renkli rozetlerle izlenir:
     - `> 30 gün`: Gri bilgi rozeti (`... gün kaldı`)
     - **`≤30 Gün`**: Mavi dikkat rozeti (`fiori-status--info`)
     - **`≤15 Gün`**: Turuncu kritik uyarı rozeti (`fiori-status--critical`, tablo üstünde **`≤15 Gün: X`**, satırda ör. **`12 gün kaldı`**)
     - **`≤7 Gün`** veya **`Gecikmiş`**: Kırmızı alarm rozeti (`fiori-status--negative`, `Son gün (0 gün)` veya `X gün gecikti`)
4. **`+90 Gün Ek Süre` İşaretleme (Toplam 180 Gün):**
   - Aracı ihracatçı yasal sürede ihraç edemeyip vergi dairesinden 90 günlük ek süre aldığında:
     - **`/kdv-iade`** ekranındaki uyarı tablosunda ilgili faturanın sağındaki **`+90 Gün Ek Süre`** butonuna **veya**
     - Fatura detay ekranındaki (**`/fatura/<id>`**) **`+90 Gün Ek Süre Tanımla`** butonuna tıklayın.
   - Yasal son tarihe otomatik `+90 gün` eklenir (alt satırda `+90 Gün Ek Süreli (180 Gün)` yazar). Yanlışlıkla işaretlendiyse aynı yerdeki **`Ek Süreyi Kaldır`** / **`+90 Gün Ek Süreyi Kaldır`** butonuyla geri alabilirsiniz.
5. **GÇB ile Kapatma (Tecil KDV Terkini):**
   - Aracı ihracatçı malı yurt dışına çıkardığında GÇB numarasını ve intaç tarihini alıp **`/gcb/yeni`** ekranından GÇB kaydını açın.
   - **`/gcb/<id>`** detay ekranında **`+ Fatura Bağla`** ile ihraç kayıtlı faturanızı bağlayın, **`Fiili İhraç Tarihi`**ni girip **`GÇB'yi Kapat & TCMB Alış Kurunu Dondur`** butonuna basın.
   - Bağlı GÇB kapandığı anda faturanın süre sayacı otomatik durur, rozet yeşil **`Tamamlandı`** *(yasal son tarihten sonra ihraç edildiyse `Tamamlandı (Gecikmeli)`)* durumuna geçer ve fatura açık uyarı listesinden düşer.

---

## 5. İstisnai & Kritik Sektör Senaryoları (Adım Adım İşlem Sırası)

### 5.1. Konsinye Satış, Kısmi Kesin Satış Mutabakatı ve Kalan Konsinye Takibi

Yurt dışındaki bir distribütörün showroom'una veya yurt içi bir bayiye *"satıldıkça bedeli ödenmek üzere"* konsinye mal gönderildiğinde:

1. **Malın Fiziksel Çıkışı / Konsinye Depoya Transferi:**
   - Mal yurt içindeki bir konsinye sahaya gidiyorsa önce `/stok/depolar/yeni` ile konsinye saha deposu açıp **`/stok/hareketler/yeni`** üzerinden **`Depolar Arası Transfer`** yapabilir; yurt dışına gümrüklü çıkıyorsa standart sevkiyat (`/sevkiyat/yeni`) ve gerekiyorsa gümrük faturasını (`/fatura/yeni`) kesebilirsiniz.
2. **Konsinye Takip Kaydını Açma (`/reklamasyon/konsinye/yeni`):**
   - **`MUHASEBE & FİNANS`** → `İade, Reklamasyon & Konsinye` (**`/reklamasyon/`**) → sağ üstteki **`+ Konsinyeye Al`** butonuna tıklayın (`Malı Konsinye Pozisyonuna Al` formu açılır).
   - **Müşteri / Konsinye Alan Cari**, **Tarih** ve **Lot / Bandıl / Kasa No** alanlarını doldurun.
   - Eğer sevkiyat sırasında resmi bir satış faturası kesildiyse **`Kaynak Satış Faturası (Nakit Akışından Düşülür)`** alanından bu faturayı seçin ve **Kaynak Fatura Ödeme Durumu**nu **`Fatura Henüz Ödenmedi — Satıldıkça Ödenecek`** (`ODENMEDI`) olarak bırakın *(bu seçim sayesinde henüz satılmamış konsinye faturası, 30/60/90 günlük Nakit Akışı projeksiyonunuzu yanıltıcı alacak olarak şişirmez!)*. Henüz fatura kesilmediyse **`-- Fatura Bağlantısı Yok --`** bırakın.
   - **Miktar**, **Birim** (`M2`, `ADET`, `TON`, `M3`), **Hedef Birim Fiyat** ve **Para Birimi** girip **`Konsinye Kaydını Oluştur`** butonuna tıklayın. Sistem `KNS-YYYY-NNNN` koduyla **`Açık (Konsinyede)`** durumunda kayıt açar.
3. **Kısmi Kesin Satış Mutabakatı (`Satış / Mutabakat Gir`):**
   - Müşteri konsinyedeki taşların bir kısmını (ör. 120 m²'nin 50 m²'sini) sattığında **`/reklamasyon/?tab=konsinye`** (`Konsinye Takibi`) sekmesini açın.
   - İlgili satırdaki **`Satış / Mutabakat Gir`** butonuna tıklayın.
   - Açılan pencerede **Satış Tarihi**, **Satılan Miktar** (ör. `50,000`) ve **Gerçekleşen Birim Fiyat** (ör. hedef `55,00 USD` iken müşteri kampanya ile `52,00 USD`'ye sattıysa `52,00`) girin:
     - **Kaynak fatura yoksa:** Sistem satılan tutarı (`50 × 52 = 2.600,00 USD`) müşteri carisine otomatik olarak **`Konsinye Satış Mutabakatı`** (`KONSINYE_SATIS`) borcu olarak işler.
     - **Kaynak fatura varsa ve gerçekleşen fiyat hedef fiyattan düşükse:** Penceredeki **`Fiyat farkı varsa otomatik Reklamasyon / Credit Note aç`** kutucuğu işaretli bırakıldığında, aradaki `150,00 USD` fiyat farkı için otomatik `CN-...` alacak dekontu üretilir (kaynak fatura ödenmediyse `Faturadan Düş` olarak doğrudan o faturanın açık borcundan düşer; fatura ödenmişse `Sonraki Siparişe Kredi` olarak müşteriye kullanılabilir kredi açar).
   - **`Kaydet`** butonuna basın.
4. **Kalan Konsinye Stoğunun Takibi:**
   - **`Konsinye Takibi`** sekmesinde kayıt durumu otomatik **`Kısmi Satıldı`** rozetine geçer; tabloda **`Kalan / Toplam Miktar`**, **`Kalan Tutar`**, **`Satılan Tutar`** ve satır altındaki açılır **`Satış Geçmişi`** tablosunda her bir kısmi satış partisi ve ortalama satış fiyatı canlı izlenir. Kalan miktar `0,000` olduğunda durum otomatik **`Kapalı (Mutabakat Tamam)`** olur. (Hatalı girilen bir kısmi satış satırı varsa `Satış Geçmişi` içindeki **`Sil`** butonuyla geri alınıp miktar konsinyeye iade edilebilir.)

### 5.2. Kapanmış Satışın Kalite Sorunu Nedeniyle Konsinyeye Çevrilip Paranın Başka Siparişe Kaydırılması

**Gerçek Saha Senaryosu:** Müşteriye mal satıldı, faturası kesilip onaylandı (hatta KDV dönemi kapandı) ve müşteri parayı ödedi. Ancak konteyner açıldığında renk/ton farkı veya kılcal damar sorunu çıktı. Müşteri *"Bu taşları iade göndermeyeyim, showroom'umda konsinye kalsın satabildiğim kadarını satayım; sana ödediğim parayı ise yeni vereceğim siparişe sayalım"* dedi.

**Kural:** Geçmiş onaylı faturaya ve kasa geçmişine **kesinlikle dokunulmaz** (iptal edilmez, tutarı değiştirilmez). İşlem sırasıyla şu 4 adımda temiz ve denetlenebilir şekilde yürütülür:

1. **Adım 1 — Eski Faturaya Dokunmadan Müşteriye İade / Credit Note Alacağı Açma:**
   - *Durum A (Mal müşterinin yurt dışı/uzak sahasında kalacak, fiziksel olarak merkez depomuza dönmeyecekse):*
     1. **`MUHASEBE & FİNANS`** → `İade, Reklamasyon & Konsinye` (**`/reklamasyon/`**) → **`+ Yeni Reklamasyon (CN)`** (**`/reklamasyon/yeni`**) ekranını açın.
     2. **Müşteri**yi ve **Kaynak Satış Faturası** olarak eski kapanmış faturayı seçin.
     3. **Tutar** alanına konsinyeye çevrilen malın fatura bedelini, **Gerekçe** alanına `Ton / Damar Farkı` (veya `Çatlak / Kılcal Kusur`) girin.
     4. **Uygulama Tipi** olarak mutlaka **`Sonraki Siparişe Kredi (Mahsup)`** (`SONRAKI_SIPARISE_KREDI`) seçin ve **`Reklamasyonu Onayla & Cariye Alacak İşle`** butonuna basın. *(Müşteri carisine `CN-YYYY-NNNN` belge numarasıyla alacak işlenir ve yeni siparişlerde kullanıma hazır kredi havuzu oluşur.)*
   - *Durum B (Mal fiziksel olarak bizim kontrolümüzdeki konsinye/liman depomuza geri alınıyorsa):*
     1. **`/reklamasyon/`** → **`+ Satıştan İade`** (**`/reklamasyon/iade/yeni`**) ekranını açın; eski faturayı ve malın alınacağı depoyu seçip **`İadeyi Onayla (Cari ALACAK + IADE_GIRIS)`** butonuna basın (`IADE-YYYY-NNNN` ile cari alacaklanır ve mal depoya girer).
     2. Ardından malı ayrı bir konsinye deposunda izleyecekseniz **`/stok/hareketler/yeni`** ekranından **`Depolar Arası Transfer`** ile konsinye deposuna aktarın.
2. **Adım 2 — Malı Konsinye Takibine Alma (`/reklamasyon/konsinye/yeni`):**
   - **`/reklamasyon/`** → **`+ Konsinyeye Al`** butonuna tıklayın.
   - Müşteriyi, lot/kasa numarasını, konsinyeye bırakılan miktarı ve yeni hedef satış birim fiyatını girin.
   - Eski fatura Credit Note / İade ile zaten mahsuplaşıp kapatıldığı için **`Kaynak Satış Faturası`** alanını **`-- Fatura Bağlantısı Yok --`** olarak bırakın (böylece müşteri ileride konsinye malı sattıkça `Satış / Mutabakat Gir` yaptığınızda cariye yeni net satış borcu işlenir) ve **`Konsinye Kaydını Oluştur`** butonuna basın.
3. **Adım 3 — Kasa Girişi Olmadan Paranın Yeni Siparişe / Faturaya Kaydırılması:**
   - **Yöntem 1 (`CN-...` Credit Note Kredisi Kullanıldıysa — En Pratik Yol):**
     1. Müşterinin yeni siparişini (**`/siparis/yeni`**) veya yeni satış faturasını (**`/fatura/yeni`**) açıp müşteriyi ve para birimini seçin.
     2. Formun alt kısmında sarı şeritli **`Reklamasyon Kredisi Kullan (Credit Note Mahsubu)`** paneli otomatik görünür.
     3. Adım 1'de açtığınız `CN-YYYY-NNNN` satırının kutucuğunu işaretleyin ve mahsup edilecek tutarı kontrol edip siparişi/faturayı kaydedin. **Kasaya tek kuruş yeni giriş yapılmadan** eski ödenmiş para yeni siparişin/faturanın tutarından otomatik düşülür!
   - **Yöntem 2 (`IADE-...` Satıştan İade veya Sipariş Avansı Kullanıldıysa):**
     - Eğer eski ödeme siparişe bağlı bir **`Avans Tahsilatı`** ise: Müşterinin Cari Detay (**`/cari/<id>`**) ekranında ilgili avans hareketinin yanındaki **`Siparişe Kaydır`** butonuna tıklayın; açılan **`Avansı Başka Siparişe Kaydır`** penceresinden yeni siparişi seçip **`Avansı Kaydır`** butonuna basın. Sistem kasaya dokunmadan eski siparişten `Avans Kaydırma (Çıkış)`, yeni siparişe `Avans Kaydırma (Giriş)` yazar.
     - Eğer `Satıştan İade` (`IADE-...`) ile cari alacak oluştuysa: Yeni siparişin faturası onaylandığında Cari Detay (**`/cari/<id>`**) → **`+ Hareket Ekle`** ekranından kasa gerektirmeyen **`Mahsup`** (`MAHSUP`) işlem tipini seçip **Kapatılacak Belge** olarak yeni faturayı bağlayarak kasa hareketi olmaksızın yeni faturayı kapatabilirsiniz.

### 5.3. Reklamasyon / Kırık Kredisi (`CN-...`) & Satıştan İade (`IADE-...`)

Operatörlerin en çok dikkat etmesi gereken ayrım, **malın fiziksel olarak depomuza geri dönüp dönmediğidir**:

| Kriter | Reklamasyon / Credit Note (`CN-YYYY-NNNN`) | Satıştan İade (`IADE-YYYY-NNNN`) |
| :--- | :--- | :--- |
| **Ne Zaman Kullanılır?** | Taş müşteride kalır; kırık, çatlak, ölçü veya ton farkı nedeniyle **fiyat indirimi / kredi notu** verilir. | Taş (kasa veya plaka) fiziksel olarak **depomuza geri gelir**. |
| **Stok Etkisi** | **Yoktur** (depo stoğu artmaz). | Seçilen depoya otomatik **`IADE_GIRIS`** stok girişi yapar. |
| **Cari Etkisi** | Onaylandığında cariye `REKLAMASYON_KREDI` **`ALACAK`** işler. | Onaylandığında cariye `IADE_SATIS` **`ALACAK`** işler. |
| **Ekran & Buton** | `/reklamasyon/yeni` → **`Reklamasyonu Onayla & Cariye Alacak İşle`** | `/reklamasyon/iade/yeni` → **`İadeyi Onayla (Cari ALACAK + IADE_GIRIS)`** |

#### Reklamasyon (`CN-...`) Uygulama Detayları
1. **`/reklamasyon/yeni`** ekranında **Gerekçe** (`Ton / Damar Farkı`, `Çatlak / Kılcal Kusur`, `Kırık / Hasarlı Ürün`, `Ölçü / Kalınlık Farkı`, `Diğer / Ticari Mutabakat`) seçilir.
2. **Uygulama Tipi** iki seçeneklidir:
   - **`Faturadan Düş (Alacak Dekontu)`** (`FATURADAN_DUS`): Müşteri kaynak faturayı henüz ödememiştir; indirim doğrudan o faturanın açık borcunu azaltır (gelecek siparişlerde tekrar indirim olarak çıkmaz). *Kaynak satış faturası seçimi zorunludur.*
   - **`Sonraki Siparişe Kredi (Mahsup)`** (`SONRAKI_SIPARISE_KREDI`): Müşteri eski faturayı ödemiştir; tutar müşterinin açık kredi havuzuna alınır ve yeni proforma/faturalarda tek tıkla mahsup edilir.
3. **Onay Akışı:** Kullanıcının **`Reklamasyon / İndirim Onay Yetkisi`** varsa kayıt doğrudan `Onaylandı` olarak cariye işlenir. Yetkisi yoksa buton **`Onay Talebi Olarak Kaydet (Onay Bekliyor)`** olarak görünür ve yetkili yönetici/muhasebeci `/reklamasyon/` listesindeki **`Onayla`** (veya detaydaki **`Reklamasyonu Onayla`**) butonuna basana kadar cari bakiyeyi etkilemez.
4. Detay ekranından (**`/reklamasyon/<id>`**) **`Ek Yükle`** ile müşterinin gönderdiği kırık taş fotoğraflarını yükleyebilir ve **`Yazdır / PDF (Credit Note — EN / TR)`** ile resmi Credit Note belgesini alabilirsiniz.

### 5.4. Avans Tahsilatı, Sipariş/Fatura Mahsubu ve Avans İadesi

1. **Müşteriden Avans Tahsilatı:**
   - Cari Detay (**`/cari/<id>`**) veya Genel Cari Hareketler (**`/cari/hareketler`**) ekranında **`+ Hareket Ekle`** butonuna tıklayın.
   - **İşlem Tipi**: **`Avans Tahsilatı`** (`AVANS_TAHSILATI`).
   - Paranın girdiği **Kasa / Banka Hesabı**nı, tutarı, para birimini ve hangi sipariş için alındıysa **`Bağlı Sipariş / Proforma`** alanını seçip **`Hareketi Kaydet`** butonuna basın. *(Hem kasa/banka bakiyesi artar hem müşteri carisi alacaklanır hem de Sipariş Ekstresi'ne avans olarak yansır.)*
2. **Sipariş Ekstresi ve Faturadan Mahsup:**
   - Cari Detay ekranındaki **`Sipariş Ekstresi`** (**`/cari/<id>/siparis-ekstresi`**) butonuna tıklayarak her bir siparişin toplam tutarını, alınan avans/tahsilatı, faturalanan tutarı ve kalan sipariş bakiyesini kronolojik olarak izleyebilirsiniz.
   - Bir siparişteki fazla avansı müşterinin başka bir aktif siparişine aktarmak için hareket satırındaki **`Siparişe Kaydır`** butonunu (veya `+ Hareket Ekle` → **`Sipariş Avans Aktarımı`** işlem tipini) kullanabilirsiniz.
3. **Kısmi veya Tam Avans İadesi:**
   - Sipariş iptal edildiğinde veya metraj küçüldüğünde müşteriye alınan avansın tamamını ya da bir kısmını geri ödemek için **`+ Hareket Ekle`** penceresini açın.
   - **İşlem Tipi**: **`Avans Ödemesi`** (`AVANS_ODEMESI`) seçin.
   - Paranın çıkacağı **Kasa / Banka Hesabı**nı, iade edilecek tutarı, ilgili **`Bağlı Sipariş / Proforma`**yı ve açıklama notunu (ör. `"METRAJ REVİZYONU NEDENİYLE KISMİ AVANS İADESİ"`) girip **`Hareketi Kaydet`** butonuna tıklayın. *(Sistem seçilen kasa/bankanın kullanılabilir limitini kontrol ederek çıkışı yapar ve cariyi borçlandırarak avans bakiyesini düşürür.)*

---

## 6. GÇB Takibi, KDV İadesi & Dönem Kilidi

### 6.1. GÇB Detayından Fatura/Sevkiyat Bağlama ve İntaç Kapanışı

**Menü Yolu:** `MUHASEBE & FİNANS` (veya `SEVKİYAT`) → `GÇB Takip & İntaç` (**`/gcb/`**)

1. **`+ Yeni GÇB Kaydı`** (**`/gcb/yeni`**) ekranından beyanname numarasını, tescil tarihini, gümrük idaresini, GTİP özetini, teslim şeklini ve döviz cinsini girip (isterseniz aynı anda bağlı fatura ve sevkiyatları da seçerek) **`GÇB Kaydını Oluştur`** butonuna tıklayın.
2. Sonradan belge bağlamak veya ayırmak için GÇB detay ekranına (**`/gcb/<id>`**) gidin:
   - **Bağlı Faturalar** kartında onaylı ihracat veya ihraç kayıtlı faturayı seçip **`+ Fatura Bağla`** butonuna basın (ayırmak için **`Bağı Kaldır`**).
   - **Bağlı Sevkiyatlar** kartında ilgili konteyner sevkiyatını seçip **`+ Sevkiyat Bağla`** butonuna basın.
   - GÇB PDF nüshasını ve gümrük alındılarını **`+ Evrak Yükle`** ile beyanname arşivine ekleyin.
3. Beyanname intaç olduğunda **`Fiili İhraç (Kapanış / İntaç) Kaydet`** bölümüne **`Fiili İhraç Tarihi`** girip **`GÇB'yi Kapat & TCMB Alış Kurunu Dondur`** butonuna tıklayın:
   - Beyanname durumu **`Kapandı (İntaç)`** olur.
   - Fiili ihraç gününün **TCMB Döviz Alış** kuru otomatik çekilip `kapanis_kuru` olarak dondurulur.
   - Bağlı ihraç kayıtlı faturaların 90/180 günlük süre sayacı yeşil **`Tamamlandı`** rozetiyle kapanır.

### 6.2. Yüklenilen KDV Dağıtımı (Tek Alış Faturasını Birden Fazla GÇB'ye Bölüştürme)

Mermer ihracatında tek bir yüksek tutarlı ham blok alış faturasının, elektrik/enerji faturasının veya fason kesim faturasının KDV'si aynı ayda veya farklı aylarda çıkan birden fazla ihracat GÇB'sinin bünyesine girebilir.

**Adım Adım Uygulama:**
1. Önce tedarikçi alış/hizmet faturasını **`MUHASEBE & FİNANS`** → `Gelen Faturalar` (**`/gelen-faturalar/`**) → **`+ Yeni Gelen Fatura`** (**`/gelen-faturalar/yeni`**) ekranından kaydedip detay sayfasında **`Onayla & Cariye ALACAK İşle`** butonuyla onaylayın. *(Örnek: `TRS2026000509` nolu blok alış faturasının toplam KDV'si `130.000,00 TRY` olsun.)*
2. **`MUHASEBE & FİNANS`** → `KDV İade & Aylık Özet` (**`/kdv-iade`**) ekranını açın ve **`Yüklenilen KDV Dağıtımı`** bölümüne inin.
3. **1. GÇB Payını Ayırma:**
   - **İade Dönemi**: İlgili ayı (ör. `2026-12`) seçin.
   - **Alış / Hizmet Faturası**: Listeden `[TAM] TRS2026000509 — ... (Kalan KDV: 130.000,00 / 130.000,00 TRY)` satırını seçin.
   - **Bağlı GÇB**: 1. ihracat beyannamesini seçin.
   - **Yüklenilen KDV Tutarı (TRY)**: Bünyeye giren payı (ör. `75.000,00`) ve açıklamasını yazıp **`+ Yüklenilen KDV Ekle`** butonuna basın.
4. **2. GÇB Payını Ayırma ve Kalan KDV Takibi:**
   - Aynı alış faturası seçim kutusunda artık otomatik olarak **`[KISMEN]`** öneki ve kalan bakiyesiyle (`Kalan KDV: 55.000,00 / 130.000,00 TRY`) görünür!
   - Aynı faturayı tekrar seçip 2. GÇB'ye örneğin `40.000,00` TRY daha dağıtabilirsiniz (tabloda kalan KDV rozeti `15.000,00 TRY` olarak güncellenir).
   - Kalan KDV `0,00 TRY` olduğunda fatura **`[TÜKENDİ]`** durumuna geçer ve seçim listesinde otomatik devre dışı (`disabled`) bırakılır. Kalan KDV'den fazla tutar girilirse sistem işlemi kesin olarak reddeder.
5. Dönemin vergi dairesi / GEKSİS başvuru sürecini takip etmek için aynı sayfadaki **`Yeni KDV İade Dosyası`** formundan dosya kaydı açıp durumunu (`Hazırlanıyor`, `Vergi Dairesinde`, `YMM İncelemede`, `Ödendi / Mahsup Edildi`, `Reddedildi`) izleyebilir, üstteki **`Excel İndir`** / **`PDF İndir`** butonlarıyla KDV İade özet raporunu dışa aktarabilirsiniz.

### 6.3. KDV Dönem Kilidi (`OTOMATIK_KDV_KILIT_GUNU = 29`, Otomatik/Manuel Kilit ve Geçici Açma)

KDV beyannamesi verildikten sonra geçmiş aya yanlışlıkla yeni satış veya alış faturası girilmesini, değiştirilmesini ya da silinmesini önlemek için BmrERP'de çift katmanlı **KDV Dönem Kilidi** çalışır:

1. **`OTOMATIK_KDV_KILIT_GUNU = 29` Kuralı:**
   - Türkiye KDV beyanname takvimine (takip eden ayın 28'i) uygun olarak, **takip eden ayın 29. gününe girildiğinde (`gün >= 29`) bir önceki ayın KDV dönemi sistem tarafından otomatik kilitlenir**.
   - Cari aydan 2 ve daha fazla ay önceki tüm geçmiş dönemler ise her zaman otomatik kilit kapsamındadır.
2. **`Otomatik` vs `Manuel` Kilit Rozetleri (`/kdv-iade`):**
   - Sistem takvim kuralıyla kilitlediyse **`Dönem Kilitli (YYYY-AA)`** yanında mavi **`Otomatik`** rozeti (Kilitleyen: `Sistem (Otomatik)`),
   - Yetkili kullanıcı beyannameyi erken bitirip **`Dönemi Kilitle (YYYY-AA)`** butonuyla kapattıysa gri **`Manuel`** rozeti görünür.
3. **Kilitli Döneme Fatura Girme Engeli:**
   - Kilitli bir aya tarihli yeni **Satış Faturası** (`/fatura/yeni`) veya **Gelen Fatura** (`/gelen-faturalar/yeni`) kaydetmeye, düzenlemeye, onaylamaya ya da silmeye çalıştığınızda sistem işlemi durdurur ve şu mesajı verir:
     > `"Kilitli döneme (AA/YYYY) kayıt yapmaya çalışıyorsunuz. İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."`
4. **Gerekçe Notuyla Geçici Kilit Açma (`kilidi_acildi`):**
   - Yalnızca **`ADMIN`**, **`YÖNETİCİ`** veya **`MUHASEBE`** rolündeki yetkili kullanıcılar kilit açabilir.
   - **`/kdv-iade`** ekranında ilgili dönemi seçip (veya *KDV Dönem Kilidi Yönetimi* tablosundaki satırdan) **`Kilit açma gerekçe notu...`** kutusuna düzeltme nedenini (ör. `"Düzeltme beyannamesi için unutulan gümrük faturası girişi"`) yazın ve **`Kilidi Aç (YYYY-AA)`** (veya satırdaki **`Kilidi Aç`**) butonuna tıklayın.
   - Dönemin durumu veritabanında `kilidi_acildi` olarak işaretlenir ve sayfa başlığında **`Dönem Açık (YYYY-AA)`** + **`Geçici Açık`** rozeti yanar. Otomatik kilit senkronizasyonu `kilidi_acildi` durumundaki dönemleri kendiliğinden tekrar kilitlemez; düzeltme faturanızı girdikten sonra aynı ekrandan **`Dönemi Kilitle (YYYY-AA)`** butonuna basarak dönemi yeniden güvenle kilitleyin. Tüm kilit açma ve kapama işlemleri **Sistem Denetim Kayıtları**na işlenir.

---

## 7. Finans, Kasa/Banka, Çek/Senet & Kredi

### 7.1. Tahsilat, Ödeme, KMH Kullanımı ve Bakiye Mutabakatı

**Menü Yolu:** `MUHASEBE & FİNANS` → `Tahsilat & Ödeme` (**`/finans/hareketler`**) → **`+ Tahsilat Kaydet`** veya **`+ Ödeme Kaydet`** (**`/finans/yeni`**)

1. **Tahsilat ve Tedarikçi Ödemesi:**
   - İşlem türünü (`TAHSILAT` veya `ODEME`), cari hesabı, kasa/banka hesabını, tutarı ve varsa kapatılacak satış faturasını seçip **`Kaydet ve İşle`** butonuna tıklayın.
   - **Çapraz Döviz Desteği:** Müşterinin USD faturasını TL banka hesabınıza gelen havale ile (veya EUR hesaptan) kapatabilirsiniz; sistem işlem günündeki TCMB kurunu (veya Cari `+ Hareket Ekle` ekranında girdiğiniz özel sözleşme kurunu) kullanarak hem kasa/banka dövizini hem cari dövizini tek atomik işlemde çevirip işler.
2. **KMH Kullanımı ve Geçmiş Tarihli Çıkış Koruması:**
   - KMH tanımlı bir banka hesabında mevduat bakiyesi bitse bile tanımlı KMH limitine kadar ödeme yapabilirsiniz (hesap bakiyesi örneğin `-145.000,00 TRY` olarak görünür, kalan kullanılabilir limit `355.000,00 TRY` olarak izlenir).
   - **Geçmiş Tarihli Çıkış Kalkanı:** Geçmiş bir tarihe ödeme girerseniz sistem yalnızca bugünkü bakiyeye bakmaz; **o tarihten bugüne kadarki tüm ara günlerin gün sonu bakiyelerini** tek tek kontrol eder. Eğer ara günlerde herhangi bir gün kasa sıfırın altına düşüyor veya banka KMH limiti aşılıyorsa işlemi reddederek hangi gün limitin aşıldığını açıkça bildirir.

### 7.2. Çek Koçanı, Müşteri Çeki / Verilen Çek ve Vade Uyarıları

**Menü Yolu:** `MUHASEBE & FİNANS` → `Çek & Senetler` (**`/ceksenet/`**)

1. **Çek Koçanı Tanımlama (`/ceksenet/kocanlar`):**
   - Kendi çekinizi kesmeden önce `/ceksenet/` ekranındaki **`Çek Koçanları`** butonuna tıklayın.
   - `Çek Kullanımı Var` işaretli banka hesabınızı, **Koçan Adı**nı, **Para Birimi**ni, **Seri Öneki**ni (ör. `ISB`), **Başlangıç No** (ör. `0004501`) ve **Yaprak Sayısı**nı (ör. `25`) girip **`+ Koçanı Kaydet`** butonuna basın.
   - Koçan detayından (**`/ceksenet/kocanlar/<id>`**) dolu/boş yaprakları izleyebilir, **`+ Sıradaki Yapraktan Çek Kes`** ile otomatik yaprak numarasıyla çek kesebilir veya hatalı/yırtılan yaprağı **`Zayi / İptal Yaprak`** → **`Zayi İşaretle`** ile kapatabilirsiniz.
2. **Müşteri Çeki (`ALINAN`) ve Verilen Çek (`VERILEN`) Girişi (`/ceksenet/yeni`):**
   - **`+ Yeni Çek / Senet`** ekranından **Evrak Türü** (`Çek` / `Senet`) ve **Yön** (`Alınan (Müşteri)` veya `Verilen (Kendi Evrakımız)`) seçin.
   - Müşteri çekinde keşideci cariyi, banka/şube bilgisini, çek numarasını, vade tarihini ve tutarını girip **`Portföye Kaydet`** butonuna basın (müşteri carisi otomatik alacaklanır, evrak **`Portföyde`** durumuna girer).
   - Kendi çekinizde koçanınızı ve tedarikçi cariyi seçip **`Verilen Evrakı Kaydet`** butonuna basın (tedarikçi carisi otomatik borçlanır).
3. **Çek/Senet Yaşam Döngüsü Aksiyonları (`/ceksenet/<id>`):**
   - **`Bankaya Tahsile Ver`**: Portföydeki müşteri çekini bankaya tahsile gönderir (`Bankada Tahsilde`).
   - **`Tahsil Et`** / **`Öde`** → **`Tahsil Et ve Hesaba İşle`**: Vadesi geldiğinde seçilen banka/kasa hesabına parayı geçirir (`Tahsil Edildi` / `Ödendi`).
   - **`Ciro Et`**: Portföydeki müşteri çekini bir tedarikçi carisine ödeme olarak devreder (`Ciro Edildi`).
   - **`Karşılıksız İşaretle`**: Karşılıksız çıkan çeki işaretleyip cari borcu otomatik geri yükler (`Karşılıksız`).
   - **`İade / İptal`**: Evrakı carisine iade eder veya iptal eder (`İade Edildi` / `İptal`).
4. **Otomatik Vade Uyarıları:** Vadesi bugün olan, **3 gün içinde dolacak** veya **vadesi geçmiş** açık çek/senetler Ana Sayfa Launchpad'in en üstünde uyarı şeridi olarak belirir; **`Yaklaşanları Gör`** ve **`Gecikenleri Gör`** butonlarıyla tek tıkla listelenir.

### 7.3. Ticari Banka Kredisi, Sabit Giderler ve Nakit Akışı Planı

Ticari işletme/makine banka kredileri, aylık sabit işletme giderleri ve 30/60/90 günlük nakit projeksiyonu şu üç ekranın entegrasyonuyla yönetilir:

1. **Sabit Giderler ve Aylık Kredi Taksit Şablonu (`/finans/sabit-giderler`):**
   - `MUHASEBE & FİNANS` → **`Sabit Giderler`** ekranını açın.
   - Tekrarlayan aylık ödemelerinizi uygun **Kategori** ile kaydedin:
     - **`Kredi / Leasing Taksiti`** (`KREDI`) — ör. *"Ziraat Bankası 24 Ay İşletme & Katrak Kredisi"*
     - `Kira & İşyeri` (`KIRA`), `Personel Maaş & SGK` (`MAAS`), `Elektrik / Su / Doğalgaz` (`ENERJI`), `Vergi & Mali Yükümlülük` (`VERGI`), `Sigorta & Kasko` (`SIGORTA`), `Haberleşme & Yazılım` (`HABERLESME`), `Diğer Sabit Gider` (`DIGER`).
   - Tutar, para birimi ve her ayın **`Ödeme Günü`**nü (`1`–`31`) girip **`Kaydet`** butonuna basın. Aktif tüm sabit giderler nakit akışı takvimine her ay otomatik yansır.
2. **Nakit Plan Kalemleri ve Kredi Taksit Ödemesini Gerçekleştirme (`/finans/nakit-plan`):**
   - Bankadan kredi kullanımı (`Nakit Girişi`) veya belirli tarihteki anapara+faiz kredi taksit ödemeleri ile faturasız beklenen giriş/çıkışları **`Nakit Plan Kalemleri`** (**`/finans/nakit-plan`**) ekranından **Tarih**, **Yön** (`Nakit Girişi` / `Nakit Çıkışı`), **Tutar** ve **Açıklama** ile **`Kaydet`** butonuna basarak planlayın.
   - Taksit ödeme günü geldiğinde ilgili satırdaki **`Gerçekleşti`** butonuna tıklayın; açılan **`Kalemi Gerçekleştir`** penceresinden ödemenin çekildiği banka hesabını (ör. KMH limitli TL hesabınızı) seçip **`Gerçekleştir`** butonuna basın. Sistem tek tıkla banka hesabınızdan çıkışı yapar ve plan kalemini banka hareketiyle ilişkilendirir! (Gerekirse **`Bekliyor Yap`** butonuyla geri alınabilir.)
3. **Nakit Akışı & Vade Projeksiyonu (`/finans/nakit-akisi`):**
   - `MUHASEBE & FİNANS` → **`Nakit Akışı & Vade Projeksiyonu`** ekranı; mevcut kasa/banka bakiyelerinizi, açık satış/gelen fatura vadelerini *(konsinyedeki ödenmemiş faturaları hariç tutarak)*, portföydeki çek/senet vadelerini, sabit gider/kredi günlerini ve bekleyen nakit plan kalemlerini birleştirir.
   - Üst sekmeden **`30 Gün` / `60 Gün` / `90 Gün`** ufkunu ve **`Günlük`**, **`Haftalık`** veya **`Takvim`** görünümünü seçerek nakit sıkışıklığı yaşanabilecek günleri önceden görebilir, **`Excel (.xlsx) İndir`** ile raporu dışa aktarabilirsiniz.

---

## 8. Yedekleme, Sistem Sağlığı & Sık Karşılaşılan Hatalar

### 8.1. Sistem Sağlığı (`/sistem/saglik`) Mutabakat Kontrolleri

**Menü Yolu:** `Ana Sayfa` → `ADMIN PANOSU` → `Sistem Sağlığı` (**`/sistem/saglik`**) *(Yalnızca Yönetici / Sistem Yöneticisi)*

Bu ekran veritabanında **hiçbir kaydı değiştirmeden (salt-okunur)** aktif firmanız için 4 kritik veri tutarlılığı taraması yapar (**`Yeniden Tara`** butonuyla anlık yenilenir):
1. **`Cari bakiye ↔ hareket toplamı`**: Her carinin döviz bazlı özet bakiye tablosu (`CariFirmaBakiyeleri`) ile aktif cari hareketlerinin (`CariHareketleri`) borç/alacak toplamını kuruşu kuruşuna karşılaştırır (fark varsa `Sorun` üretir).
2. **`Kasa/Banka bakiye ↔ hareket toplamı`**: Kasa hesaplarında negatif bakiye olup olmadığını, banka hesaplarında KMH limitinin aşılıp aşılmadığını (`Sorun`) ve kart bakiyesi ile aktif kasa/banka hareketlerinin net toplamı arasında fark olup olmadığını (`Uyarı`) denetler.
3. **`Onaylı fatura ↔ cari/stok/sevkiyat bağlantısı`**: `ONAYLANDI` durumundaki her satış faturasının aktif bir cari borç hareketine sahip olup olmadığını, bağlı sevkiyatının iptal edilip edilmediğini (`Sorun`) veya sevkiyatsız faturalarda stok çıkış hareketinin eksik kalıp kalmadığını (`Uyarı`) tarar.
4. **`Son yedek yaşı`**: Son alınan yedeğin üzerinden **7 gün** geçtiyse `Uyarı`, **30 gün** geçtiyse veya hiç yedek yoksa `Sorun` bildirir.

Tüm kontroller temizse üst özet kartında yeşil **`Sağlıklı`** rozeti ve `"Tutarsızlık bulunamadı. Sistem sağlıklı görünüyor."` mesajı yer alır.

### 8.2. Yedekleme & Felaket Kurtarma (`GPG Simetrik (AES-256)`, SHA-256, `rclone`)

**Menü Yolu:** `Ana Sayfa` → `ADMIN PANOSU` → `Yedekleme & Kurtarma` (**`/admin/yedekleme`**)

1. **İki Ayrı Yedek Türü ve SHA-256 Bütünlük Doğrulaması:**
   - **`Veri Yedeği Al (DB + Ekler)`**: PostgreSQL veritabanının sıkıştırılmış tam dökümünü (`backups/veri/veri_db_YYYYMMDD_HHMMSS.sql.gz`) ve yüklenen tüm gümrük/fatura/numune/kırık fotoğraf eklerini (`veri_uploads_YYYYMMDD_HHMMSS.zip`) yedekler.
   - **`Sistem Yedeği Al`**: Uygulama kaynak kodlarını ve şablonlarını (`backups/sistem/sistem_YYYYMMDD_HHMMSS.zip`) paketler.
   - Üretilen her yedek dosyasının yanına otomatik olarak **`.sha256`** doğrulama özeti yazılır ve listede **`SHA-256 Durumu`** sütununda yeşil **`Doğrulandı`** rozetiyle gösterilir (dosya diskte bozulursa **`Bozuk!`** uyarısı verir ve bozuk yedeğin geri yüklenmesini engeller).
2. **Bulut Eşitleme (`rclone`) ve `GPG Simetrik (AES-256)` Şifreleme:**
   - **Yedekleme & Bulut Ayarları (rclone)** kartından **Bulut Senkronizasyonu**nu `Açık (Otomatik rclone copy)` yapıp **rclone Uzak Adresi**ni (ör. `gdrive:MermerERP_Backups`) ve **Saklama Süresi (Gün)** değerini girerek **`Ayarları Kaydet`** butonuna basın. **`Bulutla Eşitle`** butonu yerel yedekleri buluta gönderir; **`Eskileri Temizle`** süresi dolan eski yerel yedekleri temizler.
   - **Şifreleme:** Sunucu `.env` dosyasında `BACKUP_GPG_PASSPHRASE` tanımlı ve GnuPG (`gpg`) kurulu olduğunda buluta gönderilen tüm yedekler otomatik olarak **`.gpg`** uzantısıyla **`GPG Simetrik (AES-256)`** standardında şifrelenir (ekranda yeşil **`GPG Simetrik (AES-256)`** rozeti görünür; `BACKUP_GPG_RECIPIENT` ile açık anahtar veya `rclone crypt` de desteklenir). Şifreleme tanımlı değilse ekranda **`Şifresiz Bulut Yedeği Uyarısı`** gösterilir.
   - **Kritik Anahtar Güvenliği:** Güvenlik gereği `.env` dosyası ve kurumsal SMTP e-posta parolalarını çözen **`ERP_SMTP_KEY`** anahtarı yedek arşivlerinin içine **dahil edilmez**. Felaket kurtarma sonrasında e-posta parolalarının çözülebilmesi için `ERP_SMTP_KEY` ve `BACKUP_GPG_PASSPHRASE` değerlerini şirket parola kasasında ayrıca saklayın.
3. **Çift Onaylı Geri Yükleme (`GERI YUKLE`):**
   - `Yerel Yedekler` sekmesindeki **`Geri Yükle`** veya `Bulut Yedekleri` sekmesindeki **`İndir & Geri Yükle`** butonuna tıkladığınızda **`Kritik İşlem: Geri Yükleme (Çift Onay)`** penceresi açılır.
   - Önce onay kutucuğunu işaretleyin, ardından metin kutusuna büyük harflerle **`GERI YUKLE`** yazıp aktifleşen **`Onayla ve Geri Yükle`** butonuna tıklayın.
   - Sistem geri yüklemeye başlamadan önce SHA-256 özetini doğrular ve mevcut veritabanınızın otomatik **`pre_restore_*.sql.gz`** (`Güvenlik Yedeği (DB)`) yedeğini alır!

### 8.3. Sık Karşılaşılan Hatalar ve Çözüm Rehberi

| Karşılaşılan Sistem Uyarısı / Hata Mesajı | Nedeni | Adım Adım Çözümü |
| :--- | :--- | :--- |
| **`"Kilitli döneme (AA/YYYY) kayıt yapmaya çalışıyorsunuz. İşlem yapabilmek için önce KDV İadesi (/kdv-iade) ekranından dönem kilidini açın."`** | Fatura tarihi, ayın 29'u geçildiği için otomatik kilitlenmiş veya muhasebe tarafından manuel kapatılmış bir KDV dönemine aittir. | Fatura tarihini cari açık aya ait olacak şekilde düzeltin. Gerçekten geçmiş döneme düzeltme kaydı girilecekse **`MUHASEBE`** veya **`YÖNETİCİ`** yetkili kullanıcı **`/kdv-iade`** ekranından gerekçe notu yazarak **`Kilidi Aç (YYYY-AA)`** butonuna basmalı, kayıt tamamlanınca dönemi tekrar **`Dönemi Kilitle`** ile kapatmalıdır. |
| **`"Yetersiz bakiye/limit: Talep edilen X TRY, kullanılabilir limit Y TRY."`** veya **`"Kasa hesabı bakiyesi sıfırın altına düşemez."`** | Nakit kasada yeterli bakiye yoktur veya banka hesabında `Güncel Bakiye + KMH Limiti` toplamı ödeme tutarını karşılamıyordur. | Ödemeyi yeterli bakiyesi olan başka bir kasa/banka hesabından yapın, kasaya önce tahsilat/virman girişi kaydedin veya bankanız KMH limitinizi artırdıysa **`/master-data/kasa-banka`** ekranından ilgili banka hesabının **KMH Limiti**ni güncelleyin. |
| **`"Geçmiş tarihli çıkış reddedildi: ... tarihli ... çıkış, ... gün sonunda kasa bakiyesini sıfırın altına düşürüyor / KMH limitini aşıyor..."`** | Bugünkü bakiye yeterli görünse bile geçmişe dönük girdiğiniz ödeme, o tarih ile bugün arasındaki ara günlerden birinde hesabı limitin altına düşürmektedir. | Ödeme tarihini ve tahsilatların giriş tarihlerini kontrol edin; önce geçmiş tarihli tahsilat/fon girişini kaydedip ardından ödeme çıkışını işleyin. |
| **İhracat faturasında (`SATIS_IHRACAT`) Kur kutusuna müdahale edilememesi / `TCMB Döviz Alış` kilidi** | Doğrudan ihracat faturalarında mevzuat gereği yalnızca TCMB Döviz Alış kuru kullanılabilir; sistem alanı otomatik kilitler. | Normal ve zorunlu sistem davranışıdır. Eğer kur kutusu boş kalıyor veya kur bulunamadı hatası veriyorsa **`/master-data/doviz-kurlari`** ekranına gidip **`TCMB Senkronize Et`** butonuna basın (veya ilgili tarihin kurunu ekleyin). |
| **`"Yüklenilen KDV toplamı (... TRY), '...' numaralı gelen faturanın toplam KDV tutarını (... TRY) aşamaz (Kalan dağıtılabilir KDV: ... TRY)."`** | Seçilen alış/hizmet faturasının KDV'sinin bir kısmı daha önce başka GÇB veya dönemlere dağıtılmıştır; girdiğiniz yeni tutar kalan KDV'yi aşmaktadır. | **`/kdv-iade`** ekranındaki seçim kutusunda faturanın yanında yazan **`Kalan KDV`** tutarını kontrol edin ve en fazla kalan tutar kadar giriş yapın. |
| **`"Stok lotu (...) 'Sevk Edildi' / 'Tükendi (Kesildi)' durumunda olduğu için faturalanamaz."`** veya **Rezerve stoğun silinememesi** | Lot başka bir siparişe rezerve edilmiştir, kesimde tüketilmiştir veya zaten sevk edilmiştir. | Sevkiyatı tamamlanmış siparişin faturasını keserken stoktan tekrar lot seçmek yerine fatura formunun üst kısmından doğrudan ilgili **`Sevkiyat`** kaydını seçin (veya `/sevkiyat/<id>` ekranındaki **`+ Satış Faturası Kes`** butonunu kullanın). Rezerve bir lotu serbest bırakmak için bağlı olduğu proforma/siparişi düzenleyin veya iptal edin. |
| **`"Bu reklamasyon kredisi aktif bir proforma veya faturada mahsup edildiği için iptal edilemez. Önce hedef belgedeki mahsubu kaldırınız veya belgeyi iptal ediniz."`** | İptal etmek istediğiniz `CN-...` Credit Note kaydı başka bir sipariş veya faturada indirim olarak kullanılmıştır. | **`/reklamasyon/<id>`** detay ekranındaki **`Kredi Kullanım / Mahsup Geçmişi`** tablosundan hangi proforma/faturada kullanıldığını görün; önce o belgedeki mahsubu kaldırın, ardından reklamasyonu iptal edin. |
| **`"Bu işlem daha önce gönderildi; mükerrer kayıt oluşmaması için tekrar işlenmedi. Sonucu ilgili listeden kontrol ediniz."`** | Kaydet butonuna çift tıklandı veya tarayıcı geri/yenile tuşuyla aynı form ikinci kez gönderildi. | Kaydınız ilk tıklamada güvenle işlenmiştir; yeni kayıt açmaya çalışmadan önce ilgili liste ekranından kaydın oluştuğunu kontrol edin. |
| **`"Hesap bilgileriniz veya yetkileriniz güncellendiği için oturumunuz sonlandırıldı. Lütfen yeniden giriş yapınız."`** | Sistem yöneticisi kullanıcı kartınızdaki yetkileri güncellemiş veya şifreniz değiştirilmiştir. | **`/auth/login`** ekranından yeniden giriş yapıp çalışma firmanızı seçerek devam edin. |
