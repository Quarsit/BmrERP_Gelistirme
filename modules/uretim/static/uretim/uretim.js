/**
 * MermerERP — Faz 3 Üretim & Fason İmalat etkileşim motoru:
 * 1) Yeni kesim emrinde seçili blok özeti ve KENDI_TESIS / FASON koşullu görünürlük
 * 2) Kesim tamamlama ekranında çoklu plaka satırı, canlı m² verimi, fire (%) ve $/m² maliyet önizlemesi
 */
(function () {
  "use strict";

  function parseTrNumber(raw) {
    if (!raw) return 0;
    let s = String(raw).trim().replace(/\s+/g, "");
    if (!s) return 0;
    if (s.includes(",") && s.includes(".")) {
      s =
        s.lastIndexOf(",") > s.lastIndexOf(".")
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

  // --- A. Yeni Kesim Emri Formu (Blok özeti + Fason koşullu görünürlük) ---
  const createForm = document.getElementById("uretimCreateForm");
  if (createForm) {
    const tipSel = document.getElementById("u_tip");
    const fasonWrap = document.getElementById("uFasonCariWrap");
    const fasonSel = document.getElementById("u_fason_cari");
    const blokSel = document.getElementById("u_kaynak_blok");
    const infoBar = document.getElementById("uBlockInfoBar");

    const syncFasonVisibility = () => {
      const isFason = tipSel && tipSel.value === "FASON";
      if (fasonWrap) fasonWrap.style.display = isFason ? "" : "none";
      if (fasonSel) {
        fasonSel.required = Boolean(isFason);
        if (!isFason) fasonSel.value = "";
      }
    };

    const syncBlockInfo = () => {
      if (!blokSel || !infoBar) return;
      const opt = blokSel.options[blokSel.selectedIndex];
      if (!opt || !opt.value) {
        infoBar.style.display = "none";
        return;
      }
      infoBar.style.display = "grid";
      const setText = (id, txt) => {
        const el = document.getElementById(id);
        if (el) el.textContent = txt;
      };
      setText("uBlkTitle", `${opt.dataset.code || ""} — ${opt.dataset.cinsi || ""}`);
      setText("uBlkDepo", `Depo: ${opt.dataset.depo || "-"}`);
      setText("uBlkVol", `${opt.dataset.hacim || "0,000"} m³`);
      setText("uBlkDim", `Ölçü: ${opt.dataset.olcu || "-"}`);
      setText("uBlkTon", `${opt.dataset.tonaj || "-"} ton`);
      setText("uBlkDensity", `Yoğunluk: ${opt.dataset.density || "2,70"} ton/m³`);
      if (opt.dataset.cost) {
        setText("uBlkCost", opt.dataset.cost);
      }
    };

    if (tipSel) tipSel.addEventListener("change", syncFasonVisibility);
    if (blokSel) blokSel.addEventListener("change", syncBlockInfo);
    syncFasonVisibility();
    syncBlockInfo();
  }

  // --- B. Kesim Tamamlama: Çoklu Plaka Satırı & Canlı Verim / Fire / $/m² Önizlemesi ---
  const completeForm = document.getElementById("uretimCompleteForm");
  if (completeForm) {
    const body = document.getElementById("cutSlabRowsBody");
    const tpl = document.getElementById("cutSlabRowTemplate");
    const addBtn = document.getElementById("btnAddSlabGroupRow");

    const tamTarihInp = document.getElementById("uc_tam_tarih");
    const baslangicNoInp = document.getElementById("uc_baslangic_no");
    const haricNolarInp = document.getElementById("uc_haric_nolar");
    const slabNumberPreview = document.getElementById("ucSlabNumberPreview");
    const fasonTutarInp = document.getElementById("uc_fason_tutar");
    const pbSel = document.getElementById("uc_pb");
    const kdvSel = document.getElementById("uc_kdv");
    const kdvDahilCb = document.getElementById("uc_kdv_dahil");
    const kurWrap = document.getElementById("ucKurWrap");
    const kurInp = document.getElementById("uc_kur");

    const prevAdet = document.getElementById("ucPrevAdet");
    const prevM2 = document.getElementById("ucPrevM2");
    const prevVol = document.getElementById("ucPrevVol");
    const prevFire = document.getElementById("ucPrevFire");
    const prevUnitUsd = document.getElementById("ucPrevUnitUsd");
    const prevTotalUsd = document.getElementById("ucPrevTotalUsd");

    const blockCode = (completeForm.dataset.blockCode || "BLOK").toUpperCase();
    const blockVolM3 = Number(completeForm.dataset.blockVolumeM3 || "0") || 0;
    const blockCostUsd = Number(completeForm.dataset.blockCostUsd || "0") || 0;
    const rateApiUrl = completeForm.dataset.rateApi || "";
    const round2 = (v) => Math.round((v + Number.EPSILON) * 100) / 100;

    const updateSlabNumberPreview = (totalAdet) => {
      if (!slabNumberPreview) return;
      const rawStart = (baslangicNoInp ? baslangicNoInp.value : "1").trim();
      const startNum = rawStart === "" ? 1 : Number(rawStart);
      if (!Number.isInteger(startNum) || startNum < 0) {
        slabNumberPreview.innerHTML =
          '<span style="color:var(--fiori-neg-text); font-weight:600;">Plaka başlangıç numarası 0 veya pozitif bir tam sayı olmalıdır.</span>';
        return;
      }

      const rawExcl = (haricNolarInp ? haricNolarInp.value : "").trim();
      const excludedSet = new Set();
      const badTokens = [];
      if (rawExcl) {
        rawExcl
          .replace(/;/g, ",")
          .replace(/\s+/g, ",")
          .split(",")
          .filter(Boolean)
          .forEach((tok) => {
            if (!/^\d+$/.test(tok)) {
              badTokens.push(tok);
            } else {
              excludedSet.add(parseInt(tok, 10));
            }
          });
      }

      if (badTokens.length > 0) {
        slabNumberPreview.innerHTML = `<span style="color:var(--fiori-neg-text); font-weight:600;">Geçersiz hariç tutulan numara: ${badTokens.join(", ")} (yalnızca 0 veya pozitif tam sayı giriniz).</span>`;
        return;
      }

      if (totalAdet <= 0) {
        slabNumberPreview.textContent =
          "Oluşacak plaka aralığı önizlemesi için sağlam plaka adedi giriniz.";
        return;
      }

      const assigned = [];
      let cur = startNum;
      while (assigned.length < totalAdet) {
        while (excludedSet.has(cur)) {
          cur += 1;
        }
        assigned.push(cur);
        cur += 1;
      }

      const firstNum = assigned[0];
      const lastNum = assigned[assigned.length - 1];
      const pad = Math.max(2, String(lastNum).length);
      const fmtCode = (n) => `${blockCode}-${String(n).padStart(pad, "0")}`;
      const sortedExcl = Array.from(excludedSet).sort((a, b) => a - b);
      const startShiftNote =
        excludedSet.has(startNum)
          ? ` <span class="muted-cell">(Başlangıç ${startNum} hariç tutulduğu için ${firstNum}'dan başlanır)</span>`
          : "";
      const skippedText =
        sortedExcl.length > 0 ? ` &nbsp;|&nbsp; <strong>Atlanan:</strong> ${sortedExcl.join(", ")}` : "";

      slabNumberPreview.innerHTML =
        `<strong>${fmtCode(firstNum)}</strong> &hellip; <strong>${fmtCode(lastNum)}</strong> ` +
        `<span class="muted-cell">(${totalAdet} sağlam plaka)</span>${startShiftNote}${skippedText}`;
    };

    const recalcCompletionPreview = () => {
      if (!body) return;
      let totalAdet = 0;
      let totalM2 = 0;
      let totalSlabVolM3 = 0;

      body.querySelectorAll("tr").forEach((tr) => {
        const boy = parseTrNumber(tr.querySelector('[name="plaka_boy_cm[]"]')?.value);
        const yuk = parseTrNumber(tr.querySelector('[name="plaka_yukseklik_cm[]"]')?.value);
        const kal = parseTrNumber(tr.querySelector('[name="plaka_kalinlik_cm[]"]')?.value);
        const adet = Math.max(0, parseInt(tr.querySelector('[name="plaka_adet[]"]')?.value || "0", 10) || 0);
        const singleM2 = boy > 0 && yuk > 0 ? Math.round(((boy * yuk) / 10000) * 1000) / 1000 : 0;
        const rowM2 = singleM2 * adet;
        const m2Cell = tr.querySelector("[data-slab-row-m2]");
        if (m2Cell) m2Cell.textContent = `${formatTr(rowM2, 3)} m²`;
        totalAdet += adet;
        totalM2 += rowM2;
        if (rowM2 > 0 && kal > 0) {
          totalSlabVolM3 += rowM2 * (kal / 100);
        }
      });

      let firePct = 0;
      if (blockVolM3 > 0 && totalSlabVolM3 > 0) {
        firePct = Math.max(0, ((blockVolM3 - totalSlabVolM3) / blockVolM3) * 100);
      }

      if (prevAdet) prevAdet.textContent = `${totalAdet} adet`;
      if (prevM2) prevM2.textContent = `${formatTr(totalM2, 3)} m²`;
      if (prevVol) prevVol.textContent = `${formatTr(totalSlabVolM3, 3)} m³`;
      if (prevFire) prevFire.textContent = `%${formatTr(firePct, 2)}`;
      updateSlabNumberPreview(totalAdet);

      if (prevUnitUsd || prevTotalUsd) {
        const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
        const tutar = parseTrNumber(fasonTutarInp ? fasonTutarInp.value : "");
        const kdvOrani = parseTrNumber(kdvSel ? kdvSel.value : "0");
        const kdvDahil = Boolean(kdvDahilCb && kdvDahilCb.checked);
        const kur = pb === "USD" ? 1 : parseTrNumber(kurInp ? kurInp.value : "");

        let fasonNet = 0;
        if (tutar > 0) {
          fasonNet = kdvDahil && kdvOrani > 0 ? round2(tutar / (1 + kdvOrani / 100)) : round2(tutar);
        }
        let fasonNetUsd = 0;
        if (fasonNet > 0 && kur > 0) {
          if (pb === "USD") fasonNetUsd = fasonNet;
          else if (pb === "EUR") fasonNetUsd = round2(fasonNet * kur);
          else fasonNetUsd = round2(kur >= 1 ? fasonNet / kur : fasonNet * kur);
        }

        const totalUsd = round2(blockCostUsd + fasonNetUsd);
        const unitUsd = totalM2 > 0 ? round2(totalUsd / totalM2) : 0;
        if (prevUnitUsd) prevUnitUsd.textContent = `${formatTr(unitUsd, 2)} USD / m²`;
        if (prevTotalUsd) prevTotalUsd.textContent = `Toplam: ${formatTr(totalUsd, 2)} USD`;
      }
    };

    const syncKurVisibility = () => {
      const pb = (pbSel ? pbSel.value : "TRY").toUpperCase();
      if (kurWrap) kurWrap.style.display = pb === "USD" ? "none" : "";
      if (kurInp) {
        if (pb === "USD") {
          kurInp.value = "1,0000";
          kurInp.readOnly = true;
        } else {
          kurInp.readOnly = false;
        }
      }
    };

    const fetchRate = async () => {
      syncKurVisibility();
      if (!pbSel || !kurInp) return;
      const pb = pbSel.value.toUpperCase();
      if (pb === "USD" || !rateApiUrl) {
        recalcCompletionPreview();
        return;
      }
      try {
        const dt = tamTarihInp ? tamTarihInp.value : "";
        const resp = await fetch(
          `${rateApiUrl}?para_birimi=${encodeURIComponent(pb)}&tarih=${encodeURIComponent(dt)}`
        );
        if (resp.ok) {
          const data = await resp.json();
          if (data && data.kur) kurInp.value = data.kur;
        }
      } catch (_) {
        // Kullanıcı manuel kur girebilir
      }
      recalcCompletionPreview();
    };

    if (addBtn && body && tpl) {
      addBtn.addEventListener("click", () => {
        body.appendChild(tpl.content.cloneNode(true));
        recalcCompletionPreview();
      });
    }
    if (body) {
      body.addEventListener("input", recalcCompletionPreview);
      body.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-remove-slab-row]");
        if (btn && body.querySelectorAll("tr").length > 1) {
          btn.closest("tr").remove();
          recalcCompletionPreview();
        }
      });
    }
    if (pbSel) pbSel.addEventListener("change", fetchRate);
    if (tamTarihInp) tamTarihInp.addEventListener("change", fetchRate);
    [baslangicNoInp, haricNolarInp, fasonTutarInp, kdvSel, kdvDahilCb, kurInp].forEach((el) => {
      if (el) {
        el.addEventListener("input", recalcCompletionPreview);
        el.addEventListener("change", recalcCompletionPreview);
      }
    });

    fetchRate();
  }
})();
