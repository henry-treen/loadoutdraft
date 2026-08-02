(function () {
  const stepSubcategory = document.getElementById("step-subcategory");
  const stepRules = document.getElementById("step-rules");
  const submitBtn = document.getElementById("submit-btn");
  const formError = document.getElementById("form-error");

  let selectedSubcategoryId = null;

  document.querySelectorAll(".category-option").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".category-option").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");

      const slug = btn.dataset.slug;
      stepSubcategory.hidden = false;
      document.querySelectorAll(".subcategory-option").forEach((sub) => {
        sub.hidden = sub.dataset.category !== slug;
        sub.classList.remove("selected");
      });

      selectedSubcategoryId = null;
      stepRules.hidden = true;
      submitBtn.disabled = true;
    });
  });

  document.querySelectorAll(".subcategory-option").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".subcategory-option").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      selectedSubcategoryId = Number(btn.dataset.id);
      stepRules.hidden = false;
      submitBtn.disabled = false;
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

  submitBtn.addEventListener("click", async () => {
    if (!selectedSubcategoryId) return;
    submitBtn.disabled = true;
    submitBtn.textContent = "Creating...";
    formError.hidden = true;

    const body = {
      subcategoryId: selectedSubcategoryId,
      budget: Number(document.querySelector('.stepper[data-field="budget"]').dataset.value),
      slots: Number(document.querySelector('.stepper[data-field="slots"]').dataset.value),
      maxPlayers: Number(document.querySelector('.stepper[data-field="maxPlayers"]').dataset.value),
    };

    try {
      const res = await fetch("/api/games", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error("request failed");
      const data = await res.json();
      window.location.href = `/room/${data.code}`;
    } catch (err) {
      formError.textContent = "Could not create the game. Try again.";
      formError.hidden = false;
      submitBtn.disabled = false;
      submitBtn.textContent = "Create a game";
    }
  });
})();
