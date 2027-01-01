// หน้าเบิก: เตือนก่อนทิ้งค่าที่ยังไม่บันทึก และปิดปุ่ม "เบิกแล้ว" ระหว่างที่มีค่าค้าง
// ฝั่ง server ตรวจการล็อกและเอกสารที่บันทึกแล้วเองเสมอ ไฟล์นี้ช่วยแค่ไม่ให้ค่าที่พิมพ์ไว้หาย
document.addEventListener("DOMContentLoaded", () => {
  const form = document.querySelector("[data-role='finance-form'][data-editable]");
  if (!form) return;

  const snapshot = () => new URLSearchParams(new FormData(form)).toString();
  // data-unsaved: server ส่งค่าที่ไม่ผ่านการตรวจกลับมาแสดง ค่าเหล่านั้นยังไม่ถูกบันทึก
  const saved = form.dataset.unsaved ? null : snapshot();
  const isDirty = () => snapshot() !== saved;

  const completeButton = document.querySelector("[data-role='open-complete']");
  const reason = document.querySelector("[data-role='complete-reason']");
  const unsavedReason = document.querySelector("[data-role='unsaved-reason']");
  const hasSavedDocument = !completeButton.disabled;
  const refresh = () => {
    const dirty = isDirty();
    completeButton.disabled = dirty || !hasSavedDocument;
    reason.classList.toggle("hidden", dirty);
    unsavedReason.classList.toggle("hidden", !dirty);
  };
  form.addEventListener("input", refresh);
  form.addEventListener("change", refresh); // ช่องวันที่ส่งแค่ change
  refresh();

  let leaving = false;
  window.addEventListener("beforeunload", (event) => {
    if (leaving || !isDirty()) return;
    event.preventDefault();
    event.returnValue = ""; // เบราว์เซอร์รุ่นเก่า
  });

  const filenameOf = (response) => {
    const header = response.headers.get("Content-Disposition") || "";
    const encoded = header.match(/filename\*=UTF-8''([^;]+)/i);
    if (encoded) return decodeURIComponent(encoded[1]);
    const plain = header.match(/filename="?([^";]+)"?/i);
    return plain ? plain[1] : "";
  };

  // ดาวน์โหลดแบบปกติหน้าเว็บไม่เปลี่ยน ทั้งที่ server บันทึกค่าแล้ว จึงโหลดไฟล์เองแล้วรีเฟรชให้เห็นสถานะล่าสุด
  const download = async (button) => {
    const body = new FormData(form);
    body.append("action", button.value);
    const response = await fetch(button.getAttribute("formaction"), { method: "POST", body, redirect: "manual" });
    if (response.type === "opaqueredirect") return true; // ไม่ได้บันทึก เหตุผลอยู่ใน flash ของหน้าถัดไป
    if (!(response.headers.get("Content-Disposition") || "").startsWith("attachment")) return false;
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await response.blob());
    link.download = filenameOf(response);
    document.body.append(link);
    link.click();
    return true;
  };

  let native = false;
  form.addEventListener("submit", async (event) => {
    const button = event.submitter;
    if (native || !button || !button.value.startsWith("download")) {
      leaving = true;
      return;
    }
    event.preventDefault();
    const buttons = form.querySelectorAll("button[name='action']");
    buttons.forEach((item) => (item.disabled = true));
    const done = await download(button).catch(() => false);
    buttons.forEach((item) => (item.disabled = false));
    if (done) {
      leaving = true;
      // ไม่ใช้ reload(): หน้าที่แสดงค่าที่ไม่ผ่านการตรวจมาจาก POST จะถูกส่งซ้ำด้วยค่าเก่า
      setTimeout(() => window.location.assign(form.getAttribute("action")), 300); // ให้เบราว์เซอร์รับไฟล์ก่อน
      return;
    }
    // ค่าไม่ผ่านการตรวจหรือเครือข่ายล่ม: ส่งแบบปกติเพื่อแสดงหน้าที่ server ตอบ
    native = true;
    form.requestSubmit(button);
  });
});
