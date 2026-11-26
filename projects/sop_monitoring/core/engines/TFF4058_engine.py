"""SOP engine for TFF4058 on machine 2."""

import importlib
from typing import Any, Dict


_BaseProductEngine = importlib.import_module(
    "projects.sop_monitoring.core.engines.639957_engine"
).ProductEngine


class ProductEngine(_BaseProductEngine):
    """Count separate entries into the mini mold and simultaneous button presses."""

    def __init__(self, sop_config: Dict[str, Any]):
        super().__init__(sop_config)
        self.product_id = "TFF4058"
        self._entry_armed = {"left": False, "right": False}
        self._entry_since = {"left": None, "right": None}
        self._outside_since = {"left": None, "right": None}
        self._buttons_since = None
        # The inherited engine loads history for its own product; reload for this one.
        try:
            import time
            from shared.db.queries import EventQueries
            summary = EventQueries.get_daily_summary(
                time.strftime('%Y-%m-%d'), camera_id=self.station_id, product_id=self.product_id
            )
            self.total_products = int(summary.get("total_products", 0))
        except Exception:
            self.total_products = 0

    def _complete_current_step(self, now: float) -> None:
        super()._complete_current_step(now)
        self._entry_armed = {"left": False, "right": False}
        self._entry_since = {"left": None, "right": None}
        self._outside_since = {"left": None, "right": None}
        self._buttons_since = None

    def reset(self, now: float = None) -> None:
        super().reset(now)
        self._entry_armed = {"left": False, "right": False}
        self._entry_since = {"left": None, "right": None}
        self._outside_since = {"left": None, "right": None}
        self._buttons_since = None

    def _check_step_logic(self, step: Dict, now: float, update_status: bool = True,
                          centroid_only: bool = False) -> bool:
        logic = step.get("logic")
        if logic == "multi_trigger":
            zone = step["required_zone"]
            if not update_status:
                return any(self._is_in_zone(side, zone, centroid_only) for side in ("left", "right"))
            for side in ("left", "right"):
                # Missing detections do not establish that the hand has left the mold.
                visible = any(h.get("label", "").lower() == side for h in self.last_hands)
                inside = visible and self._is_in_zone(side, zone, centroid_only=True)
                if not visible:
                    self._entry_since[side] = None
                    self._outside_since[side] = None
                elif not inside:
                    self._entry_since[side] = None
                    if self._outside_since[side] is None:
                        self._outside_since[side] = now
                    if now - self._outside_since[side] >= 0.3:
                        self._entry_armed[side] = True
                else:
                    self._outside_since[side] = None
                    if self._entry_armed[side]:
                        if self._entry_since[side] is None:
                            self._entry_since[side] = now
                        if now - self._entry_since[side] >= 0.15:
                            self.hit_count += 1
                            self._entry_armed[side] = False
                            self._entry_since[side] = None
            return self.hit_count >= step.get("required_count", 4)
        if logic == "dual_task":
            left, right = step["left_zone"], step["right_zone"]
            simultaneous = (
                self._is_in_zone("left", left, centroid_only=True)
                and self._is_in_zone("right", right, centroid_only=True)
            ) or (
                self._is_in_zone("right", left, centroid_only=True)
                and self._is_in_zone("left", right, centroid_only=True)
            )
            if not update_status:
                return simultaneous
            if not simultaneous:
                self._buttons_since = None
                if getattr(self, "_button_triggered_at", 0.0) > 0.0:
                    return self._confirm_button_with_turntable_spin(
                        now, True, self.turntable_counter.has_spun_since(self.step_start_time)
                    )
                return False
            if self._buttons_since is None:
                self._buttons_since = now
            btn_ready = (now - self._buttons_since) >= step.get("min_dwell_sec", 0.2)
            if btn_ready:
                self.both_buttons_pressed = True
                self.turntable_counter.trigger_button_pressed(now)
                return self._confirm_button_with_turntable_spin(
                    now, True, self.turntable_counter.has_spun_since(self.step_start_time)
                )
            return False
        return super()._check_step_logic(step, now, update_status, centroid_only)
