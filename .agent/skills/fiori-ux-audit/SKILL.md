---
name: fiori-ux-audit
description: MermerERP SAP Fiori Morning Horizon Compact Density UI/UX ergonomi, çok sütunlu dengeli grid, iş akışı sıralaması ve koşullu görünürlük denetim standartları.
---

# SAP Fiori Kompakt UI/UX Denetim Rehberi (`fiori-ux-audit`)

Bu skill, MermerERP üzerinde yeni bir ekran tasarlanırken veya mevcut formlar iyileştirilirken **SAP Fiori Morning Horizon Compact Density** tasarım ve kullanılabilirlik kurallarının eksiksiz uygulanmasını zorunlu kılar.

## 1. Kompakt Kontrol Yoğunluğu (`SAP Fiori Compact Density`)
- **Dikey Boşluk Disiplini:** Form kartlarında (`fiori-object-section`) aşırı dikey padding ve boşluklardan kaçınılır; masaüstü çalışma ekranlarında kullanıcı minimum kaydırma (scroll) ile belgenin kritik başlık, kalem ve finansal özet alanlarını görebilmelidir.
- **Kontrol Yükseklikleri:** Kompakt formlarda (`fiori-compact`) input, select ve buton yükseklikleri `32px–34px`, kart içi alan boşlukları (`gap`) `0.6rem–0.75rem`, bölüm içi dolgu (`padding`) `0.85rem–1rem` aralığında tutulur.
- **Sayısal Hizalama ve Boş Başlangıç:** Sayısal/parasal alanlar sağa hizalı (`fiori-input--num`, `tabular-nums`), yeni kayıtta `value=""` + `placeholder="0,00"` (adet için `"0"`) ile sunulur.

## 2. Dengeli Çok Sütunlu Grid Düzeni
- **3 veya 4 Sütunlu Masaüstü Satırları:** Kısa alanlar (`Belge Tipi`, `Belge No`, `Durum`, `Tarih`, `Döviz`, `TCMB Kuru`, `KDV Oranı`, `Boy`, `Yükseklik`, `Kalınlık/Genişlik`, `Adet`, `Birim`, `Birim Fiyat`, `Satır Toplamı`) tek sütuna yayılmaz; `.fiori-form-grid--3` veya `.fiori-form-grid--4` ile yatayda dengeli gruplanır.
- **Tam Genişlik İstisnası:** Yalnızca uzun açıklamalar, adresler, genel notlar ve konteyner/paketleme metinleri `fiori-field--full` (veya 2 sütun) genişlikte tutulur.
- **Responsive Kırılma:** Tablet ve mobil ekranlarda 4 sütunlu grid otomatik olarak 2 veya 1 sütuna düşerek taşma yapmadan okunabilirliğini korur.

## 3. İş Akışı Sıralaması & Koşullu Görünürlük
- **Gerçek Saha Veri Giriş Sırası:** Bölümler kullanıcının doğal çalışma sırasına göre dizilir:
  1. Belge Kimliği & Muhatap (Cari / Müşteri)
  2. İşlem Kalemleri / Miktar & Lot Seçimi
  3. Finansal Toplamlar, Vergi Rejimi & Ödeme Koşulları
  4. İşlem Türüne Özgü Ek Bölümler (ör. İhracat & Lojistik Şartları)
- **Anlamsız Alanların Dinamik Gizlenmesi:**
  - Seçilen kategoriye göre geçersiz alanlar (ör. `BLOK` kategorisinde *Yüzey İşlemi*, *Plaka Adedi*, *Kasa*; uyumsuz kategorideki stok lotları) anında gizlenir ve değerleri temizlenir.
  - Seçilen satış/vergi rejimine göre anlamsız bölümler (ör. Yurt İçi KDV'li, Tevkifatlı veya KDV Muaf satışta *İhracat & Lojistik / Incoterms / Liman* bölümü; KDV'siz satışta *KDV Oranı* ve *Tevkifat Oranı*) ekranda tamamen gizlenir.

## 4. Yüksek Yoğunluklu Veri Tablosu (Compact Table), Kart-Satır Ayrımı & Launchpad Standardı
- **Kompakt Tablo Satırları & Kart-Satır Görünümü:** Tüm List Report tablolarında (`fiori-table`, `fiori-table--compact`) `th` ve `td` dikey dolgusu **`6px 10px`** aralığında sıkı tutulur; 1080p masaüstü ekranda kaydırma yapmadan en az **10–14 satır** net biçimde görünmelidir.
- **Hafif Kart-Satır Ayrımı & Yumuşak Renk Kontrastı:** Göz yormadan satır takibi için tüm veri tablolarında `border-collapse: separate; border-spacing: 0 5px` ile satırlar arasında ince nefes alma boşluğu bırakılır; her satır `border-radius: 6px`, hafif gölge ve `#ffffff` / `#f8fafc` yumuşak şerit kontrastı taşır, üzerine gelindiğinde (`hover`) `#f1f5f9` mavi-gri vurgu uygular.
- **Tipografik Hiyerarşi & Çift Satırlı Hücreler:**
  - Ana bilgi `13px` yarı-kalın (`font-weight: 600`), ikincil yardımcı bilgi (Cari Kodu, Depo Kodu, Yüzey/Menşei, TL karşılığı) hemen altında **`11.5px`** soluk gri (`.cell-sub`) olarak gösterilir.
  - Ayrı sütun olarak yer kaplayan yardımcı kodlar (`Cari Kodu`, `Depo Kodu` vb.) ana sütunun altına alınarak yatay sütun sayısı sadeleştirilir.
  - Satır içi semantik rozetler (`fiori-status`) ve işlem butonları (`fiori-btn--sm`) **`24px–26px`** yüksekliğinde kompakt tutulur.
- **Saha Stok Kodu İlkesi:** Kullanıcı ekranlarında ve raporlarda teknik `LOT-xxxx` kimliği yerine saha kodu (`BLOK`: `MLS4591`, `PLAKA`: `K6490-01`, `EBATLI`: `Kasa No`) birincil `STOK KODU` olarak gösterilir.
- **Tam Genişlik Tek Grid Launchpad:** Fiori Launchpad kartları ayrı satır bölen grup başlıkları olmadan, kart üstünde küçük kategori etiketi (`ANA VERİ`, `STOK & DEPO`, `SATIŞ & İHRACAT`, `TANIMLAMALAR`, `SİSTEM`) taşıyarak tek kesintisiz çok sütunlu grid (`repeat(auto-fill, minmax(240px, 1fr))`) içinde dizilir.

## 5. Form & Ekran Denetim Kontrol Listesi
Her yeni ekran veya form revizyonu öncesinde aşağıdaki 7 madde doğrulanır:
- [ ] Masaüstü görünümde kısa alanlar 3–4 sütunlu kompakt satırlarda mı?
- [ ] Gereksiz dikey boşluk, devasa kart padding'i veya tek başına tam satır kaplayan kısa input var mı?
- [ ] Bölümler kullanıcının iş akışı sırasına (`Belge → Kalem → Finans/Vergi → Koşullu Lojistik`) uygun mu?
- [ ] Seçilen kategoriye veya satış/vergi türüne göre geçersiz alanlar ve bölümler dinamik gizleniyor mu?
- [ ] Liste tabloları `6px 10px` kompakt satır yüksekliği, `border-spacing: 0 5px` kart-satır ayrımı (`#ffffff` / `#f8fafc`, hover `#f1f5f9`) ve `13px / 11.5px` çift satırlı hiyerarşiyle 1080p ekranda 10–14 satır gösteriyor mu?
- [ ] Stok ekranlarında teknik `LOT-xxxx` yerine saha `STOK KODU` (`BLOK_NO` / `BLOK_NO-01`) mı gösteriliyor?
- [ ] Sabit kodlanmış oran/liste yerine merkezi `/tanimlamalar/` parametre tabloları mı kullanılıyor?
