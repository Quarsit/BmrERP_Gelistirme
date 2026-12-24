/**
 * MermerERP — SAP Fiori Morning Horizon etkileşim yardımcıları
 */
(function () {
  "use strict";

  // 00. Merkezi CSRF Koruması (fetch, XMLHttpRequest ve POST formları)
  const CSRF_MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? (meta.getAttribute("content") || "").trim() : "";
  }

  function isSameOriginUrl(url) {
    if (!url) return true;
    try {
      const parsed = new URL(String(url), window.location.href);
      return parsed.origin === window.location.origin;
    } catch (_) {
      return true;
    }
  }

  function ensureFormCsrfInput(form) {
    if (!form || form.tagName !== "FORM") return;
    const method = (form.getAttribute("method") || form.method || "get").trim().toUpperCase();
    if (!CSRF_MUTATING_METHODS.has(method)) return;
    const token = getCsrfToken();
    if (!token) return;

    let input = form.querySelector('input[name="_csrf"]');
    if (!input) {
      input = document.createElement("input");
      input.type = "hidden";
      input.name = "_csrf";
      form.appendChild(input);
    }
    input.value = token;
  }

  if (typeof window.fetch === "function") {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = function csrfAwareFetch(input, init) {
      const token = getCsrfToken();
      if (token) {
        const reqMethod = (
          (init && init.method) ||
          (input && typeof input === "object" && "method" in input ? input.method : "GET") ||
          "GET"
        ).toUpperCase();
        const reqUrl =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.href
              : input && typeof input === "object" && "url" in input
                ? input.url
                : "";

        if (CSRF_MUTATING_METHODS.has(reqMethod) && isSameOriginUrl(reqUrl)) {
          const nextInit = Object.assign({}, init || {});
          const headers = new Headers(
            nextInit.headers ||
              (input && typeof input === "object" && "headers" in input ? input.headers : undefined)
          );
          if (!headers.has("X-CSRF-Token")) {
            headers.set("X-CSRF-Token", token);
          }
          nextInit.headers = headers;
          return nativeFetch(input, nextInit);
        }
      }
      return nativeFetch(input, init);
    };
  }

  if (typeof window.XMLHttpRequest === "function") {
    const nativeOpen = window.XMLHttpRequest.prototype.open;
    const nativeSend = window.XMLHttpRequest.prototype.send;

    window.XMLHttpRequest.prototype.open = function csrfAwareOpen(method, url) {
      this._csrfMethod = String(method || "GET").toUpperCase();
      this._csrfUrl = url;
      return nativeOpen.apply(this, arguments);
    };

    window.XMLHttpRequest.prototype.send = function csrfAwareSend() {
      const token = getCsrfToken();
      if (token && CSRF_MUTATING_METHODS.has(this._csrfMethod) && isSameOriginUrl(this._csrfUrl)) {
        try {
          this.setRequestHeader("X-CSRF-Token", token);
        } catch (_) {
          // Zaten gönderilmiş veya geçersiz durumda sessizce geç
        }
      }
      return nativeSend.apply(this, arguments);
    };
  }

  // 00b. Yinelenen İstek Kalkanı: data-idempotent formlara tekil _idem anahtarı + çift gönderim engeli
  function newIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "k" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  function isIdempotentForm(form) {
    if (!form || form.tagName !== "FORM" || !form.hasAttribute("data-idempotent")) return false;
    const method = (form.getAttribute("method") || form.method || "get").trim().toUpperCase();
    return method === "POST";
  }

  function ensureFormIdempotencyKey(form) {
    if (!isIdempotentForm(form)) return;
    let input = form.querySelector('input[name="_idem"]');
    if (!input) {
      input = document.createElement("input");
      input.type = "hidden";
      input.name = "_idem";
      form.appendChild(input);
    }
    if (!input.value) input.value = newIdempotencyKey();
  }

  function unlockIdempotentForm(form) {
    delete form.dataset.submitting;
    form.querySelectorAll('button[type="submit"], input[type="submit"]').forEach((btn) => {
      btn.disabled = false;
    });
  }

  function lockIdempotentForm(form) {
    form.dataset.submitting = "1";
    window.setTimeout(() => {
      form.querySelectorAll('button[type="submit"], input[type="submit"]').forEach((btn) => {
        btn.disabled = true;
      });
    }, 0);
    // Ağ hatası / bfcache dönüşü için kilidi süre sonunda aç (anahtar aynı kalır -> sunucu çiftlemeyi engeller)
    window.setTimeout(() => unlockIdempotentForm(form), 15000);
  }

  const nativeFormSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function csrfAwareSubmit() {
    ensureFormCsrfInput(this);
    ensureFormIdempotencyKey(this);
    if (isIdempotentForm(this)) {
      if (this.dataset.submitting === "1") return undefined;
      lockIdempotentForm(this);
    }
    return nativeFormSubmit.apply(this, arguments);
  };

  document.addEventListener(
    "submit",
    (event) => {
      ensureFormCsrfInput(event.target);
      ensureFormIdempotencyKey(event.target);
    },
    true
  );

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!isIdempotentForm(form)) return;
    if (form.dataset.submitting === "1") {
      event.preventDefault();
      return;
    }
    if (event.defaultPrevented) return; // doğrulama / confirm iptali -> kilitleme
    lockIdempotentForm(form);
  });

  window.addEventListener("pageshow", () => {
    document.querySelectorAll("form[data-idempotent]").forEach(unlockIdempotentForm);
  });

  function syncAllFormsCsrf() {
    document.querySelectorAll("form").forEach((f) => {
      ensureFormCsrfInput(f);
      ensureFormIdempotencyKey(f);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", syncAllFormsCsrf);
  } else {
    syncAllFormsCsrf();
  }

  // 0. Sistem Geneli Otomatik Türkçe BÜYÜK HARF (e-posta, şifre, URL hariç)
  function shouldAutoUppercase(el) {
    if (!el) return false;
    if (el.dataset && el.dataset.noUppercase === "true") return false;
    const tag = el.tagName;
    if (tag === "TEXTAREA") return true;
    if (tag === "INPUT") {
      const type = (el.type || "text").toLowerCase();
      return type === "text" || type === "search";
    }
    return false;
  }

  document.addEventListener("input", (event) => {
    const el = event.target;
    if (!shouldAutoUppercase(el)) return;
    if (el.inputMode === "decimal" || el.classList.contains("fiori-input--num")) return;

    const original = el.value;
    const isCodeField = el.classList.contains("fiori-input--code");
    const upper = isCodeField ? original.toUpperCase() : original.toLocaleUpperCase("tr-TR");
    if (original !== upper) {
      const start = el.selectionStart;
      const end = el.selectionEnd;
      el.value = upper;
      if (typeof start === "number" && typeof end === "number") {
        try {
          el.setSelectionRange(start, end);
        } catch (_) {
          // Bazı input tiplerinde selectionRange desteklenmeyebilir
        }
      }
    }
  });

  // 0B. Sayı / Para / Fiyat Alanlarında 0 veya 0,00 Değerine Odaklanınca Tümünü Seçme Koruması
  const ZERO_NUMERIC_RE = /^-?0([.,]0+)?$/;

  function isNumericInput(el) {
    if (!el || el.tagName !== "INPUT" || el.readOnly || el.disabled) return false;
    return (
      el.classList.contains("fiori-input--num") ||
      el.inputMode === "decimal" ||
      el.type === "number"
    );
  }

  document.addEventListener("focusin", (event) => {
    const el = event.target;
    if (!isNumericInput(el)) return;
    const val = (el.value || "").trim();
    if (val !== "" && ZERO_NUMERIC_RE.test(val)) {
      el.select();
      const preventCollapseOnMouseUp = (muEvent) => {
        muEvent.preventDefault();
      };
      el.addEventListener("mouseup", preventCollapseOnMouseUp, { once: true });
      setTimeout(() => el.removeEventListener("mouseup", preventCollapseOnMouseUp), 300);
    }
  });

  // 1. Shell Bar Modül Geçiş Menüsü (Popover)
  const switcherBtn = document.getElementById("moduleSwitcherBtn");
  const switcherMenu = document.getElementById("moduleSwitcherMenu");
  const closeSwitcherMenu = () => {
    if (!switcherMenu) return false;
    const wasOpen = switcherMenu.classList.contains("is-open");
    if (wasOpen) {
      switcherMenu.classList.remove("is-open");
      if (switcherBtn) switcherBtn.setAttribute("aria-expanded", "false");
    }
    return wasOpen;
  };

  if (switcherBtn && switcherMenu) {
    switcherBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      const willOpen = !switcherMenu.classList.contains("is-open");
      if (willOpen) {
        closeAllActionsMenu();
        switcherMenu.classList.add("is-open");
        switcherBtn.setAttribute("aria-expanded", "true");
      } else {
        closeSwitcherMenu();
      }
    });

    document.addEventListener("click", (event) => {
      if (!switcherMenu.contains(event.target) && event.target !== switcherBtn) {
        closeSwitcherMenu();
      }
    });
  }

  // 1A. Shell Bar "Tüm İşlemler" Mega-Menü Paneli ve Anlık Arama
  const allActionsBtn = document.getElementById("allActionsBtn");
  const allActionsMenu = document.getElementById("allActionsMenu");
  const allActionsBackdrop = document.getElementById("allActionsBackdrop");
  const allActionsSearch = document.getElementById("allActionsSearch");
  const allActionsCloseBtn = document.getElementById("allActionsCloseBtn");
  const allActionsEmpty = document.getElementById("allActionsEmpty");

  const filterAllActions = (rawQuery) => {
    if (!allActionsMenu) return;
    const query = (rawQuery || "").trim().toLocaleLowerCase("tr-TR");
    const cols = allActionsMenu.querySelectorAll(".all-actions-col");
    let totalVisible = 0;

    cols.forEach((col) => {
      const items = col.querySelectorAll(".all-actions-item");
      let colVisible = 0;
      items.forEach((item) => {
        const haystack = (item.dataset.searchText || item.textContent || "").toLocaleLowerCase("tr-TR");
        const matched = !query || haystack.includes(query);
        item.hidden = !matched;
        if (matched) {
          colVisible += 1;
          totalVisible += 1;
        }
      });
      col.hidden = colVisible === 0;
    });

    if (allActionsEmpty) {
      allActionsEmpty.hidden = totalVisible > 0;
    }
  };

  const closeAllActionsMenu = () => {
    if (!allActionsMenu) return false;
    const wasOpen = allActionsMenu.classList.contains("is-open");
    if (wasOpen) {
      allActionsMenu.classList.remove("is-open");
      if (allActionsBtn) allActionsBtn.setAttribute("aria-expanded", "false");
      if (allActionsBackdrop) allActionsBackdrop.hidden = true;
    }
    return wasOpen;
  };

  if (allActionsBtn && allActionsMenu) {
    allActionsBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      const willOpen = !allActionsMenu.classList.contains("is-open");
      if (willOpen) {
        closeSwitcherMenu();
        closeCompanyMenu();
        allActionsMenu.classList.add("is-open");
        allActionsBtn.setAttribute("aria-expanded", "true");
        if (allActionsBackdrop) allActionsBackdrop.hidden = false;
        if (allActionsSearch) {
          allActionsSearch.value = "";
          filterAllActions("");
          setTimeout(() => allActionsSearch.focus(), 0);
        }
      } else {
        closeAllActionsMenu();
      }
    });

    if (allActionsSearch) {
      allActionsSearch.addEventListener("input", () => {
        filterAllActions(allActionsSearch.value);
      });
    }

    if (allActionsCloseBtn) {
      allActionsCloseBtn.addEventListener("click", () => {
        closeAllActionsMenu();
      });
    }

    if (allActionsBackdrop) {
      allActionsBackdrop.addEventListener("click", () => {
        closeAllActionsMenu();
      });
    }

    document.addEventListener("click", (event) => {
      if (
        allActionsMenu.classList.contains("is-open") &&
        !allActionsMenu.contains(event.target) &&
        !allActionsBtn.contains(event.target)
      ) {
        closeAllActionsMenu();
      }
    });
  }

  // 1B. Shell Bar Aktif Firma Geçiş Menüsü
  const companyBtn = document.getElementById("companySwitcherBtn");
  const companyMenu = document.getElementById("companySwitcherMenu");
  const closeCompanyMenu = () => {
    if (!companyMenu) return false;
    const wasOpen = companyMenu.classList.contains("is-open");
    if (wasOpen) {
      companyMenu.classList.remove("is-open");
      if (companyBtn) companyBtn.setAttribute("aria-expanded", "false");
    }
    return wasOpen;
  };

  if (companyBtn && companyMenu) {
    companyBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      const willOpen = !companyMenu.classList.contains("is-open");
      if (willOpen) {
        companyMenu.classList.add("is-open");
        companyBtn.setAttribute("aria-expanded", "true");
      } else {
        closeCompanyMenu();
      }
    });
    document.addEventListener("click", (event) => {
      if (!companyMenu.contains(event.target) && event.target !== companyBtn) {
        closeCompanyMenu();
      }
    });
  }

  // 1C. Global Shell Bar '← Geri' Butonu (aynı origin geçmişi varsa history.back(), yoksa modül listesi)
  const shellBackBtn = document.getElementById("shellBackBtn");
  const hasSameOriginHistory = () => {
    try {
      if (!document.referrer) return false;
      const refUrl = new URL(document.referrer);
      return refUrl.origin === window.location.origin && refUrl.href !== window.location.href;
    } catch (_) {
      return false;
    }
  };

  if (shellBackBtn) {
    shellBackBtn.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
        return;
      }
      const fallbackUrl = shellBackBtn.dataset.fallbackUrl || shellBackBtn.getAttribute("href") || "/";
      if (hasSameOriginHistory() && window.history.length > 1) {
        event.preventDefault();
        window.history.back();
      } else if (fallbackUrl) {
        event.preventDefault();
        window.location.href = fallbackUrl;
      }
    });
  }

  // 1D. Akıllı 'ESC' Kısayolu:
  // (1) Açık dropdown/menü kapat -> (2) Açık modal varsa sayfadan çıkma -> (3) Form alanındaysa blur() -> (4) ← Geri
  const isElementVisible = (el) => {
    if (!el || el.hidden) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const hasVisibleModal = () => {
    const nativeDialog = document.querySelector("dialog[open]");
    if (nativeDialog) {
      if (typeof nativeDialog.close === "function") {
        nativeDialog.close();
      }
      return true;
    }
    const modalCandidates = document.querySelectorAll(
      '.modal.show, .modal-backdrop, .fiori-modal-backdrop, [role="dialog"][aria-modal="true"]'
    );
    for (let i = 0; i < modalCandidates.length; i += 1) {
      if (isElementVisible(modalCandidates[i])) {
        return true;
      }
    }
    return false;
  };

  const closeOpenDropdownMenus = () => {
    let closedAny = false;
    if (closeSwitcherMenu()) closedAny = true;
    if (closeAllActionsMenu()) closedAny = true;
    if (closeCompanyMenu()) closedAny = true;

    document
      .querySelectorAll('.module-popover.is-open, .fiori-popover.is-open, [data-dropdown-menu].is-open')
      .forEach((menu) => {
        menu.classList.remove("is-open");
        closedAny = true;
      });
    return closedAny;
  };

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;

    // 1) Öncelik: Açık menü/dropdown varsa yalnızca onu kapat
    if (closeOpenDropdownMenus()) {
      event.preventDefault();
      return;
    }

    // 2) Öncelik: Açık bir modal varsa sayfadan çıkma (modal kendi ESC kapatıcısıyla kapanır)
    if (hasVisibleModal()) {
      return;
    }

    // 3) Öncelik: Odak bir form alanındaysa ilk ESC yalnızca odaktan çıksın (ikinci ESC geri döner)
    const activeEl = document.activeElement;
    if (activeEl && activeEl !== document.body) {
      const tag = (activeEl.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || activeEl.isContentEditable) {
        activeEl.blur();
        event.preventDefault();
        return;
      }
    }

    // 4) Öncelik: Odak serbest ve açık modal/menü yok -> '← Geri' butonunu çalıştır
    if (shellBackBtn) {
      const fallbackUrl = shellBackBtn.dataset.fallbackUrl || shellBackBtn.getAttribute("href") || "/";
      const canGoBack =
        (hasSameOriginHistory() && window.history.length > 1) ||
        (fallbackUrl && fallbackUrl !== window.location.pathname);
      if (canGoBack) {
        event.preventDefault();
        shellBackBtn.click();
      }
    }
  });

  // 2. Global Arama Kısayolu ('/' tuşu)
  const globalSearchInput = document.getElementById("globalSearchInput");
  if (globalSearchInput) {
    document.addEventListener("keydown", (event) => {
      const tag = (event.target && event.target.tagName) || "";
      if (
        event.key === "/" &&
        !event.ctrlKey &&
        !event.metaKey &&
        !event.altKey &&
        tag !== "INPUT" &&
        tag !== "TEXTAREA" &&
        tag !== "SELECT"
      ) {
        event.preventDefault();
        globalSearchInput.focus();
        globalSearchInput.select();
      }
    });
  }

  // 3. Fiori MessageStrip Kapatma
  document.querySelectorAll("[data-dismiss-strip]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const strip = btn.closest(".fiori-messagestrip");
      if (strip) {
        strip.remove();
      }
    });
  });

  // 4. Kasa/Banka Formu: Hesap Tipine göre KMH Limiti, Kod Önerisi ve Kullanılabilir Limit Önizlemesi
  const hesapTipiSelect = document.getElementById("hesap_tipi");
  const kmhWrapper = document.getElementById("kmhFieldWrapper");
  const kmhInput = document.getElementById("kmh_limiti");
  const bakiyeInput = document.getElementById("guncel_bakiye");
  const paraBirimiSelect = document.getElementById("para_birimi");
  const hesapKoduInput = document.getElementById("hesap_kodu");
  const usablePreview = document.getElementById("usableLimitPreview");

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

  function formatTrMoney(num, currency) {
    const formatted = num.toLocaleString("tr-TR", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    });
    return `${formatted} ${currency || "TRY"}`;
  }

  if (hesapTipiSelect && kmhWrapper && kmhInput) {
    const updateUsablePreview = () => {
      if (!usablePreview) return;
      const isBanka = hesapTipiSelect.value === "Banka";
      const bakiye = parseTrNum(bakiyeInput && bakiyeInput.value);
      const kmh = isBanka ? Math.max(0, parseTrNum(kmhInput.value)) : 0;
      const pb = (paraBirimiSelect && paraBirimiSelect.value) || "TRY";
      const usable = bakiye + kmh;
      usablePreview.textContent = formatTrMoney(usable, pb);
    };

    const bankaDetailsSection = document.getElementById("bankaDetailsSection");

    const syncKmhVisibility = () => {
      const isBanka = hesapTipiSelect.value === "Banka";
      kmhWrapper.style.display = isBanka ? "flex" : "none";
      kmhInput.disabled = !isBanka;
      if (bankaDetailsSection) {
        bankaDetailsSection.style.display = isBanka ? "" : "none";
        bankaDetailsSection.querySelectorAll("input, select, textarea").forEach((inp) => {
          inp.disabled = !isBanka;
        });
      }
      if (!isBanka) {
        kmhInput.value = "";
      }

      if (hesapKoduInput && hesapKoduInput.dataset.isNew === "true") {
        const kasaCode = hesapKoduInput.dataset.kasaCode || "";
        const bankaCode = hesapKoduInput.dataset.bankaCode || "";
        const currentVal = hesapKoduInput.value.trim().toLocaleUpperCase("tr-TR");
        if (currentVal === "" || currentVal === kasaCode || currentVal === bankaCode) {
          hesapKoduInput.value = isBanka ? bankaCode : kasaCode;
        }
      }
      updateUsablePreview();
    };

    hesapTipiSelect.addEventListener("change", syncKmhVisibility);
    if (bakiyeInput) bakiyeInput.addEventListener("input", updateUsablePreview);
    if (kmhInput) kmhInput.addEventListener("input", updateUsablePreview);
    if (paraBirimiSelect) paraBirimiSelect.addEventListener("change", updateUsablePreview);
    syncKmhVisibility();
  }

  // 5. Sistem Geneli Otomatik Filtreleme (Auto-Filter: change + 350ms debounce + odak koruma)
  const AUTO_FILTER_FOCUS_KEY = "mermererp_autofilter_focus";
  const AUTO_FILTER_DEBOUNCE_MS = 350;

  function restoreAutoFilterFocus() {
    try {
      const raw = window.sessionStorage.getItem(AUTO_FILTER_FOCUS_KEY);
      if (!raw) return;
      window.sessionStorage.removeItem(AUTO_FILTER_FOCUS_KEY);
      const state = JSON.parse(raw);
      if (!state || state.path !== window.location.pathname) return;

      let target = null;
      if (state.id) {
        target = document.getElementById(state.id);
      }
      if (!target && state.name) {
        target = document.querySelector(
          `form[data-auto-filter="true"] [name="${CSS.escape(state.name)}"]`
        );
      }
      if (target && typeof target.focus === "function") {
        target.focus({ preventScroll: true });
        if (typeof target.setSelectionRange === "function" && typeof target.value === "string") {
          const endPos = target.value.length;
          try {
            target.setSelectionRange(endPos, endPos);
          } catch (_) {
            // Bazı input tiplerinde setSelectionRange desteklenmeyebilir
          }
        }
      }
    } catch (_) {
      // sessionStorage erişilemezse sessizce geç
    }
  }

  function rememberAutoFilterFocus(inputEl) {
    if (!inputEl) return;
    try {
      window.sessionStorage.setItem(
        AUTO_FILTER_FOCUS_KEY,
        JSON.stringify({
          path: window.location.pathname,
          id: inputEl.id || "",
          name: inputEl.name || "",
        })
      );
    } catch (_) {
      // sessionStorage kapalıysa yoksay
    }
  }

  function isDebounceTextInput(el) {
    if (!el || el.tagName !== "INPUT") return false;
    const type = (el.type || "text").toLowerCase();
    return type === "text" || type === "search";
  }

  function isInstantChangeControl(el) {
    if (!el) return false;
    if (el.tagName === "SELECT") return true;
    if (el.tagName === "INPUT") {
      const type = (el.type || "").toLowerCase();
      return type === "checkbox" || type === "radio" || type === "date";
    }
    return false;
  }

  const autoFilterForms = document.querySelectorAll(
    'form[data-auto-filter="true"], .fiori-filterbar form[method="get"]:not([data-auto-filter="false"])'
  );

  autoFilterForms.forEach((form) => {
    let debounceTimer = null;

    const submitAutoFilter = (focusEl) => {
      if (debounceTimer) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
      }
      if (focusEl) {
        rememberAutoFilterFocus(focusEl);
      }
      form.submit();
    };

    form.addEventListener("change", (event) => {
      const target = event.target;
      if (isInstantChangeControl(target)) {
        submitAutoFilter(null);
      }
    });

    form.addEventListener("input", (event) => {
      const target = event.target;
      if (!isDebounceTextInput(target)) return;
      if (debounceTimer) {
        clearTimeout(debounceTimer);
      }
      debounceTimer = setTimeout(() => {
        submitAutoFilter(target);
      }, AUTO_FILTER_DEBOUNCE_MS);
    });

    form.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && isDebounceTextInput(event.target)) {
        if (debounceTimer) {
          clearTimeout(debounceTimer);
          debounceTimer = null;
        }
        rememberAutoFilterFocus(event.target);
      }
    });
  });

  restoreAutoFilterFocus();

  // 6. Açılır Fatura / Belge Kalem Kırılımı (Cari Detay, Genel Hareketler, Ekstre)
  function toggleBreakdownRow(targetId, triggerBtn) {
    if (!targetId) return;
    const panelRow = document.getElementById(targetId);
    if (!panelRow) return;
    const willOpen = panelRow.style.display === "none" || panelRow.style.display === "";
    panelRow.style.display = willOpen ? "table-row" : "none";
    const btn =
      triggerBtn ||
      document.querySelector(`.js-toggle-breakdown[data-breakdown-target="${CSS.escape(targetId)}"]`);
    if (btn) {
      btn.setAttribute("aria-expanded", willOpen ? "true" : "false");
      btn.classList.toggle("is-open", willOpen);
    }
  }

  document.addEventListener("click", (event) => {
    const toggleBtn = event.target.closest(".js-toggle-breakdown");
    if (toggleBtn) {
      event.stopPropagation();
      toggleBreakdownRow(toggleBtn.dataset.breakdownTarget, toggleBtn);
      return;
    }

    const expandableRow = event.target.closest("tr.js-expandable-row");
    if (expandableRow) {
      // Satır içindeki link/buton/form etkileşimlerini engelleme
      if (event.target.closest("a, button, input, select, textarea, form")) return;
      toggleBreakdownRow(expandableRow.dataset.breakdownTarget, null);
    }
  });

  // 7. Hızlı Liman Ekleme Modalı (POST /api/limanlar -> sayfa yenilemeden dropdown güncelleme)
  const qlModal = document.getElementById("quickLimanModal");
  const qlForm = document.getElementById("quickLimanForm");
  if (qlModal && qlForm) {
    const qlAd = document.getElementById("ql_ad");
    const qlUlke = document.getElementById("ql_ulke");
    const qlYukleme = document.getElementById("ql_yukleme");
    const qlBosaltma = document.getElementById("ql_bosaltma");
    const qlError = document.getElementById("quickLimanError");
    const qlSubmit = document.getElementById("ql_submit");
    let activeTargetSelect = null;

    const showQlError = (msg) => {
      if (!qlError) return;
      if (msg) {
        qlError.textContent = msg;
        qlError.hidden = false;
        qlError.style.display = "flex";
      } else {
        qlError.textContent = "";
        qlError.hidden = true;
        qlError.style.display = "none";
      }
    };

    const closeQlModal = () => {
      qlModal.hidden = true;
      qlModal.style.display = "none";
      qlForm.reset();
      showQlError("");
      activeTargetSelect = null;
    };

    // Sayfa yüklendiğinde kesinlikle kapalı başlasın
    closeQlModal();

    const appendOptionIfMissing = (selectEl, label) => {
      if (!selectEl || !label) return;
      const existing = Array.from(selectEl.options).find((opt) => opt.value === label);
      if (!existing) {
        const opt = document.createElement("option");
        opt.value = label;
        opt.textContent = label;
        selectEl.appendChild(opt);
      }
    };

    document.addEventListener("click", (event) => {
      const openBtn = event.target.closest("[data-open-quick-liman]");
      if (openBtn) {
        event.preventDefault();
        const targetSel = openBtn.dataset.targetSelect || "";
        activeTargetSelect = targetSel ? document.querySelector(targetSel) : null;
        const limanType = (openBtn.dataset.limanType || "").toLowerCase();
        qlForm.reset();
        if (qlAd) qlAd.value = "";
        if (qlUlke) qlUlke.value = "Türkiye";
        if (qlYukleme) qlYukleme.checked = limanType === "pol";
        if (qlBosaltma) qlBosaltma.checked = limanType === "pod";
        showQlError("");
        qlModal.hidden = false;
        qlModal.style.display = "flex";
        if (qlAd) setTimeout(() => qlAd.focus(), 0);
        return;
      }

      if (event.target.closest("[data-close-quick-liman]") || event.target === qlModal) {
        event.preventDefault();
        closeQlModal();
      }
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !qlModal.hidden) {
        event.preventDefault();
        closeQlModal();
      }
    });

    qlForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      showQlError("");
      const ad = (qlAd ? qlAd.value : "").trim();
      const ulke = (qlUlke ? qlUlke.value : "").trim();
      const yukleme_limani = Boolean(qlYukleme && qlYukleme.checked);
      const bosaltma_limani = Boolean(qlBosaltma && qlBosaltma.checked);

      if (!ad) {
        showQlError("Liman adı zorunludur.");
        if (qlAd) qlAd.focus();
        return;
      }
      if (!yukleme_limani && !bosaltma_limani) {
        showQlError("En az bir liman türü (Yükleme Limanı veya Boşaltma Limanı) işaretlenmelidir.");
        return;
      }

      if (qlSubmit) qlSubmit.disabled = true;
      try {
        const resp = await fetch("/api/limanlar", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ad, ulke, yukleme_limani, bosaltma_limani }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          showQlError((data.errors && data.errors.join(" ")) || "Liman kaydedilemedi.");
          return;
        }
        const liman = data.liman;
        if (liman.yukleme_limani) {
          document.querySelectorAll('select[data-liman-select="pol"]').forEach((sel) => {
            appendOptionIfMissing(sel, liman.display_label);
          });
        }
        if (liman.bosaltma_limani) {
          document.querySelectorAll('select[data-liman-select="pod"]').forEach((sel) => {
            appendOptionIfMissing(sel, liman.display_label);
          });
        }
        if (activeTargetSelect) {
          appendOptionIfMissing(activeTargetSelect, liman.display_label);
          activeTargetSelect.value = liman.display_label;
          activeTargetSelect.dispatchEvent(new Event("change", { bubbles: true }));
        }
        closeQlModal();
      } catch (_) {
        showQlError("Sunucuya bağlanırken bir hata oluştu.");
      } finally {
        if (qlSubmit) qlSubmit.disabled = false;
      }
    });
  }

  // KDV İadesi — Yüklenilen KDV "Alış / Hizmet Faturası" select görsel durum senkronizasyonu
  function syncKdvGfSelectState(sel) {
    if (!sel) return;
    const opt = sel.options && sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex] : null;
    const state = opt ? (opt.getAttribute("data-kdv-state") || "").trim() : "";
    if (state) {
      sel.setAttribute("data-kdv-state", state);
    } else {
      sel.removeAttribute("data-kdv-state");
    }
  }

  document.querySelectorAll("select.kdv-gf-select").forEach((sel) => {
    syncKdvGfSelectState(sel);
    sel.addEventListener("change", () => syncKdvGfSelectState(sel));
  });
})();
