/**
 * MermerERP — Faz 2 Sipariş & Proforma dinamik kalem, iki aşamalı tekil plaka & Bundle modalı,
 * plaka atandığında satır kilitleme (hidden mirror senkronizasyonlu), kategori bazlı lot filtresi,
 * BLOK kuralları, 5 satış rejimi ve TCMB kur otomasyonu.
 */
(function () {
  "use strict";

  const form = document.getElementById("siparisForm");
  if (!form) return;

  const container = document.getElementById("kalemRowsContainer");
  const template = document.getElementById("kalemRowTemplate");
  const btnAdd = document.getElementById("btnAddKalem");
  const cariSelect = document.getElementById("cari_id");
  const dateInput = document.getElementById("siparis_tarihi");
  const pbSelect = document.getElementById("para_birimi");
  const kurInput = document.getElementById("tcmb_kuru");
  const kurHint = document.getElementById("tcmbKurHint");
  const ekMasrafInput = document.getElementById("ek_masraf_tutari");

  // Vergi / Satış Rejimi elemanları
  const satisTuruSelect = document.getElementById("satis_turu");
  const kdvOraniWrap = document.getElementById("kdvOraniWrap");
  const kdvOraniSelect = document.getElementById("kdv_orani");
  const tevkifatOraniWrap = document.getElementById("tevkifatOraniWrap");
  const tevkifatOraniSelect = document.getElementById("tevkifat_orani");

  const previewAra = document.getElementById("previewAraToplam");
  const previewMatrah = document.getElementById("previewMatrah");
  const previewHesaplananKdv = document.getElementById("previewHesaplananKdv");
  const previewHesaplananKdvLabel = document.getElementById("previewHesaplananKdvLabel");
  const previewTecilWrap = document.getElementById("previewTecilWrap");
  const previewTecilKdv = document.getElementById("previewTecilKdv");
  const previewTevkifatWrap = document.getElementById("previewTevkifatWrap");
  const previewTevkifKdv = document.getElementById("previewTevkifKdv");
  const previewCariKdvWrap = document.getElementById("previewCariKdvWrap");
  const previewCariKdv = document.getElementById("previewCariKdv");
  const previewGenel = document.getElementById("previewGenelToplam");
  const previewCariBorc = document.getElementById("previewCariBorc");
  const previewTl = document.getElementById("previewTlKarsilik");
  const ihracKayitliNotice = document.getElementById("ihracKayitliNotice");
  const ihracatSection = document.getElementById("ihracatLojistikSection");
  const defaultKdvVal = form.dataset.defaultKdv || "20";

  // Plaka & Bundle Modalı
  const plakaPoolScript = document.getElementById("reservablePlakalarJson");
  const plakaPool = (() => {
    try {
      return plakaPoolScript ? JSON.parse(plakaPoolScript.textContent || "[]") : [];
    } catch (_) {
      return [];
    }
  })();
  const plakaById = new Map(plakaPool.map((p) => [Number(p.id), p]));

  const modalEl = document.getElementById("plakaBundleModal");
  const modalBody = document.getElementById("plakaModalTableBody");
  const modalFilterQuery = document.getElementById("modalFilterQuery");
  const modalFilterTas = document.getElementById("modalFilterTas");
  const modalFilterYuzey = document.getElementById("modalFilterYuzey");
  const modalFilterDepo = document.getElementById("modalFilterDepo");
  const modalBulkBundleNo = document.getElementById("modalBulkBundleNo");
  const btnApplyBulkBundle = document.getElementById("btnApplyBulkBundle");
  const btnSelectAllFiltered = document.getElementById("btnSelectAllFiltered");
  const btnClearModalSel = document.getElementById("btnClearModalSel");
  const modalSummary = document.getElementById("modalSelectionSummary");
  const btnCloseModal = document.getElementById("btnClosePlakaModal");
  const btnCancelModal = document.getElementById("btnCancelPlakaModal");
  const btnConfirmModal = document.getElementById("btnConfirmPlakaModal");

  // İki aşamalı modal durumu:
  // (a) modalTempChecked: geçici işaretlenen ve atama bekleyen plakalar
  // (b) modalAssignedMap: Bundle'a atanmış ve kilitlenmiş plakalar (lot_id -> bundle_no)
  let activeModalRow = null;
  let modalTempChecked = new Set();
  let modalAssignedMap = new Map();
  let userTouchedSatisTuru = false;

  const SLAB_LOCKABLE_SELECTORS = [
    '[name="item_tas_cinsi_id[]"]',
    '[name="item_yuzey_islemi_id[]"]',
    '[name="item_boy_cm[]"]',
    '[name="item_yukseklik_cm[]"]',
    '[name="item_kalinlik_genislik_cm[]"]',
    '[name="item_adet[]"]',
    '[name="item_birim[]"]',
    '[name="item_miktar[]"]',
  ];

  function parseTrNum(raw) {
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

  function round2(val) {
    return Math.round((val + Number.EPSILON) * 100) / 100;
  }

  function formatTr(val, decimals) {
    return val.toLocaleString("tr-TR", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function readRowPlakaSelections(row) {
    const inp = row.querySelector(".js-item-plaka-json");
    if (!inp || !inp.value.trim()) return [];
    try {
      const arr = JSON.parse(inp.value);
      return Array.isArray(arr) ? arr : [];
    } catch (_) {
      return [];
    }
  }

  /**
   * Stoktan plaka atandığında ilgili kalem satırı kontrollerini pasifleştirir
   * ve POST sırasında değerlerin kaybolmaması / indeks kaymaması için hidden mirror senkronize eder.
   */
  function syncRowLockMirrors(row) {
    row.querySelectorAll(".js-lock-mirror").forEach((mirror) => {
      const targetName = mirror.dataset.mirrorFor;
      const targetEl = targetName ? row.querySelector(`[data-lock-name="${targetName}"]`) : null;
      if (targetEl) {
        mirror.value = targetEl.value;
      }
    });
  }

  function setRowSlabLocked(row, locked) {
    // Önce eski mirror hidden input'larını temizle
    row.querySelectorAll(".js-lock-mirror").forEach((el) => el.remove());

    SLAB_LOCKABLE_SELECTORS.forEach((sel) => {
      const el = row.querySelector(sel) || row.querySelector(`[data-lock-name="${sel.slice(7, -2)}"]`);
      if (!el) return;
      const fieldName = el.getAttribute("name") || el.dataset.lockName;
      if (!fieldName) return;
      el.dataset.lockName = fieldName;

      if (locked) {
        el.disabled = true;
        el.classList.add("is-slab-locked");
        el.style.backgroundColor = "var(--fiori-canvas, #f5f6f7)";
        el.style.opacity = "0.82";
        const mirror = document.createElement("input");
        mirror.type = "hidden";
        mirror.className = "js-lock-mirror";
        mirror.name = fieldName;
        mirror.dataset.mirrorFor = fieldName;
        mirror.value = el.value;
        el.parentNode.insertBefore(mirror, el.nextSibling);
      } else {
        el.disabled = false;
        el.classList.remove("is-slab-locked");
        el.style.backgroundColor = "";
        el.style.opacity = "";
      }
    });
  }

  function refreshRowPlakaSummary(row) {
    const summaryEl = row.querySelector(".js-plaka-summary");
    const clearBtn = row.querySelector(".js-clear-plaka-selection");
    if (!summaryEl) return;

    const sels = readRowPlakaSelections(row);
    if (!sels.length) {
      summaryEl.textContent = "Henüz plaka seçilmedi";
      summaryEl.className = "fiori-status fiori-status--neutral js-plaka-summary";
      if (clearBtn) clearBtn.style.display = "none";
      setRowSlabLocked(row, false);
      return;
    }

    const bundles = new Set();
    let totalM2 = 0;
    let totalKg = 0;
    const userUnitKg = parseTrNum(row.querySelector('[name="item_birim_agirlik[]"]')?.value);
    sels.forEach((s) => {
      bundles.add(String(s.bundle_no || "1"));
      const p = plakaById.get(Number(s.lot_id));
      if (p) {
        const slabM2 = Number(p.alan_num || 0);
        totalM2 += slabM2;
        if (userUnitKg > 0) {
          totalKg += slabM2 * userUnitKg;
        } else {
          totalKg += Number(p.agirlik_kg_num || 0);
        }
      }
    });
    summaryEl.textContent = `${sels.length} Plaka • ${bundles.size} Bundle • ${formatTr(totalM2, 3)} m² • ${formatTr(totalKg, 0)} kg`;
    summaryEl.className = "fiori-status fiori-status--positive js-plaka-summary";
    if (clearBtn) clearBtn.style.display = "";
    setRowSlabLocked(row, true);
  }

  function syncBirimOptions(birimSel, allowedUnits, fallbackUnit) {
    if (!birimSel) return;
    const allowedSet = new Set(allowedUnits);
    Array.from(birimSel.options).forEach((opt) => {
      const ok = allowedSet.has(opt.value);
      opt.hidden = !ok;
      opt.disabled = !ok;
    });
    if (!allowedSet.has(birimSel.value)) {
      birimSel.value = fallbackUnit;
    }
  }

  function cacheLotDataset(row, opt) {
    if (!opt || !opt.value) {
      delete row.dataset.lotHacim;
      delete row.dataset.lotTonaj;
      delete row.dataset.lotAlan;
      return;
    }
    row.dataset.lotHacim = opt.dataset.hacim || "";
    row.dataset.lotTonaj = opt.dataset.tonaj || "";
    row.dataset.lotAlan = opt.dataset.alan || "";
  }

  function clearRowMeasurements(row) {
    [
      '[name="item_boy_cm[]"]',
      '[name="item_yukseklik_cm[]"]',
      '[name="item_kalinlik_genislik_cm[]"]',
      '[name="item_adet[]"]',
      '[name="item_kasa_adedi[]"]',
      '[name="item_kasa_ici_adet[]"]',
      '[name="item_miktar[]"]',
    ].forEach((sel) => {
      const el = row.querySelector(sel);
      if (el) el.value = "";
    });
  }

  function filterLotOptionsByCategory(row, clearOnMismatch) {
    const katSel = row.querySelector(".js-item-kategori");
    const lotSel = row.querySelector(".js-item-lot");
    if (!katSel || !lotSel) return;

    const selectedKat = (katSel.value || "").toUpperCase();
    let hadMismatch = false;

    Array.from(lotSel.options).forEach((opt) => {
      if (!opt.value) {
        opt.hidden = false;
        opt.disabled = false;
        return;
      }
      const optKat = (opt.dataset.kategori || "").toUpperCase();
      const matches = optKat === selectedKat;
      opt.hidden = !matches;
      opt.disabled = !matches;
      if (opt.selected && !matches) {
        hadMismatch = true;
      }
    });

    if (hadMismatch) {
      lotSel.value = "";
      cacheLotDataset(row, null);
      if (clearOnMismatch) {
        clearRowMeasurements(row);
      }
    }
  }

  function updateRowLayout(row, clearLotOnMismatch) {
    const katSel = row.querySelector(".js-item-kategori");
    const birimSel = row.querySelector(".js-item-birim");
    const kalLabel = row.querySelector(".js-kalinlik-label");
    const yuzeyWrap = row.querySelector(".js-field-yuzey");
    const yuzeySel = row.querySelector('[name="item_yuzey_islemi_id[]"]');
    const adetWrap = row.querySelector(".js-field-adet");
    const kasaWrap = row.querySelector(".js-field-kasa");
    const kasaIciWrap = row.querySelector(".js-field-kasa-ici");
    const singleLotWrap = row.querySelector(".js-single-lot-wrap");
    const plakaPickerWrap = row.querySelector(".js-plaka-picker-wrap");
    const plakaJsonInput = row.querySelector(".js-item-plaka-json");
    const lotSel = row.querySelector(".js-item-lot");
    if (!katSel) return;

    const kat = katSel.value;
    if (kat === "BLOK") {
      setRowSlabLocked(row, false);
      if (kalLabel) kalLabel.textContent = "Genişlik (cm)";
      if (yuzeyWrap) yuzeyWrap.style.display = "none";
      if (yuzeySel) yuzeySel.value = "";
      if (adetWrap) adetWrap.style.display = "none";
      if (kasaWrap) kasaWrap.style.display = "none";
      if (kasaIciWrap) kasaIciWrap.style.display = "none";
      if (singleLotWrap) singleLotWrap.style.display = "";
      if (plakaPickerWrap) plakaPickerWrap.style.display = "none";
      if (plakaJsonInput && clearLotOnMismatch) {
        plakaJsonInput.value = "";
        refreshRowPlakaSummary(row);
      }
      syncBirimOptions(birimSel, ["M3", "TON"], "M3");
    } else if (kat === "EBATLI") {
      setRowSlabLocked(row, false);
      if (kalLabel) kalLabel.textContent = "Kalınlık (cm)";
      if (yuzeyWrap) yuzeyWrap.style.display = "";
      if (adetWrap) adetWrap.style.display = "none";
      if (kasaWrap) kasaWrap.style.display = "";
      if (kasaIciWrap) kasaIciWrap.style.display = "";
      if (singleLotWrap) singleLotWrap.style.display = "";
      if (plakaPickerWrap) plakaPickerWrap.style.display = "none";
      if (plakaJsonInput && clearLotOnMismatch) {
        plakaJsonInput.value = "";
        refreshRowPlakaSummary(row);
      }
      syncBirimOptions(birimSel, ["M2", "ADET"], "M2");
    } else {
      // PLAKA -> Çoklu tekil plaka & Bundle seçimi aktif
      if (kalLabel) kalLabel.textContent = "Kalınlık (cm)";
      if (yuzeyWrap) yuzeyWrap.style.display = "";
      if (adetWrap) adetWrap.style.display = "";
      if (kasaWrap) kasaWrap.style.display = "none";
      if (kasaIciWrap) kasaIciWrap.style.display = "none";
      if (singleLotWrap) singleLotWrap.style.display = "none";
      if (plakaPickerWrap) plakaPickerWrap.style.display = "";
      if (lotSel && clearLotOnMismatch) lotSel.value = "";
      syncBirimOptions(birimSel, ["M2"], "M2");
      refreshRowPlakaSummary(row);
    }

    filterLotOptionsByCategory(row, Boolean(clearLotOnMismatch));
  }

  function applyBlokUnitMiktar(row) {
    const kat = row.querySelector(".js-item-kategori")?.value || "PLAKA";
    if (kat !== "BLOK") return;
    const birim = row.querySelector(".js-item-birim")?.value || "M3";
    const miktarEl = row.querySelector(".js-item-miktar");
    const birimAgirlikEl = row.querySelector('[name="item_birim_agirlik[]"]');

    if (birim === "TON") {
      if (miktarEl && row.dataset.lotTonaj) {
        miktarEl.value = row.dataset.lotTonaj;
      }
      if (birimAgirlikEl && (!birimAgirlikEl.value.trim() || birimAgirlikEl.dataset.autoTon === "1")) {
        birimAgirlikEl.value = "1.000,00";
        birimAgirlikEl.dataset.autoTon = "1";
      }
    } else if (birim === "M3") {
      if (birimAgirlikEl && birimAgirlikEl.dataset.autoTon === "1") {
        birimAgirlikEl.value = "";
        delete birimAgirlikEl.dataset.autoTon;
      }
      if (miktarEl) {
        if (row.dataset.lotHacim) {
          miktarEl.value = row.dataset.lotHacim;
        } else {
          const boy = parseTrNum(row.querySelector('[name="item_boy_cm[]"]')?.value);
          const yuk = parseTrNum(row.querySelector('[name="item_yukseklik_cm[]"]')?.value);
          const gen = parseTrNum(row.querySelector('[name="item_kalinlik_genislik_cm[]"]')?.value);
          if (boy > 0 && yuk > 0 && gen > 0) {
            miktarEl.value = formatTr((boy * yuk * gen) / 1000000, 3);
          }
        }
      }
    }
  }

  function applyLotSelection(row, lotSel) {
    const opt = lotSel.options[lotSel.selectedIndex];
    if (!opt || !opt.value) {
      cacheLotDataset(row, null);
      recalcAll(null);
      return;
    }

    cacheLotDataset(row, opt);
    const d = opt.dataset;
    const kat = (d.kategori || "BLOK").toUpperCase();

    const katSel = row.querySelector(".js-item-kategori");
    const tasSel = row.querySelector('[name="item_tas_cinsi_id[]"]');
    const yuzeySel = row.querySelector('[name="item_yuzey_islemi_id[]"]');
    const boyEl = row.querySelector('[name="item_boy_cm[]"]');
    const yukEl = row.querySelector('[name="item_yukseklik_cm[]"]');
    const genEl = row.querySelector('[name="item_kalinlik_genislik_cm[]"]');
    const adetEl = row.querySelector('[name="item_adet[]"]');
    const kasaEl = row.querySelector('[name="item_kasa_adedi[]"]');
    const kasaIciEl = row.querySelector('[name="item_kasa_ici_adet[]"]');
    const birimSel = row.querySelector(".js-item-birim");
    const miktarEl = row.querySelector(".js-item-miktar");
    const birimAgirlikEl = row.querySelector('[name="item_birim_agirlik[]"]');

    if (katSel && ["BLOK", "PLAKA", "EBATLI"].includes(kat)) {
      katSel.value = kat;
    }
    updateRowLayout(row, false);

    if (tasSel && d.tasCinsiId) tasSel.value = d.tasCinsiId;
    if (yuzeySel) yuzeySel.value = kat === "BLOK" ? "" : (d.yuzeyIslemiId || "");
    if (boyEl) boyEl.value = d.boy || "";
    if (yukEl) yukEl.value = d.yukseklik || "";
    if (genEl) genEl.value = d.genislik || "";
    if (adetEl) adetEl.value = kat === "PLAKA" ? (d.adet || "") : "";
    if (kasaEl) kasaEl.value = kat === "EBATLI" ? (d.kasaAdedi || "") : "";
    if (kasaIciEl) kasaIciEl.value = kat === "EBATLI" ? (d.kasaIciAdet || "") : "";
    if (birimSel) {
      birimSel.value = kat === "BLOK" ? (d.birim === "TON" ? "TON" : "M3") : "M2";
    }

    if (birimAgirlikEl) {
      delete birimAgirlikEl.dataset.autoTon;
      if (kat === "BLOK") {
        const chosenUnit = birimSel ? birimSel.value : "M3";
        if (chosenUnit === "TON") {
          birimAgirlikEl.value = "1.000,00";
          birimAgirlikEl.dataset.autoTon = "1";
        } else if (d.birimAgirlik) {
          const tonPerM3 = parseTrNum(d.birimAgirlik);
          if (tonPerM3 > 0) birimAgirlikEl.value = formatTr(tonPerM3 * 1000, 2);
        }
      } else if (d.birimAgirlik && d.genislik) {
        const tonPerM3 = parseTrNum(d.birimAgirlik);
        const kalCm = parseTrNum(d.genislik);
        if (tonPerM3 > 0 && kalCm > 0) {
          birimAgirlikEl.value = formatTr(tonPerM3 * kalCm * 10, 2);
        }
      }
    }

    if (miktarEl) {
      if (kat === "BLOK") {
        const chosenUnit = birimSel ? birimSel.value : "M3";
        miktarEl.value = chosenUnit === "TON" ? (d.tonaj || "") : (d.hacim || "");
        applyBlokUnitMiktar(row);
      } else if (d.alan) {
        miktarEl.value = d.alan;
      } else {
        miktarEl.value = "";
      }
    }

    recalcAll(miktarEl);
  }

  // --- İki Aşamalı Çoklu Bundle Modal Kontrolcüsü ---

  function getUsedLotIdsByOtherRows(excludeRow) {
    const used = new Set();
    container.querySelectorAll("[data-kalem-row]").forEach((r) => {
      if (r === excludeRow) return;
      readRowPlakaSelections(r).forEach((s) => used.add(Number(s.lot_id)));
    });
    return used;
  }

  function computeNextBundleNumber(assignedMap) {
    let maxNum = 0;
    assignedMap.forEach((bno) => {
      const n = Number(bno);
      if (Number.isInteger(n) && n > maxNum) {
        maxNum = n;
      }
    });
    return String(maxNum + 1);
  }

  function updateModalSummary() {
    if (!modalSummary) return;
    let totalM2 = 0;
    let totalKg = 0;
    const bundles = new Set();
    modalAssignedMap.forEach((bno, lid) => {
      bundles.add(bno || "1");
      const p = plakaById.get(Number(lid));
      if (p) {
        totalM2 += Number(p.alan_num || 0);
        totalKg += Number(p.agirlik_kg_num || 0);
      }
    });

    const assignedText = `Atanan: ${modalAssignedMap.size} Plaka • ${bundles.size} Bundle • ${formatTr(totalM2, 3)} m² • ${formatTr(totalKg, 0)} kg`;
    if (modalTempChecked.size > 0) {
      modalSummary.textContent = `${assignedText}  |  İşaretli (Atama Bekleyen): ${modalTempChecked.size} Plaka`;
    } else {
      modalSummary.textContent = assignedText;
    }
  }

  function getTasFacetKey(p) {
    const tid = p.tas_cinsi_id != null && String(p.tas_cinsi_id).trim() !== "" ? String(p.tas_cinsi_id).trim() : "";
    const lbl = String(p.cinsi || "").trim();
    if (!tid && !lbl) return "";
    return tid || `NAME:${lbl}`;
  }

  function getYuzeyFacetKey(p) {
    const lbl = String(p.yuzey_islemi || "").trim();
    if (!lbl) return "";
    const yid = p.yuzey_islemi_id != null && String(p.yuzey_islemi_id).trim() !== "" ? String(p.yuzey_islemi_id).trim() : "";
    return yid || `NAME:${lbl}`;
  }

  function getDepoFacetKey(p) {
    const did = p.depo_id != null && String(p.depo_id).trim() !== "" ? String(p.depo_id).trim() : "";
    const lbl = String(p.depo_adi || "").trim();
    if (!did && (!lbl || lbl === "-")) return "";
    return did || `NAME:${lbl}`;
  }

  function rebuildModalFacetSelect(selectEl, countMap, poolTotal) {
    if (!selectEl) return "";
    const prevVal = String(selectEl.value || "").trim();
    const entries = Array.from(countMap.entries())
      .map(([value, info]) => ({ value, label: info.label, count: info.count }))
      .sort((a, b) => a.label.localeCompare(b.label, "tr"));

    selectEl.innerHTML = "";
    const allOpt = document.createElement("option");
    allOpt.value = "";
    allOpt.textContent = poolTotal > 0 ? `Tümü (${poolTotal})` : "Tümü";
    selectEl.appendChild(allOpt);

    const validValues = new Set();
    entries.forEach((opt) => {
      validValues.add(opt.value);
      const o = document.createElement("option");
      o.value = opt.value;
      o.textContent = `${opt.label} (${opt.count})`;
      selectEl.appendChild(o);
    });

    const effVal = prevVal && validValues.has(prevVal) ? prevVal : "";
    selectEl.value = effVal;
    return effVal;
  }

  function syncModalCascadeFilters() {
    // 1) Taş Cinsi (tüm satılabilir plakalardan)
    const tasCounts = new Map();
    plakaPool.forEach((p) => {
      const k = getTasFacetKey(p);
      if (!k) return;
      const cur = tasCounts.get(k) || { label: String(p.cinsi || k).trim(), count: 0 };
      cur.count += 1;
      tasCounts.set(k, cur);
    });
    const effTas = rebuildModalFacetSelect(modalFilterTas, tasCounts, plakaPool.length);

    const poolTas = effTas ? plakaPool.filter((p) => getTasFacetKey(p) === effTas) : plakaPool;

    // 2) Yüzey İşlemi (Taş Cinsi ile daraltılmış havuzdan)
    const yuzeyCounts = new Map();
    poolTas.forEach((p) => {
      const k = getYuzeyFacetKey(p);
      if (!k) return;
      const cur = yuzeyCounts.get(k) || { label: String(p.yuzey_islemi || k).trim(), count: 0 };
      cur.count += 1;
      yuzeyCounts.set(k, cur);
    });
    const effYuzey = rebuildModalFacetSelect(modalFilterYuzey, yuzeyCounts, poolTas.length);

    const poolYuzey = effYuzey ? poolTas.filter((p) => getYuzeyFacetKey(p) === effYuzey) : poolTas;

    // 3) Depo (Taş Cinsi + Yüzey İşlemi ile daraltılmış havuzdan)
    const depoCounts = new Map();
    poolYuzey.forEach((p) => {
      const k = getDepoFacetKey(p);
      if (!k) return;
      const cur = depoCounts.get(k) || { label: String(p.depo_adi || k).trim(), count: 0 };
      cur.count += 1;
      depoCounts.set(k, cur);
    });
    const effDepo = rebuildModalFacetSelect(modalFilterDepo, depoCounts, poolYuzey.length);

    return { effTas, effYuzey, effDepo };
  }

  function renderModalRows() {
    if (!modalBody) return;
    const q = (modalFilterQuery?.value || "").trim().toLocaleUpperCase("tr-TR");
    const tasId = (modalFilterTas?.value || "").trim();
    const yuzeyId = (modalFilterYuzey?.value || "").trim();
    const depoId = (modalFilterDepo?.value || "").trim();
    const usedElsewhere = getUsedLotIdsByOtherRows(activeModalRow);

    const filtered = plakaPool.filter((p) => {
      if (tasId && getTasFacetKey(p) !== tasId) return false;
      if (yuzeyId && getYuzeyFacetKey(p) !== yuzeyId) return false;
      if (depoId && getDepoFacetKey(p) !== depoId) return false;
      if (q) {
        const hay = `${p.display_code || ""} ${p.lot_no} ${p.blok_no} ${p.cinsi} ${p.yuzey_islemi} ${p.depo_adi || ""}`.toLocaleUpperCase("tr-TR");
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      modalBody.innerHTML = '<tr><td colspan="10" style="text-align:center; padding:1.5rem; color:var(--fiori-text-muted);">Filtreye uygun tekil plaka bulunamadı.</td></tr>';
      updateModalSummary();
      return;
    }

    const html = filtered
      .map((p) => {
        const lid = Number(p.id);
        const lockedElsewhere = usedElsewhere.has(lid);
        const assignedBundle = modalAssignedMap.get(lid);
        const isAssigned = Boolean(assignedBundle);
        const isTempChecked = !isAssigned && !lockedElsewhere && modalTempChecked.has(lid);
        const dims = `${p.boy_str || "-"} × ${p.yukseklik_str || "-"} × ${p.genislik_str || "-"}`;

        let rowStyle = "";
        if (isAssigned) {
          rowStyle = 'style="background:#f3faec; opacity:0.86;"';
        } else if (lockedElsewhere) {
          rowStyle = 'style="opacity:0.55;"';
        }

        let bundleCellHtml = '<span class="muted-cell">-</span>';
        if (isAssigned) {
          bundleCellHtml = `
            <div style="display:inline-flex; align-items:center; gap:0.35rem;">
              <span class="fiori-status fiori-status--positive" style="font-weight:700;">&#10003; B${assignedBundle}</span>
              <button
                type="button"
                class="fiori-btn fiori-btn--sm js-modal-unassign-btn"
                data-lot-id="${lid}"
                title="Bu plakayı bundle atamasından çıkar"
                style="height:24px; padding:0 0.45rem; font-size:0.74rem;"
              >Çıkar &times;</button>
            </div>
          `;
        } else if (lockedElsewhere) {
          bundleCellHtml = '<span class="fiori-status fiori-status--neutral">Başka Satırda</span>';
        }

        return `
          <tr data-modal-lot-id="${lid}" ${rowStyle}>
            <td>
              <input
                type="checkbox"
                class="js-modal-plaka-cb"
                data-lot-id="${lid}"
                ${isTempChecked ? "checked" : ""}
                ${isAssigned || lockedElsewhere ? "disabled" : ""}
              >
            </td>
            <td class="code-cell">${p.display_code || p.lot_no}</td>
            <td>${p.blok_no || "-"}</td>
            <td class="primary-cell">${p.cinsi || "-"}</td>
            <td>${p.yuzey_islemi || "-"}</td>
            <td class="muted-cell">${dims}</td>
            <td class="num">${p.alan_str || "0,000"}</td>
            <td class="num">${p.agirlik_kg_str || "0,00"}</td>
            <td>
              ${lockedElsewhere ? '<span class="fiori-status fiori-status--neutral">Başka Satırda</span>' : (isAssigned ? '<span class="fiori-status fiori-status--positive">Atandı</span>' : `<span class="fiori-status ${p.durum === "Stokta" ? "fiori-status--positive" : "fiori-status--info"}">${p.durum}</span>`)}
            </td>
            <td>${bundleCellHtml}</td>
          </tr>
        `;
      })
      .join("");
    modalBody.innerHTML = html;

    modalBody.querySelectorAll(".js-modal-plaka-cb").forEach((cb) => {
      cb.addEventListener("change", () => {
        const lid = Number(cb.dataset.lotId);
        if (cb.checked) {
          modalTempChecked.add(lid);
        } else {
          modalTempChecked.delete(lid);
        }
        updateModalSummary();
      });
    });

    modalBody.querySelectorAll(".js-modal-unassign-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lid = Number(btn.dataset.lotId);
        modalAssignedMap.delete(lid);
        modalTempChecked.delete(lid);
        renderModalRows();
      });
    });

    updateModalSummary();
  }

  function openPlakaModal(row) {
    if (!modalEl) return;
    activeModalRow = row;
    modalTempChecked = new Set();
    modalAssignedMap = new Map();
    readRowPlakaSelections(row).forEach((s) => {
      modalAssignedMap.set(Number(s.lot_id), String(s.bundle_no || "1"));
    });
    if (modalBulkBundleNo) {
      modalBulkBundleNo.value = computeNextBundleNumber(modalAssignedMap);
    }
    const rowTas = row.querySelector('[name="item_tas_cinsi_id[]"]')?.value || "";
    const rowYuzey = row.querySelector('[name="item_yuzey_islemi_id[]"]')?.value || "";
    if (modalFilterQuery) modalFilterQuery.value = "";
    if (modalFilterTas) modalFilterTas.value = "";
    if (modalFilterYuzey) modalFilterYuzey.value = "";
    if (modalFilterDepo) modalFilterDepo.value = "";
    syncModalCascadeFilters();
    if (modalFilterTas && rowTas) {
      modalFilterTas.value = rowTas;
      syncModalCascadeFilters();
    }
    if (modalFilterYuzey && rowYuzey) {
      modalFilterYuzey.value = rowYuzey;
      syncModalCascadeFilters();
    }
    renderModalRows();
    modalEl.style.display = "flex";
  }

  function closePlakaModal() {
    if (!modalEl) return;
    modalEl.style.display = "none";
    activeModalRow = null;
  }

  function onModalCascadeChange() {
    syncModalCascadeFilters();
    renderModalRows();
  }

  if (btnCloseModal) btnCloseModal.addEventListener("click", closePlakaModal);
  if (btnCancelModal) btnCancelModal.addEventListener("click", closePlakaModal);
  if (modalFilterQuery) modalFilterQuery.addEventListener("input", renderModalRows);
  if (modalFilterTas) modalFilterTas.addEventListener("change", onModalCascadeChange);
  if (modalFilterYuzey) modalFilterYuzey.addEventListener("change", onModalCascadeChange);
  if (modalFilterDepo) modalFilterDepo.addEventListener("change", onModalCascadeChange);

  // Seçilenlere Ata -> geçici işaretli plakaları o Bundle'a kilitle ve Bundle No'yu otomatik +1 artır
  if (btnApplyBulkBundle) {
    btnApplyBulkBundle.addEventListener("click", () => {
      if (modalTempChecked.size === 0) return;
      const bNo = (modalBulkBundleNo?.value || "1").trim().toUpperCase() || "1";
      modalTempChecked.forEach((lid) => {
        modalAssignedMap.set(lid, bNo);
      });
      modalTempChecked.clear();

      if (modalBulkBundleNo) {
        if (/^\d+$/.test(bNo)) {
          modalBulkBundleNo.value = String(Number(bNo) + 1);
        } else {
          modalBulkBundleNo.value = computeNextBundleNumber(modalAssignedMap);
        }
      }
      renderModalRows();
    });
  }

  // Yalnızca boştaki (henüz atanmamış ve kilitli olmayan) filtrelenmiş satırları geçici seç
  if (btnSelectAllFiltered) {
    btnSelectAllFiltered.addEventListener("click", () => {
      modalBody?.querySelectorAll(".js-modal-plaka-cb:not(:disabled)").forEach((cb) => {
        const lid = Number(cb.dataset.lotId);
        modalTempChecked.add(lid);
      });
      renderModalRows();
    });
  }

  if (btnClearModalSel) {
    btnClearModalSel.addEventListener("click", () => {
      modalTempChecked.clear();
      modalAssignedMap.clear();
      if (modalBulkBundleNo) modalBulkBundleNo.value = "1";
      renderModalRows();
    });
  }

  // Uygula -> modalda atanmış tüm B1, B2, B3... plakalarını tek seferde kaleme uygula ve alanları kilitle
  if (btnConfirmModal) {
    btnConfirmModal.addEventListener("click", () => {
      if (!activeModalRow) return;
      const row = activeModalRow;
      const payload = [];
      let firstPlaka = null;
      let totalM2 = 0;
      let totalStoredKg = 0;

      modalAssignedMap.forEach((bno, lid) => {
        payload.push({ lot_id: lid, bundle_no: bno || "1" });
        const p = plakaById.get(lid);
        if (p) {
          if (!firstPlaka) firstPlaka = p;
          totalM2 += Number(p.alan_num || 0);
          totalStoredKg += Number(p.agirlik_kg_num || 0);
        }
      });

      const jsonInp = row.querySelector(".js-item-plaka-json");
      if (jsonInp) jsonInp.value = payload.length ? JSON.stringify(payload) : "";

      // Değerleri güncelleyebilmek için önce kilidi geçici aç, doldur, sonra refreshRowPlakaSummary ile kilitle
      setRowSlabLocked(row, false);

      if (firstPlaka && payload.length) {
        const tasSel = row.querySelector('[name="item_tas_cinsi_id[]"]');
        const yuzeySel = row.querySelector('[name="item_yuzey_islemi_id[]"]');
        const boyEl = row.querySelector('[name="item_boy_cm[]"]');
        const yukEl = row.querySelector('[name="item_yukseklik_cm[]"]');
        const kalEl = row.querySelector('[name="item_kalinlik_genislik_cm[]"]');
        const adetEl = row.querySelector('[name="item_adet[]"]');
        const birimSel = row.querySelector('[name="item_birim[]"]');
        const miktarEl = row.querySelector(".js-item-miktar");
        const birimAgirlikEl = row.querySelector('[name="item_birim_agirlik[]"]');

        if (tasSel && firstPlaka.tas_cinsi_id) tasSel.value = firstPlaka.tas_cinsi_id;
        if (yuzeySel && firstPlaka.yuzey_islemi_id) yuzeySel.value = firstPlaka.yuzey_islemi_id;
        if (boyEl) boyEl.value = payload.length === 1 ? (firstPlaka.boy_str || "") : "";
        if (yukEl) yukEl.value = payload.length === 1 ? (firstPlaka.yukseklik_str || "") : "";
        if (kalEl && firstPlaka.genislik_str) kalEl.value = firstPlaka.genislik_str;
        if (adetEl) adetEl.value = String(payload.length);
        if (birimSel) birimSel.value = "M2";
        if (miktarEl) miktarEl.value = formatTr(totalM2, 3);
        // Birim Ağırlık (kg/m²) kontrolü her zaman AKTİF kalır; seçilen plakaların toplam_kg / toplam_m2 oranı otomatik önerilir
        if (birimAgirlikEl && totalM2 > 0 && totalStoredKg > 0) {
          birimAgirlikEl.value = formatTr(totalStoredKg / totalM2, 2);
          delete birimAgirlikEl.dataset.autoTon;
        }

        refreshRowPlakaSummary(row);
        recalcAll(miktarEl);
      } else {
        clearRowMeasurements(row);
        refreshRowPlakaSummary(row);
        recalcAll(null);
      }
      closePlakaModal();
    });
  }

  function recalcRow(row, sourceEl) {
    const kat = row.querySelector(".js-item-kategori")?.value || "PLAKA";
    const birim = row.querySelector(".js-item-birim")?.value || "M2";
    const boy = parseTrNum(row.querySelector('[name="item_boy_cm[]"]')?.value);
    const yuk = parseTrNum(row.querySelector('[name="item_yukseklik_cm[]"]')?.value);
    const kal = parseTrNum(row.querySelector('[name="item_kalinlik_genislik_cm[]"]')?.value);
    const adet = Math.max(0, Math.floor(parseTrNum(row.querySelector('[name="item_adet[]"]')?.value)));
    const kasa = Math.max(0, Math.floor(parseTrNum(row.querySelector('[name="item_kasa_adedi[]"]')?.value)));
    const kasaIci = Math.max(0, Math.floor(parseTrNum(row.querySelector('[name="item_kasa_ici_adet[]"]')?.value)));

    const miktarEl = row.querySelector(".js-item-miktar");
    const birimAgirlikEl = row.querySelector('[name="item_birim_agirlik[]"]');
    const agirlikPreviewEl = row.querySelector(".js-item-agirlik");
    const fiyatEl = row.querySelector(".js-item-fiyat");
    const toplamEl = row.querySelector(".js-item-toplam");

    let miktar = parseTrNum(miktarEl?.value);
    const hasMultiPlaka = kat === "PLAKA" && readRowPlakaSelections(row).length > 0;
    const isManualMiktar = sourceEl === miktarEl || hasMultiPlaka;

    if (!isManualMiktar) {
      if (kat === "PLAKA" && boy > 0 && yuk > 0 && adet > 0) {
        miktar = (boy * yuk * adet) / 10000;
        if (miktarEl) miktarEl.value = formatTr(miktar, 3);
      } else if (kat === "EBATLI" && birim === "ADET" && kasa > 0 && kasaIci > 0) {
        miktar = kasa * kasaIci;
        if (miktarEl) miktarEl.value = formatTr(miktar, 3);
      } else if (kat === "EBATLI" && birim === "M2" && boy > 0 && yuk > 0 && kasa > 0 && kasaIci > 0) {
        miktar = (boy * yuk * kasaIci * kasa) / 10000;
        if (miktarEl) miktarEl.value = formatTr(miktar, 3);
      } else if (kat === "BLOK" && birim === "M3" && boy > 0 && yuk > 0 && kal > 0) {
        miktar = (boy * yuk * kal) / 1000000;
        if (miktarEl) miktarEl.value = formatTr(miktar, 3);
      }
    }

    // Evrensel ağırlık önizlemesi: Toplam Ağırlık (kg) = Miktar × Birim Ağırlık (kg)
    const unitKg = parseTrNum(birimAgirlikEl?.value);
    const toplamAgirlikKg = round2(miktar * unitKg);
    if (agirlikPreviewEl) {
      agirlikPreviewEl.value = toplamAgirlikKg > 0 ? `${formatTr(toplamAgirlikKg, 2)} kg` : "";
    }

    const fiyat = parseTrNum(fiyatEl?.value);
    const satirToplam = round2(miktar * fiyat);
    if (toplamEl) {
      toplamEl.value = satirToplam > 0 ? formatTr(satirToplam, 2) : "";
    }
    return satirToplam;
  }

  function updateTaxControlsVisibility() {
    const st = satisTuruSelect?.value || "IHRACAT";
    const needsKdv = st === "YURT_ICI_KDVLI" || st === "IHRAC_KAYITLI" || st === "TEVKIFATLI";
    const isTevkifat = st === "TEVKIFATLI";
    const isIhracKayitli = st === "IHRAC_KAYITLI";
    const isExportFlow = st === "IHRACAT" || st === "IHRAC_KAYITLI";

    if (kdvOraniWrap) kdvOraniWrap.style.display = needsKdv ? "" : "none";
    if (!needsKdv && kdvOraniSelect) {
      kdvOraniSelect.value = "0";
    }
    if (tevkifatOraniWrap) tevkifatOraniWrap.style.display = isTevkifat ? "" : "none";
    if (previewTecilWrap) previewTecilWrap.style.display = isIhracKayitli ? "" : "none";
    if (previewTevkifatWrap) previewTevkifatWrap.style.display = isTevkifat ? "" : "none";
    if (previewCariKdvWrap) previewCariKdvWrap.style.display = isTevkifat ? "" : "none";
    if (ihracKayitliNotice) ihracKayitliNotice.style.display = isIhracKayitli ? "" : "none";
    if (ihracatSection) ihracatSection.style.display = isExportFlow ? "" : "none";
  }

  function recalcAll(sourceEl) {
    const rows = container.querySelectorAll("[data-kalem-row]");
    let araToplam = 0;
    rows.forEach((row, idx) => {
      const title = row.querySelector(".kalem-row-title");
      if (title) title.textContent = `Kalem #${idx + 1}`;
      araToplam += recalcRow(row, sourceEl);
    });
    araToplam = round2(araToplam);
    const ekMasraf = round2(parseTrNum(ekMasrafInput?.value));
    const matrah = round2(araToplam + ekMasraf);

    const st = satisTuruSelect?.value || "IHRACAT";
    const kdvPct =
      st === "IHRACAT" || st === "KDV_MUAF" ? 0 : parseTrNum(kdvOraniSelect?.value);
    const hesaplananKdv = round2((matrah * kdvPct) / 100);

    let tevkifKdv = 0;
    let cariyeKdv = 0;
    let genelToplam = matrah;
    let cariBorc = matrah;

    if (st === "YURT_ICI_KDVLI") {
      cariyeKdv = hesaplananKdv;
      genelToplam = round2(matrah + hesaplananKdv);
      cariBorc = genelToplam;
    } else if (st === "IHRAC_KAYITLI") {
      cariyeKdv = 0;
      genelToplam = round2(matrah + hesaplananKdv);
      cariBorc = matrah;
    } else if (st === "TEVKIFATLI") {
      const tevStr = tevkifatOraniSelect?.value || "7/10";
      const parts = tevStr.split("/");
      const num = Number(parts[0] || 0);
      const den = Number(parts[1] || 10);
      tevkifKdv = den > 0 ? round2((hesaplananKdv * num) / den) : 0;
      cariyeKdv = round2(hesaplananKdv - tevkifKdv);
      genelToplam = round2(matrah + cariyeKdv);
      cariBorc = genelToplam;
    }

    const pb = pbSelect?.value || "USD";
    const kur = pb === "TRY" ? 1 : parseTrNum(kurInput?.value);
    const tlKarsilik = round2(cariBorc * (kur > 0 ? kur : 1));

    if (previewAra) previewAra.value = `${formatTr(araToplam, 2)} ${pb}`;
    if (previewMatrah) previewMatrah.value = `${formatTr(matrah, 2)} ${pb}`;
    if (previewHesaplananKdvLabel) {
      previewHesaplananKdvLabel.textContent = `Hesaplanan KDV (%${kdvPct})`;
    }
    if (previewHesaplananKdv) previewHesaplananKdv.value = `${formatTr(hesaplananKdv, 2)} ${pb}`;
    if (previewTecilKdv) previewTecilKdv.value = `${formatTr(hesaplananKdv, 2)} ${pb}`;
    if (previewTevkifKdv) previewTevkifKdv.value = `${formatTr(tevkifKdv, 2)} ${pb}`;
    if (previewCariKdv) previewCariKdv.value = `${formatTr(cariyeKdv, 2)} ${pb}`;
    if (previewGenel) previewGenel.value = `${formatTr(genelToplam, 2)} ${pb}`;
    if (previewCariBorc) previewCariBorc.value = `${formatTr(cariBorc, 2)} ${pb}`;
    if (previewTl) previewTl.textContent = `TL Karşılığı (Cari Borç): ${formatTr(tlKarsilik, 2)} TRY`;
  }

  function suggestSatisTuruFromCustomer() {
    if (!cariSelect || !satisTuruSelect || userTouchedSatisTuru) return;
    const opt = cariSelect.options[cariSelect.selectedIndex];
    if (!opt || !opt.value) return;
    const ulke = (opt.dataset.ulke || "").trim().toLocaleUpperCase("tr-TR");
    const isDomestic = !ulke || ["TÜRKİYE", "TURKIYE", "TR", "TURKEY"].includes(ulke);
    if (isDomestic) {
      satisTuruSelect.value = "YURT_ICI_KDVLI";
      if (kdvOraniSelect && kdvOraniSelect.value === "0") {
        kdvOraniSelect.value = defaultKdvVal;
      }
    } else {
      satisTuruSelect.value = "IHRACAT";
      if (kdvOraniSelect) kdvOraniSelect.value = "0";
    }
    updateTaxControlsVisibility();
    recalcAll(null);
  }

  function bindRow(row) {
    updateRowLayout(row, false);
    refreshRowPlakaSummary(row);

    const katSel = row.querySelector(".js-item-kategori");
    const birimAgirlikEl = row.querySelector('[name="item_birim_agirlik[]"]');
    const birimSel = row.querySelector(".js-item-birim");
    const lotSel = row.querySelector(".js-item-lot");
    const openModalBtn = row.querySelector(".js-open-plaka-modal");
    const clearPlakaBtn = row.querySelector(".js-clear-plaka-selection");
    const removeBtn = row.querySelector(".btn-remove-kalem");

    if (katSel && katSel.value === "BLOK") {
      applyBlokUnitMiktar(row);
    }

    if (birimAgirlikEl) {
      birimAgirlikEl.addEventListener("input", () => {
        delete birimAgirlikEl.dataset.autoTon;
        refreshRowPlakaSummary(row);
        recalcAll(birimAgirlikEl);
      });
    }

    if (lotSel && lotSel.value) {
      cacheLotDataset(row, lotSel.options[lotSel.selectedIndex]);
    }

    if (katSel) {
      katSel.addEventListener("change", () => {
        updateRowLayout(row, true);
        if (katSel.value === "BLOK") applyBlokUnitMiktar(row);
        recalcAll(katSel);
      });
    }
    if (birimSel) {
      birimSel.addEventListener("change", () => {
        applyBlokUnitMiktar(row);
        recalcAll(birimSel);
      });
    }
    if (lotSel) {
      lotSel.addEventListener("change", () => applyLotSelection(row, lotSel));
    }
    if (openModalBtn) {
      openModalBtn.addEventListener("click", () => openPlakaModal(row));
    }
    if (clearPlakaBtn) {
      clearPlakaBtn.addEventListener("click", () => {
        const jsonInp = row.querySelector(".js-item-plaka-json");
        if (jsonInp) jsonInp.value = "";
        setRowSlabLocked(row, false);
        clearRowMeasurements(row);
        refreshRowPlakaSummary(row);
        recalcAll(null);
      });
    }
    row.querySelectorAll(".js-calc-trigger").forEach((inp) => {
      inp.addEventListener("input", () => recalcAll(inp));
    });
    if (removeBtn) {
      removeBtn.addEventListener("click", () => {
        const allRows = container.querySelectorAll("[data-kalem-row]");
        if (allRows.length <= 1) {
          setRowSlabLocked(row, false);
          row.querySelectorAll("input").forEach((el) => { el.value = ""; });
          if (lotSel) lotSel.value = "";
          cacheLotDataset(row, null);
          refreshRowPlakaSummary(row);
          recalcAll(null);
          return;
        }
        row.remove();
        recalcAll(null);
      });
    }
  }

  async function refreshTcmbRate() {
    const apiBase = form.dataset.tcmbApi;
    if (!apiBase || !pbSelect || !kurInput) return;
    const pb = pbSelect.value || "USD";
    if (pb === "TRY") {
      kurInput.value = "1,0000";
      if (kurHint) kurHint.textContent = "TRY işlemlerinde kur 1,0000 olarak uygulanır.";
      recalcAll(null);
      return;
    }
    const tarih = dateInput?.value || "";
    try {
      const resp = await fetch(
        `${apiBase}?tarih=${encodeURIComponent(tarih)}&para_birimi=${encodeURIComponent(pb)}`,
        { headers: { Accept: "application/json" } }
      );
      if (!resp.ok) return;
      const data = await resp.json();
      if (data && data.kur) {
        kurInput.value = data.kur;
        if (kurHint && data.kur_tarihi) {
          kurHint.textContent = `TCMB ${data.kur_tarihi} ${pb} satış kuru otomatik yüklendi.`;
        }
        recalcAll(null);
      }
    } catch (_) {
      // Sessiz geç; kullanıcı kuru elle düzenleyebilir
    }
  }

  container.querySelectorAll("[data-kalem-row]").forEach(bindRow);

  // Form submit öncesi tüm kilitli satırların hidden mirror değerlerini son kez senkronize et
  form.addEventListener("submit", () => {
    container.querySelectorAll("[data-kalem-row]").forEach(syncRowLockMirrors);
  });

  if (btnAdd && template) {
    btnAdd.addEventListener("click", () => {
      const clone = template.content.firstElementChild.cloneNode(true);
      container.appendChild(clone);
      bindRow(clone);
      recalcAll(null);
    });
  }

  if (cariSelect) cariSelect.addEventListener("change", suggestSatisTuruFromCustomer);
  if (satisTuruSelect) {
    satisTuruSelect.addEventListener("change", () => {
      userTouchedSatisTuru = true;
      const st = satisTuruSelect.value;
      if ((st === "YURT_ICI_KDVLI" || st === "IHRAC_KAYITLI" || st === "TEVKIFATLI") && kdvOraniSelect && kdvOraniSelect.value === "0") {
        kdvOraniSelect.value = defaultKdvVal;
      }
      updateTaxControlsVisibility();
      recalcAll(null);
    });
  }
  if (kdvOraniSelect) kdvOraniSelect.addEventListener("change", () => recalcAll(null));
  if (tevkifatOraniSelect) tevkifatOraniSelect.addEventListener("change", () => recalcAll(null));
  if (dateInput) dateInput.addEventListener("change", refreshTcmbRate);
  if (pbSelect) pbSelect.addEventListener("change", refreshTcmbRate);
  if (kurInput) kurInput.addEventListener("input", () => recalcAll(null));
  if (ekMasrafInput) ekMasrafInput.addEventListener("input", () => recalcAll(null));

  // --- Banka Hesabı Seçimi & Canlı Önizleme (seçili para birimi üstte) ---
  const bankaSelect = document.getElementById("banka_hesap_id");
  const bankaPreview = document.getElementById("siparisBankaPreview");
  const bankalarJsonEl = document.getElementById("siparisBankalarJson");
  if (bankaSelect && bankalarJsonEl) {
    let bankList = [];
    try {
      bankList = JSON.parse(bankalarJsonEl.textContent || "[]");
    } catch (_) {
      bankList = [];
    }
    const bankById = new Map(bankList.map((b) => [String(b.id), b]));

    const escHtml = (s) =>
      String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");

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
        <strong style="color:var(--fiori-brand);">${escHtml(b.banka_adi || b.hesap_adi)} (${escHtml(b.para_birimi)})</strong>
        ${b.hesap_sahibi ? `<span><strong>Lehtar:</strong> ${escHtml(b.hesap_sahibi)}</span>` : ""}
        ${subeParts ? `<span><strong>Şube:</strong> ${escHtml(subeParts)}</span>` : ""}
        ${b.hesap_no ? `<span><strong>Hesap No:</strong> <code>${escHtml(b.hesap_no)}</code></span>` : ""}
        ${b.iban ? `<span><strong>IBAN:</strong> <code>${escHtml(b.iban)}</code></span>` : ""}
        ${b.swift_kodu ? `<span><strong>SWIFT / BIC:</strong> <code>${escHtml(b.swift_kodu)}</code></span>` : ""}
      `;
      bankaPreview.style.display = "flex";
    };

    const rebuildBankOptionsForCurrency = () => {
      const curPb = ((pbSelect && pbSelect.value) || "USD").toUpperCase();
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
    if (pbSelect) pbSelect.addEventListener("change", rebuildBankOptionsForCurrency);
    rebuildBankOptionsForCurrency();
  }

  updateTaxControlsVisibility();
  recalcAll(null);
})();
