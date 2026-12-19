/**
 * MermerERP — Stok & Depo Yönetimi dinamik form motoru:
 * 1) Kategori bazlı akıllı form (BLOK / PLAKA / EBATLI)
 * 2) BLOK otomatik Hacim (Boy * Yükseklik * Genişlik / 1.000.000)
 * 3) PLAKA çoklu grup ("Grup Ekle") + otomatik m² (Boy * Yükseklik * Adet / 10.000)
 * 4) EBATLI çoklu kasa ("Grup Ekle") + otomatik m² (Boy * Yükseklik * Kasa İçi * Kasa Adedi / 10.000)
 * 5) Stok hareket & transfer ekranı lot özeti ve hedef depo görünürlüğü
 */
(function () {
  "use strict";

  function parseTrNumber(raw) {
    if (!raw) return 0;
    let s = String(raw).trim().replace(/\s+/g, "");
    if (!s) return 0;
    if (s.includes(",") && s.includes(".")) {
      s = s.lastIndexOf(",") > s.lastIndexOf(".")
        ? s.replace(/\./g, "").replace(",", ".")
        : s.replace(/,/g, "");
    } else if (s.includes(",")) {
      s = s.replace(",", ".");
    }
    const n = Number(s);
    return Number.isFinite(n) ? n : 0;
  }

  function formatTr(val, decimals) {
    return val.toLocaleString("tr-TR", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  // --- A. Kategori Bazlı Akıllı Stok Girişi (BLOK / PLAKA / EBATLI) ---
  const kategoriInput = document.getElementById("kategoriInput");
  const segButtons = document.querySelectorAll("[data-cat-btn]");

  if (kategoriInput && segButtons.length > 0) {
    const showFor = (cats, activeCat) => cats.split(",").includes(activeCat);

    const applyCategory = (cat) => {
      kategoriInput.value = cat;
      segButtons.forEach((btn) => {
        btn.classList.toggle("is-active", btn.dataset.catBtn === cat);
      });

      document.querySelectorAll("[data-show-cats]").forEach((el) => {
        const visible = showFor(el.dataset.showCats, cat);
        el.style.display = visible ? (el.dataset.displayMode || "") : "none";
        el.querySelectorAll("input, select, textarea").forEach((inp) => {
          if (inp.dataset.keepEnabled === "true") return;
          inp.disabled = !visible;
        });
      });
    };

    segButtons.forEach((btn) => {
      btn.addEventListener("click", () => applyCategory(btn.dataset.catBtn));
    });

    // Taş Cinsi -> Birim Ağırlık (Ton/m³) otomatik ön dolum (kullanıcı değiştirebilir)
    const tasCinsiSelect = document.getElementById("tas_cinsi_id");
    const birimAgirlikInput = document.getElementById("birim_agirlik");
    const blokTonajInput = document.getElementById("tonaj");
    const blokWeightPreview = document.getElementById("blokWeightPreview");
    const plakaTotalWeightEl = document.getElementById("plakaTotalWeight");
    const ebatliTotalWeightEl = document.getElementById("ebatliTotalWeight");

    // BLOK Hacim Otomatik Hesaplama: Boy * Yükseklik * Genişlik / 1.000.000
    const blokBoy = document.getElementById("blok_boy_cm");
    const blokYuk = document.getElementById("blok_yukseklik_cm");
    const blokGen = document.getElementById("blok_genislik_cm");
    const blokHacim = document.getElementById("blok_hacim_m3");

    const recalcBlokVolume = () => {
      if (!blokHacim) return;
      const b = parseTrNumber(blokBoy && blokBoy.value);
      const y = parseTrNumber(blokYuk && blokYuk.value);
      const g = parseTrNumber(blokGen && blokGen.value);
      const ba = parseTrNumber(birimAgirlikInput && birimAgirlikInput.value);
      if (b > 0 && y > 0 && g > 0) {
        const vol = (b * y * g) / 1000000;
        blokHacim.value = vol.toFixed(2).replace(".", ",");
        if (ba > 0) {
          const ton = vol * ba;
          const kg = ton * 1000;
          if (blokWeightPreview) {
            blokWeightPreview.textContent = `Hesaplanan Ağırlık: ${formatTr(ton, 3)} ton (${formatTr(kg, 0)} kg)`;
          }
          if (blokTonajInput && !blokTonajInput.value.trim()) {
            blokTonajInput.value = formatTr(ton, 3);
          }
        } else if (blokWeightPreview) {
          blokWeightPreview.textContent = "Ağırlık için Birim Ağırlık (Ton/m³) giriniz.";
        }
      } else {
        blokHacim.value = "";
        if (blokWeightPreview) {
          blokWeightPreview.textContent = "Boy × Yükseklik × Genişlik / 1.000.000";
        }
      }
    };

    [blokBoy, blokYuk, blokGen].forEach((el) => {
      if (el) el.addEventListener("input", recalcBlokVolume);
    });

    // PLAKA Çoklu Grup Satırları ("Grup Ekle")
    const plakaBody = document.getElementById("plakaRowsBody");
    const plakaTpl = document.getElementById("plakaRowTemplate");
    const addPlakaBtn = document.getElementById("addPlakaGroupBtn");
    const plakaTotalAdetEl = document.getElementById("plakaTotalAdet");
    const plakaTotalM2El = document.getElementById("plakaTotalM2");

    const recalcPlakaTotals = () => {
      if (!plakaBody) return;
      let totalAdet = 0;
      let totalM2 = 0;
      let totalKg = 0;
      const ba = parseTrNumber(birimAgirlikInput && birimAgirlikInput.value);
      plakaBody.querySelectorAll("tr").forEach((tr) => {
        const boy = parseTrNumber(tr.querySelector('[name="plaka_boy_cm[]"]')?.value);
        const yuk = parseTrNumber(tr.querySelector('[name="plaka_yukseklik_cm[]"]')?.value);
        const kal = parseTrNumber(tr.querySelector('[name="plaka_kalinlik_cm[]"]')?.value);
        const adet = Math.max(0, parseInt(tr.querySelector('[name="plaka_adet[]"]')?.value || "0", 10) || 0);
        const m2 = boy > 0 && yuk > 0 && adet > 0 ? (boy * yuk * adet) / 10000 : 0;
        const m2Cell = tr.querySelector("[data-row-m2]");
        if (m2Cell) m2Cell.textContent = `${formatTr(m2, 2)} m²`;
        totalAdet += adet;
        totalM2 += m2;
        if (m2 > 0 && kal > 0 && ba > 0) {
          totalKg += m2 * (kal / 100) * ba * 1000;
        }
      });
      if (plakaTotalAdetEl) plakaTotalAdetEl.textContent = String(totalAdet);
      if (plakaTotalM2El) plakaTotalM2El.textContent = `${formatTr(totalM2, 2)} m²`;
      if (plakaTotalWeightEl) {
        plakaTotalWeightEl.textContent = `${formatTr(totalKg, 2)} kg (${formatTr(totalKg / 1000, 3)} ton)`;
      }
    };

    const addPlakaRow = () => {
      if (!plakaBody || !plakaTpl) return;
      const clone = plakaTpl.content.cloneNode(true);
      plakaBody.appendChild(clone);
      recalcPlakaTotals();
    };

    if (plakaBody) {
      plakaBody.addEventListener("input", recalcPlakaTotals);
      plakaBody.addEventListener("click", (e) => {
        const delBtn = e.target.closest("[data-remove-row]");
        if (delBtn && plakaBody.querySelectorAll("tr").length > 1) {
          delBtn.closest("tr").remove();
          recalcPlakaTotals();
        }
      });
      if (plakaBody.querySelectorAll("tr").length === 0) {
        addPlakaRow();
      } else {
        recalcPlakaTotals();
      }
    }
    if (addPlakaBtn) addPlakaBtn.addEventListener("click", addPlakaRow);

    // EBATLI Çoklu Kasa Satırları ("Grup Ekle")
    const ebatBody = document.getElementById("ebatliRowsBody");
    const ebatTpl = document.getElementById("ebatliRowTemplate");
    const addEbatBtn = document.getElementById("addEbatliGroupBtn");
    const ebatTotalKasaEl = document.getElementById("ebatliTotalKasa");
    const ebatTotalAdetEl = document.getElementById("ebatliTotalAdet");
    const ebatTotalM2El = document.getElementById("ebatliTotalM2");

    const recalcEbatliTotals = () => {
      if (!ebatBody) return;
      let totalKasa = 0;
      let totalAdet = 0;
      let totalM2 = 0;
      let totalKg = 0;
      const ba = parseTrNumber(birimAgirlikInput && birimAgirlikInput.value);
      ebatBody.querySelectorAll("tr").forEach((tr) => {
        const boy = parseTrNumber(tr.querySelector('[name="ebat_boy_cm[]"]')?.value);
        const yuk = parseTrNumber(tr.querySelector('[name="ebat_yukseklik_cm[]"]')?.value);
        const kal = parseTrNumber(tr.querySelector('[name="ebat_kalinlik_cm[]"]')?.value);
        const kasa = Math.max(0, parseInt(tr.querySelector('[name="ebat_kasa_adedi[]"]')?.value || "0", 10) || 0);
        const ici = Math.max(0, parseInt(tr.querySelector('[name="ebat_kasa_ici_adet[]"]')?.value || "0", 10) || 0);
        const m2 = boy > 0 && yuk > 0 && kasa > 0 && ici > 0 ? (boy * yuk * ici * kasa) / 10000 : 0;
        const m2Cell = tr.querySelector("[data-row-m2]");
        if (m2Cell) m2Cell.textContent = `${formatTr(m2, 2)} m²`;
        totalKasa += kasa;
        totalAdet += kasa * ici;
        totalM2 += m2;
        if (m2 > 0 && kal > 0 && ba > 0) {
          totalKg += m2 * (kal / 100) * ba * 1000;
        }
      });
      if (ebatTotalKasaEl) ebatTotalKasaEl.textContent = String(totalKasa);
      if (ebatTotalAdetEl) ebatTotalAdetEl.textContent = String(totalAdet);
      if (ebatTotalM2El) ebatTotalM2El.textContent = `${formatTr(totalM2, 2)} m²`;
      if (ebatliTotalWeightEl) {
        ebatliTotalWeightEl.textContent = `${formatTr(totalKg, 2)} kg (${formatTr(totalKg / 1000, 3)} ton)`;
      }
    };

    const recalcAllWeights = () => {
      recalcBlokVolume();
      recalcPlakaTotals();
      recalcEbatliTotals();
    };

    if (tasCinsiSelect && birimAgirlikInput) {
      tasCinsiSelect.addEventListener("change", () => {
        const opt = tasCinsiSelect.options[tasCinsiSelect.selectedIndex];
        if (opt && opt.dataset && opt.dataset.ozgul) {
          birimAgirlikInput.value = opt.dataset.ozgul;
          recalcAllWeights();
        }
      });
    }
    if (birimAgirlikInput) {
      birimAgirlikInput.addEventListener("input", recalcAllWeights);
    }

    const addEbatliRow = () => {
      if (!ebatBody || !ebatTpl) return;
      const clone = ebatTpl.content.cloneNode(true);
      ebatBody.appendChild(clone);
      recalcEbatliTotals();
    };

    if (ebatBody) {
      ebatBody.addEventListener("input", recalcEbatliTotals);
      ebatBody.addEventListener("click", (e) => {
        const delBtn = e.target.closest("[data-remove-row]");
        if (delBtn && ebatBody.querySelectorAll("tr").length > 1) {
          delBtn.closest("tr").remove();
          recalcEbatliTotals();
        }
      });
      if (ebatBody.querySelectorAll("tr").length === 0) {
        addEbatliRow();
      } else {
        recalcEbatliTotals();
      }
    }
    if (addEbatBtn) addEbatBtn.addEventListener("click", addEbatliRow);

    // İlk kategori görünümünü uygula
    applyCategory(kategoriInput.value || "BLOK");
    recalcBlokVolume();

    // Alış Tipi -> YURT İÇİ (KDV'Lİ) dışında KDV Oranı alanını gizle
    const alisTipiSel = document.getElementById("alis_tipi");
    const kdvWrap = document.getElementById("alisKdvOraniWrap");
    if (alisTipiSel && kdvWrap) {
      const syncAlisKdvVisibility = () => {
        const isKdvli = (alisTipiSel.value || "").toLocaleUpperCase("tr-TR").includes("KDV'L");
        kdvWrap.style.display = isKdvli ? "" : "none";
      };
      alisTipiSel.addEventListener("change", syncAlisKdvVisibility);
      syncAlisKdvVisibility();
    }
  }

  // --- B. Çok Kalemli & Çok Kategorili Stok Hareketi / Transfer Formu ---
  const bulkForm = document.getElementById("bulkMovementForm");
  const lotPoolEl = document.getElementById("movementLotPoolJson");
  const initialBasketEl = document.getElementById("movementInitialBasketJson");

  if (bulkForm && lotPoolEl) {
    let lotPool = [];
    try {
      lotPool = JSON.parse(lotPoolEl.textContent || "[]");
    } catch (_) {
      lotPool = [];
    }
    const lotById = new Map(lotPool.map((l) => [String(l.id), l]));

    const hareketTipiSelect = document.getElementById("hareket_tipi");
    const kaynakDepoSelect = document.getElementById("kaynak_depo_id");
    const hedefDepoSelect = document.getElementById("hedef_depo_id");
    const hedefDepoWrapper = document.getElementById("hedefDepoWrapper");

    const pickerKategori = document.getElementById("pickerKategori");
    const pickerTasCinsi = document.getElementById("pickerTasCinsi");
    const pickerSearch = document.getElementById("pickerSearch");
    const pickerSelectAll = document.getElementById("pickerSelectAll");
    const pickerBody = document.getElementById("pickerLotsBody");
    const pickerVisibleCount = document.getElementById("pickerVisibleCount");
    const pickerCheckedInfo = document.getElementById("pickerCheckedInfo");
    const addSelectedBtn = document.getElementById("addSelectedToBasketBtn");

    const basketBody = document.getElementById("basketRowsBody");
    const basketCountBadge = document.getElementById("basketCountBadge");
    const basketSummaryStrip = document.getElementById("basketSummaryStrip");
    const basketAdetColHead = document.getElementById("basketAdetColHead");
    const bulkItemsInput = document.getElementById("bulkItemsJsonInput");
    const submitBtn = document.getElementById("submitBulkMovementBtn");
    const alertBox = document.getElementById("basketValidationAlert");
    const alertText = document.getElementById("basketValidationText");

    /** @type {Array<{lot_id: string, miktar: string, transfer_adet: string, birim_fiyat: string}>} */
    let basket = [];
    const checkedIds = new Set();
    const canSeeCost = bulkForm.dataset.canSeeCost === "true";

    function escapeHtml(val) {
      return String(val ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function isTransferType() {
      const tip = hareketTipiSelect ? hareketTipiSelect.value : "";
      return tip === "Depolar Arası Transfer" || tip === "Fasona Gönderim";
    }

    function isInboundType() {
      const tip = hareketTipiSelect ? hareketTipiSelect.value : "";
      return tip === "Giriş / Satınalma" || tip === "Üretim Girişi";
    }

    function isOutboundOrTransfer() {
      const tip = hareketTipiSelect ? hareketTipiSelect.value : "";
      return (
        tip === "Depolar Arası Transfer" ||
        tip === "Fasona Gönderim" ||
        tip === "Çıkış / Sevkiyat"
      );
    }

    function showBasketAlert(msg) {
      if (!alertBox || !alertText) return;
      if (!msg) {
        alertBox.style.display = "none";
        alertText.textContent = "";
      } else {
        alertText.textContent = msg;
        alertBox.style.display = "flex";
      }
    }

    function syncHiddenItemsJson() {
      if (bulkItemsInput) {
        bulkItemsInput.value = JSON.stringify(basket);
      }
    }

    function getFilteredPickerLots() {
      const kaynakDepo = kaynakDepoSelect ? kaynakDepoSelect.value : "";
      const kat = pickerKategori ? pickerKategori.value : "";
      const tasId = pickerTasCinsi ? pickerTasCinsi.value : "";
      const q = (pickerSearch ? pickerSearch.value : "").trim().toLocaleUpperCase("tr-TR");
      const needAvailableStock = isOutboundOrTransfer();

      return lotPool.filter((lot) => {
        if (needAvailableStock) {
          if (Number(lot.mevcut_miktar_num) <= 0 || lot.durum === "Sevk Edildi") {
            return false;
          }
        }
        if (kaynakDepo && lot.depo_id !== kaynakDepo) return false;
        if (kat && lot.kategori !== kat) return false;
        if (tasId && lot.tas_cinsi_id !== tasId) return false;
        if (q) {
          const hay = [
            lot.display_code,
            lot.lot_no,
            lot.blok_no,
            lot.kasa_no,
            lot.bundle_no,
            lot.cinsi,
            lot.yuzey_islemi,
            lot.depo_adi,
          ]
            .join(" ")
            .toLocaleUpperCase("tr-TR");
          if (!hay.includes(q)) return false;
        }
        return true;
      });
    }

    function updatePickerSelectionUI(visibleLots) {
      const inBasket = new Set(basket.map((b) => b.lot_id));
      const selectableIds = visibleLots
        .map((l) => String(l.id))
        .filter((id) => !inBasket.has(id));

      // Görünür olmayan seçimleri temizle
      Array.from(checkedIds).forEach((id) => {
        if (!selectableIds.includes(id)) checkedIds.delete(id);
      });

      const count = checkedIds.size;
      if (pickerCheckedInfo) {
        pickerCheckedInfo.textContent = `${count} kayıt seçili`;
      }
      if (addSelectedBtn) {
        addSelectedBtn.disabled = count === 0;
      }
      if (pickerSelectAll) {
        pickerSelectAll.disabled = selectableIds.length === 0;
        pickerSelectAll.checked =
          selectableIds.length > 0 && selectableIds.every((id) => checkedIds.has(id));
      }
    }

    function renderPicker() {
      if (!pickerBody) return;
      const visible = getFilteredPickerLots();
      const inBasket = new Set(basket.map((b) => b.lot_id));
      if (pickerVisibleCount) pickerVisibleCount.textContent = String(visible.length);

      if (visible.length === 0) {
        pickerBody.innerHTML =
          '<tr><td colspan="9" class="muted-cell" style="text-align:center; padding:1rem;">Seçili depo ve filtrelere uygun stok lotu bulunamadı.</td></tr>';
        updatePickerSelectionUI(visible);
        return;
      }

      const rowsHtml = visible
        .map((lot) => {
          const lid = String(lot.id);
          const alreadyAdded = inBasket.has(lid);
          const isChecked = !alreadyAdded && checkedIds.has(lid);
          const displayCode = lot.display_code || lot.lot_no;
          const refBits = [];
          if (lot.bundle_no) refBits.push(`BND:${lot.bundle_no}`);
          const refHtml = refBits.length
            ? `<div class="muted-cell" style="font-size:0.74rem;">${escapeHtml(refBits.join(" / "))}</div>`
            : "";

          const statusHtml = alreadyAdded
            ? '<span class="fiori-status fiori-status--positive">Listede</span>'
            : `<span class="fiori-status ${lot.durum === "Stokta" ? "fiori-status--info" : "fiori-status--neutral"}">${escapeHtml(lot.durum)}</span>`;

          return `
            <tr style="${alreadyAdded ? "opacity:0.6; background:var(--fiori-surface-subtle);" : ""}">
              <td style="text-align:center;">
                <input
                  type="checkbox"
                  data-picker-check="${escapeHtml(lid)}"
                  ${isChecked ? "checked" : ""}
                  ${alreadyAdded ? "disabled" : ""}
                >
              </td>
              <td>
                <div class="code-cell">${escapeHtml(displayCode)}</div>
                ${refHtml}
              </td>
              <td><span class="fiori-status fiori-status--info">${escapeHtml(lot.kategori)}</span></td>
              <td>
                <div class="primary-cell">${escapeHtml(lot.cinsi)}</div>
                <div class="muted-cell" style="font-size:0.74rem;">${escapeHtml(lot.yuzey_islemi || "-")}</div>
              </td>
              <td class="muted-cell">${escapeHtml(lot.depo_adi)}</td>
              <td class="muted-cell">${escapeHtml(lot.olcu)}</td>
              <td class="num">${lot.adet}</td>
              <td class="num primary-cell">${escapeHtml(lot.mevcut_miktar)} <span class="muted-cell">${escapeHtml(lot.birim)}</span></td>
              <td>${statusHtml}</td>
            </tr>
          `;
        })
        .join("");

      pickerBody.innerHTML = rowsHtml;
      updatePickerSelectionUI(visible);
    }

    function renderBasket() {
      if (!basketBody) return;
      const isTransfer = isTransferType();
      const lockSlabQty = isOutboundOrTransfer();

      if (basketAdetColHead) {
        basketAdetColHead.style.display = isTransfer ? "" : "none";
      }
      if (basketCountBadge) {
        basketCountBadge.textContent = String(basket.length);
      }
      if (submitBtn) {
        submitBtn.textContent =
          basket.length > 0
            ? `Sevkiyatı / Hareketi Kaydet (${basket.length} Kalem)`
            : "Sevkiyatı / Hareketi Kaydet";
      }

      // Özet şeridi (kategori ve birim toplamları)
      if (basketSummaryStrip) {
        const catCounts = {};
        const unitTotals = {};
        basket.forEach((item) => {
          const lot = lotById.get(item.lot_id);
          if (!lot) return;
          catCounts[lot.kategori] = (catCounts[lot.kategori] || 0) + 1;
          const qtyVal = parseTrNumber(item.miktar);
          if (lot.birim) {
            unitTotals[lot.birim] = (unitTotals[lot.birim] || 0) + qtyVal;
          }
        });
        const badges = [];
        Object.keys(catCounts)
          .sort()
          .forEach((kat) => {
            badges.push(
              `<span class="fiori-status fiori-status--info">${catCounts[kat]} ${escapeHtml(kat)}</span>`
            );
          });
        Object.keys(unitTotals)
          .sort()
          .forEach((u) => {
            badges.push(
              `<span class="fiori-status fiori-status--neutral">${formatTr(unitTotals[u], 3)} ${escapeHtml(u)}</span>`
            );
          });
        basketSummaryStrip.innerHTML = badges.join("");
      }

      if (basket.length === 0) {
        const emptyColspan = canSeeCost ? 10 : 9;
        basketBody.innerHTML =
          `<tr><td colspan="${emptyColspan}" class="muted-cell" style="text-align:center; padding:1.25rem;">Sevkiyat listesi henüz boş. Yukarıdaki stok seçiciden bir veya birden fazla kategori seçip <strong>Seçilenleri Sevkiyat Listesine Ekle</strong> butonuna tıklayın.</td></tr>`;
        syncHiddenItemsJson();
        return;
      }

      const allowPriceEdit = canSeeCost && isInboundType();

      const html = basket
        .map((item, idx) => {
          const lot = lotById.get(item.lot_id);
          if (!lot) return "";
          const lockedSlab = lot.is_single_slab && lockSlabQty;
          const qtyCellHtml = lockedSlab
            ? `
              <div style="display:flex; align-items:center; justify-content:flex-end; gap:0.35rem;">
                <span class="fiori-status fiori-status--neutral" title="Tekil plaka tam olarak taşınır">1 Plaka</span>
                <strong>${escapeHtml(lot.mevcut_miktar)} ${escapeHtml(lot.birim)}</strong>
              </div>
            `
            : `
              <input
                type="text"
                inputmode="decimal"
                class="fiori-input fiori-input--num"
                data-basket-field="miktar"
                data-basket-idx="${idx}"
                value="${escapeHtml(item.miktar)}"
                placeholder="0,000"
              >
            `;

          const adetCellStyle = isTransfer ? "" : "display:none;";
          const adetCellHtml = lockedSlab
            ? '<span class="muted-cell">1 (Tam)</span>'
            : `
              <input
                type="number"
                min="0"
                step="1"
                class="fiori-input fiori-input--num"
                data-basket-field="transfer_adet"
                data-basket-idx="${idx}"
                value="${escapeHtml(item.transfer_adet)}"
                placeholder="${lot.adet}"
              >
            `;

          const priceCellHtml = canSeeCost
            ? `
              <td class="num">
                <input
                  type="text"
                  inputmode="decimal"
                  class="fiori-input fiori-input--num"
                  data-basket-field="birim_fiyat"
                  data-basket-idx="${idx}"
                  value="${escapeHtml(allowPriceEdit ? item.birim_fiyat : lot.birim_maliyet)}"
                  placeholder="0,00"
                  ${allowPriceEdit ? "" : 'readonly tabindex="-1" style="background:var(--fiori-surface-subtle); color:var(--fiori-text-secondary);" title="Transfer ve çıkış işlemlerinde birim maliyet değiştirilemez"'}
                >
              </td>
            `
            : "";

          return `
            <tr>
              <td class="muted-cell">${idx + 1}</td>
              <td class="code-cell">${escapeHtml(lot.display_code || lot.lot_no)}</td>
              <td><span class="fiori-status fiori-status--info">${escapeHtml(lot.kategori)}</span></td>
              <td>
                <div class="primary-cell">${escapeHtml(lot.cinsi)}</div>
                <div class="muted-cell" style="font-size:0.74rem;">${escapeHtml(lot.yuzey_islemi || "-")} &bull; ${escapeHtml(lot.olcu)}</div>
              </td>
              <td class="muted-cell">${escapeHtml(lot.depo_adi)}</td>
              <td class="num muted-cell">${escapeHtml(lot.mevcut_miktar)} ${escapeHtml(lot.birim)}</td>
              <td class="num">${qtyCellHtml}</td>
              <td class="num" style="${adetCellStyle}">${adetCellHtml}</td>
              ${priceCellHtml}
              <td class="actions-col">
                <button type="button" class="fiori-btn fiori-btn--sm" data-basket-remove="${idx}">Çıkar</button>
              </td>
            </tr>
          `;
        })
        .join("");

      basketBody.innerHTML = html;
      syncHiddenItemsJson();
    }

    function syncMovementHeaderUI() {
      const isTransfer = isTransferType();
      if (hedefDepoWrapper) {
        hedefDepoWrapper.style.display = isTransfer ? "flex" : "none";
      }
      if (hedefDepoSelect) {
        hedefDepoSelect.required = isTransfer;
        const kaynakVal = kaynakDepoSelect ? kaynakDepoSelect.value : "";
        Array.from(hedefDepoSelect.options).forEach((opt) => {
          if (!opt.value) return;
          opt.disabled = Boolean(kaynakVal && opt.value === kaynakVal);
        });
        if (kaynakVal && hedefDepoSelect.value === kaynakVal) {
          hedefDepoSelect.value = "";
        }
      }
      // Tekil plakalarda transfer/çıkış moduna geçildiğinde miktarı tam plaka miktarına sabitle
      if (isOutboundOrTransfer()) {
        basket.forEach((item) => {
          const lot = lotById.get(item.lot_id);
          if (lot && lot.is_single_slab) {
            item.miktar = lot.mevcut_miktar_input;
            item.transfer_adet = "";
          }
        });
      }
      renderPicker();
      renderBasket();
    }

    // Event bağlantıları
    if (hareketTipiSelect) hareketTipiSelect.addEventListener("change", syncMovementHeaderUI);
    if (kaynakDepoSelect) {
      kaynakDepoSelect.addEventListener("change", () => {
        checkedIds.clear();
        syncMovementHeaderUI();
      });
    }
    if (pickerKategori) pickerKategori.addEventListener("change", renderPicker);
    if (pickerTasCinsi) pickerTasCinsi.addEventListener("change", renderPicker);
    if (pickerSearch) pickerSearch.addEventListener("input", renderPicker);

    if (pickerBody) {
      pickerBody.addEventListener("change", (event) => {
        const cb = event.target.closest("[data-picker-check]");
        if (!cb) return;
        const lid = cb.dataset.pickerCheck;
        if (cb.checked) checkedIds.add(lid);
        else checkedIds.delete(lid);
        updatePickerSelectionUI(getFilteredPickerLots());
      });
    }

    if (pickerSelectAll) {
      pickerSelectAll.addEventListener("change", () => {
        const visible = getFilteredPickerLots();
        const inBasket = new Set(basket.map((b) => b.lot_id));
        visible.forEach((lot) => {
          const lid = String(lot.id);
          if (inBasket.has(lid)) return;
          if (pickerSelectAll.checked) checkedIds.add(lid);
          else checkedIds.delete(lid);
        });
        renderPicker();
      });
    }

    if (addSelectedBtn) {
      addSelectedBtn.addEventListener("click", () => {
        const inBasket = new Set(basket.map((b) => b.lot_id));
        const visibleOrder = getFilteredPickerLots().map((l) => String(l.id));
        visibleOrder.forEach((lid) => {
          if (!checkedIds.has(lid) || inBasket.has(lid)) return;
          const lot = lotById.get(lid);
          if (!lot) return;
          basket.push({
            lot_id: lid,
            miktar: lot.mevcut_miktar_input,
            transfer_adet: lot.is_single_slab ? "" : String(lot.adet || ""),
            birim_fiyat: canSeeCost ? lot.birim_maliyet : "",
          });
          inBasket.add(lid);
        });
        checkedIds.clear();
        showBasketAlert("");
        renderPicker();
        renderBasket();
      });
    }

    if (basketBody) {
      basketBody.addEventListener("input", (event) => {
        const inp = event.target.closest("[data-basket-field]");
        if (!inp) return;
        const idx = Number(inp.dataset.basketIdx);
        const field = inp.dataset.basketField;
        if (basket[idx] && field) {
          basket[idx][field] = inp.value;
          syncHiddenItemsJson();
          if (field === "miktar") {
            // Sadece özet şeridini güncelle (input odağını bozmadan)
            if (basketSummaryStrip) {
              const catCounts = {};
              const unitTotals = {};
              basket.forEach((it) => {
                const l = lotById.get(it.lot_id);
                if (!l) return;
                catCounts[l.kategori] = (catCounts[l.kategori] || 0) + 1;
                if (l.birim) unitTotals[l.birim] = (unitTotals[l.birim] || 0) + parseTrNumber(it.miktar);
              });
              const badges = [];
              Object.keys(catCounts)
                .sort()
                .forEach((kat) => {
                  badges.push(
                    `<span class="fiori-status fiori-status--info">${catCounts[kat]} ${escapeHtml(kat)}</span>`
                  );
                });
              Object.keys(unitTotals)
                .sort()
                .forEach((u) => {
                  badges.push(
                    `<span class="fiori-status fiori-status--neutral">${formatTr(unitTotals[u], 3)} ${escapeHtml(u)}</span>`
                  );
                });
              basketSummaryStrip.innerHTML = badges.join("");
            }
          }
        }
      });

      basketBody.addEventListener("click", (event) => {
        const btn = event.target.closest("[data-basket-remove]");
        if (!btn) return;
        const idx = Number(btn.dataset.basketRemove);
        if (!Number.isNaN(idx) && idx >= 0 && idx < basket.length) {
          basket.splice(idx, 1);
          renderPicker();
          renderBasket();
        }
      });
    }

    bulkForm.addEventListener("submit", (event) => {
      syncHiddenItemsJson();
      if (basket.length === 0) {
        event.preventDefault();
        showBasketAlert("Kaydetmeden önce sevkiyat listesine en az bir stok kalemi ekleyiniz.");
        return;
      }
      if (isTransferType() && hedefDepoSelect && !hedefDepoSelect.value) {
        event.preventDefault();
        showBasketAlert("Transfer veya fason gönderimi için Hedef Depo seçimi zorunludur.");
        hedefDepoSelect.focus();
        return;
      }
      showBasketAlert("");
    });

    // Başlangıç sepeti (ör. ?lot_id=... veya doğrulama hatası sonrası geri dönüş)
    if (initialBasketEl) {
      try {
        const initItems = JSON.parse(initialBasketEl.textContent || "[]");
        if (Array.isArray(initItems)) {
          initItems.forEach((it) => {
            const lid = String(it.lot_id || "");
            const lot = lotById.get(lid);
            if (!lot) return;
            if (basket.some((b) => b.lot_id === lid)) return;
            basket.push({
              lot_id: lid,
              miktar: it.miktar || lot.mevcut_miktar_input,
              transfer_adet: it.transfer_adet || "",
              birim_fiyat: it.birim_fiyat || lot.birim_maliyet,
            });
          });
        }
      } catch (_) {
        // yoksay
      }
    }

    syncMovementHeaderUI();
  }

  // --- C. Stok Listesi Tıklanabilir Satırlar -> Stok Detay Ekranı ---
  document.querySelectorAll("tr[data-row-href]").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("a, button, input, select, label, form")) return;
      const href = row.dataset.rowHref;
      if (href) {
        window.location.href = href;
      }
    });
  });

  // --- D. Stok Detay: + Maliyet Ekle / Düzenle Modalı & Canlı KDV / Net / Cari Önizlemesi ---
  const costModal = document.getElementById("addCostModal");
  const costForm = document.getElementById("addCostForm");
  if (costModal && costForm) {
    const openBtns = [
      document.getElementById("btnOpenCostModal"),
      ...document.querySelectorAll(".js-open-cost-modal"),
    ].filter(Boolean);
    const editBtns = [...document.querySelectorAll(".js-edit-cost-btn")];
    const closeBtns = [
      document.getElementById("btnCloseCostModal"),
      document.getElementById("btnCancelCostModal"),
    ].filter(Boolean);

    const modalTitle = document.getElementById("addCostModalTitle");
    const submitBtn = document.getElementById("cmSubmitBtn");
    const turSel = document.getElementById("cm_tur");
    const belgeInp = document.getElementById("cm_belge");
    const tarihInp = document.getElementById("cm_tarih");
    const tutarInp = document.getElementById("cm_tutar");
    const pbSel = document.getElementById("cm_pb");
    const kdvSel = document.getElementById("cm_kdv");
    const cariSel = document.getElementById("cm_cari");
    const kdvDahilCb = document.getElementById("cm_kdv_dahil");
    const aciklamaInp = document.getElementById("cm_aciklama");
    const kurRow = document.getElementById("cmKurRow");
    const kurInp = document.getElementById("cm_kur");
    const kurHelp = document.getElementById("cmKurHelp");

    const netPreview = document.getElementById("cmNetPreview");
    const usdPreview = document.getElementById("cmUsdPreview");
    const brutPreview = document.getElementById("cmBrutPreview");
    const cariPreviewNote = document.getElementById("cmCariPreviewNote");

    const rateApiUrl = costForm.dataset.rateApi || "";
    const createActionUrl = costForm.dataset.createAction || costForm.action;
    const defaultTodayIso = costForm.dataset.todayIso || "";
    const defaultTitle = (modalTitle && modalTitle.dataset.defaultTitle) || "+ Maliyet Ekle";

    const round2 = (val) => Math.round((val + Number.EPSILON) * 100) / 100;

    const syncKurRowVisibility = () => {
      const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
      if (kurRow) {
        kurRow.style.display = pb === "USD" ? "none" : "";
      }
      if (kurInp) {
        if (pb === "USD") {
          kurInp.value = "1,0000";
          kurInp.readOnly = true;
        } else {
          kurInp.readOnly = false;
        }
      }
    };

    const updateCostPreview = () => {
      const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
      const tutar = parseTrNumber(tutarInp ? tutarInp.value : "");
      const kdvOrani = parseTrNumber(kdvSel ? kdvSel.value : "0");
      const kdvDahil = Boolean(kdvDahilCb && kdvDahilCb.checked);
      const hasSupplier = Boolean(cariSel && cariSel.value);
      const kur = pb === "USD" ? 1 : parseTrNumber(kurInp ? kurInp.value : "");

      let net = 0;
      let kdv = 0;
      let brut = 0;

      if (tutar > 0) {
        if (kdvOrani <= 0) {
          net = round2(tutar);
          kdv = 0;
          brut = net;
        } else if (kdvDahil) {
          brut = round2(tutar);
          net = round2(brut / (1 + kdvOrani / 100));
          kdv = round2(brut - net);
        } else {
          net = round2(tutar);
          kdv = round2(net * (kdvOrani / 100));
          brut = round2(net + kdv);
        }
      }

      let usd = 0;
      if (net > 0 && kur > 0) {
        if (pb === "USD") usd = net;
        else if (pb === "EUR") usd = round2(net * kur);
        else if (pb === "TRY") usd = round2(kur >= 1 ? net / kur : net * kur);
      }

      if (netPreview) netPreview.textContent = `${formatTr(net, 2)} ${pb}`;
      if (usdPreview) {
        usdPreview.textContent = pb === "USD" ? "" : `(${formatTr(usd, 2)} USD)`;
      }
      if (brutPreview) brutPreview.textContent = `${formatTr(brut, 2)} ${pb}`;
      if (cariPreviewNote) {
        if (!hasSupplier) {
          cariPreviewNote.textContent = "(tedarikçi seçilmedi)";
        } else if (kdv > 0) {
          cariPreviewNote.textContent = `(KDV: ${formatTr(kdv, 2)} ${pb})`;
        } else {
          cariPreviewNote.textContent = "(cariye işlenecek)";
        }
      }
    };

    const fetchUsdRate = async () => {
      syncKurRowVisibility();
      if (!pbSel || !kurInp) return;
      const pb = pbSel.value.toUpperCase();
      if (pb === "USD") {
        if (kurHelp) kurHelp.textContent = "Baz döviz USD (çevrim kuru 1,0000).";
        updateCostPreview();
        return;
      }
      if (!rateApiUrl) {
        updateCostPreview();
        return;
      }
      try {
        const tarihVal = tarihInp ? tarihInp.value : "";
        const resp = await fetch(
          `${rateApiUrl}?para_birimi=${encodeURIComponent(pb)}&tarih=${encodeURIComponent(tarihVal)}`
        );
        if (resp.ok) {
          const data = await resp.json();
          if (data && data.kur) {
            kurInp.value = data.kur;
            if (kurHelp) {
              const dtStr = data.kur_tarihi ? ` (${data.kur_tarihi} TCMB)` : "";
              kurHelp.textContent =
                pb === "TRY"
                  ? `USD/TRY satış kuru${dtStr}: Net Tutar / Kur = USD`
                  : `EUR/USD çapraz kuru${dtStr}: Net Tutar × Kur = USD`;
            }
          }
        }
      } catch (_) {
        // Ağ veya API erişilemezse kullanıcı manuel kur girebilir
      }
      updateCostPreview();
    };

    const resetCreateMode = () => {
      costForm.action = createActionUrl;
      if (modalTitle) modalTitle.textContent = defaultTitle;
      if (submitBtn) submitBtn.textContent = "Maliyeti Kaydet";
      if (turSel && turSel.options.length > 0) turSel.selectedIndex = 0;
      if (belgeInp) belgeInp.value = "";
      if (tarihInp && defaultTodayIso) tarihInp.value = defaultTodayIso;
      if (tutarInp) tutarInp.value = "";
      if (pbSel) pbSel.value = "TRY";
      if (kdvSel) {
        const zeroOpt = Array.from(kdvSel.options).find((o) => parseTrNumber(o.value) === 0);
        if (zeroOpt) kdvSel.value = zeroOpt.value;
      }
      if (cariSel) cariSel.value = "";
      if (kdvDahilCb) kdvDahilCb.checked = false;
      if (aciklamaInp) aciklamaInp.value = "";
    };

    const openCreateModal = () => {
      resetCreateMode();
      costModal.style.display = "flex";
      fetchUsdRate();
      if (tutarInp) setTimeout(() => tutarInp.focus(), 50);
    };

    const openEditModal = (btn) => {
      costForm.action = btn.dataset.action || createActionUrl;
      if (modalTitle) modalTitle.textContent = "Ek Maliyet Kalemini Düzenle";
      if (submitBtn) submitBtn.textContent = "Değişiklikleri Kaydet";
      if (turSel) turSel.value = btn.dataset.maliyetTuru || turSel.value;
      if (belgeInp) belgeInp.value = btn.dataset.belgeNo || "";
      if (tarihInp) tarihInp.value = btn.dataset.islemTarihi || defaultTodayIso;
      if (tutarInp) tutarInp.value = btn.dataset.tutar || "";
      if (pbSel) pbSel.value = btn.dataset.paraBirimi || "TRY";
      if (kdvSel) {
        const targetKdv = parseTrNumber(btn.dataset.kdvOrani || "0");
        const matchOpt = Array.from(kdvSel.options).find(
          (o) => Math.abs(parseTrNumber(o.value) - targetKdv) < 0.001
        );
        if (matchOpt) kdvSel.value = matchOpt.value;
      }
      if (cariSel) cariSel.value = btn.dataset.tedarikciCariId || "";
      if (kdvDahilCb) kdvDahilCb.checked = btn.dataset.kdvDahil === "1";
      if (aciklamaInp) aciklamaInp.value = btn.dataset.aciklama || "";
      syncKurRowVisibility();
      if (kurInp && btn.dataset.kurDegeri) {
        kurInp.value = btn.dataset.kurDegeri;
      }
      costModal.style.display = "flex";
      updateCostPreview();
      if (tutarInp) setTimeout(() => tutarInp.focus(), 50);
    };

    const closeModal = () => {
      costModal.style.display = "none";
    };

    openBtns.forEach((btn) => btn.addEventListener("click", openCreateModal));
    editBtns.forEach((btn) => btn.addEventListener("click", () => openEditModal(btn)));
    closeBtns.forEach((btn) => btn.addEventListener("click", closeModal));
    costModal.addEventListener("click", (e) => {
      if (e.target === costModal) closeModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && costModal.style.display === "flex") closeModal();
    });

    if (pbSel) pbSel.addEventListener("change", fetchUsdRate);
    if (tarihInp) tarihInp.addEventListener("change", fetchUsdRate);
    if (tutarInp) tutarInp.addEventListener("input", updateCostPreview);
    if (kurInp) kurInp.addEventListener("input", updateCostPreview);
    if (kdvSel) kdvSel.addEventListener("change", updateCostPreview);
    if (kdvDahilCb) kdvDahilCb.addEventListener("change", updateCostPreview);
    if (cariSel) cariSel.addEventListener("change", updateCostPreview);
  }

  // --- E. Stok Listesi: Hızlı Maliyet Ekle Modalı (Aranabilir Çoklu Stok Seçimi + Oransal Dağıtım) ---
  const quickModal = document.getElementById("quickCostModal");
  const quickForm = document.getElementById("quickCostForm");
  if (quickModal && quickForm) {
    const openBtn = document.getElementById("btnOpenQuickCostModal");
    const closeBtns = [
      document.getElementById("btnCloseQuickCostModal"),
      document.getElementById("btnCancelQuickCostModal"),
    ].filter(Boolean);

    const searchInp = document.getElementById("qmLotSearch");
    const katFilter = document.getElementById("qmLotKatFilter");
    const lotListEl = document.getElementById("qmLotList");
    const noMatchEl = document.getElementById("qmLotNoMatch");
    const chipsEl = document.getElementById("qmSelectedChips");
    const countBadge = document.getElementById("qmSelectedCount");
    const selectFilteredBtn = document.getElementById("qmSelectFilteredBtn");
    const clearLotsBtn = document.getElementById("qmClearLotsBtn");
    const basisWrap = document.getElementById("qmBasisWrap");
    const basisSel = document.getElementById("qm_dagitim_bazi");
    const lotErrorEl = document.getElementById("qmLotError");
    const allocPreviewEl = document.getElementById("qmAllocationPreview");

    const turSel = document.getElementById("qm_tur");
    const belgeInp = document.getElementById("qm_belge");
    const tarihInp = document.getElementById("qm_tarih");
    const tutarInp = document.getElementById("qm_tutar");
    const pbSel = document.getElementById("qm_pb");
    const kdvSel = document.getElementById("qm_kdv");
    const cariSel = document.getElementById("qm_cari");
    const kdvDahilCb = document.getElementById("qm_kdv_dahil");
    const aciklamaInp = document.getElementById("qm_aciklama");
    const kurRow = document.getElementById("qmKurRow");
    const kurInp = document.getElementById("qm_kur");
    const kurHelp = document.getElementById("qmKurHelp");

    const netPreview = document.getElementById("qmNetPreview");
    const usdPreview = document.getElementById("qmUsdPreview");
    const brutPreview = document.getElementById("qmBrutPreview");
    const cariPreviewNote = document.getElementById("qmCariPreviewNote");

    const rateApiUrl = quickForm.dataset.rateApi || "";
    const defaultTodayIso = quickForm.dataset.todayIso || "";
    const round2 = (val) => Math.round((val + Number.EPSILON) * 100) / 100;

    const getAllCheckboxes = () =>
      lotListEl ? Array.from(lotListEl.querySelectorAll(".js-qm-lot-cb")) : [];

    const getSelectedCheckboxes = () => getAllCheckboxes().filter((cb) => cb.checked);

    const resolveWeights = (selectedCbs) => {
      const basis = (basisSel ? basisSel.value : "auto").toLowerCase();
      const weightsKg = selectedCbs.map((cb) => Number(cb.dataset.weightKg || "0") || 0);
      const areasM2 = selectedCbs.map((cb) => Number(cb.dataset.areaM2 || "0") || 0);
      const qtys = selectedCbs.map((cb) => Number(cb.dataset.qty || "0") || 0);

      if (basis === "agirlik" && weightsKg.every((w) => w > 0)) {
        return { weights: weightsKg, label: "Ağırlık (kg/ton)" };
      }
      if (basis === "alan" && areasM2.every((a) => a > 0)) {
        return { weights: areasM2, label: "Alan (m²)" };
      }
      if (basis === "esit") {
        return { weights: selectedCbs.map(() => 1), label: "Eşit" };
      }
      if (weightsKg.every((w) => w > 0)) {
        return { weights: weightsKg, label: "Ağırlık (kg/ton)" };
      }
      if (areasM2.every((a) => a > 0)) {
        return { weights: areasM2, label: "Alan (m²)" };
      }
      if (qtys.every((q) => q > 0)) {
        return { weights: qtys, label: "Miktar" };
      }
      return { weights: selectedCbs.map(() => 1), label: "Eşit" };
    };

    const filterLotOptions = () => {
      if (!lotListEl) return;
      const q = (searchInp ? searchInp.value : "").trim().toLocaleLowerCase("tr-TR");
      const kat = (katFilter ? katFilter.value : "").trim().toUpperCase();
      let visibleCount = 0;

      lotListEl.querySelectorAll(".quick-lot-option").forEach((row) => {
        const hay = (row.dataset.lotSearch || "").toLocaleLowerCase("tr-TR");
        const rowKat = (row.dataset.lotKat || "").toUpperCase();
        const matches = (!q || hay.includes(q)) && (!kat || rowKat === kat);
        row.style.display = matches ? "" : "none";
        if (matches) visibleCount += 1;
      });
      if (noMatchEl) {
        noMatchEl.style.display = visibleCount === 0 ? "" : "none";
      }
      if (selectFilteredBtn) {
        selectFilteredBtn.disabled = visibleCount === 0;
      }
    };

    const syncQuickKurVisibility = () => {
      const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
      if (kurRow) kurRow.style.display = pb === "USD" ? "none" : "";
      if (kurInp) {
        if (pb === "USD") {
          kurInp.value = "1,0000";
          kurInp.readOnly = true;
        } else {
          kurInp.readOnly = false;
        }
      }
    };

    const updateQuickPreview = () => {
      const selected = getSelectedCheckboxes();
      const count = selected.length;

      if (countBadge) {
        countBadge.textContent = `${count} stok seçili`;
        countBadge.className =
          count > 0 ? "fiori-status fiori-status--info" : "fiori-status fiori-status--neutral";
      }
      if (clearLotsBtn) clearLotsBtn.disabled = count === 0;
      if (basisWrap) basisWrap.style.display = count > 1 ? "inline-flex" : "none";
      if (lotErrorEl && count > 0) lotErrorEl.style.display = "none";

      // Seçili stok etiketlerini güncelle
      if (chipsEl) {
        if (count === 0) {
          chipsEl.style.display = "none";
          chipsEl.innerHTML = "";
        } else {
          chipsEl.style.display = "flex";
          chipsEl.innerHTML = selected
            .map(
              (cb) =>
                `<span class="quick-lot-chip">` +
                `<strong>${cb.dataset.code || ""}</strong>` +
                `<span class="muted-cell">(${cb.dataset.qtyLabel || ""})</span>` +
                `<button type="button" class="quick-lot-chip-rm" data-uncheck-lot="${cb.value}" aria-label="Kaldır">&times;</button>` +
                `</span>`
            )
            .join("");
        }
      }

      const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
      const tutar = parseTrNumber(tutarInp ? tutarInp.value : "");
      const kdvOrani = parseTrNumber(kdvSel ? kdvSel.value : "0");
      const kdvDahil = Boolean(kdvDahilCb && kdvDahilCb.checked);
      const hasSupplier = Boolean(cariSel && cariSel.value);
      const kur = pb === "USD" ? 1 : parseTrNumber(kurInp ? kurInp.value : "");

      let net = 0;
      let kdv = 0;
      let brut = 0;
      if (tutar > 0) {
        if (kdvOrani <= 0) {
          net = round2(tutar);
          brut = net;
        } else if (kdvDahil) {
          brut = round2(tutar);
          net = round2(brut / (1 + kdvOrani / 100));
          kdv = round2(brut - net);
        } else {
          net = round2(tutar);
          kdv = round2(net * (kdvOrani / 100));
          brut = round2(net + kdv);
        }
      }

      let usd = 0;
      if (net > 0 && kur > 0) {
        if (pb === "USD") usd = net;
        else if (pb === "EUR") usd = round2(net * kur);
        else if (pb === "TRY") usd = round2(kur >= 1 ? net / kur : net * kur);
      }

      if (netPreview) netPreview.textContent = `${formatTr(net, 2)} ${pb}`;
      if (usdPreview) usdPreview.textContent = pb === "USD" ? "" : `(${formatTr(usd, 2)} USD)`;
      if (brutPreview) brutPreview.textContent = `${formatTr(brut, 2)} ${pb}`;
      if (cariPreviewNote) {
        if (!hasSupplier) {
          cariPreviewNote.textContent = "(tedarikçi seçilmedi)";
        } else if (kdv > 0) {
          cariPreviewNote.textContent = `(KDV: ${formatTr(kdv, 2)} ${pb})`;
        } else {
          cariPreviewNote.textContent = "(cariye işlenecek)";
        }
      }

      // Çoklu stok dağıtım önizlemesi
      if (allocPreviewEl) {
        if (count > 1 && net > 0) {
          const { weights, label } = resolveWeights(selected);
          const sumW = weights.reduce((acc, v) => acc + v, 0) || 1;
          let allocated = 0;
          const parts = selected.map((cb, idx) => {
            const pct = (weights[idx] / sumW) * 100;
            const share =
              idx === selected.length - 1
                ? round2(net - allocated)
                : round2((net * weights[idx]) / sumW);
            allocated = round2(allocated + share);
            return `<strong>${cb.dataset.code || ""}</strong> %${formatTr(pct, 1)} (${formatTr(share, 2)} ${pb} net)`;
          });
          allocPreviewEl.innerHTML = `<span class="muted-cell">Dağıtım (${label}):</span> ${parts.join(" &bull; ")}`;
          allocPreviewEl.style.display = "block";
        } else {
          allocPreviewEl.style.display = "none";
          allocPreviewEl.innerHTML = "";
        }
      }
    };

    const fetchQuickUsdRate = async () => {
      syncQuickKurVisibility();
      if (!pbSel || !kurInp) return;
      const pb = pbSel.value.toUpperCase();
      if (pb === "USD") {
        if (kurHelp) kurHelp.textContent = "Baz döviz USD (çevrim kuru 1,0000).";
        updateQuickPreview();
        return;
      }
      if (!rateApiUrl) {
        updateQuickPreview();
        return;
      }
      try {
        const tarihVal = tarihInp ? tarihInp.value : "";
        const resp = await fetch(
          `${rateApiUrl}?para_birimi=${encodeURIComponent(pb)}&tarih=${encodeURIComponent(tarihVal)}`
        );
        if (resp.ok) {
          const data = await resp.json();
          if (data && data.kur) {
            kurInp.value = data.kur;
            if (kurHelp) {
              const dtStr = data.kur_tarihi ? ` (${data.kur_tarihi} TCMB)` : "";
              kurHelp.textContent =
                pb === "TRY"
                  ? `USD/TRY satış kuru${dtStr}: Net Tutar / Kur = USD`
                  : `EUR/USD çapraz kuru${dtStr}: Net Tutar × Kur = USD`;
            }
          }
        }
      } catch (_) {
        // Kullanıcı manuel kur girebilir
      }
      updateQuickPreview();
    };

    const resetQuickModal = () => {
      if (searchInp) searchInp.value = "";
      if (katFilter) katFilter.value = "";
      getAllCheckboxes().forEach((cb) => {
        cb.checked = false;
      });
      if (basisSel) basisSel.value = "auto";
      if (turSel && turSel.options.length > 0) turSel.selectedIndex = 0;
      if (belgeInp) belgeInp.value = "";
      if (tarihInp && defaultTodayIso) tarihInp.value = defaultTodayIso;
      if (tutarInp) tutarInp.value = "";
      if (pbSel) pbSel.value = "TRY";
      if (kdvSel) {
        const zeroOpt = Array.from(kdvSel.options).find((o) => parseTrNumber(o.value) === 0);
        if (zeroOpt) kdvSel.value = zeroOpt.value;
      }
      if (cariSel) cariSel.value = "";
      if (kdvDahilCb) kdvDahilCb.checked = false;
      if (aciklamaInp) aciklamaInp.value = "";
      if (lotErrorEl) lotErrorEl.style.display = "none";
      filterLotOptions();
    };

    const openQuickModal = () => {
      resetQuickModal();
      quickModal.style.display = "flex";
      fetchQuickUsdRate();
      if (searchInp) setTimeout(() => searchInp.focus(), 50);
    };

    const closeQuickModal = () => {
      quickModal.style.display = "none";
    };

    if (openBtn) openBtn.addEventListener("click", openQuickModal);
    closeBtns.forEach((btn) => btn.addEventListener("click", closeQuickModal));
    quickModal.addEventListener("click", (e) => {
      if (e.target === quickModal) closeQuickModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && quickModal.style.display === "flex") closeQuickModal();
    });

    if (searchInp) searchInp.addEventListener("input", filterLotOptions);
    if (katFilter) katFilter.addEventListener("change", filterLotOptions);
    if (lotListEl) {
      lotListEl.addEventListener("change", (e) => {
        if (e.target && e.target.classList.contains("js-qm-lot-cb")) {
          updateQuickPreview();
        }
      });
    }
    if (chipsEl) {
      chipsEl.addEventListener("click", (e) => {
        const rm = e.target.closest("[data-uncheck-lot]");
        if (!rm || !lotListEl) return;
        const targetId = rm.dataset.uncheckLot;
        const cb = lotListEl.querySelector(`.js-qm-lot-cb[value="${CSS.escape(targetId)}"]`);
        if (cb) {
          cb.checked = false;
          updateQuickPreview();
        }
      });
    }
    if (selectFilteredBtn && lotListEl) {
      selectFilteredBtn.addEventListener("click", () => {
        lotListEl.querySelectorAll(".quick-lot-option").forEach((row) => {
          if (row.style.display === "none") return;
          const cb = row.querySelector(".js-qm-lot-cb");
          if (cb && !cb.disabled) {
            cb.checked = true;
          }
        });
        updateQuickPreview();
      });
    }
    if (clearLotsBtn) {
      clearLotsBtn.addEventListener("click", () => {
        getAllCheckboxes().forEach((cb) => {
          cb.checked = false;
        });
        updateQuickPreview();
      });
    }
    if (basisSel) basisSel.addEventListener("change", updateQuickPreview);
    if (pbSel) pbSel.addEventListener("change", fetchQuickUsdRate);
    if (tarihInp) tarihInp.addEventListener("change", fetchQuickUsdRate);
    if (tutarInp) tutarInp.addEventListener("input", updateQuickPreview);
    if (kurInp) kurInp.addEventListener("input", updateQuickPreview);
    if (kdvSel) kdvSel.addEventListener("change", updateQuickPreview);
    if (kdvDahilCb) kdvDahilCb.addEventListener("change", updateQuickPreview);
    if (cariSel) cariSel.addEventListener("change", updateQuickPreview);

    quickForm.addEventListener("submit", (e) => {
      if (getSelectedCheckboxes().length === 0) {
        e.preventDefault();
        if (lotErrorEl) lotErrorEl.style.display = "block";
        if (searchInp) searchInp.focus();
      }
    });
  }

  // --- F. Tekil Stok Silme Modalı (lot_detail.html) ---
  const singleDelModal = document.getElementById("deleteLotModal");
  const singleDelForm = document.getElementById("deleteLotForm");
  if (singleDelModal && singleDelForm) {
    const openDelBtn = document.getElementById("btnOpenDeleteLotModal");
    const closeDelBtns = singleDelModal.querySelectorAll("[data-close-delete-lot]");
    const reasonInp = document.getElementById("del_lot_gerekce");
    const reasonErr = document.getElementById("delLotReasonError");

    const openSingleDel = () => {
      if (reasonInp && !reasonInp.disabled) reasonInp.value = "";
      if (reasonErr) reasonErr.style.display = "none";
      singleDelModal.style.display = "flex";
      if (reasonInp && !reasonInp.disabled) setTimeout(() => reasonInp.focus(), 50);
    };
    const closeSingleDel = () => {
      singleDelModal.style.display = "none";
    };

    if (openDelBtn) openDelBtn.addEventListener("click", openSingleDel);
    closeDelBtns.forEach((b) => b.addEventListener("click", closeSingleDel));
    singleDelModal.addEventListener("click", (e) => {
      if (e.target === singleDelModal) closeSingleDel();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && singleDelModal.style.display === "flex") closeSingleDel();
    });
    singleDelForm.addEventListener("submit", (e) => {
      if (!reasonInp || reasonInp.value.trim().length < 5) {
        e.preventDefault();
        if (reasonErr) reasonErr.style.display = "block";
        if (reasonInp) reasonInp.focus();
      }
    });
  }

  // --- G. Toplu Stok Seçimi & Seçilenleri Sil Modalı (lotlar_list.html) ---
  const bulkDelModal = document.getElementById("bulkDeleteLotModal");
  const bulkDelForm = document.getElementById("bulkDeleteLotForm");
  const rowCbs = Array.from(document.querySelectorAll(".js-bulk-lot-cb"));
  if (bulkDelModal && bulkDelForm && rowCbs.length > 0) {
    const enabledCbs = rowCbs.filter((cb) => !cb.disabled);
    const masterCb = document.getElementById("cbSelectAllVisibleLots");
    const selectFilteredBtn = document.getElementById("btnSelectFilteredLots");
    const clearSelectedBtn = document.getElementById("btnClearSelectedLots");
    const openBulkBtn = document.getElementById("btnOpenBulkDeleteModal");
    const countSpan = document.getElementById("bulkDeleteSelectedCount");
    const hiddenWrap = document.getElementById("bulkDeleteHiddenInputs");
    const summaryText = document.getElementById("bulkDeleteSummaryText");
    const reasonInp = document.getElementById("bulk_del_gerekce");
    const reasonErr = document.getElementById("bulkDelReasonError");
    const closeBtns = bulkDelModal.querySelectorAll("[data-close-bulk-delete]");

    const getChecked = () => enabledCbs.filter((cb) => cb.checked);

    const syncBulkUi = () => {
      const checked = getChecked();
      const n = checked.length;
      if (countSpan) countSpan.textContent = String(n);
      if (openBulkBtn) openBulkBtn.disabled = n === 0;
      if (clearSelectedBtn) clearSelectedBtn.style.display = n > 0 ? "inline-flex" : "none";
      if (masterCb) {
        masterCb.checked = enabledCbs.length > 0 && n === enabledCbs.length;
        masterCb.indeterminate = n > 0 && n < enabledCbs.length;
      }
    };

    rowCbs.forEach((cb) => cb.addEventListener("change", syncBulkUi));

    if (masterCb) {
      masterCb.addEventListener("change", () => {
        const target = masterCb.checked;
        enabledCbs.forEach((cb) => {
          cb.checked = target;
        });
        syncBulkUi();
      });
    }

    if (selectFilteredBtn) {
      selectFilteredBtn.addEventListener("click", () => {
        enabledCbs.forEach((cb) => {
          cb.checked = true;
        });
        syncBulkUi();
      });
    }

    if (clearSelectedBtn) {
      clearSelectedBtn.addEventListener("click", () => {
        enabledCbs.forEach((cb) => {
          cb.checked = false;
        });
        syncBulkUi();
      });
    }

    const openBulkModal = () => {
      const checked = getChecked();
      if (checked.length === 0) return;
      if (hiddenWrap) {
        hiddenWrap.innerHTML = checked
          .map((cb) => `<input type="hidden" name="lot_ids" value="${cb.value}">`)
          .join("");
      }
      if (summaryText) {
        const codes = checked.map((cb) => cb.dataset.code || cb.value);
        const preview =
          codes.length <= 6
            ? codes.join(", ")
            : `${codes.slice(0, 3).join(", ")} ... ${codes.slice(-2).join(", ")}`;
        summaryText.innerHTML = `<strong>${codes.length} stok seçili:</strong> ${preview}<br><span style="font-size:0.78rem;">Bağlı maliyet kalemleri ve otomatik oluşan cari etkileri de geri alınacaktır.</span>`;
      }
      if (reasonInp) reasonInp.value = "";
      if (reasonErr) reasonErr.style.display = "none";
      bulkDelModal.style.display = "flex";
      if (reasonInp) setTimeout(() => reasonInp.focus(), 50);
    };

    const closeBulkModal = () => {
      bulkDelModal.style.display = "none";
    };

    if (openBulkBtn) openBulkBtn.addEventListener("click", openBulkModal);
    closeBtns.forEach((b) => b.addEventListener("click", closeBulkModal));
    bulkDelModal.addEventListener("click", (e) => {
      if (e.target === bulkDelModal) closeBulkModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && bulkDelModal.style.display === "flex") closeBulkModal();
    });

    bulkDelForm.addEventListener("submit", (e) => {
      if (!reasonInp || reasonInp.value.trim().length < 5) {
        e.preventDefault();
        if (reasonErr) reasonErr.style.display = "block";
        if (reasonInp) reasonInp.focus();
      }
    });

    syncBulkUi();
  }

  // --- Belge Bazlı Maliyet Düzenleme & Gerekçeli Silme Modalları (/stok/maliyet-dokumu) ---
  const cdeModal = document.getElementById("costDocEditModal");
  const cdeForm = document.getElementById("costDocEditForm");
  if (cdeModal && cdeForm) {
    const cdeTitle = document.getElementById("costDocEditTitle");
    const cdeSub = document.getElementById("costDocEditSub");
    const cdeBelgeNo = document.getElementById("cde_belge_no");
    const cdeTarih = document.getElementById("cde_tarih");
    const cdeTur = document.getElementById("cde_tur");
    const cdeCari = document.getElementById("cde_cari");
    const cdeTutar = document.getElementById("cde_tutar");
    const cdePb = document.getElementById("cde_pb");
    const cdeKur = document.getElementById("cde_kur");
    const cdeKdv = document.getElementById("cde_kdv");
    const cdeKdvDahil = document.getElementById("cde_kdv_dahil");
    const cdeAciklama = document.getElementById("cde_aciklama");
    const rateApi = cdeModal.dataset.rateApi || "/stok/api/usd-kur";

    const syncCdeRate = (forceFetch) => {
      if (!cdePb || !cdeKur) return;
      const pb = (cdePb.value || "TRY").toUpperCase();
      if (pb === "USD") {
        cdeKur.value = "1,0000";
        cdeKur.readOnly = true;
        return;
      }
      cdeKur.readOnly = false;
      if (!forceFetch) return;
      const dt = (cdeTarih && cdeTarih.value) || "";
      fetch(`${rateApi}?para_birimi=${encodeURIComponent(pb)}&tarih=${encodeURIComponent(dt)}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (d && d.rate_formatted) {
            cdeKur.value = d.rate_formatted;
          }
        })
        .catch(() => {});
    };

    const openCostDocEdit = (doc) => {
      if (!doc || !doc.anchor_id) return;
      cdeForm.action = `/stok/maliyet-dokumu/belge/${doc.anchor_id}/duzenle`;
      if (cdeTitle) {
        cdeTitle.textContent = `Maliyet Belgesini Düzenle — ${doc.belge_no || `#${doc.anchor_id}`}`;
      }
      if (cdeSub) {
        cdeSub.textContent = `${doc.lot_preview || `${doc.lot_count || 1} Lot`} · Yeni toplam tutar bağlı ${doc.lot_count || 1} lota mevcut pay oranlarında (En Büyük Kalan yöntemiyle kuruş farkı olmadan) yeniden dağıtılır.`;
      }
      if (cdeBelgeNo) cdeBelgeNo.value = doc.belge_no || "";
      if (cdeTarih) cdeTarih.value = doc.islem_tarihi || "";
      if (cdeTur && doc.maliyet_turu) cdeTur.value = doc.maliyet_turu;
      if (cdeCari) cdeCari.value = doc.tedarikci_cari_id || "";
      if (cdeTutar) cdeTutar.value = doc.tutar || "";
      if (cdePb) cdePb.value = doc.para_birimi || "TRY";
      if (cdeKur) cdeKur.value = doc.kur_degeri || "1,0000";
      if (cdeKdv) cdeKdv.value = doc.kdv_orani || "0";
      if (cdeKdvDahil) cdeKdvDahil.checked = Boolean(doc.kdv_dahil);
      if (cdeAciklama) cdeAciklama.value = doc.aciklama || "";
      syncCdeRate(false);
      cdeModal.style.display = "flex";
    };

    const closeCostDocEdit = () => {
      cdeModal.style.display = "none";
    };

    document.querySelectorAll(".js-edit-cost-doc").forEach((btn) => {
      btn.addEventListener("click", () => {
        try {
          const doc = JSON.parse(btn.dataset.doc || "{}");
          openCostDocEdit(doc);
        } catch (_) {}
      });
    });

    cdeModal.querySelectorAll("[data-close-cost-doc-edit]").forEach((btn) => {
      btn.addEventListener("click", closeCostDocEdit);
    });
    cdeModal.addEventListener("click", (e) => {
      if (e.target === cdeModal) closeCostDocEdit();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && cdeModal.style.display === "flex") closeCostDocEdit();
    });

    if (cdePb) cdePb.addEventListener("change", () => syncCdeRate(true));
    if (cdeTarih) cdeTarih.addEventListener("change", () => syncCdeRate(true));

    // ?edit_doc=<id> ile gelindiyse belge düzenleme modalını otomatik aç
    if (cdeModal.dataset.autoEditDoc) {
      try {
        const autoDoc = JSON.parse(cdeModal.dataset.autoEditDoc);
        if (autoDoc && autoDoc.anchor_id) {
          openCostDocEdit(autoDoc);
        }
      } catch (_) {}
    }
  }

  const cddModal = document.getElementById("costDocDeleteModal");
  const cddForm = document.getElementById("costDocDeleteForm");
  if (cddModal && cddForm) {
    const cddSummary = document.getElementById("costDocDeleteSummary");
    const cddGerekce = document.getElementById("cdd_gerekce");
    const cddErr = document.getElementById("cdd_error");

    const closeCostDocDelete = () => {
      cddModal.style.display = "none";
    };

    document.querySelectorAll(".js-delete-cost-doc").forEach((btn) => {
      btn.addEventListener("click", () => {
        const aid = btn.dataset.anchorId;
        if (!aid) return;
        cddForm.action = `/stok/maliyet-dokumu/belge/${aid}/sil`;
        if (cddSummary) {
          cddSummary.innerHTML = `<div><strong>${btn.dataset.label || `#${aid}`}</strong><div style="font-size:0.82rem; margin-top:0.2rem;">${btn.dataset.summary || ""} — Bağlı tüm lot maliyet kalemleri ve cari hareket kaydı atomik silinecektir.</div></div>`;
        }
        if (cddGerekce) cddGerekce.value = "";
        if (cddErr) cddErr.style.display = "none";
        cddModal.style.display = "flex";
        if (cddGerekce) setTimeout(() => cddGerekce.focus(), 50);
      });
    });

    cddModal.querySelectorAll("[data-close-cost-doc-delete]").forEach((btn) => {
      btn.addEventListener("click", closeCostDocDelete);
    });
    cddModal.addEventListener("click", (e) => {
      if (e.target === cddModal) closeCostDocDelete();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && cddModal.style.display === "flex") closeCostDocDelete();
    });

    cddForm.addEventListener("submit", (e) => {
      if (!cddGerekce || cddGerekce.value.trim().length < 5) {
        e.preventDefault();
        if (cddErr) cddErr.style.display = "block";
        if (cddGerekce) cddGerekce.focus();
      }
    });
  }

  // --- Fire / Kırık / Sayım Farkı Düşüm Modalı ---
  const fireModal = document.getElementById("fireDeductModal");
  const btnOpenFire = document.getElementById("btnOpenFireModal");
  if (fireModal) {
    const fireMiktar = document.getElementById("fire_miktar");
    const openFireModal = () => {
      fireModal.style.display = "flex";
      if (fireMiktar) setTimeout(() => fireMiktar.focus(), 50);
    };
    const closeFireModal = () => {
      fireModal.style.display = "none";
    };
    if (btnOpenFire) {
      btnOpenFire.addEventListener("click", openFireModal);
    }
    fireModal.querySelectorAll("[data-close-fire-modal]").forEach((btn) => {
      btn.addEventListener("click", closeFireModal);
    });
    fireModal.addEventListener("click", (e) => {
      if (e.target === fireModal) closeFireModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && fireModal.style.display === "flex") closeFireModal();
    });
    if (fireModal.dataset.autoOpen === "1") {
      openFireModal();
    }
  }
})();
