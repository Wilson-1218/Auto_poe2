"""Auto-Follow v2 雙訊號視覺管線單元測試（ScreenTag + VanillaMinimap + HybridTracker）。"""

from __future__ import annotations

import cv2
import numpy as np

from vision.follow_types import PlayerDetection, template_dir
from vision.hybrid_tracker import HybridFollowVision, TimePositionTracker
from vision.screen_tag_detector import ScreenTagDetector
from vision.vanilla_minimap_detector import VanillaMinimapDetector


def _paste(dst: np.ndarray, patch: np.ndarray, cx: int, cy: int) -> None:
    th, tw = patch.shape[:2]
    x1 = cx - tw // 2
    y1 = cy - th // 2
    dst[y1 : y1 + th, x1 : x1 + tw] = patch


def test_screen_tag_detector_finds_p1_and_p2_on_synthetic_1080p() -> None:
    td = template_dir()
    p1_tmpl = cv2.imread(str(td / "screen_p1.png"))
    p2_tmpl = cv2.imread(str(td / "screen_p2.png"))
    assert p1_tmpl is not None and p2_tmpl is not None

    frame = np.full((1080, 1920, 3), (38, 42, 48), dtype=np.uint8)
    _paste(frame, p1_tmpl, 1100, 400)
    _paste(frame, p2_tmpl, 780, 480)

    det = ScreenTagDetector()
    p1, p2 = det.detect(frame)
    assert p1 is not None and p2 is not None
    assert p1.tag_pos is not None and p2.tag_pos is not None
    assert abs(p1.tag_pos[0] - 1100) <= 2 and abs(p1.tag_pos[1] - 400) <= 2
    assert abs(p2.tag_pos[0] - 780) <= 2 and abs(p2.tag_pos[1] - 480) <= 2
    assert p1.confidence > 0.9 and p2.confidence > 0.9
    # 腳底應在頭頂標籤正下方
    assert p1.pos[1] > p1.tag_pos[1] + 40


def test_vanilla_minimap_rejects_yellow_npc_and_white_text_wall() -> None:
    td = template_dir()
    mm_p1 = cv2.imread(str(td / "minimap_p1.png"))
    mm_p2 = cv2.imread(str(td / "minimap_p2.png"))
    assert mm_p1 is not None and mm_p2 is not None

    mm = np.full((275, 362, 3), (24, 20, 18), dtype=np.uint8)
    # 畫一條原版淡紫藍牆線（H≈110, S≈70, V≈180 -> BGR≈(180, 145, 130)）
    cv2.line(mm, (40, 40), (320, 40), (190, 150, 130), 3)
    # 疊上純白 NPC 標籤文字（S≈0），應被牆壁過濾掉
    cv2.rectangle(mm, (20, 90), (110, 120), (10, 10, 10), -1)
    cv2.putText(mm, "STASH", (25, 112), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (240, 240, 240), 2)
    # 放一顆黃色 NPC X 假干擾（BGR: 低B高G高R，H≈25）
    cv2.line(mm, (250, 90), (258, 98), (110, 210, 225), 2)
    cv2.line(mm, (258, 90), (250, 98), (110, 210, 225), 2)
    # 放真實 P1 橘 X 與 P2 藍 X（靠近中心對稱）
    _paste(mm, mm_p1, 200, 132)
    _paste(mm, mm_p2, 162, 142)

    det = VanillaMinimapDetector(path_wall_downsample=1)
    p1, p2, wall, _ = det.analyze_minimap(mm)
    assert p1 is not None and p2 is not None
    assert abs(p1.pos[0] - 200) <= 2 and abs(p1.pos[1] - 132) <= 2
    assert abs(p2.pos[0] - 162) <= 2 and abs(p2.pos[1] - 142) <= 2
    # 牆線位置應被偵測為牆，純白文字 STASH 位置不應成為牆
    assert int(np.count_nonzero(wall[37:44, 60:300])) > 100
    assert int(np.count_nonzero(wall[92:118, 22:108])) == 0


def test_time_position_tracker_rejects_single_frame_jump_and_expires_by_seconds() -> None:
    trk = TimePositionTracker(
        tau_sec=0.0, max_jump_px=80.0, confirm_sec=0.25, max_memory_sec=0.3
    )
    d0 = trk.update(PlayerDetection(pos=(100, 100), confidence=0.95), now=1.0)
    assert d0 is not None and d0.pos == (100, 100)

    # 單幀大跳變被拒絕，維持舊座標並標記 rejected_jump
    d1 = trk.update(PlayerDetection(pos=(500, 500), confidence=0.9), now=1.05)
    assert trk.rejected_jump is True
    assert d1 is not None and d1.pos == (100, 100) and d1.method == "memory"

    # 失追超過 max_memory_sec (0.3s) 後應回傳 None
    assert trk.update(None, now=1.15) is not None
    assert trk.update(None, now=1.45) is None


def test_hybrid_vision_falls_back_to_minimap_when_screen_occluded() -> None:
    td = template_dir()
    mm_p1 = cv2.imread(str(td / "minimap_p1.png"))
    mm_p2 = cv2.imread(str(td / "minimap_p2.png"))
    assert mm_p1 is not None and mm_p2 is not None

    # 主畫面全黑（模擬滿屏技能遮擋 P1/P2），僅右上小地圖清晰
    frame = np.full((1080, 1920, 3), (20, 18, 16), dtype=np.uint8)
    _paste(frame, mm_p1, 1548 + 200, 5 + 135)
    _paste(frame, mm_p2, 1548 + 165, 5 + 145)

    hv = HybridFollowVision()
    obs = hv.analyze(frame, now=1.0)
    assert obs.source == "minimap_only"
    assert obs.p1_minimap is not None and obs.p2_minimap is not None


def test_minimap_palette_loads_custom_patch_json_and_extracts_yellow_walls(tmp_path) -> None:
    import json
    from vision.minimap_palettes import get_minimap_palette, list_minimap_palettes

    custom = {
        "label": "自訂黃牆補丁",
        "p1_hsv_lower": [50, 160, 160],
        "p1_hsv_upper": [75, 255, 255],
        "p2_hsv_lower": [140, 180, 160],
        "p2_hsv_upper": [165, 255, 255],
        "wall_hsv_lower": [20, 160, 160],
        "wall_hsv_upper": [40, 255, 255],
        "wall_min_area": 20,
    }
    (tmp_path / "yellow_patch.json").write_text(json.dumps(custom), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{bad json", encoding="utf-8")

    pals = list_minimap_palettes(custom_dir=tmp_path)
    assert "vanilla" in pals and "yellow_patch" in pals and "broken" not in pals
    pal = get_minimap_palette("yellow_patch", custom_dir=tmp_path)
    assert pal.label == "自訂黃牆補丁"

    # 用黃牆配色驗證可正確抓出亮黃牆線（BGR: 0, 230, 230 -> H=30）
    mm = np.full((120, 160, 3), (15, 15, 15), dtype=np.uint8)
    cv2.line(mm, (10, 30), (150, 30), (0, 230, 230), 3)
    det = VanillaMinimapDetector(path_wall_downsample=1, palette=pal)
    _, _, wall, _ = det.analyze_minimap(mm)
    assert int(np.count_nonzero(wall[27:34, 15:145])) > 100


def test_gold_wall_patch_palette_and_auto_detection_on_screenshot_new2() -> None:
    """驗證內建黃牆補丁配色與原版模式自動偵測金黃牆，並實測 screenshot_new2.png 雙訊號＋A* 尋路。"""
    from pathlib import Path
    from ai.pathfinder import find_path_on_minimap
    from vision.minimap_palettes import list_minimap_palettes

    pals = list_minimap_palettes()
    assert "gold_wall_patch" in pals

    # 合成金黃牆小地圖（無藍白牆）：即使維持預設 vanilla 配色也應自動偵測出金黃牆線
    mm_syn = np.full((275, 362, 3), (16, 16, 16), dtype=np.uint8)
    cv2.line(mm_syn, (20, 40), (340, 40), (15, 220, 240), 3)
    cv2.line(mm_syn, (20, 220), (340, 220), (15, 220, 240), 3)
    det_auto = VanillaMinimapDetector(path_wall_downsample=1, palette="vanilla")
    _, _, w_auto, _ = det_auto.analyze_minimap(mm_syn)
    assert int(np.count_nonzero(w_auto[37:44, 30:330])) > 200

    p_img = Path("User_remarks/screenshot_new2.png")
    if not p_img.is_file():
        return
    img = cv2.imdecode(np.fromfile(str(p_img), dtype=np.uint8), cv2.IMREAD_COLOR)
    assert img is not None

    hv = HybridFollowVision(minimap_palette="vanilla")
    obs = hv.analyze(img, now=1.0)
    assert obs.p1_screen is not None and obs.p2_screen is not None
    assert obs.p1_minimap is not None and obs.p2_minimap is not None
    # 自動抓到金黃牆藍圖（相較舊版僅 247 格外圈青霧，應遠超 450 格）
    assert int(np.count_nonzero(obs.wall_mask)) >= 450

    path, margin = find_path_on_minimap(
        obs.wall_mask,
        obs.p2_minimap.pos,
        obs.p1_minimap.pos,
        grid_scale=obs.wall_path_pixel_step,
        wall_path_pixel_step=obs.wall_path_pixel_step,
    )
    assert len(path) >= 2 and margin >= 1
