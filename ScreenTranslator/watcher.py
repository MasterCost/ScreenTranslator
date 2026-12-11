"""ตัดสินว่าในช่องที่เฝ้าดูมีข้อความใหม่ที่ควรแปลหรือยัง (ใช้กับโหมดแปลต่อเนื่อง)"""
import io
from difflib import SequenceMatcher

from PIL import Image


def text_key(text):
    """ย่อข้อความให้เหลือส่วนที่ใช้เปรียบเทียบ คืน "" ถ้าไม่มีตัวหนังสือเลย"""
    key = " ".join(text.split()).lower()
    return key if any(c.isalpha() for c in key) else ""


def image_key(png_bytes):
    """ใช้แทนข้อความเมื่อเครื่องไม่มีตัวอ่านข้อความ: ภาพย่อขาวดำ"""
    return Image.open(io.BytesIO(png_bytes)).convert("L").resize((160, 80)).tobytes()


def similar(a, b):
    if a is None or b is None or type(a) is not type(b):
        return False
    if isinstance(a, str):  # เผื่อตัวอ่านข้อความอ่านเพี้ยนเล็กน้อยในแต่ละรอบ
        return SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.92
    changed = sum(abs(x - y) > 25 for x, y in zip(a, b))
    return changed / len(a) < 0.004


class ChangeDetector:
    def __init__(self):
        self.previous = None    # ค่าของรอบก่อน
        self.translated = None  # ค่าที่แปลไปแล้วล่าสุด
        self.last_time = float("-inf")

    def feed(self, key, now, min_gap):
        """คืน True เมื่อข้อความนิ่งแล้ว (เหมือนรอบก่อน) และต่างจากที่แปลไปล่าสุด"""
        stable = similar(key, self.previous)
        self.previous = key
        if not key or not stable or similar(key, self.translated):
            return False
        if now - self.last_time < min_gap:  # เว้นระยะ ไม่ให้โควตาหมดเร็ว
            return False
        self.translated, self.last_time = key, now
        return True
