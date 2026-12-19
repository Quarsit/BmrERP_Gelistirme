/**
 * MermerERP — Çek & Senet Durum Aksiyon Modalları, Koçan Zayi ve Dinamik Form Etkileşimi
 */
(function () {
  "use strict";

  function init() {
    function openModal(el) {
      if (!el) return;
      el.style.display = "flex";
      const focusEl = el.querySelector(
        "select:not([disabled]), textarea, input:not([type=hidden]):not([type=date])"
      );
      if (focusEl) {
        setTimeout(() => focusEl.focus(), 40);
      }
    }

    function closeModal(el) {
      if (el) el.style.display = "none";
    }

    document.querySelectorAll(".js-cs-close-modal").forEach((btn) => {
      btn.addEventListener("click", () => {
        const backdrop = btn.closest(".fiori-modal-backdrop");
        closeModal(backdrop);
      });
    });

    document.querySelectorAll(".fiori-modal-backdrop[data-cs-modal]").forEach((backdrop) => {
      backdrop.addEventListener("click", (ev) => {
        if (ev.target === backdrop) closeModal(backdrop);
      });
    });

    // 1) Tahsil Et / Öde Modalı
    const settleModal = document.getElementById("csSettleModal");
    const settleForm = document.getElementById("csSettleForm");
    const settleTitle = document.getElementById("csSettleTitle");
    const settleSummary = document.getElementById("csSettleSummary");
    const settleKb = document.getElementById("cs_settle_kb");
    const settleSubmit = document.getElementById("csSettleSubmit");

    document.querySelectorAll(".js-cs-settle").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!settleModal || !settleForm) return;
        const isAlinan = (btn.dataset.yon || "ALINAN") === "ALINAN";
        settleForm.action = btn.dataset.url || "";
        if (settleTitle) {
          settleTitle.textContent = isAlinan ? "Çek / Senet Tahsil Et" : "Verilen Çek / Senet Öde";
        }
        if (settleSubmit) {
          settleSubmit.textContent = isAlinan ? "Tahsil Et ve Hesaba İşle" : "Öde ve Hesaptan Düş";
        }
        if (settleSummary) {
          settleSummary.textContent =
            (btn.dataset.summary || "") +
            (isAlinan
              ? " — Tutar seçilen Kasa/Banka hesabına giriş yapılır (cari bakiye değişmez)."
              : " — Tutar seçilen Kasa/Banka hesabından KMH/eksi kasa kontrolüyle düşülür.");
        }
        if (settleKb) {
          settleKb.value = btn.dataset.kbId || "";
        }
        openModal(settleModal);
      });
    });

    // 2) Bankaya Tahsile Ver Modalı
    const bankModal = document.getElementById("csBankModal");
    const bankForm = document.getElementById("csBankForm");
    const bankSummary = document.getElementById("csBankSummary");
    const bankSelect = document.getElementById("cs_bank_kb");

    document.querySelectorAll(".js-cs-bank").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!bankModal || !bankForm) return;
        bankForm.action = btn.dataset.url || "";
        if (bankSummary) bankSummary.textContent = btn.dataset.summary || "";
        if (bankSelect) bankSelect.value = btn.dataset.kbId || "";
        openModal(bankModal);
      });
    });

    // 3) Ciro Et Modalı
    const endorseModal = document.getElementById("csEndorseModal");
    const endorseForm = document.getElementById("csEndorseForm");
    const endorseSummary = document.getElementById("csEndorseSummary");
    const endorseSelect = document.getElementById("cs_ciro_cari_id");

    document.querySelectorAll(".js-cs-endorse").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!endorseModal || !endorseForm) return;
        endorseForm.action = btn.dataset.url || "";
        if (endorseSummary) endorseSummary.textContent = btn.dataset.summary || "";
        const ownerCariId = String(btn.dataset.cariId || "");
        if (endorseSelect) {
          endorseSelect.value = "";
          Array.from(endorseSelect.options).forEach((opt) => {
            if (!opt.value) return;
            const isSame = ownerCariId !== "" && opt.value === ownerCariId;
            opt.disabled = isSame;
            opt.hidden = isSame;
          });
        }
        openModal(endorseModal);
      });
    });

    // 4) Karşılıksız İşaretle Modalı
    const bounceModal = document.getElementById("csBounceModal");
    const bounceForm = document.getElementById("csBounceForm");
    const bounceSummary = document.getElementById("csBounceSummary");
    const bounceWarn = document.getElementById("csBounceWarn");
    const bounceReason = document.getElementById("cs_bounce_gerekce");

    document.querySelectorAll(".js-cs-bounce").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!bounceModal || !bounceForm) return;
        bounceForm.action = btn.dataset.url || "";
        if (bounceSummary) bounceSummary.textContent = btn.dataset.summary || "";
        const isEndorsed = btn.dataset.durum === "CIRO_EDILDI";
        if (bounceWarn) {
          bounceWarn.textContent = isEndorsed
            ? "DİKKAT: Bu çek ciro edilmiş! Müşterinin carisine BORÇ kaydı açılacak ve ciro edilen tedarikçinin carisine de otomatik ALACAK kaydı işlenecektir."
            : "DİKKAT: Müşterinin carisine tutar kadar BORÇ (Karşılıksız Çek/Senet) hareketi işlenecek ve denetim kaydı tutulacaktır.";
        }
        if (bounceReason) bounceReason.value = "";
        openModal(bounceModal);
      });
    });

    // 5) İade / İptal Modalı
    const cancelModal = document.getElementById("csCancelModal");
    const cancelForm = document.getElementById("csCancelForm");
    const cancelSummary = document.getElementById("csCancelSummary");
    const cancelReason = document.getElementById("cs_cancel_gerekce");

    document.querySelectorAll(".js-cs-cancel").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!cancelModal || !cancelForm) return;
        cancelForm.action = btn.dataset.url || "";
        if (cancelSummary) cancelSummary.textContent = btn.dataset.summary || "";
        if (cancelReason) cancelReason.value = "";
        openModal(cancelModal);
      });
    });

    // 6) Koçan Zayi / İptal Yaprak Modalı (kocan_detail.html)
    const zayiModal = document.getElementById("csZayiModal");
    const zayiYaprakInput = document.getElementById("cs_zayi_yaprak_no");
    const zayiSummary = document.getElementById("csZayiSummary");
    const zayiReason = document.getElementById("cs_zayi_gerekce");

    document.querySelectorAll(".js-kocan-zayi").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!zayiModal) return;
        const yno = btn.dataset.yaprakNo || "";
        if (zayiYaprakInput) zayiYaprakInput.value = yno;
        if (zayiSummary) zayiSummary.textContent = `Yaprak No: ${yno}`;
        if (zayiReason) zayiReason.value = "";
        openModal(zayiModal);
      });
    });

    // 6B) Koçan Oluşturma Banka → Para Birimi Ön-Seçimi & Düzenle Modalı (kocanlar_list.html)
    const ckBankaSel = document.getElementById("ck_banka");
    const ckPbSel = document.getElementById("ck_para_birimi");
    if (ckBankaSel && ckPbSel) {
      ckBankaSel.addEventListener("change", () => {
        const opt = ckBankaSel.options[ckBankaSel.selectedIndex];
        if (opt && opt.dataset.pb) {
          ckPbSel.value = opt.dataset.pb;
        }
      });
    }

    const kocanEditModal = document.getElementById("csKocanEditModal");
    const kocanEditForm = document.getElementById("csKocanEditForm");
    const kocanEditAd = document.getElementById("ck_edit_ad");
    const kocanEditPb = document.getElementById("ck_edit_pb");
    const kocanEditPbHelp = document.getElementById("ck_edit_pb_help");
    const kocanEditTarih = document.getElementById("ck_edit_tarih");
    const kocanEditAciklama = document.getElementById("ck_edit_aciklama");

    document.querySelectorAll(".js-edit-kocan").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!kocanEditModal || !kocanEditForm) return;
        kocanEditForm.action = btn.dataset.url || "";
        if (kocanEditAd) kocanEditAd.value = btn.dataset.ad || "";
        if (kocanEditPb) {
          kocanEditPb.value = btn.dataset.pb || "TRY";
          const kesilen = Number(btn.dataset.kesilen || "0");
          if (kocanEditPbHelp) {
            if (kesilen > 0) {
              kocanEditPbHelp.textContent = "Bu koçandan çek kesildiği için döviz değiştirilemez.";
              kocanEditPbHelp.style.display = "block";
            } else {
              kocanEditPbHelp.style.display = "none";
            }
          }
        }
        if (kocanEditTarih) kocanEditTarih.value = btn.dataset.tarih || "";
        if (kocanEditAciklama) kocanEditAciklama.value = btn.dataset.aciklama || "";
        openModal(kocanEditModal);
      });
    });

    // 7) Yeni Çek / Senet Formu — Döviz → Banka → Çek Koçanı Kaskad Akışı & Salt Okunur Sıra No
    const turSel = document.getElementById("cs_evrak_turu");
    const yonSel = document.getElementById("cs_yon");
    const cariLabel = document.getElementById("cs_cari_label");
    const submitBtn = document.getElementById("cs_submit_btn");
    const cariSelectForm = document.getElementById("cs_kesideci_cari_id");
    const pbSelectForm = document.getElementById("cs_para_birimi");
    const pbHelp = document.getElementById("cs_pb_help");
    const belgeNoInput = document.getElementById("cs_belge_no");
    const belgeNoHelp = document.getElementById("cs_belge_no_help");

    const alinanBankWrap = document.getElementById("cs_alinan_cek_bank_wrap");
    const alinanSubeWrap = document.getElementById("cs_alinan_cek_sube_wrap");
    const verilenBankWrap = document.getElementById("cs_verilen_cek_bank_wrap");
    const verilenKocanWrap = document.getElementById("cs_verilen_cek_kocan_wrap");

    const bankaInput = document.getElementById("cs_banka_adi");
    const subeInput = document.getElementById("cs_sube_adi");
    const ownBankSelect = document.getElementById("cs_kasa_banka_hesap_id");
    const bankaInfo = document.getElementById("cs_banka_info");
    const kocanSelect = document.getElementById("cs_kocan_id");
    const kocanInfo = document.getElementById("cs_kocan_info");
    const bankaDataEl = document.getElementById("csBankaData");
    const kocanDataEl = document.getElementById("csKocanData");

    let allBankalar = [];
    if (bankaDataEl) {
      try {
        allBankalar = JSON.parse(bankaDataEl.textContent || "[]");
      } catch (_) {
        allBankalar = [];
      }
    }

    let allKocanlar = [];
    if (kocanDataEl) {
      try {
        allKocanlar = JSON.parse(kocanDataEl.textContent || "[]");
      } catch (_) {
        allKocanlar = [];
      }
    }

    function getActivePb() {
      return pbSelectForm && pbSelectForm.value ? String(pbSelectForm.value).toUpperCase() : "TRY";
    }

    function isVerilenCekActive() {
      const yonVal = yonSel ? String(yonSel.value || "").toUpperCase() : "ALINAN";
      const turVal = turSel ? String(turSel.value || "").toUpperCase() : "CEK";
      return yonVal === "VERILEN" && turVal === "CEK";
    }

    function setBelgeNoReadOnly(isLocked) {
      if (!belgeNoInput) return;
      belgeNoInput.readOnly = isLocked;
      if (isLocked) {
        belgeNoInput.style.background = "var(--sap-bg-subtle, #f1f5f9)";
        belgeNoInput.style.cursor = "not-allowed";
      } else {
        belgeNoInput.style.background = "";
        belgeNoInput.style.cursor = "";
      }
    }

    function applySelectedKocan() {
      if (!kocanSelect) return;
      const opt = kocanSelect.options[kocanSelect.selectedIndex];
      if (!opt || !opt.value) {
        if (kocanInfo) {
          kocanInfo.textContent =
            "Koçan seçildiğinde sıradaki boş yaprak numarası otomatik ve salt okunur atanır.";
        }
        if (belgeNoInput && isVerilenCekActive()) belgeNoInput.value = "";
        if (belgeNoHelp) belgeNoHelp.style.display = "none";
        return;
      }
      const nextNo = opt.dataset.nextNo || "";
      const kocanPb = opt.dataset.pb || getActivePb();
      const kalan = opt.dataset.kalan || "0";
      const toplam = opt.dataset.toplam || "0";
      if (kocanInfo) {
        kocanInfo.innerHTML = `<strong>[${kocanPb}] Kalan Yaprak: ${kalan} / ${toplam}</strong>${nextNo ? ` &bull; Sıradaki No: <code>${nextNo}</code>` : ""}`;
      }
      if (belgeNoInput) {
        belgeNoInput.value = nextNo;
      }
      if (belgeNoHelp && nextNo) {
        belgeNoHelp.textContent = `Otomatik koçan yaprağı — salt okunur (${kalan}/${toplam} kaldı)`;
        belgeNoHelp.style.display = "block";
      }
    }

    function rebuildKocanOptions(preserveKocanId) {
      if (!kocanSelect || !ownBankSelect) return;
      const activePb = getActivePb();
      const bankId = String(ownBankSelect.value || "");
      kocanSelect.innerHTML = "";

      if (!bankId) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "Önce banka seçiniz...";
        kocanSelect.appendChild(opt);
        applySelectedKocan();
        return;
      }

      const matching = allKocanlar.filter(
        (k) =>
          String(k.banka_id) === bankId &&
          String(k.para_birimi || "TRY").toUpperCase() === activePb &&
          Number(k.kalan) > 0
      );

      if (matching.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = `Bu bankada ${activePb} dövizinde boş yapraklı koçan yok`;
        kocanSelect.appendChild(opt);
        if (kocanInfo) {
          kocanInfo.textContent = `${activePb} dövizinde aktif çek koçanı tanımlayınız.`;
        }
        if (belgeNoInput) belgeNoInput.value = "";
        if (belgeNoHelp) belgeNoHelp.style.display = "none";
        return;
      }

      const emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = "Çek koçanı seçiniz...";
      kocanSelect.appendChild(emptyOpt);

      matching.forEach((k) => {
        const pb = String(k.para_birimi || "TRY").toUpperCase();
        const opt = document.createElement("option");
        opt.value = String(k.id);
        opt.dataset.nextNo = k.siradaki_no || "";
        opt.dataset.pb = pb;
        opt.dataset.kalan = String(k.kalan);
        opt.dataset.toplam = String(k.toplam);
        opt.textContent = `${k.kocan_adi} [${pb}] — Kalan: ${k.kalan}/${k.toplam} (Sıradaki: ${k.siradaki_no})`;
        kocanSelect.appendChild(opt);
      });

      if (preserveKocanId && matching.some((k) => String(k.id) === String(preserveKocanId))) {
        kocanSelect.value = String(preserveKocanId);
      } else if (matching.length === 1) {
        kocanSelect.value = String(matching[0].id);
      }
      applySelectedKocan();
    }

    function rebuildVerilenBankOptions(preserveBankId, preserveKocanId) {
      if (!ownBankSelect) return;
      const activePb = getActivePb();

      // Yalnızca seçili para biriminde boş yaprağı kalan aktif koçanı bulunan çek karneli bankalar
      const kocanByBank = new Map();
      allKocanlar.forEach((k) => {
        if (String(k.para_birimi || "TRY").toUpperCase() === activePb && Number(k.kalan) > 0) {
          const bid = String(k.banka_id);
          const prev = kocanByBank.get(bid) || { count: 0, kalan: 0 };
          prev.count += 1;
          prev.kalan += Number(k.kalan);
          kocanByBank.set(bid, prev);
        }
      });

      const matchingBanks = allBankalar.filter((b) => kocanByBank.has(String(b.id)));
      ownBankSelect.innerHTML = "";

      if (matchingBanks.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "Seçili para biriminde aktif çek koçanı tanımlı banka bulunamadı";
        ownBankSelect.appendChild(opt);
        if (bankaInfo) {
          bankaInfo.style.color = "#aa0808";
          bankaInfo.textContent = `Seçili para biriminde (${activePb}) aktif çek koçanı tanımlı banka bulunamadı.`;
        }
        rebuildKocanOptions("");
        return;
      }

      if (bankaInfo) {
        bankaInfo.style.color = "";
        bankaInfo.textContent = `${activePb} dövizinde boş yapraklı koçanı olan ${matchingBanks.length} banka listeleniyor.`;
      }

      const emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = `${activePb} çek koçanlı banka seçiniz...`;
      ownBankSelect.appendChild(emptyOpt);

      matchingBanks.forEach((b) => {
        const stat = kocanByBank.get(String(b.id));
        const opt = document.createElement("option");
        opt.value = String(b.id);
        opt.dataset.pb = b.para_birimi || activePb;
        opt.textContent = `${b.label} (${stat.count} koçan · ${stat.kalan} boş yaprak)`;
        ownBankSelect.appendChild(opt);
      });

      if (preserveBankId && matchingBanks.some((b) => String(b.id) === String(preserveBankId))) {
        ownBankSelect.value = String(preserveBankId);
      } else if (matchingBanks.length === 1) {
        ownBankSelect.value = String(matchingBanks[0].id);
      }

      rebuildKocanOptions(preserveKocanId);
    }

    function syncFormVisibility(isInitialLoad) {
      if (!yonSel) return;
      const yonVal = String(yonSel.value || "").toUpperCase();
      const turVal = turSel ? String(turSel.value || "").toUpperCase() : "CEK";
      const isVerilen = yonVal === "VERILEN";
      const isCek = turVal === "CEK";

      if (cariLabel) {
        cariLabel.innerHTML = isVerilen
          ? 'Verilen Cari (Tedarikçi / Alacaklı) <span class="req">*</span>'
          : 'Alınan Cari (Müşteri / Borçlu) <span class="req">*</span>';
      }

      if (submitBtn) {
        submitBtn.textContent = isVerilen ? "Verilen Evrakı Kaydet" : "Portföye Kaydet";
      }

      const showAlinanCek = isCek && !isVerilen;
      const showVerilenCek = isCek && isVerilen;

      // Fiziksel Çek / Senet No yalnızca VERILEN + CEK için salt okunur (readonly)
      setBelgeNoReadOnly(showVerilenCek);
      if (pbHelp) pbHelp.style.display = showVerilenCek ? "block" : "none";

      if (alinanBankWrap) alinanBankWrap.style.display = showAlinanCek ? "" : "none";
      if (alinanSubeWrap) alinanSubeWrap.style.display = showAlinanCek ? "" : "none";
      if (bankaInput) {
        bankaInput.required = showAlinanCek;
        bankaInput.disabled = !showAlinanCek;
        if (!showAlinanCek && !isInitialLoad) bankaInput.value = "";
      }
      if (subeInput) {
        subeInput.disabled = !showAlinanCek;
        if (!showAlinanCek && !isInitialLoad) subeInput.value = "";
      }

      if (verilenBankWrap) verilenBankWrap.style.display = showVerilenCek ? "" : "none";
      if (verilenKocanWrap) verilenKocanWrap.style.display = showVerilenCek ? "" : "none";
      if (ownBankSelect) {
        ownBankSelect.required = showVerilenCek;
        ownBankSelect.disabled = !showVerilenCek;
      }
      if (kocanSelect) {
        kocanSelect.required = showVerilenCek;
        kocanSelect.disabled = !showVerilenCek;
      }

      if (showVerilenCek) {
        const initBankId = isInitialLoad
          ? (ownBankSelect && ownBankSelect.dataset.initialBanka) || ""
          : (ownBankSelect && ownBankSelect.value) || "";
        const initKocanId = isInitialLoad
          ? (kocanSelect && kocanSelect.dataset.initialKocan) || ""
          : (kocanSelect && kocanSelect.value) || "";
        rebuildVerilenBankOptions(initBankId, initKocanId);
      } else {
        if (belgeNoHelp) belgeNoHelp.style.display = "none";
      }
    }

    if (yonSel) {
      yonSel.addEventListener("change", () => syncFormVisibility(false));
    }
    if (turSel) {
      turSel.addEventListener("change", () => syncFormVisibility(false));
    }
    if (pbSelectForm) {
      pbSelectForm.addEventListener("change", () => {
        if (isVerilenCekActive()) {
          rebuildVerilenBankOptions(ownBankSelect ? ownBankSelect.value : "", "");
        }
      });
    }
    if (ownBankSelect) {
      ownBankSelect.addEventListener("change", () => {
        rebuildKocanOptions("");
      });
    }
    if (kocanSelect) {
      kocanSelect.addEventListener("change", () => applySelectedKocan());
    }
    if (cariSelectForm && pbSelectForm) {
      cariSelectForm.addEventListener("change", () => {
        const opt = cariSelectForm.options[cariSelectForm.selectedIndex];
        if (opt && opt.dataset.pb) {
          pbSelectForm.value = opt.dataset.pb;
          if (isVerilenCekActive()) {
            rebuildVerilenBankOptions(ownBankSelect ? ownBankSelect.value : "", "");
          }
        }
      });
    }
    if (yonSel || turSel) {
      syncFormVisibility(true);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
