"""模擬啟動相關輔助（共用小地圖擷取／分析等）。"""

from __future__ import annotations

from core.profile_manager import ProfileManager, FOLLOW_SLOT_COUNT
from vision.shared_minimap_analysis import (
    SharedMinimapAnalysis,
    analyzer_kwargs_from_follow_settings,
    follow_vision_configs_equal,
)
from vision.shared_minimap_grab import SharedMinimapGrabber, capture_regions_equal


def create_shared_minimap_grabber(
    profiles: ProfileManager,
    *,
    fps: float = 12.0,
) -> SharedMinimapGrabber | None:
    """兩槽截圖區域相同、但視覺設定不同時，僅共用 mss。"""
    if FOLLOW_SLOT_COUNT < 2:
        return None
    r0 = profiles.get_follow_settings(0).get("capture_region")
    r1 = profiles.get_follow_settings(1).get("capture_region")
    if not (capture_regions_equal(r0, r1) and r0 is not None):
        return None
    fs0 = profiles.get_follow_settings(0)
    fs1 = profiles.get_follow_settings(1)
    if follow_vision_configs_equal(fs0, fs1):
        # 視覺設定相同時改由 SharedMinimapAnalysis 涵蓋擷取
        return None
    return SharedMinimapGrabber(r0, fps=fps)


def create_shared_minimap_analysis(
    profiles: ProfileManager,
    *,
    fps: float = 12.0,
) -> SharedMinimapAnalysis | None:
    """兩槽區域與視覺設定皆相同時，共用擷取 + 單次 analyze。"""
    if FOLLOW_SLOT_COUNT < 2:
        return None
    fs0 = profiles.get_follow_settings(0)
    fs1 = profiles.get_follow_settings(1)
    if not follow_vision_configs_equal(fs0, fs1):
        return None
    region = fs0.get("capture_region")
    if region is None:
        return None
    return SharedMinimapAnalysis(
        region,
        fps=fps,
        analyzer_kwargs=analyzer_kwargs_from_follow_settings(fs0),
    )
