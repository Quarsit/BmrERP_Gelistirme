# MermerERP Proje Kuralları ve Geliştirme Rehberi

Bu dosya, `C:\Projeler\BmrERP` çalışma alanında yürütülen tüm geliştirme, refaktör ve modül ekleme görevleri için kalıcı proje anayasasıdır.

## Ortam ve Araçlar
- **Python Ortamı:** Yalnızca proje kökündeki `.venv` (Python 3.14) sanal ortamı kullanılır.
- **Veritabanı:** Lokal PostgreSQL 19 (`mermer_erp`), bağlantı ayarları `.env` dosyasından okunur.
- **Kod Denetimi ve Test:** Her görev sonunda `.venv\Scripts\ruff.exe check .` ve `.venv\Scripts\pytest.exe` çalıştırılıp tüm kontrollerin geçtiği doğrulanmalıdır.

## Zorunlu Proje Kural Dosyaları (`.agent/rules/`)
Aşağıdaki 4 kural seti bu projedeki her modül ve değişiklikte bağlayıcıdır:

1. **[01-accounting-integrity.md](.agent/rules/01-accounting-integrity.md)** — `Decimal` / `Numeric(15,2)` ve `Numeric(12,4)` hassasiyeti, Kasa negatif bakiye yasağı, Banka KMH limiti kontrolü, atomik transaction/rollback ve Türkçe formatlama (`tr_money`, `tr_rate`).
2. **[02-sap-fiori-ui.md](.agent/rules/02-sap-fiori-ui.md)** — SAP Fiori Morning Horizon List Report ve Object Page standartları, sağa hizalı `tabular-nums` sayısal sütunlar, `MessageStrip` flash standartları ve `core/registry.py` üzerinden dinamik Launchpad Tile kaydı.
3. **[03-code-audit-architecture.md](.agent/rules/03-code-audit-architecture.md)** — `core/` + `modules/` katman ayrımı, modüller arası cross-module import yasağı ve görev sonu `ruff check .` + `pytest` doğrulaması.
4. **[04-stone-erp-domain.md](.agent/rules/04-stone-erp-domain.md)** — Doğal taş sektörü ölçü birimleri (`Blok: ton/m3`, `Plaka: m2/adet`, `Ebatlı: m2/kasa`), blok/bandıl/kasa lot izlenebilirliği ve üretim fire hesaplama kuralları.
5. **[safe-commands.md](.agent/rules/safe-commands.md)** — `.venv` içindeki güvenli denetim, test, `init-db`, `sync-tcmb` ve salt-okunur `test_client` doğrulama komutları.

## Proje İçi Uzmanlık Skill'leri (`.agent/skills/`)
- **[fiori-ux-audit](.agent/skills/fiori-ux-audit/SKILL.md)** — SAP Fiori Compact Density, 3–4 sütunlu dengeli grid, saha iş akışı sıralaması ve koşullu görünürlük UI/UX denetim standartları.
