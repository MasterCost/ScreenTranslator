"""แปลงข้อความปุ่มลัด เช่น Ctrl+Alt+Shift+A เป็นรหัสที่ Windows ใช้"""

DEFAULT = "Ctrl+Alt+Shift+A"
MODIFIERS = {"Ctrl": 0x2, "Alt": 0x1, "Shift": 0x4, "Win": 0x8}
# F12 ไม่ใส่ เพราะ Windows สงวนไว้
KEYS = {
    **{c: ord(c) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
    **{f"F{n}": 0x6F + n for n in range(1, 12)},
}


def build(modifiers, key):
    return "+".join([m for m in MODIFIERS if m in modifiers] + [key])


def parse(text):
    """คืน (modifiers, virtual key) หรือ None ถ้าใช้ไม่ได้"""
    *mods, key = str(text).split("+")
    if key not in KEYS or any(m not in MODIFIERS for m in mods):
        return None
    # ตัวอักษรและตัวเลขต้องกดคู่กับ Ctrl, Alt หรือ Win ไม่อย่างนั้นจะพิมพ์ไม่ได้
    if not key.startswith("F") or len(key) == 1:
        if not {"Ctrl", "Alt", "Win"} & set(mods):
            return None
    code = 0
    for m in mods:
        code |= MODIFIERS[m]
    return code, KEYS[key]
