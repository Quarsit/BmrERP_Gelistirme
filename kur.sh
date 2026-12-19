#!/usr/bin/env bash
# MermerERP Pardus / Linux Felaket Kurtarma & Sıfırdan Kurulum Scripti (kur.sh)
# 1. python3 kontrolü yapar ve .venv sanal ortamını oluşturur.
# 2. requirements.txt bağımlılıklarını kurar.
# 3. .env yoksa .env.example dosyasından kopyalar.
# 4. flask --app app init-db ile veritabanı şemasını oluşturur/doğrular.

set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

echo "============================================================"
echo "  MermerERP Linux / Pardus Kurulum Scripti (kur.sh)"
echo "============================================================"

# 1. Python 3 kontrolü
if ! command -v python3 >/dev/null 2>&1; then
    echo "HATA: python3 sistemde bulunamadı. Lütfen python3 ve python3-venv paketlerini kurun." >&2
    exit 1
fi

VENV_DIR="$PROJECT_ROOT/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_FLASK="$VENV_DIR/bin/flask"

# 2. .venv oluştur
if [ ! -x "$VENV_PYTHON" ]; then
    echo "[1/4] Sanal ortam (.venv) oluşturuluyor..."
    python3 -m venv "$VENV_DIR"
else
    echo "[1/4] Mevcut .venv sanal ortamı kullanılacak."
fi

# 3. Bağımlılıkları yükle
echo "[2/4] requirements.txt bağımlılıkları yükleniyor..."
"$VENV_PYTHON" -m pip install --upgrade pip
"$VENV_PYTHON" -m pip install -r "$PROJECT_ROOT/requirements.txt"

# 4. .env dosyası oluştur
if [ ! -f "$PROJECT_ROOT/.env" ]; then
    if [ -f "$PROJECT_ROOT/.env.example" ]; then
        cp "$PROJECT_ROOT/.env.example" "$PROJECT_ROOT/.env"
        echo "[3/4] .env.example -> .env kopyalandı."
        echo "      UYARI: Lütfen .env içindeki DATABASE_URL ve FLASK_SECRET_KEY değerlerini düzenleyin!"
    else
        echo "UYARI: .env.example bulunamadı; .env oluşturulamadı." >&2
    fi
else
    echo "[3/4] Mevcut .env dosyası korundu."
fi

# 5. Veritabanı şemasını oluştur / doğrula
echo "[4/4] Veritabanı şeması hazırlanıyor (flask --app app init-db)..."
if ! "$VENV_FLASK" --app app init-db; then
    echo "UYARI: init-db tamamlanamadı. PostgreSQL servisini ve .env içindeki DATABASE_URL bilgisini kontrol edip tekrar çalıştırın:" >&2
    echo "       .venv/bin/flask --app app init-db" >&2
    exit 1
fi

echo ""
echo "Kurulum başarıyla tamamlandı!"
echo "Uygulamayı başlatmak için:"
echo "  .venv/bin/python app.py"
echo "Gece otomatik yedekleme (cron) için:"
echo "  .venv/bin/python scripts/auto_backup.py"
