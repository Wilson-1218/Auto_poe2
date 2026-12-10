"""MinimapAnalyzer OpenCV 偵錯 CLI（python -m vision.minimap_debug）。"""
from __future__ import annotations

import sys
import time
from typing import Tuple

import cv2
import numpy as np

from vision.minimap_analyzer import MinimapAnalyzer, _minimap_template_dir
from vision.minimap_state import MinimapState


def _label(method: str, conf: float) -> str:
    """產生標記旁的偵錯標籤字串。"""
    if method == "template":
        return f"[T:{conf:.2f}]"
    if method == "hsv":
        return "[H]"
    if method == "memory":
        return "[M]"    # 記憶位置（遮擋中）
    return "[?]"


def _build_debug_frame(
    frame_bgr: np.ndarray,
    state: MinimapState,
    target_mask: np.ndarray,
) -> np.ndarray:
    """
    在原始畫面上疊加偵錯標記，右側拼接 Target Mask 黑白圖。

    標記說明：
      綠圈（實線） = Self 已偵測
      綠圈（虛線） = Self 記憶位置（遮擋中）
      紅圈（實線） = Target 已偵測
      藍紫圈（虛線）= Target 記憶位置（遮擋中）
      小十字   = 本幀原始偵測點（與平滑位置不同時顯示）

    標籤：[T:0.82]=模板  [H]=HSV備援  [M]=記憶  [?]=遺失
    """
    vis = frame_bgr.copy()

    # ── Self ──
    if state.self_pos is not None:
        cx, cy = state.self_pos
        is_mem = state.self_lost > 0
        if is_mem:
            color = (180, 220, 180)   # 淡綠 = 記憶
            thick = 1
        elif state.self_method == "template":
            color = (0, 255, 0)       # 亮綠 = 模板
            thick = 2
        else:
            color = (0, 200, 100)     # 中綠 = HSV
            thick = 2
        cv2.circle(vis, (cx, cy), 9, color, thick)
        lbl = "S" + _label(state.self_method, state.self_conf)
        if is_mem:
            lbl += f"×{state.self_lost}"
        cv2.putText(vis, lbl, (cx + 10, cy - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1)
        # 原始偵測點（若與平滑位置不同則顯示小十字）
        if state.self_pos_raw and state.self_pos_raw != state.self_pos:
            rx, ry = state.self_pos_raw
            cv2.drawMarker(vis, (rx, ry), (100, 255, 100),
                           cv2.MARKER_CROSS, 7, 1)

    # ── Target ──
    if state.target_pos is not None:
        tx, ty = state.target_pos
        is_mem = state.target_lost > 0
        if is_mem:
            color = (200, 180, 255)   # 淡紫 = 記憶
            thick = 1
        elif state.target_method == "template":
            color = (0, 0, 255)       # 亮紅 = 模板
            thick = 2
        else:
            color = (0, 100, 220)     # 橙紅 = HSV
            thick = 2
        cv2.circle(vis, (tx, ty), 9, color, thick)
        lbl = "T" + _label(state.target_method, state.target_conf)
        if is_mem:
            lbl += f"×{state.target_lost}"
        cv2.putText(vis, lbl, (tx + 10, ty - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.38, color, 1)
        # 原始偵測點
        if state.target_pos_raw and state.target_pos_raw != state.target_pos:
            rx, ry = state.target_pos_raw
            cv2.drawMarker(vis, (rx, ry), (100, 100, 255),
                           cv2.MARKER_CROSS, 7, 1)

    mask_3ch = cv2.cvtColor(target_mask, cv2.COLOR_GRAY2BGR)
    cv2.putText(mask_3ch, "Target Mask", (4, 16),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (80, 220, 80), 1)
    cv2.putText(mask_3ch, "(HSV fallback view)", (4, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.33, (120, 120, 120), 1)

    return np.hstack([vis, mask_3ch])


# ── HSV Tuner 滑桿設定 ────────────────────────────────────────────
_TB_DEFAULTS = {
    "H_MIN": 140,   # 洋紅色 #FF00FF
    "H_MAX": 165,
    "S_MIN": 180,
    "S_MAX": 255,
    "V_MIN": 180,
    "V_MAX": 255,
}
_TUNER_WIN = "HSV Tuner"


def _create_trackbars() -> None:
    blank = np.zeros((60, 400, 3), dtype=np.uint8)
    cv2.imshow(_TUNER_WIN, blank)
    cv2.createTrackbar("H_MIN", _TUNER_WIN, _TB_DEFAULTS["H_MIN"], 179, lambda _: None)
    cv2.createTrackbar("H_MAX", _TUNER_WIN, _TB_DEFAULTS["H_MAX"], 179, lambda _: None)
    cv2.createTrackbar("S_MIN", _TUNER_WIN, _TB_DEFAULTS["S_MIN"], 255, lambda _: None)
    cv2.createTrackbar("S_MAX", _TUNER_WIN, _TB_DEFAULTS["S_MAX"], 255, lambda _: None)
    cv2.createTrackbar("V_MIN", _TUNER_WIN, _TB_DEFAULTS["V_MIN"], 255, lambda _: None)
    cv2.createTrackbar("V_MAX", _TUNER_WIN, _TB_DEFAULTS["V_MAX"], 255, lambda _: None)


def _read_trackbars() -> Tuple[np.ndarray, np.ndarray]:
    lower = np.array([
        cv2.getTrackbarPos("H_MIN", _TUNER_WIN),
        cv2.getTrackbarPos("S_MIN", _TUNER_WIN),
        cv2.getTrackbarPos("V_MIN", _TUNER_WIN),
    ], dtype=np.uint8)
    upper = np.array([
        cv2.getTrackbarPos("H_MAX", _TUNER_WIN),
        cv2.getTrackbarPos("S_MAX", _TUNER_WIN),
        cv2.getTrackbarPos("V_MAX", _TUNER_WIN),
    ], dtype=np.uint8)
    return lower, upper


def _set_topmost(*window_names: str) -> None:
    """
    將指定的 OpenCV 視窗設為 Always-on-Top（Windows only）。

    必須在 cv2.imshow() + cv2.waitKey(1) 至少執行一次後才能呼叫，
    因為視窗要先讓 Windows 完成建立才能透過 Win32 API 找到它。

    Args:
        *window_names: 一個或多個視窗標題字串。
    """
    if sys.platform != "win32":
        return

    import ctypes
    user32 = ctypes.windll.user32
    HWND_TOPMOST = -1
    SWP_NOMOVE   = 0x0002
    SWP_NOSIZE   = 0x0001
    flags        = SWP_NOMOVE | SWP_NOSIZE

    for name in window_names:
        hwnd = user32.FindWindowW(None, name)
        if hwnd:
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)



if __name__ == "__main__":
    TARGET_FPS  = 20
    FRAME_DELAY = 1.0 / TARGET_FPS

    r = MinimapAnalyzer.CAPTURE_REGION
    print("=== Minimap Analyzer Debug（雙模偵測 + 位置追蹤）===")
    print(f"擷取區域 : 左上 ({r['left']}, {r['top']}) → "
          f"右下 ({r['left']+r['width']}, {r['top']+r['height']})  "
          f"[{r['width']} × {r['height']} px]")
    print(f"模板目錄 : {_minimap_template_dir()}")
    print(f"目標 FPS : {TARGET_FPS}")
    print()
    print("標籤說明：")
    print("  S[T:0.82] = Self 用模板找到，信心 0.82")
    print("  S[H]      = Self 用 HSV 備援找到")
    print("  S[?]      = Self 找不到")
    print()
    print("按鍵：")
    print("  e → 把當前幀的偵測結果存成模板（self_marker.png / target_marker.png）")
    print("      ※ 兩個標記都要先被找到（圓圈出現）才能存")
    print("  p → 列印目前 HSV 滑桿數值（可貼回程式碼）")
    print("  s → 截圖存檔")
    print("  q → 退出\n")

    screenshot_count = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    with MinimapAnalyzer() as analyzer:
        # 啟動時顯示模板載入狀態
        tl = analyzer.templates_loaded
        print(f"模板載入：Self={'✓' if tl['self'] else '✗'}  "
              f"Target={'✓' if tl['target'] else '✗'}")
        if not any(tl.values()):
            print("  → 尚無模板，目前使用 HSV 備援模式")
            print("  → 等畫面中出現標記後按 'e' 建立模板\n")
        else:
            print()

        _create_trackbars()

        _topmost_set = False   # 只需設定一次
        while True:
            t_start = time.perf_counter()

            frame = analyzer.capture()
            hsv   = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)

            # ── 從滑桿讀取 Target 的即時 HSV 閾值 ──
            tuner_lower, tuner_upper = _read_trackbars()
            live_target_mask = cv2.inRange(hsv, tuner_lower, tuner_upper)
            live_target_mask = cv2.morphologyEx(
                live_target_mask, cv2.MORPH_OPEN, kernel
            )

            # ── 完整分析（使用固定閾值 + 模板）──
            state = analyzer.analyze(frame)

            # ── 終端機輸出 ──
            sp = state.self_pos
            tp = state.target_pos
            self_str   = f"({sp[0]:3d},{sp[1]:3d}){_label(state.self_method,state.self_conf)}" \
                         if sp else "  NOT FOUND  "
            target_str = f"({tp[0]:3d},{tp[1]:3d}){_label(state.target_method,state.target_conf)}" \
                         if tp else "  NOT FOUND  "
            print(
                f"\r[Self]{self_str}  [Target]{target_str}  "
                f"H[{tuner_lower[0]:3d}~{tuner_upper[0]:3d}] "
                f"S[{tuner_lower[1]:3d}~{tuner_upper[1]:3d}] "
                f"V[{tuner_lower[2]:3d}~{tuner_upper[2]:3d}]",
                end="", flush=True,
            )

            debug_frame = _build_debug_frame(frame, state, live_target_mask)
            cv2.imshow("Minimap Debug", debug_frame)

            key = cv2.waitKey(1) & 0xFF

            # 第一幀渲染完後設頂置（waitKey 後視窗才真正建立完成）
            if not _topmost_set:
                _set_topmost("Minimap Debug", _TUNER_WIN)
                _topmost_set = True

            if key == ord("q"):
                print("\n結束偵錯。")
                break

            elif key == ord("e"):
                # ── 存模板 ──
                saved = []
                if state.self_pos is not None:
                    p = analyzer.save_template(frame, state.self_pos, "self_marker.png")
                    saved.append(f"Self  → {p}")
                if state.target_pos is not None:
                    p = analyzer.save_template(frame, state.target_pos, "target_marker.png")
                    saved.append(f"Target→ {p}")
                if saved:
                    print("\n模板已儲存：")
                    for s in saved:
                        print(f"  {s}")
                    tl = analyzer.templates_loaded
                    print(f"  現在：Self={'✓' if tl['self'] else '✗'}  "
                          f"Target={'✓' if tl['target'] else '✗'}")
                else:
                    print("\n  ✗ 無偵測結果，無法儲存模板（請先確認圓圈出現）")

            elif key == ord("p"):
                print(
                    f"\n>>> TARGET_HSV_LOWER = np.array([{tuner_lower[0]:3d}, "
                    f"{tuner_lower[1]:3d}, {tuner_lower[2]:3d}], dtype=np.uint8)"
                )
                print(
                    f">>> TARGET_HSV_UPPER = np.array([{tuner_upper[0]:3d}, "
                    f"{tuner_upper[1]:3d}, {tuner_upper[2]:3d}], dtype=np.uint8)"
                )

            elif key == ord("s"):
                screenshot_count += 1
                fname = f"minimap_debug_{screenshot_count:03d}.png"
                cv2.imwrite(fname, debug_frame)
                print(f"\n截圖已存至 {fname}")

            elapsed    = time.perf_counter() - t_start
            sleep_time = FRAME_DELAY - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)

    cv2.destroyAllWindows()

