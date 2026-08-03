(function () {
  const stepSubcategory = document.getElementById("step-subcategory");
  const stepRules = document.getElementById("step-rules");
  const submitBtn = document.getElementById("submit-btn");
  const formError = document.getElementById("form-error");
  const searchInput = document.getElementById("arena-search");
  const subcategoryLabel = document.getElementById("subcategory-label");
  const noResults = document.getElementById("no-results");
  const subcategoryOptions = Array.from(document.querySelectorAll(".subcategory-option"));

  let selectedSubcategoryId = null;

  function clearSelection() {
    subcategoryOptions.forEach((b) => b.classList.remove("selected"));
    selectedSubcategoryId = null;
    stepRules.hidden = true;
    submitBtn.disabled = true;
  }

  document.querySelectorAll(".category-option").forEach((btn) => {
    btn.addEventListener("click", () => {
      searchInput.value = "";
      document.querySelectorAll(".category-option").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");

      const slug = btn.dataset.slug;
      stepSubcategory.hidden = false;
      subcategoryLabel.textContent = "2. Arena";
      noResults.hidden = true;
      subcategoryOptions.forEach((sub) => {
        sub.hidden = sub.dataset.category !== slug;
      });
      clearSelection();
    });
  });

  // Search jumps straight past the category step and filters every arena.
  searchInput.addEventListener("input", () => {
    const query = searchInput.value.trim().toLowerCase();

    if (!query) {
      const active = document.querySelector(".category-option.selected");
      if (active) {
        subcategoryOptions.forEach((sub) => (sub.hidden = sub.dataset.category !== active.dataset.slug));
        subcategoryLabel.textContent = "2. Arena";
      } else {
        stepSubcategory.hidden = true;
      }
      noResults.hidden = true;
      clearSelection();
      return;
    }

    document.querySelectorAll(".category-option").forEach((b) => b.classList.remove("selected"));
    stepSubcategory.hidden = false;
    subcategoryLabel.textContent = "Search results";

    let matches = 0;
    subcategoryOptions.forEach((sub) => {
      const hit = sub.dataset.search.includes(query);
      sub.hidden = !hit;
      if (hit) matches += 1;
    });
    noResults.hidden = matches > 0;
    clearSelection();
  });

  subcategoryOptions.forEach((btn) => {
    btn.addEventListener("click", () => {
      subcategoryOptions.forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      selectedSubcategoryId = Number(btn.dataset.id);
      stepRules.hidden = false;
      submitBtn.disabled = false;
      stepRules.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  document.querySelectorAll(".stepper").forEach((stepper) => {
    const span = stepper.querySelector("span");
    const min = Number(stepper.dataset.min);
    const max = Number(stepper.dataset.max);

    stepper.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dir = Number(btn.dataset.dir);
        let value = Number(stepper.dataset.value) + dir;
        value = Math.max(min, Math.min(max, value));
        stepper.dataset.value = String(value);
        span.textContent = String(value);
      });
    });
  });

  // ---- custom pool mode ---------------------------------------------------

  const MIN_CUSTOM_ITEMS = 4;
  const presetMode = document.getElementById("preset-mode");
  const customMode = document.getElementById("custom-mode");
  const customTitle = document.getElementById("custom-title");
  const customItems = document.getElementById("custom-items");
  const customCount = document.getElementById("custom-count");
  let mode = "preset";

  function parseCustomItems() {
    const seen = new Set();
    const out = [];
    customItems.value.split("\n").forEach((line) => {
      const name = line.trim().replace(/\s+/g, " ").slice(0, 60);
      if (!name) return;
      const key = name.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(name);
    });
    return out;
  }

  function refreshCustomState() {
    const items = parseCustomItems();
    const enough = items.length >= MIN_CUSTOM_ITEMS;
    customCount.textContent = `${items.length} item${items.length === 1 ? "" : "s"}`;
    customCount.style.color = enough ? "var(--tier-uncommon)" : "var(--cream-400)";
    stepRules.hidden = !enough;
    submitBtn.disabled = !enough;
  }

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      mode = btn.dataset.mode;
      formError.hidden = true;

      const custom = mode === "custom";
      presetMode.hidden = custom;
      customMode.hidden = !custom;

      if (custom) {
        clearSelection();
        refreshCustomState();
      } else {
        stepRules.hidden = !selectedSubcategoryId;
        submitBtn.disabled = !selectedSubcategoryId;
      }
    });
  });

  customItems.addEventListener("input", refreshCustomState);

  submitBtn.addEventListener("click", async () => {
    const stepperValue = (field) => Number(document.querySelector(`.stepper[data-field="${field}"]`).dataset.value);
    const body = {
      budget: stepperValue("budget"),
      slots: stepperValue("slots"),
      maxPlayers: stepperValue("maxPlayers"),
      roundSeconds: stepperValue("roundSeconds"),
    };

    if (mode === "custom") {
      const items = parseCustomItems();
      if (items.length < MIN_CUSTOM_ITEMS) return;
      body.customItems = items;
      const title = customTitle.value.trim();
      if (title) body.customTitle = title;
    } else {
      if (!selectedSubcategoryId) return;
      body.subcategoryId = selectedSubcategoryId;
    }

    submitBtn.disabled = true;
    submitBtn.textContent = "Creating...";
    formError.hidden = true;

    try {
      const res = await fetch("/api/games", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        let detail = "Could not create the game. Try again.";
        try {
          const err = await res.json();
          if (err.detail) detail = err.detail;
        } catch {}
        throw new Error(detail);
      }
      const data = await res.json();
      window.location.href = `/room/${data.code}`;
    } catch (err) {
      formError.textContent = err.message || "Could not create the game. Try again.";
      formError.hidden = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "Create a game";
    }
  });
})();
