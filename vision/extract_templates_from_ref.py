"""
vision/extract_templates_from_ref.py
從參考截圖自動萃取 self / target 模板（一次性工具腳本）

使用時機：
  若你手邊有一張小地圖的截圖，且知道 Self / Target 的大概位置，
  可執行此腳本直接萃取模板，不需要進遊戲按 'e'。

執行方式：
  python vision/extract_templates_from_ref.py
"""

from pathlib import Path
import cv2
import numpy as np
import sys

from core.paths import app_base_dir

# ── 路徑設定 ──────────────────────────────────────────────────────
REF_IMAGE_PATH = (
    r"C:\Users\user\.cursor\projects\f-Cursor-project-Auto-poe2\assets"
    r"\c__Users_user_AppData_Roaming_Cursor_User_workspaceStorage_acdb53792b98f0312b3651a182bfe35c"
    r"_images_Snipaste_2026-03-29_13-34-33-d0d55605-6cf9-49ec-98d2-b0be56b28757.png"
)
TEMPLATE_DIR = app_base_dir() / "vision" / "templates"
TEMPLATE_HALF = 12      # 模板半徑（與 MinimapAnalyzer.TEMPLATE_HALF 一致）

# ── 自動偵測使用的 HSV 參數 ───────────────────────────────────────
ORANGE_LOWER = np.array([  6, 120,  60], dtype=np.uint8)
ORANGE_UPPER = np.array([ 25, 255, 200], dtype=np.uint8)
CYAN_LOWER   = np.array([ 88, 150,  50], dtype=np.uint8)
CYAN_UPPER   = np.array([125, 255, 180], dtype=np.uint8)
AREA_MIN, AREA_MAX = 5, 40


def find_marker(img_bgr: np.ndarray, lower, upper) -> tuple | None:
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, lower, upper)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2, 2))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    valid = [c for c in cnts if AREA_MIN <= cv2.contourArea(c) <= AREA_MAX]
    if not valid:
        return None
    best = max(valid, key=cv2.contourArea)
    M = cv2.moments(best)
    if M["m00"] == 0:
        return None
    return (int(M["m10"] / M["m00"]), int(M["m01"] / M["m00"]))


def crop_template(img: np.ndarray, cx: int, cy: int, half: int) -> np.ndarray:
    x1 = max(0, cx - half)
    y1 = max(0, cy - half)
    x2 = min(img.shape[1], cx + half + 1)
    y2 = min(img.shape[0], cy + half + 1)
    return img[y1:y2, x1:x2]


def main():
    img = cv2.imread(REF_IMAGE_PATH)
    if img is None:
        print(f"[ERROR] 無法讀取參考圖片：{REF_IMAGE_PATH}")
        sys.exit(1)

    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    results = []

    for name, lower, upper, filename in [
        ("Target（橙色）", ORANGE_LOWER, ORANGE_UPPER, "target_marker.png"),
        ("Self  （青藍色）", CYAN_LOWER,   CYAN_UPPER,   "self_marker.png"),
    ]:
        pos = find_marker(img, lower, upper)
        if pos is None:
            print(f"  MISS {name}: not found, skip")
            continue
        tmpl = crop_template(img, pos[0], pos[1], TEMPLATE_HALF)
        save_path = TEMPLATE_DIR / filename
        cv2.imwrite(str(save_path), tmpl)
        print(f"  OK {name}: center={pos}, "
              f"size={tmpl.shape[1]}x{tmpl.shape[0]} -> {save_path}")
        results.append((name, pos, tmpl, save_path))

    if not results:
        print(f"\n[WARN] No templates saved, check REF_IMAGE_PATH.")
        sys.exit(1)

    # ── 輸出驗證圖：在參考圖上標記萃取位置 ──
    vis = img.copy()
    colors = {"Target（橙色）": (0, 0, 255), "Self  （青藍色）": (0, 255, 0)}
    for name, (cx, cy), _, _ in results:
        h = TEMPLATE_HALF
        cv2.rectangle(vis, (cx - h, cy - h), (cx + h, cy + h), colors[name], 1)
        cv2.circle(vis, (cx, cy), 2, colors[name], -1)

    verify_path = TEMPLATE_DIR / "extract_verify.png"
    cv2.imwrite(str(verify_path), vis)
    print(f"\nVerify image saved: {verify_path}")
    print("(Green box=Self, Red box=Target; check positions are correct)")
    print("\nDone! minimap_analyzer.py will auto-load these templates on next run.")


if __name__ == "__main__":
    main()
