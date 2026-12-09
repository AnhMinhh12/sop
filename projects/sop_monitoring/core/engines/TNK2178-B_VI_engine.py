import time
import logging
import cv2
import numpy as np
from typing import Dict, List, Any, Optional

logger = logging.getLogger(__name__)


class ProductEngine:
    """
    Engine logic độc lập cho mã sản phẩm TNK2178-B_VI (6 bước, không dùng bàn giữa, không có robot):
      B1: Lấy SP ra khỏi khuôn (bắt buộc không còn SP trong khuôn)
      B2: Lấy 2 slide ra (bắt buộc còn 2/4 slide trong khuôn)
      B3: Lắp 2 slide vào khuôn (bắt buộc đủ 4/4 slide trong khuôn)
      B4: Lấy 2 slide còn lại ra (bắt buộc còn 2/4 slide trong khuôn)
      B5: Lắp 2 slide vào khuôn (bắt buộc đủ 4/4 slide trong khuôn)
      B6: Nhấn nút xanh bên phải (bắt buộc mâm xoay phải xoay mới hoàn thành)
    """

    def __init__(self, sop_config: Dict[str, Any]):
        self.station_id = sop_config.get("station_id")
        self.zones = sop_config.get("zones", {})
        self.sop_steps = sop_config.get("steps", [])
        self.config = sop_config.get("config", {"w": 640, "h": 480})
        self.product_id = sop_config.get("product_id", "TNK2178-B_VI")
        self.max_cycle_time = float(self.config.get("max_cycle_time_sec", 65.0))
        self.restart_threshold = self.config.get(
            "restart_allowed_until_step", len(self.sop_steps) // 2
        )

        self.sorted_zones = []
        for name, pts in self.zones.items():
            poly = np.array(pts, np.float32)
            self.sorted_zones.append({
                "name": name,
                "pts": pts,
                "area": cv2.contourArea(poly),
            })
        self.sorted_zones.sort(key=lambda x: x["area"])

        self.current_step_idx = 0
        self.step_start_time = 0.0
        self.last_update_time = 0.0
        self._completed_at = 0.0
        self.last_hands: List[Dict] = []
        self.last_products: List[Dict] = []
        self.last_robots: List[Dict] = []
        self.hand_dist = -1.0

        self.is_failed = False
        self.violation_notified = False
        self.failed_step_idx = -1
        self.violation_type: Optional[str] = None
        self.last_completed_zone: Optional[str] = None
        self.last_completed_time = 0.0
        self.status_msg = "Sẵn sàng"

        self.hand_states = {
            "left": {"zone": None, "entry_time": 0.0},
            "right": {"zone": None, "entry_time": 0.0},
        }
        self.hand_last_seen = {"left": 0.0, "right": 0.0}

        self._zone_last_seen: Dict[str, Dict[str, float]] = {}
        self._stay_timer: Dict[str, Dict[str, float]] = {}
        self._zone_triggered: Dict[str, Dict[str, bool]] = {}
        self._hit_registered: Dict[str, Dict[str, bool]] = {}
        self.robot_entered_zone: Dict[str, bool] = {}
        self.hit_count = 0
        self.last_trigger_states: Dict[str, Any] = {}
        self.waiting_for_start = True
        self.cycle_count = 0
        self.s1_withdrawn = True
        self.start_zone_entry_time = 0.0
        self.cycle_start_time = 0.0
        self._slide_stable_since = 0.0
        self.last_spin_confirmed_time = 0.0

        self.total_products = 0
        self._pending_product_event: Optional[Dict[str, Any]] = None

        self.turntable_fgbg = cv2.createBackgroundSubtractorMOG2(
            history=20, varThreshold=50, detectShadows=False
        )
        self.turntable_state = "IDLE"
        self.turntable_trigger_time = 0.0
        self.turntable_spin_start_time = 0.0
        self.turntable_spin_finish_time = 0.0
        self.turntable_spin_frames = 0
        self.turntable_spin_gap_frames = 0
        self.turntable_peak_motion = 0
        self.turntable_max_prods = 0
        self.turntable_last_count_time = 0.0
        self.turntable_debounce_sec = 5.0
        self.max_allowed_spin_duration = 5.5
        self.last_turntable_motion_score = 0
        self.is_turntable_moving = False
        self.current_date = time.strftime("%Y-%m-%d")

        try:
            from shared.db.queries import EventQueries
            today_str = time.strftime("%Y-%m-%d")
            db_summary = EventQueries.get_daily_summary(
                today_str, camera_id=self.station_id, product_id=self.product_id
            )
            self.total_products = int(db_summary.get("total_products", 0))
        except Exception as e:
            logger.warning(f"ProductEngine [{self.product_id}]: Could not load history from DB: {e}")

    def log_debug(self, msg: str, tag: str = ""):
        import os
        os.makedirs("data/logs", exist_ok=True)
        safe_pid = str(tag or self.product_id).replace("/", "_").replace("\\", "_")
        log_path = os.path.join("data/logs", f"{safe_pid}_debug.txt")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] {msg}\n")
        except Exception:
            pass
        logger.debug(f"[{safe_pid}] {msg}")

    def reset(self, now: float = None) -> None:
        now_ts = now if now else time.time()
        self.current_step_idx = 0
        self.is_failed = False
        self.violation_notified = False
        self.violation_type = None
        self.failed_step_idx = -1
        self.step_start_time = now_ts
        self.last_update_time = now_ts
        self.last_trigger_states = {}
        self.waiting_for_start = True
        self._zone_last_seen = {}
        self._stay_timer = {}
        self._zone_triggered = {}
        self._hit_registered = {}
        self.robot_entered_zone = {}
        self.robot_entered_zone = {}
        self.hit_count = 0
        self.last_completed_zone = None
        self.last_completed_time = now_ts
        self.start_zone_entry_time = 0.0
        self.cycle_start_time = 0.0
        self._slide_stable_since = 0.0
        self.hand_states = {
            "left": {"zone": None, "entry_time": 0.0},
            "right": {"zone": None, "entry_time": 0.0},
        }
        self.hand_last_seen = {"left": 0.0, "right": 0.0}
        self.log_debug("ENGINE RESET", self.product_id)

    def get_status(self) -> Dict[str, Any]:
        return self._get_status_result({"left": None, "right": None}, "idle")

    def update(
        self,
        hands_data: List[Dict],
        products_data: List[Dict] = None,
        robot_data: List[Dict] = None,
    ) -> Dict[str, Any]:
        now = time.time()
        self.max_cycle_time = float(self.config.get("max_cycle_time_sec", 65.0))

        today = time.strftime("%Y-%m-%d")
        if today != self.current_date:
            self.current_date = today
            self.total_products = 0
            self.cycle_count = 0

        self.last_hands = hands_data or []
        self.last_products = products_data if products_data is not None else []
        self.last_robots = robot_data if robot_data is not None else []

        if self.sop_steps:
            s1_zones = self._get_all_zones_for_step(self.sop_steps[0])
            if not any(self._is_in_zone(side, z) for side in ("left", "right") for z in s1_zones):
                self.s1_withdrawn = True

        seen_sides = set()
        for hand in self.last_hands:
            side = str(hand.get("label", "")).lower()
            if side in ("left", "right"):
                self.hand_last_seen[side] = now
                seen_sides.add(side)

        for side in ("left", "right"):
            if side not in seen_sides and self.hand_last_seen[side] > 0.0 and (now - self.hand_last_seen[side] > 0.8):
                if self.hand_states[side]["zone"] is not None:
                    self.hand_states[side]["zone"] = None
                    self.hand_states[side]["entry_time"] = 0.0

        active_zones = {"left": None, "right": None}
        for side in ("left", "right"):
            current_zone = None
            if self.current_step_idx < len(self.sop_steps):
                for z_name in self._get_all_zones_for_step(self.sop_steps[self.current_step_idx]):
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break
            if not current_zone and self.current_step_idx + 1 < len(self.sop_steps):
                for z_name in self._get_all_zones_for_step(self.sop_steps[self.current_step_idx + 1]):
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break
            if not current_zone and self.current_step_idx > 0 and self.sop_steps:
                for z_name in self._get_all_zones_for_step(self.sop_steps[0]):
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break

            active_zones[side] = current_zone
            if current_zone != self.hand_states[side]["zone"]:
                self.hand_states[side]["zone"] = current_zone
                self.hand_states[side]["entry_time"] = now

        if self.last_update_time == 0.0:
            self.last_update_time = now
            self.step_start_time = now
            return self._get_status_result(active_zones, "idle")

        self.last_update_time = now
        self.hand_dist = self._get_hand_distance()

        if self._completed_at > 0.0:
            if now - self._completed_at < 1.5:
                return self._get_status_result(active_zones, "completed")
            self._completed_at = 0.0
            self.reset(now=now)

        if self.is_failed:
            step_1_zones = self._get_all_zones_for_step(self.sop_steps[0]) if self.sop_steps else []
            sustained = any(
                self._is_in_zone(side, z)
                and (now - (self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == z else now)) >= 0.2
                for side in ("left", "right")
                for z in step_1_zones
            )
            if sustained:
                self.reset(now=now)
                self.cycle_count += 1
                self.waiting_for_start = False
                self.cycle_start_time = now
                return self._get_status_result(active_zones, "processing")
            return self._get_status_result(active_zones, "violation", violation_type=self.violation_type)

        if self.current_step_idx < len(self.sop_steps):
            current_step = self.sop_steps[self.current_step_idx]
            current_zones = self._get_all_zones_for_step(current_step)
            is_in_current_area = any(
                self._is_in_zone(side, z) for side in ("left", "right") for z in current_zones
            )

            if self.waiting_for_start:
                if is_in_current_area:
                    if self.start_zone_entry_time == 0.0:
                        self.start_zone_entry_time = now
                    if now - self.start_zone_entry_time >= 0.1:
                        self.waiting_for_start = False
                        self.cycle_start_time = now
                        self.cycle_count += 1
                        self.step_start_time = now
                        self.last_completed_time = now
                        self.start_zone_entry_time = 0.0
                        if current_step.get("logic") == "robot_and_zone_absent":
                            self.robot_entered_zone[current_step.get("required_zone")] = True
                        elif current_step.get("logic") == "multi_trigger":
                            self.hit_count = 1
                    else:
                        self.status_msg = "Sẵn sàng (Đang kích hoạt...)"
                        return self._get_status_result(active_zones, "idle")
                else:
                    self.start_zone_entry_time = 0.0
                    self.status_msg = "Sẵn sàng"
                    return self._get_status_result(active_zones, "idle")

            if (now - self.cycle_start_time) > self.max_cycle_time:
                self.is_failed = True
                self.violation_type = "timeout"
                self.failed_step_idx = self.current_step_idx
                return self._get_status_result(active_zones, "violation", violation_type="timeout")

            if (
                self.current_step_idx > self.restart_threshold
                and self.current_step_idx < len(self.sop_steps) - 1
                and self.s1_withdrawn
                and (now - self.last_completed_time > 2.5)
                and not is_in_current_area
                and self.sop_steps
            ):
                s1_zones = self._get_all_zones_for_step(self.sop_steps[0])
                next_zones = (
                    self._get_all_zones_for_step(self.sop_steps[self.current_step_idx + 1])
                    if self.current_step_idx + 1 < len(self.sop_steps)
                    else []
                )
                if not any(z in current_zones for z in s1_zones) and not any(z in next_zones for z in s1_zones):
                    if not any(z == self.last_completed_zone and (now - self.last_completed_time < 1.0) for z in s1_zones):
                        sustained_s1 = any(
                            self._is_in_zone(side, z)
                            and self.hand_states[side]["zone"] == z
                            and self.hand_states[side]["entry_time"] > self.step_start_time
                            and (now - self.hand_states[side]["entry_time"]) >= 0.2
                            for side in ("left", "right")
                            for z in s1_zones
                        )
                        if sustained_s1:
                            self.is_failed = True
                            self.violation_type = "skip_step"
                            self.failed_step_idx = self.current_step_idx
                            return self._get_status_result(active_zones, "violation", violation_type="skip_step")

            if self._check_step_logic(current_step, now):
                min_dwell = current_step.get("min_dwell_sec", self.config.get("min_step_dwell_sec", 0.3))
                if (now - self.step_start_time) >= min_dwell:
                    self._complete_current_step(now)

            self.status_msg = (
                f"Đang thực hiện: {current_step['step_name']}"
                if is_in_current_area
                else f"Đang chờ: {current_step['step_name']}"
            )

        return self._get_status_result(active_zones, "processing")

    def _complete_current_step(self, now: float) -> None:
        step = self.sop_steps[self.current_step_idx]
        self.log_debug(f"STEP COMPLETED: {self.current_step_idx + 1}/{len(self.sop_steps)} - {step['step_name']}", self.product_id)
        self.last_completed_zone = step.get("required_zone")
        self.last_completed_time = now
        self._slide_stable_since = 0.0

        if self.sop_steps and self.last_completed_zone in self._get_all_zones_for_step(self.sop_steps[0]):
            self.s1_withdrawn = False

        self.current_step_idx += 1
        self.step_start_time = now
        self.hit_count = 0
        self.last_trigger_states = {}
        self._stay_timer = {}
        self._zone_last_seen = {}
        self._zone_triggered = {}
        self._hit_registered = {}
        self.robot_entered_zone = {}

        if self.current_step_idx >= len(self.sop_steps):
            self._completed_at = now

    def _get_status_result(self, active_zones: Dict, status: str, violation_type: str = None) -> Dict:
        step_list = [s["step_name"] for s in self.sop_steps]
        cur_step_name = (
            self.sop_steps[self.current_step_idx]["step_name"]
            if self.current_step_idx < len(self.sop_steps)
            else "HOÀN THÀNH"
        )
        detected_parts = [f"{side[0].upper()}:{zone}" for side, zone in active_zones.items() if zone]
        detected_label = ", ".join(detected_parts) if detected_parts else "Idle"

        if self.waiting_for_start:
            cycle_time_left = self.max_cycle_time
        elif self.is_failed or self.current_step_idx >= len(self.sop_steps):
            cycle_time_left = 0.0
        else:
            cycle_time_left = max(0.0, self.max_cycle_time - (self.last_update_time - self.cycle_start_time))

        res: Dict[str, Any] = {
            "sop_status": status,
            "status_msg": self.status_msg,
            "expected_step": cur_step_name,
            "detected_label": detected_label,
            "step_index": self.current_step_idx,
            "progress_percent": (
                (self.current_step_idx / len(self.sop_steps)) * 100
                if self.current_step_idx < len(self.sop_steps)
                else 100
            ),
            "is_failed": self.is_failed,
            "failed_step_idx": self.failed_step_idx,
            "hit_count": self.hit_count,
            "cycle_count": self.cycle_count,
            "hands_info": active_zones,
            "step_list": step_list,
            "cycle_time_left": cycle_time_left,
            "max_cycle_time": self.max_cycle_time,
            "is_machine_stopped": False,
            "machine_stopped_duration": 0.0,
            "stop_count": 0,
            "total_downtime_sec": 0.0,
            "machine_status": "running",
            "total_products": self.total_products,
            "product_id": self.product_id,
            "turntable_state": self.turntable_state,
            "is_turntable_moving": self.is_turntable_moving,
        }

        if self._pending_product_event:
            res["new_product_event"] = self._pending_product_event
            self._pending_product_event = None

        if self.is_failed:
            if violation_type:
                self.violation_type = violation_type
            if not self.violation_notified:
                self.violation_notified = True
            else:
                status = "failed_silent"

            msg = "VI PHẠM - QUAY LẠI BƯỚC 1"
            if self.violation_type == "timeout":
                msg = "VI PHẠM - QUÁ THỜI GIAN CHỜ"
            elif self.violation_type == "skip_step":
                msg = "VI PHẠM - BỎ BƯỚC"

            elapsed = (self.last_update_time - self.cycle_start_time) if self.cycle_start_time > 0 else self.max_cycle_time
            res.update({
                "detected_label": msg,
                "sop_status": status,
                "violation_type": self.violation_type or "skip_step",
                "step_index": 0,
                "progress_percent": 0,
                "cycle_time_left": 0.0,
                "duration": round(elapsed, 1),
            })

        return res

    def _check_step_logic(
        self,
        step: Dict,
        now: float,
        update_status: bool = True,
        centroid_only: bool = False,
        shrink_factor: float = 0.0,
    ) -> bool:
        logic = step.get("logic")
        target = step.get("required_zone")
        mode = step.get("active_hand", "any")

        if logic == "robot_and_zone_absent":
            min_dwell = float(step.get("min_dwell_sec", 0.2))
            hand_in_zone = any(
                self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                for side in ("left", "right")
            )
            robot_in_zone = self._is_object_in_zone(self.last_robots, target)
            actor_in_zone = hand_in_zone or robot_in_zone

            if not update_status:
                return actor_in_zone

            if target not in self._zone_last_seen:
                self._zone_last_seen[target] = {"left": 0.0, "right": 0.0}
            if actor_in_zone:
                if self._zone_last_seen[target]["left"] == 0.0:
                    self._zone_last_seen[target]["left"] = now
                if (now - self._zone_last_seen[target]["left"]) >= min_dwell:
                    self.robot_entered_zone[target] = True
            else:
                self._zone_last_seen[target]["left"] = 0.0

            if not self.robot_entered_zone.get(target, False):
                return False
            if actor_in_zone:
                return False
            w, h = self.config.get("w", 640), self.config.get("h", 480)
            return self.count_products_in_mold(self.last_products, w, h) == 0

        if logic == "zone_trigger":
            if target not in self._zone_triggered:
                self._zone_triggered[target] = {"left": False, "right": False}
            for side in ("left", "right"):
                is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                if is_in and step.get("require_product", False) and not self._is_product_in_zone(target):
                    is_in = False
                if is_in and update_status:
                    entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == target else now
                    if entry > 0.0 and (now - entry) >= step.get("min_dwell_sec", 0.2):
                        self._zone_triggered[target][side] = True

            if not update_status:
                if mode == "both":
                    return self._is_in_zone("left", target, centroid_only, shrink_factor) and self._is_in_zone("right", target, centroid_only, shrink_factor)
                return any(self._is_in_zone(side, target, centroid_only, shrink_factor) for side in ("left", "right"))

            if mode == "both":
                matched = self._zone_triggered[target]["left"] and self._zone_triggered[target]["right"]
            elif mode == "any":
                matched = self._zone_triggered[target]["left"] or self._zone_triggered[target]["right"]
            else:
                matched = self._zone_triggered[target].get(mode, False)

            if matched and target in ("button_right", "button_left"):
                return (now - self.last_spin_confirmed_time) <= 5.0 and self.last_spin_confirmed_time >= self.step_start_time
            return matched

        if logic == "stay_in_zone":
            min_dur = step.get("min_duration_sec", 0.5)
            if target not in self._stay_timer:
                self._stay_timer[target] = {"left": 0.0, "right": 0.0}
            for side in ("left", "right"):
                is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                if is_in and step.get("require_product", False) and not self._is_product_in_zone(target):
                    is_in = False
                if is_in and update_status:
                    if self._stay_timer[target][side] == 0.0:
                        self._stay_timer[target][side] = now
                elif update_status:
                    self._stay_timer[target][side] = 0.0

            if mode == "any":
                return any(self._stay_timer[target][s] > 0.0 and (now - self._stay_timer[target][s]) >= min_dur for s in ("left", "right"))
            if mode == "both":
                return all(self._stay_timer[target][s] > 0.0 and (now - self._stay_timer[target][s]) >= min_dur for s in ("left", "right"))
            return self._stay_timer[target].get(mode, 0.0) > 0.0 and (now - self._stay_timer[target].get(mode, 0.0)) >= min_dur

        if logic == "multi_trigger":
            count_needed = step.get("required_count", 1)
            nearest = self._select_nearest_hands("work_area", n=2) if mode == "nearest_2" else {"left", "right"}
            if target not in self._zone_last_seen:
                self._zone_last_seen[target] = {"left": 0.0, "right": 0.0}
            if target not in self._hit_registered:
                self._hit_registered[target] = {"left": False, "right": False}

            for side in ("left", "right"):
                if mode == "nearest_2" and side not in nearest:
                    continue
                is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                if is_in and step.get("require_product", False) and not self._is_product_in_zone(target):
                    is_in = False
                is_in_debounced = is_in
                if not is_in and update_status:
                    last_seen = self._zone_last_seen[target].get(side, 0.0)
                    if last_seen > 0.0 and (now - last_seen) < 0.3:
                        is_in_debounced = True
                if update_status and is_in:
                    self._zone_last_seen[target][side] = now

                if update_status:
                    entry_dwell = min(0.15, float(step.get("min_dwell_sec", 0.15)))
                    if is_in_debounced:
                        entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == target else now
                        if entry > 0.0 and (now - entry) >= entry_dwell and not self._hit_registered[target].get(side, False):
                            self.hit_count += 1
                            self._hit_registered[target][side] = True
                    else:
                        self._hit_registered[target][side] = False
                    self.last_trigger_states[side] = is_in_debounced

            if not update_status:
                return any(self._is_in_zone(side, target, centroid_only, shrink_factor) for side in nearest)

            base_ok = self.hit_count >= count_needed
            has_exact, has_min = "expected_slides_exact" in step, "expected_slides_min" in step
            if not has_exact and not has_min:
                return base_ok

            if not base_ok or any(self._is_in_zone(side, target) for side in ("left", "right")):
                self._slide_stable_since = 0.0
                return False

            w, h = self.config.get("w", 640), self.config.get("h", 480)
            slide_cnt = self.count_slides_in_mold(self.last_products, w, h)
            if (has_exact and slide_cnt != int(step["expected_slides_exact"])) or (
                has_min and slide_cnt < int(step["expected_slides_min"])
            ):
                self._slide_stable_since = 0.0
                return False

            if self._slide_stable_since == 0.0:
                self._slide_stable_since = now
            return (now - self._slide_stable_since) >= float(step.get("slide_confirm_sec", 0.15))

        if logic == "dual_task":
            l_zone, r_zone = step.get("left_zone"), step.get("right_zone")
            if not update_status:
                return (
                    self._is_in_zone("left", l_zone, centroid_only, shrink_factor)
                    and self._is_in_zone("right", r_zone, centroid_only, shrink_factor)
                ) or (
                    self._is_in_zone("right", l_zone, centroid_only, shrink_factor)
                    and self._is_in_zone("left", r_zone, centroid_only, shrink_factor)
                )
            for side in ("left", "right"):
                for z in (l_zone, r_zone):
                    is_in = self._is_in_zone(side, z, centroid_only, shrink_factor)
                    if is_in and step.get("require_product", False) and not self._is_product_in_zone(z):
                        is_in = False
                    if is_in:
                        entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == z else now
                        if entry > 0.0 and (now - entry) >= 0.2:
                            self.last_trigger_states[f"dual_{side}_{z}"] = True

            normal_ok = self.last_trigger_states.get(f"dual_left_{l_zone}", False) and self.last_trigger_states.get(f"dual_right_{r_zone}", False)
            swapped_ok = self.last_trigger_states.get(f"dual_right_{l_zone}", False) and self.last_trigger_states.get(f"dual_left_{r_zone}", False)
            return normal_ok or swapped_ok

        return False

    def _select_nearest_hands(self, ref_zone: str, n: int = 2) -> List[str]:
        pts = self.zones.get(ref_zone)
        if not pts:
            return ["left", "right"][:n]
        poly = np.array(pts, dtype=np.float32)
        m = cv2.moments(poly)
        rx = (m["m10"] / m["m00"]) if m["m00"] else 0.5
        ry = (m["m01"] / m["m00"]) if m["m00"] else 0.5
        scored = []
        for h in self.last_hands:
            side = str(h.get("label", "")).lower()
            c = h.get("centroid")
            if side in ("left", "right") and c and len(c) >= 2:
                dist = float(np.hypot(c[0] - rx, c[1] - ry))
                scored.append((dist, side))
        scored.sort(key=lambda x: x[0])
        return [s for _, s in scored[:n]] or ["left", "right"][:n]

    def _is_object_in_zone(self, objects: List[Dict], zone_name: str) -> bool:
        zone_pts = self.zones.get(zone_name)
        if not objects or not zone_pts:
            return False
        poly = np.array(zone_pts, dtype=np.float32)
        w, h = self.config.get("w", 640), self.config.get("h", 480)
        for obj in objects:
            c = obj.get("centroid")
            if c and len(c) >= 2:
                cx = float(c[0]) / w if c[0] > 1.0 else float(c[0])
                cy = float(c[1]) / h if c[1] > 1.0 else float(c[1])
                if cv2.pointPolygonTest(poly, (cx, cy), False) >= 0:
                    return True
            if "bbox" in obj:
                bx = obj["bbox"]
                bx1 = bx[0] / w if bx[0] > 1.0 else bx[0]
                by1 = bx[1] / h if bx[1] > 1.0 else bx[1]
                bx2 = bx[2] / w if bx[2] > 1.0 else bx[2]
                by2 = bx[3] / h if bx[3] > 1.0 else bx[3]
                if any(cv2.pointPolygonTest(poly, pt, False) >= 0 for pt in [(bx1, by1), (bx2, by1), (bx1, by2), (bx2, by2)]):
                    return True
        return False

    def _is_product_in_zone(self, zone_name: str) -> bool:
        zone_pts = self.zones.get(zone_name)
        if not self.last_products or not zone_pts:
            return False
        poly = np.array(zone_pts, dtype=np.float32)
        w, h = self.config.get("w", 640), self.config.get("h", 480)
        for prod in self.last_products:
            centroid = prod.get("centroid")
            bbox = prod.get("bbox")
            if not centroid and bbox:
                centroid = [(bbox[0] + bbox[2]) / 2.0 / w, (bbox[1] + bbox[3]) / 2.0 / h]
            if centroid and cv2.pointPolygonTest(poly, (float(centroid[0]), float(centroid[1])), False) >= 0:
                return True
            if bbox:
                pts = [
                    (bbox[0] / w, bbox[1] / h),
                    (bbox[2] / w, bbox[1] / h),
                    (bbox[0] / w, bbox[3] / h),
                    (bbox[2] / w, bbox[3] / h),
                ]
                if any(cv2.pointPolygonTest(poly, pt, False) >= 0 for pt in pts):
                    return True
        return False

    def _is_in_zone(self, side: str, zone_name: str, centroid_only: bool = False, shrink_factor: float = 0.0) -> bool:
        zone_pts = self.zones.get(zone_name)
        if not zone_pts:
            return False
        if shrink_factor > 0.0:
            poly = np.array(zone_pts, dtype=np.float32)
            m = cv2.moments(poly)
            if m["m00"] != 0:
                cx, cy = m["m10"] / m["m00"], m["m01"] / m["m00"]
                zone_pts = [[pt[0] + (cx - pt[0]) * shrink_factor, pt[1] + (cy - pt[1]) * shrink_factor] for pt in zone_pts]
        poly_np = np.array(zone_pts, dtype=np.float32)
        w, h = self.config.get("w", 640), self.config.get("h", 480)
        for hand in self.last_hands:
            if str(hand.get("label", "")).lower() != side:
                continue
            c = hand.get("centroid")
            if c and len(c) >= 2:
                cx = float(c[0]) / w if c[0] > 1.0 else float(c[0])
                cy = float(c[1]) / h if c[1] > 1.0 else float(c[1])
                if cv2.pointPolygonTest(poly_np, (cx, cy), False) >= 0:
                    return True
            if not centroid_only and "bbox" in hand:
                bx = hand["bbox"]
                bx1 = bx[0] / w if bx[0] > 1.0 else bx[0]
                by1 = bx[1] / h if bx[1] > 1.0 else bx[1]
                bx2 = bx[2] / w if bx[2] > 1.0 else bx[2]
                by2 = bx[3] / h if bx[3] > 1.0 else bx[3]
                if any(cv2.pointPolygonTest(poly_np, pt, False) >= 0 for pt in [(bx1, by1), (bx2, by1), (bx1, by2), (bx2, by2)]):
                    return True
        return False

    def _get_all_zones_for_step(self, step: Dict) -> List[str]:
        z = []
        for k in ("required_zone", "left_zone", "right_zone"):
            if k in step and step[k]:
                z.append(step[k])
        return z

    def _get_hand_distance(self) -> float:
        l_pos = r_pos = None
        for h in self.last_hands:
            if str(h.get("label", "")).lower() == "left":
                l_pos = h.get("centroid")
            elif str(h.get("label", "")).lower() == "right":
                r_pos = h.get("centroid")
        if l_pos and r_pos and len(l_pos) >= 2 and len(r_pos) >= 2:
            return float(np.hypot(l_pos[0] - r_pos[0], l_pos[1] - r_pos[1]))
        return -1.0

    def _count_by_classes(self, products_data: Optional[List[Dict]], w: int, h: int, classes: tuple) -> int:
        mold_pts = self.zones.get("mold")
        if not products_data or not mold_pts or len(mold_pts) < 3:
            return 0
        poly_np = np.array(mold_pts, dtype=np.float32)
        count = 0
        for p in products_data:
            if str(p.get("class", "")).lower().strip() not in classes:
                continue
            centroid = p.get("centroid")
            if centroid and len(centroid) >= 2:
                cx = float(centroid[0]) / w if centroid[0] > 1.0 else float(centroid[0])
                cy = float(centroid[1]) / h if centroid[1] > 1.0 else float(centroid[1])
                if cv2.pointPolygonTest(poly_np, (cx, cy), False) >= 0:
                    count += 1
                    continue
            if "bbox" in p:
                bx = p["bbox"]
                bx1 = bx[0] / w if bx[0] > 1.0 else bx[0]
                by1 = bx[1] / h if bx[1] > 1.0 else bx[1]
                bx2 = bx[2] / w if bx[2] > 1.0 else bx[2]
                by2 = bx[3] / h if bx[3] > 1.0 else bx[3]
                if any(cv2.pointPolygonTest(poly_np, pt, False) >= 0 for pt in [(bx1, by1), (bx2, by1), (bx1, by2), (bx2, by2)]):
                    count += 1
        return count

    def count_slides_in_mold(self, products_data: Optional[List[Dict]], w: int, h: int) -> int:
        return self._count_by_classes(products_data, w, h, ("slide", "slider"))

    def count_products_in_mold(self, products_data: Optional[List[Dict]], w: int, h: int) -> int:
        return self._count_by_classes(products_data, w, h, ("product", "sp"))

    def update_turntable_motion(
        self, frame: np.ndarray, curr_time: float, products_data: Optional[List[Dict]] = None
    ) -> None:
        if frame is None:
            return
        h, w = frame.shape[:2]
        turntable_pts = self.zones.get("mold") or self.zones.get("work_area")
        if not turntable_pts:
            return

        poly_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in turntable_pts], np.int32)
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(mask, [poly_pts], 255)
        roi = cv2.bitwise_and(frame, frame, mask=mask)
        fgmask = self.turntable_fgbg.apply(roi)
        motion_score = cv2.countNonZero(fgmask)
        self.last_turntable_motion_score = motion_score

        scale_factor = (w * h) / (640 * 360)
        self.is_turntable_moving = motion_score > int(1500 * scale_factor)

        hand_in_btn = any(self._is_in_zone(side, "button_right") for side in ("left", "right"))
        hand_in_mold = any(self._is_in_zone(side, "mold") for side in ("left", "right"))

        if (curr_time - self.turntable_last_count_time) > self.turntable_debounce_sec:
            if self.turntable_state == "COOLDOWN_LOCK":
                self.turntable_state = "IDLE"

            if self.turntable_state == "IDLE":
                if hand_in_btn:
                    self.turntable_state = "TRIGGERED_WAIT_SPIN"
                    self.turntable_trigger_time = curr_time
                    self.turntable_spin_frames = 0
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = 0

            elif self.turntable_state == "TRIGGERED_WAIT_SPIN":
                if self.is_turntable_moving and not hand_in_mold:
                    self.turntable_state = "SPINNING"
                    self.turntable_spin_start_time = curr_time
                    self.turntable_spin_frames = 1
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = motion_score
                elif (curr_time - self.turntable_trigger_time) > 10.0:
                    self.turntable_state = "IDLE"

            elif self.turntable_state == "SPINNING":
                spin_elapsed = curr_time - self.turntable_spin_start_time
                if self.is_turntable_moving:
                    self.turntable_spin_frames += 1
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = max(self.turntable_peak_motion, motion_score)
                    if self.turntable_spin_frames >= 1:
                        self.last_spin_confirmed_time = max(self.last_spin_confirmed_time, curr_time)
                    if spin_elapsed > self.max_allowed_spin_duration:
                        self.turntable_state = "ERROR_SPIN_ANOMALY"
                else:
                    self.turntable_spin_gap_frames += 1
                    if self.turntable_spin_gap_frames > 6:
                        actual_spin_dur = spin_elapsed - 0.2
                        min_peak_thresh = int(4000 * scale_factor)
                        if (
                            self.turntable_spin_frames >= 6
                            and (0.7 <= actual_spin_dur <= 4.5)
                            and self.turntable_peak_motion >= min_peak_thresh
                        ):
                            self.turntable_state = "WAIT_MOLD_PRODUCTS"
                            self.turntable_spin_finish_time = curr_time
                            self.turntable_max_prods = 0
                        else:
                            self.turntable_state = "IDLE"
                            self.turntable_spin_frames = 0
                            self.turntable_spin_gap_frames = 0

            elif self.turntable_state == "WAIT_MOLD_PRODUCTS":
                mold_elapsed = curr_time - self.turntable_spin_finish_time
                cur_count = self.count_products_in_mold(
                    products_data if products_data is not None else self.last_products, w, h
                )
                self.turntable_max_prods = max(self.turntable_max_prods, cur_count)
                if (self.turntable_max_prods > 0 and mold_elapsed >= 0.4) or (mold_elapsed >= 1.2):
                    final_count = self.turntable_max_prods
                    self.turntable_last_count_time = curr_time
                    self.turntable_state = "COOLDOWN_LOCK"
                    self.turntable_spin_frames = 0
                    self.turntable_spin_gap_frames = 0
                    if final_count > 0:
                        self.total_products += final_count
                        self._pending_product_event = {
                            "added_products": final_count,
                            "total_products": self.total_products,
                        }

            elif self.turntable_state == "ERROR_SPIN_ANOMALY" and not self.is_turntable_moving:
                self.turntable_state = "IDLE"
                self.turntable_spin_frames = 0
                self.turntable_spin_gap_frames = 0
                self.turntable_last_count_time = curr_time
        else:
            self.turntable_state = "COOLDOWN_LOCK"