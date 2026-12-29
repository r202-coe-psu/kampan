CSRF_EXPIRED_MESSAGE = "หน้านี้เปิดค้างนานเกินไป กรุณารีเฟรชหน้าแล้วลองใหม่อีกครั้ง"


def first_form_error(form, default: str) -> str:
    """ข้อความ error แรกของฟอร์มสำหรับ flash · ข้อผิดพลาด CSRF (ภาษาอังกฤษจาก Flask-WTF) แปลงเป็นข้อความไทย"""
    errors = [error for field_errors in form.errors.values() for error in field_errors]
    if not errors:
        return default
    first = errors[0]
    if isinstance(first, str) and first.startswith("The CSRF"):
        return CSRF_EXPIRED_MESSAGE
    return first
