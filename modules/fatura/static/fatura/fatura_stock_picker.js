/**
 * MermerERP — Satış Faturası Çoklu Stok Seçici Modalı, Satır İçi Hızlı Arama & Canlı Toplam Hesabı
 */
(function () {
  "use strict";

  const form = document.getElementById("faturaForm");
  const linesBody = document.getElementById("faturaLinesBody");
  const btnOpenModal = document.getElementById("btnOpenFaturaStockModal");
  const btnAddLine = document.getElementById("btnAddFaturaLine");

  const faturaTipiSelect = document.getElementById("fatura_tipi");
  const kdvWrap = document.getElementById("kdvWrap");
  const kdvOraniSelect = document.getElementById("kdv_orani");
  const paraBirimiSelect = document.getElementById("para_birimi");
  const cariSelect = document.getElementById("cari_id");
  const siparisSelect = document.getElementById("src_siparis");

  const liveAraEl = document.getElementById("faturaLiveAraToplam");
  const liveKdvLabelEl = document.getElementById("faturaLiveKdvLabel");
  const liveKdvEl = document.getElementById("faturaLiveKdvTutari");
  const liveGenelEl = document.getElementById("faturaLiveGenelToplam");
  const datalistEl = document.getElementById("faturaStokDatalist");

  // Modal bileşenleri
  const modal = document.getElementById("faturaStockPickerModal");
  const fKat = document.getElementById("fsp_kategori");
  const fTas = document.getElementById("fsp_tas_cinsi");
  const fYuzey = document.getElementById("fsp_yuzey");
  const fDepo = document.getElementById("fsp_depo");
  const fQ = document.getElementById("fsp_q");
  const fspSelectAll = document.getElementById("fspSelectAll");
  const fspTableBody = document.getElementById("fspTableBody");
  const fspSummary = document.getElementById("fspSelectionSummary");
  const fspCommonPrice = document.getElementById("fspCommonPrice");
  const fspApplyBtn = document.getElementById("fspApplyBtn");

  if (!form || !linesBody) return;

  const stockApiUrl = form.dataset.stockApiUrl || "/fatura/api/stok-lotlari";

  // Başlangıç lot önbelleği (satır içi autocomplete ve hızlı erişim için)
  let lotCatalog = [];
  const lotBySuggestion = new Map();
  const lotByCode = new Map();
  const modalLotsById = new Map();
  const selectedIds = new Set();

  function parseTrNum(raw) {
    if (raw === null || raw === undefined) return 0;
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

  function formatTrNumber(num, decimals) {
    const safe = Number.isFinite(num) ? num : 0;
    return safe.toLocaleString("tr-TR", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function formatTrMoney(num, pb) {
    return `${formatTrNumber(num, 2)} ${pb || "USD"}`;
  }

  function getActiveCurrency() {
    return (paraBirimiSelect && paraBirimiSelect.value) || "USD";
  }

  function indexCatalog(lots) {
    lotCatalog = Array.isArray(lots) ? lots : [];
    lotBySuggestion.clear();
    lotByCode.clear();
    if (datalistEl) datalistEl.innerHTML = "";

    lotCatalog.forEach((lot) => {
      if (lot.suggestion_label) {
        lotBySuggestion.set(lot.suggestion_label.toUpperCase(), lot);
      }
      if (lot.lot_kodu) {
        lotByCode.set(String(lot.lot_kodu).trim().toUpperCase(), lot);
      }
      if (lot.lot_no) {
        lotByCode.set(String(lot.lot_no).trim().toUpperCase(), lot);
      }
      if (datalistEl && lot.suggestion_label) {
        const opt = document.createElement("option");
        opt.value = lot.suggestion_label;
        datalistEl.appendChild(opt);
      }
    });
  }

  // Başlangıç JSON verisini yükle
  const initDataEl = document.getElementById("faturaInitialLotsData");
  if (initDataEl) {
    try {
      indexCatalog(JSON.parse(initDataEl.textContent || "[]"));
    } catch (_) {
      indexCatalog([]);
    }
  }

  // --- Canlı Satır ve Fatura Toplam Hesabı ---
  function recalcTotals() {
    const pb = getActiveCurrency();
    let araToplam = 0;

    Array.from(linesBody.querySelectorAll("tr")).forEach((tr) => {
      const mEl = tr.querySelector(".js-line-miktar");
      const fEl = tr.querySelector(".js-line-fiyat");
      const tEl = tr.querySelector(".js-line-total");
      const miktar = parseTrNum(mEl && mEl.value);
      const fiyat = parseTrNum(fEl && fEl.value);
      const satirTutari = Math.round(miktar * fiyat * 100) / 100;
      araToplam += satirTutari;
      if (tEl) {
        tEl.textContent = formatTrMoney(satirTutari, pb);
      }
    });

    araToplam = Math.round(araToplam * 100) / 100;
    const tipVal = faturaTipiSelect ? faturaTipiSelect.value : "SATIS_IHRACAT";
    const isIhracat = tipVal === "SATIS_IHRACAT";
    const isIhracKayitli = tipVal === "SATIS_IHRAC_KAYITLI";
    const kdvOran = isIhracat ? 0 : parseTrNum(kdvOraniSelect && kdvOraniSelect.value);
    const kdvTutari = Math.round(araToplam * (kdvOran / 100) * 100) / 100;
    const genelToplam = isIhracKayitli
      ? araToplam
      : Math.round((araToplam + kdvTutari) * 100) / 100;

    if (kdvWrap) {
      kdvWrap.style.display = isIhracat ? "none" : "";
    }
    if (liveAraEl) liveAraEl.textContent = formatTrMoney(araToplam, pb);
    if (liveKdvLabelEl) {
      liveKdvLabelEl.textContent = isIhracKayitli
        ? `Tecil KDV (%${formatTrNumber(kdvOran, 0)})`
        : `KDV (%${formatTrNumber(kdvOran, 0)})`;
    }
    if (liveKdvEl) liveKdvEl.textContent = formatTrMoney(kdvTutari, pb);
    if (liveGenelEl) liveGenelEl.textContent = formatTrMoney(genelToplam, pb);
  }

  function createLineRow(data) {
    const tr = document.createElement("tr");
    tr.className = "js-fatura-line-row";

    const lotId = data && data.stok_lot_id ? String(data.stok_lot_id) : "";
    const stokKodu = data && data.stok_kodu ? String(data.stok_kodu) : "";
    const aciklama = data && data.aciklama ? String(data.aciklama) : "";
    const miktar = data && data.miktar ? String(data.miktar) : "";
    const birim = data && data.birim ? String(data.birim) : "M2";
    const birimFiyat = data && data.birim_fiyat !== undefined ? String(data.birim_fiyat) : "";

    tr.innerHTML = `
      <td>
        <input type="hidden" name="line_stok_lot_id[]" class="js-line-lot-id" value="">
        <input name="line_stok_kodu[]" type="text" list="faturaStokDatalist" class="fiori-input fiori-input--code js-line-stok-kodu" placeholder="K6490-01" autocomplete="off">
        <div class="cell-sub js-line-lot-badge" style="color:var(--fiori-pos-text); display:none;">Stok lotu bağlı</div>
      </td>
      <td>
        <input name="line_aciklama[]" type="text" class="fiori-input js-line-aciklama" placeholder="PLAKA - TRAVERTEN (CİLALI)" required>
      </td>
      <td>
        <input name="line_miktar[]" type="text" inputmode="decimal" class="fiori-input fiori-input--num js-line-miktar" placeholder="0,000" required>
      </td>
      <td>
        <input name="line_birim[]" type="text" class="fiori-input fiori-input--code js-line-birim" style="width:74px;">
      </td>
      <td>
        <input name="line_birim_fiyat[]" type="text" inputmode="decimal" class="fiori-input fiori-input--num js-line-fiyat" placeholder="0,00" required>
      </td>
      <td class="num primary-cell js-line-total" style="white-space:nowrap;">0,00</td>
      <td class="actions-col">
        <button type="button" class="fiori-btn fiori-btn--transparent fiori-btn--sm js-remove-fatura-line" title="Satırı Kaldır">&times;</button>
      </td>
    `;

    tr.querySelector(".js-line-lot-id").value = lotId;
    tr.querySelector(".js-line-stok-kodu").value = stokKodu;
    tr.querySelector(".js-line-aciklama").value = aciklama;
    tr.querySelector(".js-line-miktar").value = miktar;
    tr.querySelector(".js-line-birim").value = birim;
    tr.querySelector(".js-line-fiyat").value = birimFiyat;
    if (lotId) {
      tr.querySelector(".js-line-lot-badge").style.display = "block";
    }
    return tr;
  }

  function getExistingLotIdsInTable() {
    const ids = new Set();
    linesBody.querySelectorAll(".js-line-lot-id").forEach((el) => {
      if (el.value && /^\d+$/.test(el.value.trim())) {
        ids.add(Number(el.value.trim()));
      }
    });
    return ids;
  }

  function isRowBlank(tr) {
    const k = (tr.querySelector(".js-line-stok-kodu")?.value || "").trim();
    const a = (tr.querySelector(".js-line-aciklama")?.value || "").trim();
    const m = (tr.querySelector(".js-line-miktar")?.value || "").trim();
    const l = (tr.querySelector(".js-line-lot-id")?.value || "").trim();
    return !k && !a && !m && !l;
  }

  // --- Satır İçi Hızlı Stok Arama (Autocomplete / Datalist) ---
  function tryApplyInlineLotSelection(inputEl) {
    const tr = inputEl.closest("tr");
    if (!tr) return;
    const raw = (inputEl.value || "").trim();
    const key = raw.toUpperCase();
    const lotIdInput = tr.querySelector(".js-line-lot-id");
    const badgeEl = tr.querySelector(".js-line-lot-badge");

    let matched = lotBySuggestion.get(key) || lotByCode.get(key);
    if (!matched && raw.includes(" — ")) {
      const prefix = raw.split(" — ")[0].trim().toUpperCase();
      matched = lotByCode.get(prefix);
    }

    if (matched) {
      inputEl.value = matched.lot_kodu;
      if (lotIdInput) lotIdInput.value = String(matched.id);
      if (badgeEl) badgeEl.style.display = "block";
      const aciklamaEl = tr.querySelector(".js-line-aciklama");
      const miktarEl = tr.querySelector(".js-line-miktar");
      const birimEl = tr.querySelector(".js-line-birim");
      if (aciklamaEl) aciklamaEl.value = matched.aciklama || "";
      if (miktarEl) miktarEl.value = matched.miktar_str || "";
      if (birimEl) birimEl.value = matched.birim || "M2";
      recalcTotals();
    } else if (lotIdInput && lotIdInput.value) {
      // Kullanıcı bağlı stok kodunu manuel değiştirdiyse eski lot bağlantısını temizle
      lotIdInput.value = "";
      if (badgeEl) badgeEl.style.display = "none";
    }
  }

  linesBody.addEventListener("input", (ev) => {
    const target = ev.target;
    if (
      target.classList.contains("js-line-miktar") ||
      target.classList.contains("js-line-fiyat")
    ) {
      recalcTotals();
    } else if (target.classList.contains("js-line-stok-kodu")) {
      const raw = (target.value || "").trim().toUpperCase();
      if (lotBySuggestion.has(raw)) {
        tryApplyInlineLotSelection(target);
      }
    }
  });

  linesBody.addEventListener("change", (ev) => {
    const target = ev.target;
    if (target.classList.contains("js-line-stok-kodu")) {
      tryApplyInlineLotSelection(target);
    }
  });

  linesBody.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".js-remove-fatura-line");
    if (!btn) return;
    const rows = linesBody.querySelectorAll("tr");
    if (rows.length > 1) {
      btn.closest("tr").remove();
    } else {
      const tr = btn.closest("tr");
      tr.querySelectorAll("input").forEach((inp) => {
        inp.value = inp.classList.contains("js-line-birim") ? "M2" : "";
      });
      const badge = tr.querySelector(".js-line-lot-badge");
      if (badge) badge.style.display = "none";
    }
    recalcTotals();
  });

  if (btnAddLine) {
    btnAddLine.addEventListener("click", () => {
      const newRow = createLineRow({ birim: "M2" });
      linesBody.appendChild(newRow);
      recalcTotals();
      const firstInput = newRow.querySelector(".js-line-stok-kodu");
      if (firstInput) firstInput.focus();
    });
  }

  if (faturaTipiSelect) faturaTipiSelect.addEventListener("change", recalcTotals);
  if (kdvOraniSelect) kdvOraniSelect.addEventListener("change", recalcTotals);
  if (paraBirimiSelect) paraBirimiSelect.addEventListener("change", recalcTotals);

  function refreshDatalistForContext() {
    const params = new URLSearchParams();
    if (cariSelect && cariSelect.value) params.set("cari_id", cariSelect.value);
    if (siparisSelect && siparisSelect.value) params.set("siparis_id", siparisSelect.value);
    fetch(`${stockApiUrl}?${params.toString()}`, { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (data && Array.isArray(data.lots)) {
          indexCatalog(data.lots);
        }
      })
      .catch(() => {
        // Ağ hatasında mevcut datalist korunur
      });
  }

  if (cariSelect) cariSelect.addEventListener("change", refreshDatalistForContext);

  // --- Çoklu Stok Seçici Modalı ---
  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function updateModalSelectionSummary() {
    if (!fspSummary) return;
    let count = 0;
    let totalM2 = 0;
    let totalTon = 0;
    selectedIds.forEach((id) => {
      const lot = modalLotsById.get(id);
      if (!lot) return;
      count += 1;
      totalM2 += Number(lot.net_m2 || 0);
      totalTon += Number(lot.tonaj || 0);
    });
    fspSummary.textContent =
      `${count} lot seçili • ${formatTrNumber(totalM2, 3)} m² • ${formatTrNumber(totalTon, 3)} ton`;

    // Tümünü Seç durumunu senkronize et
    if (fspSelectAll && fspTableBody) {
      const checkboxes = Array.from(fspTableBody.querySelectorAll(".js-fsp-check:not(:disabled)"));
      if (checkboxes.length === 0) {
        fspSelectAll.checked = false;
        fspSelectAll.indeterminate = false;
      } else {
        const checkedCount = checkboxes.filter((cb) => cb.checked).length;
        fspSelectAll.checked = checkedCount === checkboxes.length;
        fspSelectAll.indeterminate = checkedCount > 0 && checkedCount < checkboxes.length;
      }
    }
  }

  function renderModalRows(lots) {
    if (!fspTableBody) return;
    const alreadyInInvoice = getExistingLotIdsInTable();

    if (!lots || lots.length === 0) {
      fspTableBody.innerHTML =
        '<tr><td colspan="6" class="muted-cell" style="text-align:center; padding:1.25rem;">Seçili filtrelere uygun satılabilir stok lotu bulunamadı.</td></tr>';
      updateModalSelectionSummary();
      return;
    }

    const htmlParts = lots.map((lot) => {
      modalLotsById.set(lot.id, lot);
      const isAdded = alreadyInInvoice.has(lot.id);
      const isChecked = !isAdded && selectedIds.has(lot.id);
      const statusCls = lot.durum === "Stokta" ? "fiori-status--positive" : "fiori-status--info";
      const yuzeyPart = lot.yuzey_islemi ? ` (${escapeHtml(lot.yuzey_islemi)})` : "";
      const ebatPart = lot.ebat_ozet ? `<div class="primary-cell" style="font-weight:500;">${escapeHtml(lot.ebat_ozet)}</div>` : "";
      const addedBadge = isAdded
        ? '<span class="fiori-status fiori-status--neutral" style="margin-left:4px; font-size:0.68rem;">Faturada</span>'
        : "";

      return `
        <tr class="js-fsp-row ${isAdded ? "is-disabled-row" : ""}" data-lot-id="${lot.id}">
          <td style="text-align:center;">
            <input
              type="checkbox"
              class="js-fsp-check"
              value="${lot.id}"
              ${isChecked ? "checked" : ""}
              ${isAdded ? "disabled" : ""}
            >
          </td>
          <td style="white-space:nowrap;">
            <div class="code-cell">${escapeHtml(lot.lot_kodu)}${addedBadge}</div>
            ${lot.blok_no && lot.blok_no !== lot.lot_kodu ? `<div class="cell-sub">Blok: ${escapeHtml(lot.blok_no)}</div>` : ""}
          </td>
          <td>
            <div class="primary-cell">${escapeHtml(lot.kategori)} — ${escapeHtml(lot.cinsi)}${yuzeyPart}</div>
            ${lot.bundle_no ? `<div class="cell-sub">Bundle: ${escapeHtml(lot.bundle_no)}</div>` : ""}
          </td>
          <td>
            ${ebatPart}
            <div class="cell-sub">${escapeHtml(lot.depo_adi)}</div>
          </td>
          <td>
            <span class="fiori-status ${statusCls}">${escapeHtml(lot.durum)}</span>
          </td>
          <td class="num primary-cell" style="white-space:nowrap;">
            ${escapeHtml(lot.miktar_str)} ${escapeHtml(lot.birim_lbl)}
          </td>
        </tr>
      `;
    });

    fspTableBody.innerHTML = htmlParts.join("");
    updateModalSelectionSummary();
  }

  function rebuildSelectFromFacet(selectEl, options, selectedValue) {
    if (!selectEl) return;
    const list = Array.isArray(options) ? options : [];
    const totalCount = list.reduce((sum, item) => sum + Number(item.count || 0), 0);
    selectEl.innerHTML = "";

    const allOpt = document.createElement("option");
    allOpt.value = "";
    allOpt.textContent = totalCount > 0 ? `Tümü (${totalCount})` : "Tümü";
    selectEl.appendChild(allOpt);

    list.forEach((item) => {
      const opt = document.createElement("option");
      opt.value = String(item.value);
      opt.textContent = `${item.label} (${item.count})`;
      selectEl.appendChild(opt);
    });

    const targetVal = selectedValue ? String(selectedValue) : "";
    const exists = list.some((item) => String(item.value) === targetVal);
    selectEl.value = exists ? targetVal : "";
  }

  function applyFacetsFromResponse(data) {
    if (!data || !data.facets) return;
    const applied = data.applied_filters || {};
    rebuildSelectFromFacet(fKat, data.facets.kategoriler, applied.kategori || "");
    rebuildSelectFromFacet(fTas, data.facets.tas_cinsleri, applied.tas_cinsi_id || "");
    rebuildSelectFromFacet(fYuzey, data.facets.yuzey_islemleri, applied.yuzey_islemi_id || "");
    rebuildSelectFromFacet(fDepo, data.facets.depolar, applied.depo_id || "");
  }

  let modalFetchTimer = null;
  function fetchModalLots() {
    if (!fspTableBody) return;
    const params = new URLSearchParams();
    if (fKat && fKat.value) params.set("kategori", fKat.value);
    if (fTas && fTas.value) params.set("tas_cinsi_id", fTas.value);
    if (fYuzey && fYuzey.value) params.set("yuzey_islemi_id", fYuzey.value);
    if (fDepo && fDepo.value) params.set("depo_id", fDepo.value);
    if (fQ && fQ.value.trim()) params.set("q", fQ.value.trim());
    if (cariSelect && cariSelect.value) params.set("cari_id", cariSelect.value);
    if (siparisSelect && siparisSelect.value) params.set("siparis_id", siparisSelect.value);

    fspTableBody.innerHTML =
      '<tr><td colspan="6" class="muted-cell" style="text-align:center; padding:1rem;">Stok lotları yükleniyor...</td></tr>';

    fetch(`${stockApiUrl}?${params.toString()}`, { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : { lots: [] }))
      .then((data) => {
        applyFacetsFromResponse(data);
        renderModalRows(data.lots || []);
      })
      .catch(() => {
        fspTableBody.innerHTML =
          '<tr><td colspan="6" class="muted-cell" style="text-align:center; padding:1rem; color:var(--fiori-neg-text);">Stok listesi alınırken hata oluştu.</td></tr>';
      });
  }

  function openStockModal() {
    if (!modal) return;
    selectedIds.clear();
    if (fspCommonPrice) fspCommonPrice.value = "";
    modal.style.display = "flex";
    fetchModalLots();
    if (fQ) setTimeout(() => fQ.focus(), 40);
  }

  function closeStockModal() {
    if (modal) modal.style.display = "none";
  }

  if (btnOpenModal && modal) {
    btnOpenModal.addEventListener("click", openStockModal);
    document.querySelectorAll(".js-close-fsp-modal").forEach((btn) => {
      btn.addEventListener("click", closeStockModal);
    });
    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) closeStockModal();
    });

    [fKat, fTas, fYuzey, fDepo].forEach((sel) => {
      if (sel) sel.addEventListener("change", fetchModalLots);
    });

    if (fQ) {
      fQ.addEventListener("input", () => {
        if (modalFetchTimer) clearTimeout(modalFetchTimer);
        modalFetchTimer = setTimeout(fetchModalLots, 220);
      });
    }

    if (fspSelectAll) {
      fspSelectAll.addEventListener("change", () => {
        const checked = fspSelectAll.checked;
        fspTableBody.querySelectorAll(".js-fsp-check:not(:disabled)").forEach((cb) => {
          cb.checked = checked;
          const id = Number(cb.value);
          if (checked) selectedIds.add(id);
          else selectedIds.delete(id);
        });
        updateModalSelectionSummary();
      });
    }

    if (fspTableBody) {
      fspTableBody.addEventListener("change", (ev) => {
        const cb = ev.target.closest(".js-fsp-check");
        if (!cb) return;
        const id = Number(cb.value);
        if (cb.checked) selectedIds.add(id);
        else selectedIds.delete(id);
        updateModalSelectionSummary();
      });
    }

    if (fspApplyBtn) {
      fspApplyBtn.addEventListener("click", () => {
        if (selectedIds.size === 0) {
          closeStockModal();
          return;
        }
        const commonPriceRaw = (fspCommonPrice && fspCommonPrice.value ? fspCommonPrice.value : "").trim();
        const priceValue = commonPriceRaw || "0,00";
        const existingIds = getExistingLotIdsInTable();

        // Tek boş şablon satır varsa önce temizle
        const currentRows = Array.from(linesBody.querySelectorAll("tr"));
        if (currentRows.length === 1 && isRowBlank(currentRows[0])) {
          currentRows[0].remove();
        }

        selectedIds.forEach((id) => {
          if (existingIds.has(id)) return;
          const lot = modalLotsById.get(id);
          if (!lot) return;
          const tr = createLineRow({
            stok_lot_id: lot.id,
            stok_kodu: lot.lot_kodu,
            aciklama: lot.aciklama,
            miktar: lot.miktar_str,
            birim: lot.birim,
            birim_fiyat: priceValue,
          });
          linesBody.appendChild(tr);
          existingIds.add(id);
        });

        recalcTotals();
        closeStockModal();
      });
    }
  }

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") closeStockModal();
  });

  // --- Banka Hesabı Seçimi & Canlı Önizleme (seçili para birimi üstte) ---
  const bankaSelect = document.getElementById("banka_hesap_id");
  const bankaPreview = document.getElementById("faturaBankaPreview");
  const bankalarJsonEl = document.getElementById("faturaBankalarJson");
  if (bankaSelect && bankalarJsonEl) {
    let bankList = [];
    try {
      bankList = JSON.parse(bankalarJsonEl.textContent || "[]");
    } catch (_) {
      bankList = [];
    }
    const bankById = new Map(bankList.map((b) => [String(b.id), b]));

    const renderBankPreview = () => {
      if (!bankaPreview) return;
      const b = bankById.get(String(bankaSelect.value || ""));
      if (!b) {
        bankaPreview.style.display = "none";
        bankaPreview.innerHTML = "";
        return;
      }
      const subeParts = [b.sube_adi, b.sube_kodu ? `Kod: ${b.sube_kodu}` : ""].filter(Boolean).join(" / ");
      bankaPreview.innerHTML = `
        <strong style="color:var(--fiori-brand);">${escapeHtml(b.banka_adi || b.hesap_adi)} (${escapeHtml(b.para_birimi)})</strong>
        ${b.hesap_sahibi ? `<span><strong>Lehtar:</strong> ${escapeHtml(b.hesap_sahibi)}</span>` : ""}
        ${subeParts ? `<span><strong>Şube:</strong> ${escapeHtml(subeParts)}</span>` : ""}
        ${b.hesap_no ? `<span><strong>Hesap No:</strong> <code>${escapeHtml(b.hesap_no)}</code></span>` : ""}
        ${b.iban ? `<span><strong>IBAN:</strong> <code>${escapeHtml(b.iban)}</code></span>` : ""}
        ${b.swift_kodu ? `<span><strong>SWIFT / BIC:</strong> <code>${escapeHtml(b.swift_kodu)}</code></span>` : ""}
      `;
      bankaPreview.style.display = "flex";
    };

    const rebuildBankOptionsForCurrency = () => {
      const curPb = getActiveCurrency().toUpperCase();
      const prevVal = bankaSelect.value;
      const same = bankList.filter((b) => (b.para_birimi || "").toUpperCase() === curPb);
      const other = bankList.filter((b) => (b.para_birimi || "").toUpperCase() !== curPb);

      bankaSelect.innerHTML = "";
      const emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = "— Banka Hesabı Seçilmedi —";
      bankaSelect.appendChild(emptyOpt);

      const appendGroup = (label, items) => {
        if (!items.length) return;
        const og = document.createElement("optgroup");
        og.label = label;
        items.forEach((b) => {
          const o = document.createElement("option");
          o.value = String(b.id);
          const subeTxt = b.sube_adi ? ` (${b.sube_adi})` : "";
          const ibanTxt = b.iban ? ` — ${b.iban}` : "";
          o.textContent = `${b.para_birimi} • ${b.banka_adi || b.hesap_adi}${subeTxt}${ibanTxt}`;
          og.appendChild(o);
        });
        bankaSelect.appendChild(og);
      };

      appendGroup(`Uygun Döviz (${curPb})`, same);
      appendGroup("Diğer Döviz Hesapları", other);
      bankaSelect.value = prevVal;
      renderBankPreview();
    };

    bankaSelect.addEventListener("change", renderBankPreview);
    if (paraBirimiSelect) paraBirimiSelect.addEventListener("change", rebuildBankOptionsForCurrency);
    rebuildBankOptionsForCurrency();
  }

  // İlk yüklemede mevcut satır tutarlarını ve fatura toplamlarını hesapla
  recalcTotals();
})();
