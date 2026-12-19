/**
 * MermerERP — 4 Adımlı Akıllı Excel'den Toplu Stok & Kesim Listesi İçe Aktarma Sihirbazı
 * Hem Stok & Lot Yönetimi (`data-mode="stok"`) hem Üretim & Fason İmalat (`data-mode="uretim"`) tarafından paylaşılır.
 */
(function () {
  "use strict";

  function escapeHtml(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function colIndexToLetter(idx) {
    var n = idx + 1;
    var s = "";
    while (n > 0) {
      var r = (n - 1) % 26;
      s = String.fromCharCode(65 + r) + s;
      n = Math.floor((n - 1) / 26);
    }
    return s;
  }

  function parseExcludedCsv(raw) {
    var out = new Set();
    if (!raw) return out;
    String(raw)
      .split(/[,;\s]+/)
      .forEach(function (tok) {
        var t = tok.trim();
        if (/^\d+$/.test(t)) {
          out.add(parseInt(t, 10));
        }
      });
    return out;
  }

  function initExcelWizard(modalEl) {
    if (!modalEl) return;

    var mode = modalEl.getAttribute("data-mode") || "stok";
    var inspectUrl = modalEl.getAttribute("data-inspect-url");
    var previewUrl = modalEl.getAttribute("data-preview-url");
    var commitUrl = modalEl.getAttribute("data-commit-url");
    var openBtnId = modalEl.getAttribute("data-open-btn");
    var rateApiUrl = modalEl.getAttribute("data-rate-api") || "";
    var blockCode = modalEl.getAttribute("data-block-code") || "";

    var openBtn = openBtnId ? document.getElementById(openBtnId) : null;
    var closeBtn = modalEl.querySelector("[data-excel-close]");
    var form = modalEl.querySelector("form[data-excel-form]");
    var fileInput = modalEl.querySelector("[data-excel-file]");
    var dropzone = modalEl.querySelector("[data-excel-dropzone]");
    var fileSummaryBar = modalEl.querySelector("[data-excel-file-summary]");
    var fileSummaryText = modalEl.querySelector("[data-excel-file-summary-text]");
    var changeFileBtn = modalEl.querySelector("[data-excel-change-file]");
    var errorBox = modalEl.querySelector("[data-excel-errors]");

    var stepPills = Array.prototype.slice.call(modalEl.querySelectorAll("[data-excel-step-btn]"));
    var stepPanes = Array.prototype.slice.call(modalEl.querySelectorAll("[data-excel-step-pane]"));
    var prevBtn = modalEl.querySelector("[data-excel-prev]");
    var nextBtn = modalEl.querySelector("[data-excel-next]");
    var submitBtn = modalEl.querySelector("[data-excel-submit]");

    var sheetSelect = modalEl.querySelector("[data-excel-sheet]");
    var kategoriSelect = modalEl.querySelector("[data-excel-kategori]");
    var mappingGrid = modalEl.querySelector("[data-excel-mapping-grid]");
    var previewSummary = modalEl.querySelector("[data-excel-preview-summary]");
    var previewTbody = modalEl.querySelector("[data-excel-preview-tbody]");
    var previewErrorsBox = modalEl.querySelector("[data-excel-preview-errors]");
    var mappingHidden = modalEl.querySelector("[data-excel-mapping-json]");

    var state = {
      step: 1,
      file: null,
      inspected: null,
      sheetName: "",
      kategori: mode === "uretim" ? "PLAKA" : "PLAKA",
      mapping: {},
      lastPreview: null,
      busy: false,
    };

    function showErrors(errList) {
      if (!errorBox) return;
      if (!errList || !errList.length) {
        errorBox.style.display = "none";
        errorBox.innerHTML = "";
        return;
      }
      var items = errList
        .map(function (msg) {
          return "<li>" + escapeHtml(msg) + "</li>";
        })
        .join("");
      errorBox.innerHTML = "<strong>İşlem doğrulanamadı:</strong><ul>" + items + "</ul>";
      errorBox.style.display = "block";
    }

    function getActiveSheetInfo() {
      if (!state.inspected || !state.inspected.sheets) return null;
      for (var i = 0; i < state.inspected.sheets.length; i++) {
        if (state.inspected.sheets[i].name === state.sheetName) {
          return state.inspected.sheets[i];
        }
      }
      return state.inspected.sheets[0] || null;
    }

    function updateStepVisibility() {
      var hasFile = !!state.inspected;
      stepPills.forEach(function (btn) {
        var s = parseInt(btn.getAttribute("data-excel-step-btn"), 10);
        btn.classList.toggle("is-active", s === state.step);
        btn.classList.toggle("is-done", hasFile && s < state.step);
        btn.disabled = s > 1 && !hasFile;
      });
      stepPanes.forEach(function (pane) {
        var s = parseInt(pane.getAttribute("data-excel-step-pane"), 10);
        pane.classList.toggle("is-active", s === state.step);
      });

      if (prevBtn) {
        prevBtn.style.display = state.step > 1 ? "inline-flex" : "none";
      }
      if (nextBtn) {
        nextBtn.style.display = state.step < 4 ? "inline-flex" : "none";
        nextBtn.disabled = !hasFile || state.busy;
      }
      if (submitBtn) {
        submitBtn.style.display = state.step === 4 ? "inline-flex" : "none";
        submitBtn.disabled = !hasFile || state.busy;
      }
      updateSlabRangePreview();
    }

    function syncAutoDetectedBlokNo(detectedCode) {
      if (mode !== "stok") return;
      var ortakBlokInp = modalEl.querySelector("[data-excel-ortak-blok]");
      if (!ortakBlokInp) return;
      var code = (detectedCode || "").trim().toUpperCase();
      if (!code) return;
      var curVal = ortakBlokInp.value.trim();
      var wasAuto = ortakBlokInp.getAttribute("data-auto-filled") === "1";
      var userEdited = ortakBlokInp.getAttribute("data-user-edited") === "1";
      if (!curVal || (wasAuto && !userEdited)) {
        ortakBlokInp.value = code;
        ortakBlokInp.setAttribute("data-auto-filled", "1");
      }
    }

    function goToStep(stepNum) {
      if (stepNum < 1 || stepNum > 4) return;
      if (stepNum > 1 && !state.inspected) return;
      showErrors([]);
      state.step = stepNum;
      if (stepNum === 4 && state.lastPreview && state.lastPreview.summary) {
        syncAutoDetectedBlokNo(state.lastPreview.summary.single_blok_no);
      }
      updateStepVisibility();
      if (stepNum === 3) {
        requestPreview();
      }
    }

    function applyCategoryVisibility() {
      if (mode !== "stok") return;
      var kat = state.kategori;
      modalEl.querySelectorAll("[data-excel-only-kat]").forEach(function (el) {
        var allowed = (el.getAttribute("data-excel-only-kat") || "").split(",");
        var visible = allowed.indexOf(kat) !== -1;
        el.style.display = visible ? "" : "none";
      });

      // Kategoriye göre mantıklı varsayılan fiyat birimi seç
      var fiyatBirimSel = modalEl.querySelector("[data-excel-fiyat-birimi]");
      if (fiyatBirimSel && !fiyatBirimSel.getAttribute("data-user-touched")) {
        fiyatBirimSel.value = kat === "BLOK" ? "TON" : "M2";
      }

      // Alış tipi KDV görünürlüğü
      var alisTipiSel = modalEl.querySelector("[data-excel-alis-tipi]");
      var kdvFields = modalEl.querySelectorAll("[data-excel-kdv-field]");
      var isKdvli = !alisTipiSel || alisTipiSel.value === "YURT_ICI_KDVLI";
      kdvFields.forEach(function (el) {
        el.style.display = isKdvli ? "" : "none";
      });

      // Fatura bekleniyor notu
      var faturaDurumSel = modalEl.querySelector("[data-excel-fatura-durumu]");
      var faturaHint = modalEl.querySelector("[data-excel-fatura-hint]");
      if (faturaHint && faturaDurumSel) {
        faturaHint.style.display =
          faturaDurumSel.value === "FATURA_BEKLENIYOR" ? "block" : "none";
      }
    }

    function updateSlabRangePreview() {
      var prevEl = modalEl.querySelector("[data-excel-slab-range]");
      if (!prevEl) return;
      var totalAdet =
        state.lastPreview && state.lastPreview.summary
          ? parseInt(state.lastPreview.summary.total_adet || 0, 10)
          : 0;
      if (totalAdet <= 0) {
        prevEl.textContent = "Excel'den okunacak plaka adedine göre numara aralığı burada gösterilir.";
        return;
      }
      var startInp = modalEl.querySelector("[data-excel-start-no]");
      var exclInp = modalEl.querySelector("[data-excel-excl-no]");
      var rawStart = startInp ? startInp.value.trim() : "";
      var startNum = rawStart === "" ? 1 : parseInt(rawStart, 10);
      if (isNaN(startNum) || startNum < 0) startNum = 1;
      var exclSet = parseExcludedCsv(exclInp ? exclInp.value : "");

      var prefix = blockCode;
      if (!prefix) {
        var ortakBlokInp = modalEl.querySelector("[data-excel-ortak-blok]");
        var detectedSingle =
          (state.lastPreview &&
            state.lastPreview.summary &&
            state.lastPreview.summary.single_blok_no) ||
          "";
        prefix =
          (ortakBlokInp && ortakBlokInp.value.trim().toUpperCase()) ||
          detectedSingle ||
          "BLOK";
      }

      var nums = [];
      var cur = startNum;
      var guard = 0;
      while (nums.length < totalAdet && guard < 10000) {
        if (!exclSet.has(cur)) {
          nums.push(cur);
        }
        cur++;
        guard++;
      }
      if (!nums.length) return;
      var pad = Math.max(2, String(nums[nums.length - 1]).length);
      var firstCode = prefix + "-" + String(nums[0]).padStart(pad, "0");
      var lastCode = prefix + "-" + String(nums[nums.length - 1]).padStart(pad, "0");
      var skipped = Array.from(exclSet).sort(function (a, b) {
        return a - b;
      });
      var startNote = rawStart === "" && mode === "stok" ? " (boş: mevcut blokta devam eder)" : "";
      prevEl.innerHTML =
        "<strong>" +
        totalAdet +
        " tekil plaka</strong> &rarr; <code>" +
        escapeHtml(firstCode) +
        "</code> ... <code>" +
        escapeHtml(lastCode) +
        "</code>" +
        escapeHtml(startNote) +
        (skipped.length ? " | <strong>Atlanan:</strong> " + escapeHtml(skipped.join(", ")) : "");
    }

    function renderMappingControls() {
      if (!mappingGrid || !state.inspected) return;
      var sheetInfo = getActiveSheetInfo();
      if (!sheetInfo) return;

      var fieldDefsKey = mode === "uretim" ? "URETIM" : state.kategori;
      var fieldDefs =
        (state.inspected.field_defs && state.inspected.field_defs[fieldDefsKey]) || [];
      var autoMap =
        (sheetInfo.auto_mappings && sheetInfo.auto_mappings[state.kategori]) || {};

      state.mapping = {};
      var headers = sheetInfo.headers || [];
      var html = "";

      fieldDefs.forEach(function (fdef) {
        var matchedIdx = autoMap[fdef.key];
        state.mapping[fdef.key] = matchedIdx !== undefined ? matchedIdx : null;
        var reqStar = fdef.required ? ' <span class="req">*</span>' : "";
        var optionsHtml = '<option value="">— Eşleştirilmedi —</option>';
        headers.forEach(function (h) {
          var selected = matchedIdx === h.index ? " selected" : "";
          optionsHtml +=
            '<option value="' +
            h.index +
            '"' +
            selected +
            ">" +
            colIndexToLetter(h.index) +
            ": " +
            escapeHtml(h.label) +
            "</option>";
        });

        html +=
          '<div class="fiori-field">' +
          '<label class="fiori-label">' +
          escapeHtml(fdef.label) +
          reqStar +
          "</label>" +
          '<select class="fiori-select" data-excel-map-field="' +
          escapeHtml(fdef.key) +
          '">' +
          optionsHtml +
          "</select>" +
          "</div>";
      });

      mappingGrid.innerHTML = html;
      syncMappingHidden();

      mappingGrid.querySelectorAll("[data-excel-map-field]").forEach(function (sel) {
        sel.addEventListener("change", function () {
          var fk = sel.getAttribute("data-excel-map-field");
          state.mapping[fk] = sel.value === "" ? null : parseInt(sel.value, 10);
          syncMappingHidden();
          requestPreview();
        });
      });
    }

    function syncMappingHidden() {
      if (mappingHidden) {
        mappingHidden.value = JSON.stringify(state.mapping);
      }
    }

    function renderPreview(data) {
      state.lastPreview = data;
      if (data && data.summary && data.summary.single_blok_no) {
        syncAutoDetectedBlokNo(data.summary.single_blok_no);
      }
      if (previewSummary) {
        var s = data.summary || {};
        var parts = [
          "<span><strong>Geçerli Satır:</strong> " + escapeHtml(s.valid_count || 0) + "</span>",
          "<span><strong>Toplam Adet:</strong> " + escapeHtml(s.total_adet || 0) + "</span>",
        ];
        if (s.single_blok_no) {
          parts.push("<span><strong>Blok No:</strong> <code>" + escapeHtml(s.single_blok_no) + "</code></span>");
        }
        if (state.kategori === "BLOK") {
          parts.push("<span><strong>Toplam Hacim:</strong> " + escapeHtml(s.total_m3 || "0,000") + " m³</span>");
          if (s.total_ton_raw && parseFloat(s.total_ton_raw) > 0) {
            parts.push("<span><strong>Toplam Tonaj:</strong> " + escapeHtml(s.total_ton) + " ton</span>");
          }
        } else {
          parts.push("<span><strong>Toplam Alan:</strong> " + escapeHtml(s.total_m2 || "0,000") + " m²</span>");
          if (mode === "uretim" && s.fire_orani !== undefined) {
            parts.push(
              '<span style="color:var(--fiori-crit-text);"><strong>Tahmini Fire:</strong> %' +
                escapeHtml(s.fire_orani) +
                "</span>"
            );
          }
        }
        if ((s.skipped_count || 0) > 0) {
          parts.push(
            '<span class="muted-cell">(' +
              escapeHtml(s.skipped_count) +
              " boş/toplam satırı filtrelendi)</span>"
          );
        }
        previewSummary.innerHTML = parts.join(" &bull; ");
      }

      if (previewErrorsBox) {
        if (data.errors && data.errors.length) {
          var errItems = data.errors
            .map(function (e) {
              return "<li>" + escapeHtml(e) + "</li>";
            })
            .join("");
          var extra =
            data.total_error_count > data.errors.length
              ? "<li>...ve " + (data.total_error_count - data.errors.length) + " ek hata</li>"
              : "";
          previewErrorsBox.innerHTML =
            "<strong>Önizleme Uyarıları / Eksikler:</strong><ul>" + errItems + extra + "</ul>";
          previewErrorsBox.style.display = "block";
        } else {
          previewErrorsBox.style.display = "none";
          previewErrorsBox.innerHTML = "";
        }
      }

      if (previewTbody) {
        var rows = data.preview_rows || [];
        if (!rows.length) {
          previewTbody.innerHTML =
            '<tr><td colspan="7" class="muted-cell" style="text-align:center; padding:0.75rem;">Önizlenecek geçerli satır bulunamadı. Lütfen sütun eşleştirmelerini kontrol ediniz.</td></tr>';
        } else {
          previewTbody.innerHTML = rows
            .map(function (r) {
              return (
                "<tr>" +
                '<td class="num muted-cell">#' +
                escapeHtml(r.excel_row) +
                "</td>" +
                '<td class="code-cell">' +
                escapeHtml(r.kod) +
                "</td>" +
                "<td>" +
                escapeHtml(r.olcu) +
                "</td>" +
                '<td class="num">' +
                escapeHtml(r.adet) +
                "</td>" +
                '<td class="num primary-cell">' +
                escapeHtml(r.miktar) +
                "</td>" +
                "<td>" +
                escapeHtml(r.cinsi) +
                "</td>" +
                '<td class="num">' +
                escapeHtml(r.fiyat) +
                "</td>" +
                "</tr>"
              );
            })
            .join("");
        }
      }
      updateSlabRangePreview();
    }

    function requestPreview() {
      if (!state.file || !previewUrl) return;
      var fd = new FormData();
      fd.append("excel_file", state.file);
      fd.append("sheet_name", state.sheetName);
      fd.append("kategori", state.kategori);
      fd.append("mapping_json", JSON.stringify(state.mapping));

      var kalInp = modalEl.querySelector("[data-excel-default-kal]");
      if (kalInp && kalInp.value) fd.append("kalinlik_cm", kalInp.value);
      var tasSel = modalEl.querySelector("[data-excel-tas-cinsi]");
      if (tasSel && tasSel.value) fd.append("tas_cinsi_id", tasSel.value);

      fetch(previewUrl, { method: "POST", body: fd })
        .then(function (resp) {
          return resp.json();
        })
        .then(function (data) {
          if (!data.ok) {
            showErrors([data.error || "Önizleme oluşturulamadı."]);
            return;
          }
          showErrors([]);
          renderPreview(data);
        })
        .catch(function () {
          showErrors(["Önizleme isteği sırasında ağ hatası oluştu."]);
        });
    }

    function inspectSelectedFile(file) {
      if (!file || !inspectUrl) return;
      state.file = file;
      state.busy = true;
      showErrors([]);
      updateStepVisibility();

      var fd = new FormData();
      fd.append("excel_file", file);

      fetch(inspectUrl, { method: "POST", body: fd })
        .then(function (resp) {
          return resp.json();
        })
        .then(function (data) {
          state.busy = false;
          if (!data.ok) {
            state.file = null;
            state.inspected = null;
            if (fileSummaryBar) fileSummaryBar.style.display = "none";
            showErrors([data.error || "Excel dosyası okunamadı."]);
            updateStepVisibility();
            return;
          }

          state.inspected = data;
          state.sheetName = data.default_sheet || (data.sheets[0] && data.sheets[0].name) || "";
          if (mode === "uretim") {
            state.kategori = "PLAKA";
          } else if (kategoriSelect && kategoriSelect.value) {
            state.kategori = kategoriSelect.value;
          }

          // Sayfa listesini doldur
          if (sheetSelect) {
            sheetSelect.innerHTML = data.sheets
              .map(function (sh) {
                var sel = sh.name === state.sheetName ? " selected" : "";
                return (
                  '<option value="' +
                  escapeHtml(sh.name) +
                  '"' +
                  sel +
                  ">" +
                  escapeHtml(sh.name) +
                  " (" +
                  sh.row_count +
                  " satır)</option>"
                );
              })
              .join("");
          }

          if (fileSummaryBar && fileSummaryText) {
            fileSummaryText.textContent =
              data.filename +
              " · " +
              data.sheet_count +
              " sayfa · " +
              data.total_rows +
              " satır";
            fileSummaryBar.style.display = "flex";
          }

          // Yeni dosya yüklendiğinde otomatik doldurulmuş blok no bayrağını sıfırla
          var ortakBlokInpReset = modalEl.querySelector("[data-excel-ortak-blok]");
          if (ortakBlokInpReset && ortakBlokInpReset.getAttribute("data-auto-filled") === "1") {
            ortakBlokInpReset.value = "";
            ortakBlokInpReset.removeAttribute("data-auto-filled");
            ortakBlokInpReset.removeAttribute("data-user-edited");
          }

          renderMappingControls();
          applyCategoryVisibility();
          state.step = 2;
          updateStepVisibility();
          requestPreview();
        })
        .catch(function () {
          state.busy = false;
          showErrors(["Dosya analiz edilirken beklenmeyen hata oluştu."]);
          updateStepVisibility();
        });
    }

    function openModal() {
      modalEl.style.display = "flex";
      document.body.style.overflow = "hidden";
      showErrors([]);
      applyCategoryVisibility();
      updateStepVisibility();
    }

    function closeModal() {
      modalEl.style.display = "none";
      document.body.style.overflow = "";
    }

    if (openBtn) {
      openBtn.addEventListener("click", openModal);
    }
    if (closeBtn) {
      closeBtn.addEventListener("click", closeModal);
    }
    modalEl.addEventListener("click", function (ev) {
      if (ev.target === modalEl) closeModal();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && modalEl.style.display === "flex") {
        closeModal();
      }
    });

    if (fileInput) {
      fileInput.addEventListener("change", function () {
        if (fileInput.files && fileInput.files[0]) {
          inspectSelectedFile(fileInput.files[0]);
        }
      });
    }

    if (dropzone && fileInput) {
      dropzone.addEventListener("click", function () {
        fileInput.click();
      });
      dropzone.addEventListener("dragover", function (ev) {
        ev.preventDefault();
        dropzone.classList.add("is-dragover");
      });
      dropzone.addEventListener("dragleave", function () {
        dropzone.classList.remove("is-dragover");
      });
      dropzone.addEventListener("drop", function (ev) {
        ev.preventDefault();
        dropzone.classList.remove("is-dragover");
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files[0]) {
          inspectSelectedFile(ev.dataTransfer.files[0]);
        }
      });
    }

    if (changeFileBtn && fileInput) {
      changeFileBtn.addEventListener("click", function () {
        fileInput.value = "";
        fileInput.click();
      });
    }

    if (sheetSelect) {
      sheetSelect.addEventListener("change", function () {
        state.sheetName = sheetSelect.value;
        renderMappingControls();
        requestPreview();
      });
    }

    if (kategoriSelect) {
      kategoriSelect.addEventListener("change", function () {
        state.kategori = kategoriSelect.value;
        renderMappingControls();
        applyCategoryVisibility();
        requestPreview();
      });
    }

    // Adım 4 koşullu alan dinleyicileri
    var fiyatBirimSel = modalEl.querySelector("[data-excel-fiyat-birimi]");
    if (fiyatBirimSel) {
      fiyatBirimSel.addEventListener("change", function () {
        fiyatBirimSel.setAttribute("data-user-touched", "1");
      });
    }
    var alisTipiSel = modalEl.querySelector("[data-excel-alis-tipi]");
    if (alisTipiSel) {
      alisTipiSel.addEventListener("change", applyCategoryVisibility);
    }
    var faturaDurumSel = modalEl.querySelector("[data-excel-fatura-durumu]");
    if (faturaDurumSel) {
      faturaDurumSel.addEventListener("change", applyCategoryVisibility);
    }

    var ortakBlokField = modalEl.querySelector("[data-excel-ortak-blok]");
    if (ortakBlokField) {
      ortakBlokField.addEventListener("input", function () {
        if (ortakBlokField.value.trim()) {
          ortakBlokField.setAttribute("data-user-edited", "1");
          ortakBlokField.removeAttribute("data-auto-filled");
        } else {
          ortakBlokField.removeAttribute("data-user-edited");
          ortakBlokField.removeAttribute("data-auto-filled");
        }
      });
    }

    modalEl
      .querySelectorAll("[data-excel-start-no], [data-excel-excl-no], [data-excel-ortak-blok]")
      .forEach(function (inp) {
        inp.addEventListener("input", updateSlabRangePreview);
      });

    // Üretim modunda TCMB USD kuru otomatik çekimi
    if (mode === "uretim" && rateApiUrl) {
      var pbSel = modalEl.querySelector("[data-excel-fason-pb]");
      var dateInp = modalEl.querySelector("[data-excel-fason-date]");
      var kurInp = modalEl.querySelector("[data-excel-fason-kur]");
      var kurWrap = modalEl.querySelector("[data-excel-fason-kur-wrap]");
      var refreshUretimKur = function () {
        if (!pbSel || !kurInp) return;
        var pb = pbSel.value || "TRY";
        if (kurWrap) kurWrap.style.display = pb === "USD" ? "none" : "";
        if (pb === "USD") {
          kurInp.value = "1,0000";
          return;
        }
        var dt = dateInp ? dateInp.value : "";
        fetch(rateApiUrl + "?para_birimi=" + encodeURIComponent(pb) + "&tarih=" + encodeURIComponent(dt))
          .then(function (r) {
            return r.json();
          })
          .then(function (d) {
            if (d && d.kur) kurInp.value = d.kur;
          })
          .catch(function () {});
      };
      if (pbSel) pbSel.addEventListener("change", refreshUretimKur);
      if (dateInp) dateInp.addEventListener("change", refreshUretimKur);
      refreshUretimKur();
    }

    // Adım gezintisi
    stepPills.forEach(function (btn) {
      btn.addEventListener("click", function () {
        var targetStep = parseInt(btn.getAttribute("data-excel-step-btn"), 10);
        goToStep(targetStep);
      });
    });

    if (prevBtn) {
      prevBtn.addEventListener("click", function () {
        goToStep(state.step - 1);
      });
    }

    if (nextBtn) {
      nextBtn.addEventListener("click", function () {
        if (state.step === 3 && state.lastPreview && state.lastPreview.total_error_count > 0) {
          showErrors(state.lastPreview.errors);
          return;
        }
        goToStep(state.step + 1);
      });
    }

    if (form) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (!state.file || state.busy) {
          showErrors(["Lütfen önce bir Excel dosyası yükleyiniz."]);
          return;
        }
        syncMappingHidden();
        state.busy = true;
        showErrors([]);
        if (submitBtn) {
          submitBtn.disabled = true;
          submitBtn.textContent = "İçe Aktarılıyor...";
        }

        var fd = new FormData(form);
        fd.set("excel_file", state.file, state.file.name);
        fd.set("sheet_name", state.sheetName);
        fd.set("kategori", state.kategori);
        fd.set("mapping_json", JSON.stringify(state.mapping));
        fd.set("ajax", "1");

        fetch(commitUrl || form.getAttribute("action"), {
          method: "POST",
          body: fd,
          headers: { "X-Requested-With": "XMLHttpRequest" },
        })
          .then(function (resp) {
            return resp.json().then(function (body) {
              return { status: resp.status, body: body };
            });
          })
          .then(function (res) {
            state.busy = false;
            if (submitBtn) {
              submitBtn.disabled = false;
              submitBtn.textContent =
                mode === "uretim" ? "Kesimi Tamamla & Plakaları Üret" : "Stokları İçe Aktar";
            }
            if (!res.body || !res.body.ok) {
              showErrors((res.body && res.body.errors) || ["İçe aktarma tamamlanamadı."]);
              return;
            }
            window.location.href = res.body.redirect_url || window.location.href;
          })
          .catch(function () {
            state.busy = false;
            if (submitBtn) {
              submitBtn.disabled = false;
              submitBtn.textContent =
                mode === "uretim" ? "Kesimi Tamamla & Plakaları Üret" : "Stokları İçe Aktar";
            }
            showErrors(["Sunucu ile iletişim sırasında hata oluştu."]);
          });
      });
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-excel-wizard]").forEach(initExcelWizard);
    try {
      var params = new URLSearchParams(window.location.search);
      if (params.get("open_excel") === "1") {
        var btn = document.getElementById("btnOpenExcelImportModal");
        if (btn) btn.click();
      }
    } catch (_) {}
  });
})();
