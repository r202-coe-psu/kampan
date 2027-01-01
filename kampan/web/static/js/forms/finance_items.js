// หน้าเบิก: เพิ่ม/ลบรายการค่าอาหาร พขร. และสรุปยอดที่กรอกไว้ด้านขวา
// ยอดในเอกสารคำนวณที่ server (FinanceData) เสมอ สรุปนี้ปัดเศษแบบเดียวกันเพื่อให้ตัวเลขตรงกัน
document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("[data-role='finance-form']");
  const summary = document.querySelector("[data-role='claim-summary']");
  const field = (name) => form.querySelector(`[name='${name}']`);
  if (!form || !field("allowance_amount")) return; // ใบที่ล็อกโดยไม่เคยบันทึกไม่มีช่องให้สรุป

  // ---- รายการค่าอาหาร ----
  const meals = [...form.querySelectorAll("[data-role='meal-item']")];
  const inputsOf = (meal) => [...meal.querySelectorAll("input")];
  const addButton = form.querySelector("[data-role='add-meal']");
  const shown = () => meals.filter((meal) => !meal.hidden);

  const refreshMeals = () => {
    if (!addButton) return;
    addButton.disabled = shown().length === meals.length;
    shown().forEach((meal, _, all) => {
      meal.querySelector("[data-role='remove-meal']").classList.toggle("invisible", all.length === 1);
    });
  };

  addButton?.addEventListener("click", () => {
    const next = meals.find((meal) => meal.hidden);
    next.hidden = false;
    refreshMeals();
    inputsOf(next)[0].focus();
  });

  meals.forEach((meal, index) => {
    meal.querySelector("[data-role='remove-meal']")?.addEventListener("click", () => {
      // เลื่อนค่ารายการถัดไปขึ้นมาแทน เลขรายการจึงเรียงต่อกันเสมอ
      const visible = shown();
      for (let i = index; i < visible.length; i++) {
        const following = visible[i + 1] ? inputsOf(visible[i + 1]) : [];
        inputsOf(visible[i]).forEach((input, n) => (input.value = following[n]?.value ?? ""));
      }
      visible.at(-1).hidden = true;
      refreshMeals();
      form.dispatchEvent(new Event("input"));
      inputsOf(shown()[Math.min(index, shown().length - 1)])[0].focus();
    });
  });

  // ---- สรุปยอด ---- (เก็บเป็นจำนวนเต็มหน่วย 1/100 กันเศษทศนิยมเพี้ยน)
  const hundredths = (name) => Math.round(Number(field(name).value || 0) * 100);
  const halfEven = (n) => {
    const quotient = Math.floor(n / 100);
    const rest = n % 100;
    return rest > 50 || (rest === 50 && quotient % 2) ? quotient + 1 : quotient;
  };
  const number = (value) => value.toLocaleString("en-US", { maximumFractionDigits: 2 });
  const baht = (cents) =>
    (cents / 100).toLocaleString("en-US", { minimumFractionDigits: cents % 100 ? 2 : 0, maximumFractionDigits: 2 });
  const withDays = (label, days) => (days ? `${label} (${number(days / 100)} วัน)` : label);

  const claimItems = () => {
    const allowanceDays = hundredths("allowance_days");
    const lodgingDays = hundredths("lodging_days");
    const type = field("allowance_type").value.trim();
    return [
      {
        label: withDays(`ค่าเบี้ยเลี้ยงเดินทาง ${type}`.trim(), allowanceDays),
        cents: hundredths("allowance_amount"),
        started: type || allowanceDays,
      },
      { label: withDays("ค่าเช่าที่พัก", lodgingDays), cents: hundredths("lodging_amount"), started: lodgingDays },
      { label: "ค่าพาหนะ", cents: hundredths("vehicle_cost"), started: false },
      ...meals.map((_, index) => {
        const rate = hundredths(`meal_rate_${index + 1}`);
        const days = hundredths(`meal_days_${index + 1}`);
        return {
          label: `ค่าอาหาร พขร. (${rate ? baht(rate) : "-"} บาท x ${days ? number(days / 100) : "-"} วัน)`,
          cents: halfEven(rate * days),
          started: rate || days,
        };
      }),
    ].filter((item) => item.cents || item.started);
  };

  const line = ({ label, cents }) => {
    const row = document.createElement("div");
    row.className = "flex items-baseline justify-between gap-3";
    const term = document.createElement("dt");
    term.className = "min-w-0 break-words text-base-content/70";
    term.textContent = label;
    const amount = document.createElement("dd");
    amount.className = cents ? "shrink-0 font-medium tabular-nums" : "shrink-0 text-base-content/60";
    amount.textContent = cents ? baht(cents) : "กรอกไม่ครบ";
    row.append(term, amount);
    return row;
  };

  const refreshSummary = () => {
    const items = claimItems();
    summary.querySelector("[data-role='summary-items']").replaceChildren(...items.map(line));
    summary.querySelector("[data-role='summary-empty']").hidden = items.length > 0;
    const total = items.reduce((sum, item) => sum + item.cents, 0);
    summary.querySelector("[data-role='summary-total']").textContent = `${baht(total)} บาท`;
  };

  form.addEventListener("input", refreshSummary);
  refreshMeals();
  refreshSummary();
  summary.hidden = false;
});
