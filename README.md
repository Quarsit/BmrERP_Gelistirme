# MermerERP

Doğal taş (mermer, traverten, blok/plaka/ebatlı) işletmeleri için **SAP Fiori Morning Horizon** tasarım dilinde geliştirilmiş modüler Kurumsal Kaynak Planlama (ERP) uygulaması.

## Gereksinimler

- **Python** 3.11+ (`venv` modülü ile birlikte)
- **PostgreSQL** 15+ (lokal veya ağ üzerinde çalışan bir `mermer_erp` veritabanı)
- **Git**
- *(Opsiyonel)* **rclone** — Google Drive / OneDrive bulut yedekleme senkronizasyonu için

---

## Sıfırdan Kurulum

### 1. Windows (`kur.ps1`)

1. **Depoyu klonlayın:**
   ```powershell
   git clone <REPO_URL> MermerERP
   cd MermerERP
   ```
2. **Ortam dosyasını oluşturun ve düzenleyin:**
   ```powershell
   Copy-Item .env.example .env
   ```
   `.env` dosyasında en azından şu alanları kendi ortamınıza göre doldurun:
   - `DATABASE_URL` (PostgreSQL kullanıcı adı, şifre ve veritabanı adı)
   - `FLASK_SECRET_KEY` (güçlü rastgele anahtar)
   - `ERP_SMTP_KEY` (Fernet anahtarı; **otomatik üretilmez** — tanımlı değilse SMTP parolası kaydedilemez/çözülemez ve işlem hata ile durur. Üretmek için: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`)
   - Üretimde `ORTAM=uretim` (veya `FLASK_ENV=production`) iken `FLASK_SECRET_KEY` boş/varsayılan ise uygulama **hata verip açılmaz**.
3. **Kurulum scriptini çalıştırın** (`.venv` oluşturur, paketleri kurar ve veritabanı tablolarını hazırlar):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\kur.ps1
   ```
4. **Uygulamayı başlatın:**
   ```powershell
   .venv\Scripts\python.exe app.py
   ```
   Tarayıcıdan `http://127.0.0.1:5000` adresini açın.

---

### 2. Pardus 25 / Linux (`kur.sh`)

1. **Gerekli sistem paketlerini kurun (ilk kez kuruluyorsa):**
   ```bash
   sudo apt update
   sudo apt install -y git python3 python3-venv python3-pip postgresql postgresql-client
   ```
   PostgreSQL'de `mermer_erp` veritabanını oluşturun (ör. `sudo -u postgres createdb mermer_erp`).
2. **Depoyu klonlayın:**
   ```bash
   git clone <REPO_URL> MermerERP
   cd MermerERP
   ```
3. **Ortam dosyasını oluşturun ve düzenleyin:**
   ```bash
   cp .env.example .env
   nano .env
   ```
   `DATABASE_URL`, `FLASK_SECRET_KEY` ve gerekirse `ERP_SMTP_KEY` / `BACKUP_*` değerlerini girin.
4. **Kurulum scriptini çalıştırın:**
   ```bash
   chmod +x kur.sh
   ./kur.sh
   ```
5. **Uygulamayı başlatın:**
   ```bash
   .venv/bin/python app.py
   ```
   Tarayıcıdan `http://127.0.0.1:5000` adresini açın.

---

## İlk Giriş ve Yedekten Geri Yükleme (`ADMIN`)

1. Sıfırdan kurulumda sistemde hiç kullanıcı yoksa otomatik olarak **`ADMIN`** hesabı oluşturulur:
   - **Kullanıcı Adı:** `ADMIN`
   - Başlangıç şifresini sistem yöneticisinden alın; ilk girişte **şifre değiştirme zorunludur** (otomatik olarak şifre değiştirme ekranına yönlendirilirsiniz).
2. Mevcut bir kurulumdan alınan yedeği geri yüklemek için:
   - `ADMIN` hesabı ile giriş yapın.
   - Launchpad üzerinden **Yedekleme & Kurtarma** modülünü açın.
   - Aldığınız tam yedek paketini (`.zip`) veya veritabanı dökümünü (`.sql` / `.sql.gz`) seçip **Geri Yükle** işlemini çalıştırın.
3. **Otomatik Gece Yedekleme:**
   - Windows Görev Zamanlayıcı: `.venv\Scripts\python.exe scripts\auto_backup.py`
   - Linux / Pardus `cron`: `.venv/bin/python scripts/auto_backup.py`
4. **Şifreli Bulut Yedeği & `ERP_SMTP_KEY` Güvenliği:**
   - `.env` dosyası ve kurumsal e-posta parolalarını çözen **`ERP_SMTP_KEY` anahtarı yedek arşivlerine dahil edilmez**; parola yöneticisinde ve çevrimdışı güvenli kasada ayrıca saklanmalıdır.
   - `rclone crypt` veya `GPG` (`BACKUP_GPG_PASSPHRASE` / `BACKUP_GPG_RECIPIENT`) ile şifreli bulut yedeği kurulumu, geri yükleme adımları ve aylık tatbikat kontrol listesi için: **[docs/yedekleme_guvenligi.md](docs/yedekleme_guvenligi.md)**
   - Alembic veritabanı şema göç (`stamp head`, `revision --autogenerate`, `upgrade head`, `downgrade -1`) rehberi için: **[docs/alembic_kullanim.md](docs/alembic_kullanim.md)**

---

## Geliştirme ve Doğrulama Komutları

Geliştirme araçlarını kurmak için `pip install -r requirements-dev.txt` çalıştırabilirsiniz.

```powershell
# Kod denetimi (Windows)
.venv\Scripts\ruff.exe check .

# Otomatik testler (Windows)
.venv\Scripts\pytest.exe

# TCMB döviz kurlarını güncelleme
.venv\Scripts\flask.exe --app app sync-tcmb
```
