// หน้าเบิก: เปิด/ปิดและเพิ่ม/ลบรายการค่าใช้จ่ายอื่นๆ และสรุปยอดที่กรอกไว้ด้านขวา
// ยอดในเอกสารคำนวณที่ server (FinanceData) เสมอ สรุปนี้ปัดเศษแบบเดียวกันเพื่อให้ตัวเลขตรงกัน
document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("[data-role='finance-form']");
  const summary = document.querySelector("[data-role='claim-summary']");
  const field = (name) => form.querySelector(`[name='${name}']`);
  if (!form || !field("allowance_amount")) return; // ใบที่ล็อกโดยไม่เคยบันทึกไม่มีช่องให้สรุป

  // ---- ค่าใช้จ่ายอื่นๆ ----
  const changed = () => form.dispatchEvent(new Event("input"));
  const hasOther = field("has_other");
  const others = form.querySelector("[data-role='other-expenses']");
  const list = form.querySelector("[data-role='other-items']");
  const addButton = form.querySelector("[data-role='add-other']");
  const template = form.querySelector("[data-role='other-item-template']");
  const input = (item, name) => item.querySelector(`[name$='-${name}']`);

  hasOther.addEventListener("change", () => {
    // ส่วนที่ซ่อนต้อง disabled ด้วย: ไม่ถูกส่งและไม่ถูกบังคับกรอก
    others.hidden = others.disabled = !hasOther.checked;
    changed();
    if (hasOther.checked) field("other_heading").focus();
  });

  const refreshItems = () => {
    if (!addButton) return;
    const items = [...list.children];
    addButton.disabled = items.length >= Number(list.dataset.max);
    items.forEach((item, index) => {
      item.setAttribute("aria-label", `รายการที่ ${index + 1}`);
      item.querySelector("[data-role='other-number']").textContent = `${index + 1}.`;
      const remove = item.querySelector("[data-role='remove-other']");
      remove.setAttribute("aria-label", `ลบรายการที่ ${index + 1}`);
      remove.classList.toggle("invisible", items.length === 1);
    });
  };

  let nextIndex = list.children.length; // ชื่อช่องต้องไม่ซ้ำ server เรียงตามเลขนี้ เว้นช่วงได้
  addButton?.addEventListener("click", () => {
    list.insertAdjacentHTML("beforeend", template.innerHTML.replaceAll("__index__", nextIndex++));
    refreshItems();
    changed();
    input(list.lastElementChild, "name").focus();
  });

  list.addEventListener("click", (event) => {
    const item = event.target.closest("[data-role='remove-other']")?.closest("[data-role='other-item']");
    if (!item) return;
    const neighbour = item.nextElementSibling || item.previousElementSibling;
    item.remove();
    refreshItems();
    changed();
    input(neighbour, "name").focus();
  });

  // ---- สรุปยอด ---- (เก็บเป็นจำนวนเต็มหน่วย 1/100 กันเศษทศนิยมเพี้ยน)
  const toHundredths = (element) => Math.round(Number(element.value || 0) * 100);
  const hundredths = (name) => toHundredths(field(name));
  const halfEven = (n) => {
    const quotient = Math.floor(n / 100);
    const rest = n % 100;
    return rest > 50 || (rest === 50 && quotient % 2) ? quotient + 1 : quotient;
  };
  const number = (value) => value.toLocaleString("en-US", { maximumFractionDigits: 2 });
  const baht = (cents) =>
    (cents / 100).toLocaleString("en-US", { minimumFractionDigits: cents % 100 ? 2 : 0, maximumFractionDigits: 2 });
  const withDays = (label, days) => (days ? `${label} (${number(days / 100)} วัน)` : label);

  const otherItems = () =>
    [...list.children].map((item) => {
      const name = input(item, "name").value.trim();
      const rate = toHundredths(input(item, "rate"));
      const days = toHundredths(input(item, "days"));
      return {
        label: `${name || "(ยังไม่ระบุรายการ)"} (${rate ? baht(rate) : "-"} บาท x ${days ? number(days / 100) : "-"} วัน)`,
        cents: halfEven(rate * days),
        started: name || rate || days,
        group: field("other_heading").value.trim() || "ค่าใช้จ่ายอื่นๆ",
      };
    });

  const claimItems = () => {
    const allowanceDays = hundredths("allowance_days");
    const lodgingDays = hundredths("lodging_days");
    const type = field("allowance_type").value.trim();
    const lodgingType = field("lodging_type").value.trim();
    return [
      {
        label: withDays(`ค่าเบี้ยเลี้ยงเดินทาง ${type}`.trim(), allowanceDays),
        cents: hundredths("allowance_amount"),
        started: type || allowanceDays,
      },
      {
        label: withDays(`ค่าเช่าที่พัก ${lodgingType}`.trim(), lodgingDays),
        cents: hundredths("lodging_amount"),
        started: lodgingType || lodgingDays,
      },
      { label: "ค่าพาหนะ", cents: hundredths("vehicle_cost"), started: false },
      ...(hasOther.checked ? otherItems() : []),
    ].filter((item) => item.cents || item.started);
  };

  const groupHeading = (text) => {
    const row = document.createElement("div");
    row.className = "break-words pt-1 font-medium";
    row.textContent = text;
    return row;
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
    const claimed = claimItems();
    const firstOther = claimed.find((item) => item.group);
    const rows = claimed.flatMap((item) => (item === firstOther ? [groupHeading(item.group), line(item)] : [line(item)]));
    summary.querySelector("[data-role='summary-items']").replaceChildren(...rows);
    summary.querySelector("[data-role='summary-empty']").hidden = claimed.length > 0;
    const total = claimed.reduce((sum, item) => sum + item.cents, 0);
    summary.querySelector("[data-role='summary-total']").textContent = `${baht(total)} บาท`;
  };

  form.addEventListener("input", refreshSummary);
  refreshItems();
  refreshSummary();
  summary.hidden = false;
});
