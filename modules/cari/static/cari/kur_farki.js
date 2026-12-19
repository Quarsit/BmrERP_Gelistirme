/**
 * MermerERP — Kur Farkı Hesaplama Ekranı Canlı Satır Seçimi & KDV/Yön Özeti
 */
(function () {
  "use strict";

  function init() {
    const yontemSel = document.getElementById("kf_yontem");
    const valDateWrap = document.getElementById("kfValDateWrap");
    const valRateWrap = document.getElementById("kfValRateWrap");

    function syncYontemFields() {
      if (!yontemSel) return;
      const isAcik = yontemSel.value === "ACIK_BAKIYE";
      if (valDateWrap) valDateWrap.style.display = isAcik ? "" : "none";
      if (valRateWrap) valRateWrap.style.display = isAcik ? "" : "none";
    }
    if (yontemSel) {
      yontemSel.addEventListener("change", syncYontemFields);
      syncYontemFields();
    }

    const execForm = document.getElementById("kfExecuteForm");
    if (!execForm) return;

    const selectAll = document.getElementById("kfSelectAll");
    const rowCbs = Array.from(document.querySelectorAll(".js-kf-row-cb"));
    const selectedBadge = document.getElementById("kfSelectedCountBadge");
    const summaryBanner = document.getElementById("kfSummaryBanner");
    const dirTitle = document.getElementById("kfDirectionTitle");
    const matrahEl = document.getElementById("kfMatrahText");
    const kdvEl = document.getElementById("kfKdvText");
    const genelEl = document.getElementById("kfGenelText");
    const bizWrap = document.getElementById("kfBizOnayWrap");
    const karsiWrap = document.getElementById("kfKarsiFaturaWrap");
    const karsiInput = document.getElementById("kf_karsi_fatura_no");
    const submitBtn = document.getElementById("kfSubmitBtn");

    const kdvOrani = Number(execForm.dataset.kdvOrani || "0") || 0;
    const kdvModu = String(execForm.dataset.kdvModu || "HARIC").toUpperCase();

    function fmtTry(val) {
      return (
        val.toLocaleString("tr-TR", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }) + " TRY"
      );
    }

    function recalcSelection() {
      let count = 0;
      let net = 0;
      rowCbs.forEach((cb) => {
        if (cb.checked) {
          count += 1;
          net += Number(cb.dataset.fark || "0") || 0;
        }
      });
      net = Math.round(net * 100) / 100;

      if (selectAll) {
        selectAll.checked = rowCbs.length > 0 && count === rowCbs.length;
        selectAll.indeterminate = count > 0 && count < rowCbs.length;
      }
      if (selectedBadge) {
        selectedBadge.textContent = `${count} satır seçili`;
      }

      const absAmt = Math.abs(net);
      let matrah = absAmt;
      let kdv = 0;
      let genel = absAmt;
      if (absAmt > 0 && kdvOrani > 0) {
        if (kdvModu === "DAHIL") {
          genel = absAmt;
          matrah = Math.round((absAmt / (1 + kdvOrani / 100)) * 100) / 100;
          kdv = Math.round((genel - matrah) * 100) / 100;
        } else {
          matrah = absAmt;
          kdv = Math.round(((absAmt * kdvOrani) / 100) * 100) / 100;
          genel = Math.round((matrah + kdv) * 100) / 100;
        }
      }

      if (matrahEl) matrahEl.textContent = fmtTry(matrah);
      if (kdvEl) kdvEl.textContent = fmtTry(kdv);
      if (genelEl) genelEl.textContent = fmtTry(genel);

      const isBiz = net > 0;
      const isKarsi = net < 0;

      if (dirTitle) {
        dirTitle.textContent = isBiz
          ? "Biz Kur Farkı Faturası Keseceğiz (Cariye BORÇ)"
          : isKarsi
          ? "Karşı Taraf Bize Kur Farkı Faturası Kesecek (Cariye ALACAK)"
          : "Seçili satırlarda net kur farkı 0,00 TRY";
      }
      if (summaryBanner) {
        summaryBanner.style.borderLeftColor = isBiz ? "#107e3e" : isKarsi ? "#e76500" : "#64748b";
      }
      if (bizWrap) bizWrap.style.display = isBiz ? "" : "none";
      if (karsiWrap) karsiWrap.style.display = isKarsi ? "" : "none";
      if (karsiInput) karsiInput.required = isKarsi;
      if (submitBtn) {
        submitBtn.disabled = count === 0 || net === 0;
        submitBtn.textContent = isBiz
          ? "Kur Farkı Faturası Oluştur"
          : isKarsi
          ? "Kur Farkı Alacak Kaydını İşle"
          : "Satır Seçiniz";
      }
    }

    if (selectAll) {
      selectAll.addEventListener("change", () => {
        rowCbs.forEach((cb) => {
          cb.checked = selectAll.checked;
        });
        recalcSelection();
      });
    }
    rowCbs.forEach((cb) => cb.addEventListener("change", recalcSelection));
    recalcSelection();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
