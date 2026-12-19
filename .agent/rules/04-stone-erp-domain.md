---
trigger: always_on
description: Doğal taş (mermer/traverten) sektörü stok birimleri, lot/kasa/paket takibi ve üretim fire hesaplama kuralları.
---

# 04 — Doğal Taş Sektörü (Stone ERP) Domain Kuralları

MermerERP, mermer / traverten / doğal taş işletmelerinin gerçek saha akışlarına göre tasarlanır. Stok, üretim, fason ve sevkiyat modüllerinde aşağıdaki alan kuralları esastır:

## 1. Kategoriye Göre Stok ve Ölçü Birimleri
| Kategori | Birincil Ölçü Birimi | İkincil / Takip Birimi | Notlar |
| :--- | :--- | :--- | :--- |
| **Blok** | `ton` veya `m3` | Blok No (tekil kimlik) | Brüt/net boyut (`en × boy × yükseklik`, cm/m) ve yoğunluk (`ton/m3`) üzerinden hacim-ağırlık dönüşümü desteklenmelidir. |
| **Plaka** | `m2` | `adet` (plaka sayısı) + Bandıl/Lot No | Standart kalınlık (`2 cm`, `3 cm` vb.) ve yüzey işlemi (`Ham`, `Honlu`, `Cilalı`, `Kumlamalı`, `Fırçalı`, `Patlatma`) zorunlu teknik niteliklerdir. |
| **Ebatlı** | `m2` | `kasa` / `sandık` (`adet` / paket) | Ebat (`30x60x2 cm`, `60x60x2 cm` vb.) ve ihracat/sevkiyat bazlı kasa/sandık içeriği (`m2/kasa`, brüt/net kg) izlenir. |
| **Sarf Malzeme** | `adet`, `ton`, `m2`, `m3` | — | Elmas tel, katrak laması, epoksi, file, ahşap kasa vb. üretim gider kalemleri. |

## 2. Lot, Blok, Bandıl ve Kasa Takibi
- **İzlenebilirlik Zinciri:** Ocak/Tedarikçi Girişi (**Blok No**) → Kesim (**Bandıl / Plaka Lot No**) → Ebatlama & Paketleme (**Kasa / Sandık No**) → Sevkiyat / Çeki Listesi.
- Aynı ürün kartına ait farklı blok/bandıl/kasa partileri seleksiyon (kalite sınıfı: `1. Kalite`, `Ticari`, `Ekonomik`), ton/damar uyumu ve ebat farkı nedeniyle **lot/kasa bazında ayrı stok bakiyesi** ile takip edilir.
- Çeki listesi (Packing List) ve irsaliye çıktılarında kasa numarası, parça adedi, net `m2` ve ağırlık (`kg`/`ton`) toplamları birebir mutabık olmalıdır.

## 3. Üretim ve Kesim Fire Hesaplama Kuralları
- **Blok → Plaka Kesim Verimi:**
  - Teorik plaka alanı (`m2`), blok net hacmi (`m3`), plaka kalınlığı ve testere/katrak kesim payı (kerf) dikkate alınarak hesaplanır.
  - Gerçekleşen üretim sonrasında `Fire Oranı (%) = ((Giren Miktar - Çıkan Net Miktar) / Giren Miktar) * 100` formülü ile `Decimal` hassasiyetinde kaydedilir (giren miktar `0` ise sıfıra bölme koruması uygulanır).
- **Plaka → Ebatlı Kesim ve Kırık/İskarta:**
  - Kesim firesi, köşe/kenar kırığı ve kalite düşüşleri ayrı fire/hurda hareketi olarak kayıt altına alınır; stoktan sessizce düşülmez.
  - Birim maliyet hesabında üretim firesi ve fason/sarf giderleri net çıkan salim ürün (`m2` veya `ton`) üzerine doğru şekilde dağıtılır.
