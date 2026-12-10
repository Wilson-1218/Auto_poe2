"""模擬啟動相關輔助（Auto-Follow v2 共用雙訊號視覺管線）。"""

from __future__ import annotations

from core.profile_manager import FOLLOW_SLOT_COUNT, ProfileManager
from vision.follow_types import DEFAULT_MINIMAP_REGION
from vision.shared_follow_vision import SharedFollowVision


def create_shared_follow_vision(
    profiles: ProfileManager,
    *,
    fps: float = 15.0,
) -> SharedFollowVision:
    """建立供所有跟隨槽共用的單一背景擷取＋雙訊號分析執行緒。"""
    fs0 = profiles.get_follow_settings(0)
    region = dict(fs0.get("minimap_region") or DEFAULT_MINIMAP_REGION)
    palette = str(fs0.get("minimap_palette") or "vanilla")
    max_fps = float(fps)
    for slot in range(FOLLOW_SLOT_COUNT):
        s_fps = float(profiles.get_follow_settings(slot).get("follow_update_fps", 12.0))
        max_fps = max(max_fps, s_fps)
    return SharedFollowVision(
        minimap_region=region,
        minimap_palette=palette,
        fps=min(24.0, max_fps),
    )
