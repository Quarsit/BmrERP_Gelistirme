/**
 * MermerERP — Kapsamlı Cari Hareket Ekle/Düzenle Modalı, Kişiler & Temaslar Etkileşimi
 */
(function () {
  "use strict";

  const modal = document.getElementById("cariHareketModal");
  const form = document.getElementById("cariHareketForm");
  const titleEl = document.getElementById("cariHareketModalTitle");
  const submitBtn = document.getElementById("cm_submit_btn");
  const yonBanner = document.getElementById("cariModalYonBanner");
  const yonTitle = document.getElementById("cariModalYonTitle");
  const yonDesc = document.getElementById("cariModalYonDesc");

  const cariSelect = document.getElementById("cm_cari_id");
  const tipSelect = document.getElementById("cm_islem_alt_tipi");
  const tarihInput = document.getElementById("cm_tarih");
  const vadeInput = document.getElementById("cm_vade_tarihi");
  const tutarInput = document.getElementById("cm_tutar");
  const pbSelect = document.getElementById("cm_para_birimi");
  const belgeInput = document.getElementById("cm_belge_no");
  const sozlesmeCheck = document.getElementById("cm_sozlesme_kuru_mu");
  const kurInput = document.getElementById("cm_uygulanan_kur");
  const kurBadge = document.getElementById("cm_kur_badge");

  const kbWrap = document.getElementById("cm_kb_wrap");
  const kbSelect = document.getElementById("cm_kasa_banka_hesap_id");
  const kbPreview = document.getElementById("cm_kb_preview");

  const karsiWrap = document.getElementById("cm_karsi_cari_wrap");
  const karsiSelect = document.getElementById("cm_karsi_cari_id");
  const karsiReq = document.getElementById("cm_karsi_req");
  const karsiHelp = document.getElementById("cm_karsi_help");

  const kapatilacakSelect = document.getElementById("cm_kapatilacak_belge");
  const siparisSelect = document.getElementById("cm_bagli_siparis_id");
  const aciklamaInput = document.getElementById("cm_aciklama");
  const kurFarkinaTabiCheck = document.getElementById("cm_kur_farkina_tabi");
  const avansAktarimWrap = document.getElementById("cm_avans_aktarim_wrap");
  const kaynakSiparisSelect = document.getElementById("cm_kaynak_siparis_id");
  const hedefSiparisSelect = document.getElementById("cm_hedef_siparis_id");
  const docLinksWrap = document.getElementById("cm_doc_links_wrap");
  const cekSenetWrap = document.getElementById("cm_ceksenet_wrap");
  const cekTurSelect = document.getElementById("cm_cek_evrak_turu");
  const cekBankaInput = document.getElementById("cm_cek_banka_adi");
  const cekSubeInput = document.getElementById("cm_cek_sube_adi");
  const cekHesapInput = document.getElementById("cm_cek_hesap_no");

  const accountsDataEl = document.getElementById("cariModalAccountsData");
  let allAccounts = [];
  if (accountsDataEl) {
    try {
      allAccounts = JSON.parse(accountsDataEl.textContent || "[]");
    } catch (_) {
      allAccounts = [];
    }
  }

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

  function formatTrMoney(num, pb) {
    const f = num.toLocaleString("tr-TR", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    return `${f} ${pb || "TRY"}`;
  }

  function formatTrRate(num) {
    return num.toLocaleString("tr-TR", {
      minimumFractionDigits: 4,
      maximumFractionDigits: 4,
    });
  }

  function getSelectedOptionMeta() {
    if (!tipSelect) return { yon: "ALACAK", kasa: false, kbTuru: "", karsi: "yok" };
    const opt = tipSelect.options[tipSelect.selectedIndex];
    if (!opt) return { yon: "ALACAK", kasa: false, kbTuru: "", karsi: "yok" };
    return {
      yon: opt.dataset.yon || "ALACAK",
      kasa: opt.dataset.kasa === "1",
      kbTuru: opt.dataset.kbTuru || "",
      karsi: opt.dataset.karsi || "yok",
    };
  }

  function syncDirectionAndConditionalFields() {
    const meta = getSelectedOptionMeta();

    const isOrderAdvTransfer = tipSelect && tipSelect.value === "SIPARIS_AVANS_AKTARIM";
    const isCekSenet =
      tipSelect && (tipSelect.value === "ALINAN_CEK" || tipSelect.value === "VERILEN_CEK");

    // 1. Dinamik BORÇ / ALACAK Yön Bandı
    if (yonBanner && yonTitle && yonDesc) {
      if (isOrderAdvTransfer) {
        yonBanner.className = "cari-direction-banner cari-direction-banner--alacak";
        yonTitle.textContent = "SİPARİŞ AVANS AKTARIMI";
        yonDesc.textContent = "Genel cari bakiye değişmez; kaynak siparişteki avans hedef aktif siparişe aktarılır.";
      } else if (meta.yon === "BORC") {
        yonBanner.className = "cari-direction-banner cari-direction-banner--borc";
        yonTitle.textContent = "BORÇ";
        yonDesc.textContent = "Carinin bize olan borcu artar (veya tedarikçiye olan borcumuz azalır).";
      } else {
        yonBanner.className = "cari-direction-banner cari-direction-banner--alacak";
        yonTitle.textContent = "ALACAK";
        yonDesc.textContent = "Cariye borcumuz artar / müşterinin bize olan borcu azalır.";
      }
    }

    // 1B. Sipariş Avans Aktarımı Koşullu Paneli
    if (avansAktarimWrap) {
      avansAktarimWrap.style.display = isOrderAdvTransfer ? "block" : "none";
      if (kaynakSiparisSelect) kaynakSiparisSelect.required = isOrderAdvTransfer;
      if (hedefSiparisSelect) hedefSiparisSelect.required = isOrderAdvTransfer;
      if (!isOrderAdvTransfer) {
        if (kaynakSiparisSelect) kaynakSiparisSelect.value = "";
        if (hedefSiparisSelect) hedefSiparisSelect.value = "";
      }
    }
    if (docLinksWrap) {
      if (kapatilacakSelect && kapatilacakSelect.closest(".fiori-field")) {
        kapatilacakSelect.closest(".fiori-field").style.display = isOrderAdvTransfer ? "none" : "";
      }
      if (siparisSelect && siparisSelect.closest(".fiori-field")) {
        siparisSelect.closest(".fiori-field").style.display = isOrderAdvTransfer ? "none" : "";
      }
    }

    // 1C. Çek / Senet Portföy Koşullu Paneli
    if (cekSenetWrap) {
      cekSenetWrap.style.display = isCekSenet ? "block" : "none";
      if (!isCekSenet) {
        if (cekTurSelect) cekTurSelect.value = "CEK";
        if (cekBankaInput) cekBankaInput.value = "";
        if (cekSubeInput) cekSubeInput.value = "";
        if (cekHesapInput) cekHesapInput.value = "";
      }
    }

    // 2. Kasa / Banka Alanı Görünürlüğü
    if (kbWrap && kbSelect) {
      kbWrap.style.display = meta.kasa ? "block" : "none";
      kbSelect.required = meta.kasa;
      if (!meta.kasa) {
        kbSelect.value = "";
      } else {
        rebuildKasaBankaOptions(kbSelect.value);
      }
    }

    // 3. Karşı Cari Alanı Görünürlüğü
    if (karsiWrap && karsiSelect) {
      const showKarsi = meta.karsi === "zorunlu" || meta.karsi === "opsiyonel";
      karsiWrap.style.display = showKarsi ? "block" : "none";
      karsiSelect.required = meta.karsi === "zorunlu";
      if (karsiReq) {
        karsiReq.style.display = meta.karsi === "zorunlu" ? "inline" : "none";
      }
      if (karsiHelp) {
        karsiHelp.textContent =
          meta.karsi === "zorunlu"
            ? "Zorunlu: Seçilen karşı cariye ters yönlü ALACAK hareketi eşzamanlı yazılır."
            : "Opsiyonel: Seçilirse karşı cariye ters yönlü BORÇ mahsup hareketi eşzamanlı yazılır.";
      }
      if (!showKarsi) {
        karsiSelect.value = "";
      } else {
        filterKarsiCariSelf();
      }
    }

    updateKbPreview();
  }

  function filterKarsiCariSelf() {
    if (!karsiSelect || !cariSelect) return;
    const currentId = String(cariSelect.value || "");
    Array.from(karsiSelect.options).forEach((opt) => {
      if (!opt.value) return;
      const isSame = currentId !== "" && opt.value === currentId;
      opt.disabled = isSame;
      opt.hidden = isSame;
      if (isSame && karsiSelect.value === opt.value) {
        karsiSelect.value = "";
      }
    });
  }

  function rebuildKasaBankaOptions(preserveValue) {
    if (!kbSelect) return;
    const activePb = (pbSelect && pbSelect.value ? pbSelect.value : "TRY").toUpperCase();
    const sameList = allAccounts.filter((a) => (a.pb || "TRY").toUpperCase() === activePb);
    const diffList = allAccounts.filter((a) => (a.pb || "TRY").toUpperCase() !== activePb);

    kbSelect.innerHTML = "";
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "Kasa / Banka hesabı seçiniz...";
    kbSelect.appendChild(blank);

    if (sameList.length > 0) {
      const grpSame = document.createElement("optgroup");
      grpSame.label = `Aynı döviz (${activePb})`;
      sameList.forEach((a) => {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.dataset.pb = a.pb;
        opt.textContent = `${a.ad} [${a.tip}] — Kullanılabilir: ${a.kullanilabilir}`;
        grpSame.appendChild(opt);
      });
      kbSelect.appendChild(grpSame);
    }

    if (diffList.length > 0) {
      const grpDiff = document.createElement("optgroup");
      grpDiff.label = "Farklı döviz — kurla çevrilir";
      diffList.forEach((a) => {
        const opt = document.createElement("option");
        opt.value = a.id;
        opt.dataset.pb = a.pb;
        opt.textContent = `${a.ad} (${a.pb}) [${a.tip}] — Kullanılabilir: ${a.kullanilabilir}`;
        grpDiff.appendChild(opt);
      });
      kbSelect.appendChild(grpDiff);
    }

    if (preserveValue) {
      kbSelect.value = String(preserveValue);
    }
    updateKbPreview();
  }

  function updateKbPreview() {
    if (!kbPreview || !kbSelect || !pbSelect || !tutarInput || !kurInput) return;
    const selectedOpt = kbSelect.options[kbSelect.selectedIndex];
    const kbPb = selectedOpt && selectedOpt.dataset.pb ? selectedOpt.dataset.pb.toUpperCase() : "";
    const cariPb = (pbSelect.value || "TRY").toUpperCase();
    const amt = parseTrNum(tutarInput.value);
    const kur = parseTrNum(kurInput.value);

    if (!kbPb) {
      kbPreview.textContent = "Hesap seçildiğinde bakiye etkisi hesaplanır.";
      return;
    }
    if (kbPb === cariPb) {
      kbPreview.textContent =
        amt > 0
          ? `Hesaba doğrudan işlenecek: ${formatTrMoney(amt, kbPb)}`
          : `Aynı döviz (${kbPb}) — çevrim gerekmez.`;
      return;
    }
    if (amt <= 0) {
      kbPreview.textContent = `Farklı döviz (${cariPb} → ${kbPb}) — tutar girildiğinde çevrim gösterilir.`;
      return;
    }
    if (cariPb !== "TRY" && kbPb === "TRY" && kur > 0) {
      const converted = amt * kur;
      kbPreview.textContent = `Kurla çevrilir: ${formatTrMoney(converted, "TRY")} (1 ${cariPb} = ${formatTrRate(kur)} ₺)`;
    } else if (cariPb === "TRY" && kbPb !== "TRY" && kur > 0) {
      const converted = amt / kur;
      kbPreview.textContent = `Kurla çevrilir: ${formatTrMoney(converted, kbPb)} (Kur: ${formatTrRate(kur)})`;
    } else {
      kbPreview.textContent = `Çapraz döviz (${cariPb} → ${kbPb}) — kayıt anında TCMB kuruyla kesin Decimal hesaplanır.`;
    }
  }

  function syncRateLockState() {
    if (!sozlesmeCheck || !kurInput || !kurBadge) return;
    const isContract = sozlesmeCheck.checked;
    kurInput.readOnly = !isContract;
    kurInput.required = isContract;
    if (isContract) {
      kurBadge.textContent = "Sözleşme Kuru (Manuel 4 Ondalık)";
      kurBadge.classList.add("is-contract");
    } else {
      kurBadge.classList.remove("is-contract");
      fetchTcmbRate();
    }
  }

  function fetchTcmbRate() {
    if (!modal || !kurInput || !pbSelect || !tarihInput) return;
    if (sozlesmeCheck && sozlesmeCheck.checked) return;

    const pb = (pbSelect.value || "TRY").toUpperCase();
    const tarih = tarihInput.value || modal.dataset.todayIso || "";

    if (pb === "TRY") {
      // Farklı döviz kasa seçiliyse kur önizlemesi yine TCMB'den çekilebilir
      const selKb = kbSelect && kbSelect.options[kbSelect.selectedIndex];
      const kbPb = selKb && selKb.dataset.pb ? selKb.dataset.pb.toUpperCase() : "TRY";
      if (kbPb === "TRY") {
        kurInput.value = "1,0000";
        if (kurBadge) kurBadge.textContent = "TRY (1,0000)";
        updateKbPreview();
        return;
      }
    }

    const queryPb =
      pb !== "TRY"
        ? pb
        : (kbSelect &&
            kbSelect.options[kbSelect.selectedIndex] &&
            kbSelect.options[kbSelect.selectedIndex].dataset.pb) ||
          "TRY";

    if (queryPb === "TRY") {
      kurInput.value = "1,0000";
      if (kurBadge) kurBadge.textContent = "TRY (1,0000)";
      updateKbPreview();
      return;
    }

    const baseUrl = modal.dataset.tcmbUrl;
    if (!baseUrl) return;
    const url = `${baseUrl}?tarih=${encodeURIComponent(tarih)}&para_birimi=${encodeURIComponent(queryPb)}`;
    fetch(url, { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data || (sozlesmeCheck && sozlesmeCheck.checked)) return;
        kurInput.value = data.kur || "1,0000";
        if (kurBadge) {
          kurBadge.textContent = data.kur_tarihi
            ? `TCMB (${queryPb}) • ${data.kur_tarihi}`
            : `TCMB (${queryPb})`;
        }
        updateKbPreview();
      })
      .catch(() => {
        // Ağ kesintisinde mevcut kur değerini koru
      });
  }

  function refreshCariDocuments(cariId, preserveFatura, preserveSiparis) {
    if (!modal || !cariId || !kapatilacakSelect || !siparisSelect) return;
    const tpl = modal.dataset.belgelerUrlTemplate;
    if (!tpl) return;
    const url = tpl.replace(/\/0$/, `/${encodeURIComponent(cariId)}`);

    fetch(url, { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data) return;
        kapatilacakSelect.innerHTML = "";
        const emptyF = document.createElement("option");
        emptyF.value = "";
        emptyF.textContent = "— Serbest Hareket (Belge Bağımsız) —";
        kapatilacakSelect.appendChild(emptyF);

        if (data.satis_faturalari && data.satis_faturalari.length > 0) {
          const grp1 = document.createElement("optgroup");
          grp1.label = "Açık Satış Faturaları";
          data.satis_faturalari.forEach((inv) => {
            const opt = document.createElement("option");
            opt.value = inv.value;
            opt.dataset.kalan = inv.kalan;
            opt.dataset.pb = inv.para_birimi;
            opt.textContent = inv.label;
            grp1.appendChild(opt);
          });
          kapatilacakSelect.appendChild(grp1);
        }

        if (data.alis_borclari && data.alis_borclari.length > 0) {
          const grp2 = document.createElement("optgroup");
          grp2.label = "Açık Alış / Maliyet Borçları";
          data.alis_borclari.forEach((a) => {
            const opt = document.createElement("option");
            opt.value = a.value;
            opt.dataset.kalan = a.kalan;
            opt.dataset.pb = a.para_birimi;
            opt.textContent = a.label;
            grp2.appendChild(opt);
          });
          kapatilacakSelect.appendChild(grp2);
        }

        if (preserveFatura) {
          kapatilacakSelect.value = preserveFatura;
        }

        siparisSelect.innerHTML = "";
        const emptyS = document.createElement("option");
        emptyS.value = "";
        emptyS.textContent = "— Sipariş Bağlama —";
        siparisSelect.appendChild(emptyS);

        (data.siparisler || []).forEach((s) => {
          const opt = document.createElement("option");
          opt.value = s.id;
          opt.textContent = s.label;
          siparisSelect.appendChild(opt);
        });
        if (preserveSiparis) {
          siparisSelect.value = preserveSiparis;
        }
        if (kaynakSiparisSelect && hedefSiparisSelect) {
          kaynakSiparisSelect.innerHTML = '<option value="">Kaynak sipariş seçiniz...</option>';
          hedefSiparisSelect.innerHTML = '<option value="">Hedef sipariş seçiniz...</option>';
          (data.siparisler || []).forEach((s) => {
            const o1 = document.createElement("option");
            o1.value = s.id;
            o1.textContent = s.label;
            kaynakSiparisSelect.appendChild(o1);
            if (!String(s.label || "").includes("[İPTAL]")) {
              const o2 = document.createElement("option");
              o2.value = s.id;
              o2.textContent = s.label;
              hedefSiparisSelect.appendChild(o2);
            }
          });
        }
      })
      .catch(() => {
        // Sessizce mevcut seçenekleri koru
      });
  }

  function openCreateModal() {
    if (!modal || !form) return;
    form.action = modal.dataset.createUrl || "";
    if (titleEl) titleEl.textContent = "Yeni Cari Hareket";
    if (submitBtn) submitBtn.textContent = "Hareketi Kaydet";

    if (cariSelect && cariSelect.tagName === "SELECT") {
      cariSelect.value = "";
    }
    if (tipSelect) tipSelect.value = "TAHSILAT";
    if (tarihInput) tarihInput.value = modal.dataset.todayIso || "";
    if (vadeInput) vadeInput.value = "";
    if (tutarInput) tutarInput.value = "";
    if (pbSelect) pbSelect.value = modal.dataset.defaultPb || "USD";
    if (belgeInput) belgeInput.value = "";
    if (sozlesmeCheck) sozlesmeCheck.checked = false;
    if (kurInput) {
      kurInput.readOnly = true;
      kurInput.value = modal.dataset.defaultKur || "1,0000";
    }
    if (karsiSelect) karsiSelect.value = "";
    if (kapatilacakSelect) kapatilacakSelect.value = "";
    if (siparisSelect) siparisSelect.value = "";
    if (aciklamaInput) aciklamaInput.value = "";
    if (kurFarkinaTabiCheck) kurFarkinaTabiCheck.checked = true;
    if (cekTurSelect) cekTurSelect.value = "CEK";
    if (cekBankaInput) cekBankaInput.value = "";
    if (cekSubeInput) cekSubeInput.value = "";
    if (cekHesapInput) cekHesapInput.value = "";

    rebuildKasaBankaOptions("");
    syncDirectionAndConditionalFields();
    fetchTcmbRate();

    modal.style.display = "flex";
    if (tutarInput) {
      setTimeout(() => tutarInput.focus(), 40);
    }
  }

  function openEditModal(payload) {
    if (!modal || !form || !payload) return;
    const editTpl = modal.dataset.editUrlTemplate || "";
    form.action = editTpl.replace(/\/0\/duzenle$/, `/${encodeURIComponent(payload.id)}/duzenle`);
    if (titleEl) titleEl.textContent = `Cari Hareketi Düzenle (#${payload.id})`;
    if (submitBtn) submitBtn.textContent = "Değişiklikleri Kaydet";

    if (cariSelect) {
      cariSelect.value = payload.cari_id || "";
    }
    if (tipSelect && payload.islem_alt_tipi) {
      tipSelect.value = payload.islem_alt_tipi;
    }
    if (tarihInput) tarihInput.value = payload.tarih || modal.dataset.todayIso || "";
    if (vadeInput) vadeInput.value = payload.vade_tarihi || "";
    if (tutarInput) tutarInput.value = payload.tutar || "";
    if (pbSelect) pbSelect.value = payload.para_birimi || "TRY";
    if (belgeInput) belgeInput.value = payload.belge_no || "";
    if (sozlesmeCheck) sozlesmeCheck.checked = Boolean(payload.sozlesme_kuru_mu);
    if (kurInput) {
      kurInput.readOnly = !Boolean(payload.sozlesme_kuru_mu);
      kurInput.value = payload.uygulanan_kur || "1,0000";
    }
    if (kurBadge) {
      if (payload.sozlesme_kuru_mu) {
        kurBadge.textContent = "Sözleşme Kuru (Manuel 4 Ondalık)";
        kurBadge.classList.add("is-contract");
      } else {
        kurBadge.textContent = "TCMB";
        kurBadge.classList.remove("is-contract");
      }
    }

    rebuildKasaBankaOptions(payload.kasa_banka_hesap_id || "");
    if (karsiSelect) karsiSelect.value = payload.karsi_cari_id || "";
    if (aciklamaInput) aciklamaInput.value = payload.aciklama || "";
    if (kurFarkinaTabiCheck) kurFarkinaTabiCheck.checked = payload.kur_farkina_tabi !== false;

    if (cariSelect && cariSelect.tagName === "SELECT" && payload.cari_id) {
      refreshCariDocuments(payload.cari_id, payload.kapatilacak_belge || "", payload.bagli_siparis_id || "");
    } else {
      if (kapatilacakSelect) kapatilacakSelect.value = payload.kapatilacak_belge || "";
      if (siparisSelect) siparisSelect.value = payload.bagli_siparis_id || "";
    }

    syncDirectionAndConditionalFields();
    modal.style.display = "flex";
  }

  function closeModal() {
    if (modal) modal.style.display = "none";
  }

  if (modal) {
    document.querySelectorAll(".js-open-cari-hareket-modal").forEach((btn) => {
      btn.addEventListener("click", openCreateModal);
    });

    document.querySelectorAll(".js-edit-cari-hareket").forEach((btn) => {
      btn.addEventListener("click", () => {
        try {
          const payload = JSON.parse(btn.dataset.hareket || "{}");
          openEditModal(payload);
        } catch (_) {
          // Geçersiz JSON varsa açma
        }
      });
    });

    document.querySelectorAll(".js-close-cari-modal").forEach((btn) => {
      btn.addEventListener("click", closeModal);
    });

    modal.addEventListener("click", (ev) => {
      if (ev.target === modal) closeModal();
    });

    if (tipSelect) tipSelect.addEventListener("change", syncDirectionAndConditionalFields);
    if (pbSelect) {
      pbSelect.addEventListener("change", () => {
        rebuildKasaBankaOptions(kbSelect ? kbSelect.value : "");
        fetchTcmbRate();
      });
    }
    if (tarihInput) tarihInput.addEventListener("change", fetchTcmbRate);
    if (sozlesmeCheck) sozlesmeCheck.addEventListener("change", syncRateLockState);
    if (tutarInput) tutarInput.addEventListener("input", updateKbPreview);
    if (kurInput) kurInput.addEventListener("input", updateKbPreview);
    if (kbSelect) {
      kbSelect.addEventListener("change", () => {
        if (pbSelect && pbSelect.value === "TRY" && sozlesmeCheck && !sozlesmeCheck.checked) {
          fetchTcmbRate();
        } else {
          updateKbPreview();
        }
      });
    }

    if (kapatilacakSelect) {
      kapatilacakSelect.addEventListener("change", () => {
        const opt = kapatilacakSelect.options[kapatilacakSelect.selectedIndex];
        if (!opt || !opt.value) return;
        if (opt.dataset.pb && pbSelect) {
          pbSelect.value = opt.dataset.pb;
          rebuildKasaBankaOptions(kbSelect ? kbSelect.value : "");
          fetchTcmbRate();
        }
        if (opt.dataset.kalan && tutarInput && !tutarInput.value.trim()) {
          tutarInput.value = opt.dataset.kalan;
          updateKbPreview();
        }
      });
    }

    if (cariSelect && cariSelect.tagName === "SELECT") {
      cariSelect.addEventListener("change", () => {
        const opt = cariSelect.options[cariSelect.selectedIndex];
        if (opt && opt.dataset.pb && pbSelect) {
          pbSelect.value = opt.dataset.pb;
          rebuildKasaBankaOptions("");
          fetchTcmbRate();
        }
        filterKarsiCariSelf();
        if (cariSelect.value) {
          refreshCariDocuments(cariSelect.value, "", "");
        }
      });
    }
  }

  // --- Gerekçeli Hareket İptal Modalı ---
  const iptalModal = document.getElementById("cariHareketIptalModal");
  const iptalForm = document.getElementById("cariIptalForm");
  const iptalSummary = document.getElementById("cariIptalModalSummary");
  const iptalReason = document.getElementById("cm_iptal_gerekce");

  function closeIptalModal() {
    if (iptalModal) iptalModal.style.display = "none";
  }

  if (iptalModal && iptalForm) {
    document.querySelectorAll(".js-cancel-cari-hareket").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = btn.dataset.hareketId;
        const desc = btn.dataset.summary || "";
        const tpl = iptalModal.dataset.cancelUrlTemplate || "";
        iptalForm.action = tpl.replace(/\/0\/iptal$/, `/${encodeURIComponent(hid)}/iptal`);
        if (iptalSummary) {
          iptalSummary.textContent = desc
            ? `${desc} — Bağlı kasa/banka ve karşı cari bakiyeleri atomik geri alınır.`
            : "Bağlı kasa/banka ve karşı cari bakiyeleri atomik geri alınır.";
        }
        if (iptalReason) iptalReason.value = "";
        iptalModal.style.display = "flex";
        if (iptalReason) setTimeout(() => iptalReason.focus(), 40);
      });
    });

    document.querySelectorAll(".js-close-iptal-modal").forEach((btn) => {
      btn.addEventListener("click", closeIptalModal);
    });
    iptalModal.addEventListener("click", (ev) => {
      if (ev.target === iptalModal) closeIptalModal();
    });
  }

  // --- Cari Kişiler & Temaslar Modalları ---
  const kisiModal = document.getElementById("cariKisiModal");
  const kisiTitle = document.getElementById("cariKisiModalTitle");
  const kisiIdInput = document.getElementById("ck_kisi_id");
  const kisiAdInput = document.getElementById("ck_ad_soyad");
  const kisiUnvanInput = document.getElementById("ck_unvan");
  const kisiTelInput = document.getElementById("ck_telefon");
  const kisiMailInput = document.getElementById("ck_eposta");
  const kisiNotInput = document.getElementById("ck_notlar");

  function closeKisiModal() {
    if (kisiModal) kisiModal.style.display = "none";
  }

  if (kisiModal) {
    document.querySelectorAll(".js-open-kisi-modal").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (kisiTitle) kisiTitle.textContent = "Yeni Yetkili Kişi Ekle";
        if (kisiIdInput) kisiIdInput.value = "";
        if (kisiAdInput) kisiAdInput.value = "";
        if (kisiUnvanInput) kisiUnvanInput.value = "";
        if (kisiTelInput) kisiTelInput.value = "";
        if (kisiMailInput) kisiMailInput.value = "";
        if (kisiNotInput) kisiNotInput.value = "";
        kisiModal.style.display = "flex";
        if (kisiAdInput) setTimeout(() => kisiAdInput.focus(), 40);
      });
    });

    document.querySelectorAll(".js-edit-kisi").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (kisiTitle) kisiTitle.textContent = "Yetkili Kişiyi Düzenle";
        if (kisiIdInput) kisiIdInput.value = btn.dataset.id || "";
        if (kisiAdInput) kisiAdInput.value = btn.dataset.ad || "";
        if (kisiUnvanInput) kisiUnvanInput.value = btn.dataset.unvan || "";
        if (kisiTelInput) kisiTelInput.value = btn.dataset.telefon || "";
        if (kisiMailInput) kisiMailInput.value = btn.dataset.eposta || "";
        if (kisiNotInput) kisiNotInput.value = btn.dataset.notlar || "";
        kisiModal.style.display = "flex";
      });
    });

    document.querySelectorAll(".js-close-kisi-modal").forEach((btn) => {
      btn.addEventListener("click", closeKisiModal);
    });
    kisiModal.addEventListener("click", (ev) => {
      if (ev.target === kisiModal) closeKisiModal();
    });
  }

  const temasModal = document.getElementById("cariTemasModal");
  const temasOzetInput = document.getElementById("ct_ozet");

  function closeTemasModal() {
    if (temasModal) temasModal.style.display = "none";
  }

  if (temasModal) {
    document.querySelectorAll(".js-open-temas-modal").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (temasOzetInput) temasOzetInput.value = "";
        temasModal.style.display = "flex";
        if (temasOzetInput) setTimeout(() => temasOzetInput.focus(), 40);
      });
    });
    document.querySelectorAll(".js-close-temas-modal").forEach((btn) => {
      btn.addEventListener("click", closeTemasModal);
    });
    temasModal.addEventListener("click", (ev) => {
      if (ev.target === temasModal) closeTemasModal();
    });
  }

  // 4) Avansı Başka Siparişe Kaydır Modalı
  const reassignModal = document.getElementById("advanceReassignModal");
  const reassignForm = document.getElementById("advanceReassignForm");
  const reassignSub = document.getElementById("advanceReassignSub");
  const reassignTargetSel = document.getElementById("ar_hedef_siparis_id");
  const reassignTutarInp = document.getElementById("ar_tutar");
  const reassignHelp = document.getElementById("ar_tutar_help");
  const reassignNoteInp = document.getElementById("ar_aciklama");

  function closeReassignModal() {
    if (reassignModal) reassignModal.style.display = "none";
  }

  if (reassignModal && reassignForm) {
    document.querySelectorAll(".js-reassign-advance").forEach((btn) => {
      btn.addEventListener("click", () => {
        const hid = btn.dataset.hareketId;
        const srcSipId = String(btn.dataset.siparisId || "");
        const srcSipNo = btn.dataset.siparisNo || `#${srcSipId}`;
        const kalan = btn.dataset.kalan || "";
        const pb = btn.dataset.pb || "USD";
        const tpl = reassignModal.dataset.reassignUrlTemplate || "";
        reassignForm.action = tpl.replace(/\/0\/siparise-kaydir$/, `/${encodeURIComponent(hid)}/siparise-kaydir`);
        if (reassignSub) {
          reassignSub.textContent = `Kaynak Sipariş: ${srcSipNo} · Aktarılabilir Kalan: ${kalan} ${pb}`;
        }
        if (reassignTutarInp) reassignTutarInp.value = kalan;
        if (reassignHelp) {
          reassignHelp.textContent = `En fazla ${kalan} ${pb} aktarılabilir (tam veya kısmi tutar girebilirsiniz).`;
        }
        if (reassignNoteInp) reassignNoteInp.value = "";
        if (reassignTargetSel) {
          reassignTargetSel.value = "";
          Array.from(reassignTargetSel.options).forEach((opt) => {
            if (!opt.value) return;
            const same = opt.value === srcSipId;
            opt.disabled = same;
            opt.hidden = same;
          });
        }
        reassignModal.style.display = "flex";
      });
    });

    document.querySelectorAll(".js-close-reassign-modal").forEach((btn) => {
      btn.addEventListener("click", closeReassignModal);
    });
    reassignModal.addEventListener("click", (ev) => {
      if (ev.target === reassignModal) closeReassignModal();
    });
  }

  // ESC tuşu ile açık tüm modalları kapat
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      closeModal();
      closeIptalModal();
      closeKisiModal();
      closeTemasModal();
      closeReassignModal();
    }
  });
})();
