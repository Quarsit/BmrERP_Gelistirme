# MermerERP — Alembic Veritabanı Göç (Migration) Kullanım Kılavuzu

Bu doküman, MermerERP projesinde SQLAlchemy 2.0 modelleri ile **Alembic** şema göç altyapısının nasıl kullanılacağını açıklar.

> **Geriye Uyumluluk Notu:** Mevcut `flask --app app init-db` komutu ve `_upgrade_existing_postgres_schema()` başlangıç yükseltme mekanizması korunmuştur. Yeni şema değişikliklerinde kontrollü sürüm takibi için Alembic iş akışı kullanılır.

---

## 1. Yapılandırma Özeti

- **`alembic.ini`**: Proje kök dizinindeki ana Alembic yapılandırma dosyasıdır. İçerisinde sabit veritabanı şifresi tutulmaz.
- **`alembic/env.py`**:
  - Veritabanı adresini `.env` / ortam değişkenindeki `DATABASE_URL` (veya `core.config.Config.DATABASE_URL`) üzerinden otomatik okur.
  - Hem `core/models.py` hem de tüm `modules/*/models.py` altındaki ORM modellerini (`target_metadata = Base.metadata`) otomatik yükler.
  - PostgreSQL ve SQLite (`render_as_batch=True`) ile uyumludur.
- **`alembic/versions/0001_baseline.py`**: Mevcut çalışan veritabanlarını bozmadan geçiş sağlayan başlangıç (**baseline**) revizyonudur.

> **Not:** Tüm komutlar proje kök dizininde yalnızca `.venv` sanal ortamı ile çalıştırılmalıdır:
> - **Windows (PowerShell):** `.venv\Scripts\alembic.exe ...`
> - **Linux / Pardus:** `.venv/bin/alembic ...`

---

## 2. Mevcut Çalışan Veritabanını Alembic'e Tanıtma (`stamp head`)

Halihazırda `init-db` ile kurulmuş ve içinde canlı veri bulunan bir PostgreSQL (veya SQLite) veritabanında tablolar zaten mevcuttur. Tablolara hiç dokunmadan veritabanını mevcut başlangıç sürümüne (`0001_baseline`) işaretlemek için **bir kez** şu komutu çalıştırın:

```powershell
# Windows
.venv\Scripts\alembic.exe stamp head

# Linux / Pardus
.venv/bin/alembic stamp head
```

Mevcut işaretli sürümü kontrol etmek için:

```powershell
.venv\Scripts\alembic.exe current
```

---

## 3. Yeni Şema Değişikliği (Migration) Üretme (`revision --autogenerate`)

`core/models.py` veya `modules/<modul>/models.py` içinde yeni bir tablo, sütun veya indeks eklediğinizde otomatik göç dosyası oluşturmak için:

```powershell
.venv\Scripts\alembic.exe revision --autogenerate -m "kisa_ve_acik_degisiklik_ozeti"
```

1. `alembic/versions/` altında yeni oluşan `.py` dosyasını mutlaka açıp `upgrade()` ve `downgrade()` adımlarını gözden geçirin.
2. Parasal alanların `sa.Numeric(15, 2)` ve döviz kurlarının `sa.Numeric(12, 4)` olduğunu doğrulayın (`Float` kullanmayın).
3. Mevcut dolu bir tabloya `nullable=False` sütun ekliyorsanız `server_default` tanımladığınızdan emin olun.

---

## 4. Göçleri Veritabanına Uygulama (`upgrade head`)

Bekleyen tüm yeni şema revizyonlarını veritabanına uygulamak için:

```powershell
# Üretim yükseltmesi öncesi her zaman veri yedeği alınması önerilir:
.venv\Scripts\python.exe scripts\auto_backup.py --only-data

# Bekleyen göçleri uygula:
.venv\Scripts\alembic.exe upgrade head
```

Farklı bir veritabanı URL'si üzerinde (ör. test veya staging) çalıştırmak için `-x db_url=...` parametresini kullanabilirsiniz:

```powershell
.venv\Scripts\alembic.exe -x db_url=sqlite:///test_gecici.db upgrade head
```

---

## 5. Son Göçü Geri Alma (`downgrade -1`)

Son uygulanan revizyonu bir adım geri almak için:

```powershell
.venv\Scripts\alembic.exe downgrade -1
```

> **Güvenlik Kuralı:** `0001_baseline` başlangıç revizyonunun `downgrade()` adımı, canlı ERP tablolarının yanlışlıkla silinmesini önlemek amacıyla yıkıcı `DROP TABLE` çalıştırmaz.

---

## 6. Sık Kullanılan Komutlar Özeti

| İşlem | Komut (Windows `.venv`) |
| :--- | :--- |
| Mevcut DB sürümünü görüntüle | `.venv\Scripts\alembic.exe current` |
| Göç geçmişini listele | `.venv\Scripts\alembic.exe history --verbose` |
| Mevcut çalışan DB'yi baseline olarak işaretle | `.venv\Scripts\alembic.exe stamp head` |
| Model değişikliğinden yeni revizyon üret | `.venv\Scripts\alembic.exe revision --autogenerate -m "aciklama"` |
| Veritabanını en son şemaya yükselt | `.venv\Scripts\alembic.exe upgrade head` |
| Son şema değişikliğini 1 adım geri al | `.venv\Scripts\alembic.exe downgrade -1` |
