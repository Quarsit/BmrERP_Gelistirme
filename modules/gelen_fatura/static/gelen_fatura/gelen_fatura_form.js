(function () {
  "use strict";

  function parseTrNumber(raw) {
    if (raw === null || raw === undefined) return 0;
    var s = String(raw).trim();
    if (!s) return 0;
    if (s.indexOf(",") !== -1) {
      s = s.replace(/\./g, "").replace(",", ".");
    }
    var n = Number(s);
    return Number.isFinite(n) ? n : 0;
  }

  function formatTrMoney(val, currency) {
    var fixed = (Number.isFinite(val) ? val : 0).toFixed(2);
    var parts = fixed.split(".");
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ".");
    return parts.join(",") + (currency ? " " + currency : "");
  }

  function parseTevkifat(code) {
    if (!code) return 0;
    var parts = String(code).trim().split("/");
    if (parts.length !== 2) return 0;
    var num = parseInt(parts[0], 10);
    var den = parseInt(parts[1], 10);
    if (!den || num <= 0 || num > den) return 0;
    return num / den;
  }

  function initGelenFaturaForm() {
    var form = document.getElementById("gelenFaturaForm");
    if (!form) return;

    var matrahEl = document.getElementById("gf_matrah");
    var kdvEl = document.getElementById("gf_kdv_orani");
    var tevEl = document.getElementById("gf_tevkifat_orani");
    var pbEl = document.getElementById("gf_para_birimi");
    var kurEl = document.getElementById("gf_kur");
    var tarihEl = document.getElementById("gf_fatura_tarihi");
    var kurHintEl = document.getElementById("gf_kur_hint");
    var kurFarkiWrap = document.getElementById("gf_kur_farki_wrap");
    var tcmbUrl = form.getAttribute("data-tcmb-url") || "";
    var gTarihEl = document.getElementById("gf_gumruk_tarihi");
    var gKurEl = document.getElementById("gf_gumruk_kuru");
    var gHintEl = document.getElementById("gf_gumruk_hint");
    // Faturanın üzerindeki (elle girilmiş / kayıtlı) kur birincil kaynaktır; otomatik TCMB onu ezmez
    var kurManual = !!(kurEl && kurEl.value && (pbEl ? pbEl.value : "TRY") !== "TRY");

    var outMatrah = document.getElementById("preview_matrah");
    var outKdv = document.getElementById("preview_kdv");
    var outTev = document.getElementById("preview_tevkifat");
    var outGenel = document.getElementById("preview_genel_toplam");
    var outTry = document.getElementById("preview_try_karsilik");

    function recalc() {
      var pb = pbEl ? (pbEl.value || "TRY").toUpperCase() : "TRY";
      var matrah = Math.max(0, parseTrNumber(matrahEl ? matrahEl.value : 0));
      var kdvOran = Math.max(0, parseTrNumber(kdvEl ? kdvEl.value : 0));
      var tevRatio = parseTevkifat(tevEl ? tevEl.value : "");
      var kur = pb === "TRY" ? 1 : Math.max(0, parseTrNumber(kurEl ? kurEl.value : 1));

      var kdv = Math.round(matrah * kdvOran) / 100;
      var tevkifat = kdv > 0 && tevRatio > 0 ? Math.round(kdv * tevRatio * 100) / 100 : 0;
      var genel = Math.round((matrah + kdv - tevkifat) * 100) / 100;
      var tryVal = Math.round(genel * (kur || 1) * 100) / 100;

      if (outMatrah) outMatrah.textContent = formatTrMoney(matrah, pb);
      if (outKdv) outKdv.textContent = formatTrMoney(kdv, pb);
      if (outTev) outTev.textContent = formatTrMoney(tevkifat, pb);
      if (outGenel) outGenel.textContent = formatTrMoney(genel, pb);
      if (outTry) {
        outTry.textContent = pb === "TRY" ? "" : "≈ " + formatTrMoney(tryVal, "TRY");
      }

      if (kurFarkiWrap) {
        kurFarkiWrap.style.display = pb === "TRY" ? "none" : "";
      }
      if (kurEl && pb === "TRY") {
        kurEl.value = "1,0000";
        kurEl.readOnly = true;
      } else if (kurEl) {
        kurEl.readOnly = false;
      }
    }

    function fetchTcmbRate() {
      if (!tcmbUrl || !pbEl || !kurEl) return;
      var pb = (pbEl.value || "TRY").toUpperCase();
      if (pb === "TRY") {
        kurEl.value = "1,0000";
        if (kurHintEl) kurHintEl.textContent = "TRY sabit kur";
        recalc();
        return;
      }
      if (kurManual) return;
      var tarih = tarihEl ? tarihEl.value : "";
      var url = tcmbUrl + "?para_birimi=" + encodeURIComponent(pb) + "&tarih=" + encodeURIComponent(tarih);
      fetch(url, { headers: { Accept: "application/json" } })
        .then(function (resp) {
          return resp.ok ? resp.json() : null;
        })
        .then(function (data) {
          if (data && data.kur) {
            kurEl.value = data.kur;
            if (kurHintEl) {
              kurHintEl.textContent = data.kur_tarihi
                ? "TCMB " + data.kur_tarihi
                : "TCMB otomatik";
            }
            recalc();
          } else {
            kurEl.value = "";
            if (kurHintEl) kurHintEl.textContent = "TCMB kuru bulunamadı — faturadaki kuru giriniz";
            recalc();
          }
        })
        .catch(function () {
          kurEl.value = "";
          if (kurHintEl) kurHintEl.textContent = "TCMB kuru alınamadı — faturadaki kuru giriniz";
        });
    }

    function suggestGumrukRate() {
      if (!tcmbUrl || !gTarihEl || !gKurEl || !gTarihEl.value || gKurEl.value) return;
      var pb = (pbEl ? pbEl.value : "TRY").toUpperCase();
      if (pb === "TRY") return;
      var url = tcmbUrl + "?para_birimi=" + encodeURIComponent(pb) + "&kur_turu=satis&tarih=" + encodeURIComponent(gTarihEl.value);
      fetch(url, { headers: { Accept: "application/json" } })
        .then(function (resp) { return resp.ok ? resp.json() : null; })
        .then(function (data) {
          if (data && data.kur) {
            gKurEl.value = data.kur;
            if (gHintEl) gHintEl.textContent = "(TCMB Satış " + (data.kur_tarihi || "") + ")";
          }
        })
        .catch(function () {});
    }
    if (gTarihEl) gTarihEl.addEventListener("change", suggestGumrukRate);
    if (kurEl) {
      kurEl.addEventListener("input", function () { kurManual = kurEl.value.trim() !== ""; });
    }

    [matrahEl, kdvEl, tevEl, kurEl].forEach(function (el) {
      if (el) {
        el.addEventListener("input", recalc);
        el.addEventListener("change", recalc);
      }
    });

    if (pbEl) {
      pbEl.addEventListener("change", function () {
        kurManual = false;
        fetchTcmbRate();
        recalc();
      });
    }
    if (tarihEl) {
      tarihEl.addEventListener("change", fetchTcmbRate);
    }

    recalc();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initGelenFaturaForm);
  } else {
    initGelenFaturaForm();
  }
})();
