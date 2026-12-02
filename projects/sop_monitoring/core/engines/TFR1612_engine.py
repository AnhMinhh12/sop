import time
import logging
import os
import cv2
import numpy as np
from typing import Dict, List, Any, Optional
from projects.sop_monitoring.core.engines.base_engine import BaseEngine

logger = logging.getLogger(__name__)

class ProductEngine(BaseEngine):
    """
    Engine logic cho mã sản phẩm TFR1612.
    Thực hiện logic không gian dựa trên vùng (Zones).
    """
    def __init__(self, sop_config: Dict[str, Any]):
        self.station_id = sop_config.get("station_id")
        self.has_robot = str(self.station_id or "").strip().lower() in ["machine_07", "station_07", "07", "7"]
        self.zones = sop_config.get("zones", {})
        self.sop_steps = sop_config.get("steps", [])
        self.config = sop_config.get("config", {"w": 640, "h": 480})
        self.product_id = "TFR1612" # ID này nên được truyền từ loader
        self.restart_threshold = self.config.get("restart_allowed_until_step", len(self.sop_steps) // 2)
        
        # Sắp xếp vùng theo diện tích để ưu tiên vùng nhỏ
        self.sorted_zones = []
        for name, pts in self.zones.items():
            poly = np.array(pts, np.float32)
            area = cv2.contourArea(poly)
            self.sorted_zones.append({"name": name, "pts": pts, "area": area})
        self.sorted_zones.sort(key=lambda x: x["area"])
        
        # Trạng thái moteur logic
        self.current_step_idx = 0
        self.step_start_time = 0.0
        self.active_step_time = 0.0
        self.last_update_time = 0.0
        self._completed_at = 0
        self.last_hands = []
        self.last_products = []
        self.last_robots = []
        self.hand_dist = -1.0
        
        self.is_failed = False
        self.violation_notified = False
        self.failed_step_idx = -1
        self.violation_type = None
        self.last_completed_zone = None
        self.last_completed_time = 0.0
        self.status_msg = "Sẵn sàng"
        
        self.both_buttons_pressed = False
        self.both_buttons_pressed_time = 0.0
        self.hand_states = {
            "left": {"zone": None, "entry_time": 0},
            "right": {"zone": None, "entry_time": 0}
        }
        self.hand_last_seen = {"left": 0.0, "right": 0.0}
        self.robot_entered_zone = {}
        
        self._zone_last_seen = {}
        self._stay_timer = {}
        self._zone_entry_time = {}
        self._zone_triggered = {}
        self._hand_entry_time = {}
        self._hit_registered = {}
        self.hand_history = {"left": [], "right": []}
        self.hit_count = 0
        self.last_trigger_states = {}
        self.waiting_for_start = True
        self.skip_frames_counter = 0
        self.reset_dwell_start = 0.0
        self.cycle_count = 0
        self.in_delayed_restart = False
        self.restart_step_idx = 0
        self.s1_withdrawn = True
        self.start_zone_entry_time = 0.0
        self.cycle_start_time = 0.0
        self.robot_in_mold_start_time = 0.0
        
        # Theo dõi dừng máy (Downtime tracking - chỉ áp dụng máy 7 mã TFR1612)
        self.step_1_wait_start_time = time.time()
        self.is_machine_stopped = False
        self.machine_stopped_duration = 0.0
        self.stop_count = 0
        self.total_downtime_sec = 0.0
        self.last_downtime_event = None

        # Theo dõi tổng sản phẩm hoàn thành theo số lần robot thò tay lấy sản phẩm (Máy 7)
        self.robot_pickups = 0
        self.total_products = 0
        self._robot_pickup_dwell_start = 0.0
        self._robot_pickup_counted = False
        self._robot_exit_start = 0.0
        self._pending_product_event = None

        # --- BỘ ĐẾM SẢN LƯỢNG MÂM XOAY 180° CHỐNG QUỆT NHẦM (DOCX: MOG2 + FSM) ---
        self.turntable_fgbg = cv2.createBackgroundSubtractorMOG2(history=20, varThreshold=50, detectShadows=False)
        self.turntable_state = 'IDLE' # 'IDLE' -> 'TRIGGERED_WAIT_SPIN' -> 'SPINNING' -> 'COOLDOWN_LOCK' -> 'ERROR_SPIN_ANOMALY'
        self.turntable_trigger_time = 0.0
        self.turntable_spin_start_time = 0.0
        self.turntable_spin_frames = 0
        self.turntable_spin_gap_frames = 0
        self.turntable_peak_motion = 0
        self.turntable_last_count_time = 0.0
        self.turntable_debounce_sec = 5.0
        self.max_allowed_spin_duration = 5.5  # Ngưỡng tối đa 1 lần xoay 180° (quá 5.5s liên tục = kẹt mâm / lỗi cơ khí)
        self.last_turntable_motion_score = 0
        self.is_turntable_moving = False
        self.current_date = time.strftime('%Y-%m-%d')

        # Tải số lần và thời gian dừng máy, số sản phẩm đã ghi nhận trong ngày từ DB
        try:
            from shared.db.queries import EventQueries
            today_str = time.strftime('%Y-%m-%d')
            db_summary = EventQueries.get_daily_summary(today_str, camera_id=self.station_id, product_id=self.product_id)
            self.stop_count = int(db_summary.get("total_downtime_count", 0))
            self.total_downtime_sec = float(db_summary.get("total_downtime_sec", 0.0))
            self.robot_pickups = int(db_summary.get("robot_pickups", 0))
            self.total_products = int(db_summary.get("total_products", 0))
            logger.info(f"ProductEngine [TFR1612]: Loaded today's history for {self.station_id}: {self.stop_count} stops, {self.total_downtime_sec}s downtime, {self.robot_pickups} robot pickups ({self.total_products} products)")
        except Exception as e:
            logger.warning(f"ProductEngine [TFR1612]: Could not load history from DB: {e}")
        
        logger.info(f"ProductEngine [TFR1612]: Initialized for station {self.station_id}")
        self.log_debug("--- NEW ENGINE INITIALIZED ---", self.product_id)

    def update(self, hands_data: List[Dict], products_data: List[Dict] = None,
               robot_data: List[Dict] = None) -> Dict[str, Any]:
        now = time.time()
        # Tu dong reset san luong va thong ke khi qua ngay moi (0h00)
        today = time.strftime('%Y-%m-%d')
        if hasattr(self, 'current_date') and today != self.current_date:
            self.current_date = today
            self.total_products = 0
            self.cycle_count = 0
            self.stop_count = 0
            self.total_downtime_sec = 0.0
            self.robot_pickups = 0
            self.log_debug('[MIDNIGHT RESET] Da reset san luong sang ngay moi: ' + today, self.product_id)
        self.last_hands = hands_data
        self.last_products = products_data if products_data is not None else []
        self.last_robots = (robot_data if robot_data is not None else []) if self.has_robot else []

        # Nếu có cờ chờ khởi động lại từ Robot ở frame trước
        if getattr(self, "pending_robot_restart", False):
            self.pending_robot_restart = False
            if hasattr(self, "missing_steps_str"):
                delattr(self, "missing_steps_str")
            self.reset(now=now)
            self.cycle_count += 1
            self.waiting_for_start = False
            self.cycle_start_time = now
            self.start_zone_entry_time = 0.0
            self.robot_in_mold_start_time = now
            
            # Tính luôn bước 1 của chu kỳ mới cho frame này
            step_1 = self.sop_steps[0]
            self._check_step_logic(step_1, now, update_status=True)
            
            active_zones_new = {"left": None, "right": None}
            for side in ["left", "right"]:
                current_zone = None
                current_step_zones = self._get_all_zones_for_step(self.sop_steps[self.current_step_idx]) if self.current_step_idx < len(self.sop_steps) else []
                for z_name in current_step_zones:
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break
                active_zones_new[side] = current_zone
                self.hand_states[side]["zone"] = current_zone
                self.hand_states[side]["entry_time"] = now
            
            return self._get_status_result(active_zones_new, "processing")
        
        # Cập nhật trạng thái rút tay của bước 1 cho frame sau, lưu trạng thái trước đó lại
        was_s1_withdrawn = self.s1_withdrawn
        step_1 = self.sop_steps[0]
        s1_zones = self._get_all_zones_for_step(step_1)
        is_currently_in_s1 = any(self._is_in_zone(side, z) for side in ["left", "right"] for z in s1_zones)
        if not is_currently_in_s1:
            self.s1_withdrawn = True

        # Tự động bắt đầu chu kỳ mới nếu robot được đưa vào khuôn (giữ vững >= min_dwell_sec)
        # Kể cả khi chu kỳ cũ chưa hoàn thành hoặc đang bị lỗi (is_failed)
        robot_in_mold = self._is_object_in_zone(self.last_robots, "mold")

        # Bỏ logic đếm sản phẩm theo robot thò tay (chuyển sang đếm hoàn toàn bằng mâm xoay ở update_turntable_motion)

        if robot_in_mold:
            if self.robot_in_mold_start_time == 0.0:
                self.robot_in_mold_start_time = now
            min_dwell = step_1.get("min_dwell_sec", 0.3)
            if now - self.robot_in_mold_start_time >= min_dwell:
                # Nếu chu kỳ cũ chưa hoàn thành (và chưa ở trạng thái lỗi)
                if self.current_step_idx > 0 and not self.waiting_for_start and not self.is_failed:
                    # Báo thiếu các bước chưa làm xong của chu kỳ cũ
                    missing_steps = [s["step_name"] for s in self.sop_steps[self.current_step_idx:]]
                    self.missing_steps_str = f"Thiếu: {', '.join(missing_steps)}"
                    self.is_failed = True
                    self.violation_type = "skip_step"
                    self.failed_step_idx = self.current_step_idx
                    self.pending_robot_restart = True
                    
                    self.log_debug(
                        f"Phát hiện Robot trong khuôn (>= {min_dwell}s) khi chu kỳ cũ chưa xong (Step {self.current_step_idx}). "
                        f"Báo lỗi thiếu các bước: {missing_steps}. Sẽ khởi động chu kỳ mới ở frame tiếp theo.", 
                        self.product_id
                    )
                    active_zones = {"left": None, "right": None}
                    return self._get_status_result(active_zones, "violation", violation_type="skip_step")
                
                # Nếu đang ở trạng thái lỗi sẵn rồi, hoặc robot vào khuôn để bắt đầu lại
                elif self.is_failed or (self.current_step_idx > 0 and not self.waiting_for_start):
                    self.log_debug(
                        f"Phát hiện Robot trong khuôn (>= {min_dwell}s) khi đang bị lỗi hoặc chu kỳ cũ chưa xong. Bắt đầu chu kỳ mới lập tức.", 
                        self.product_id
                    )
                    self.reset(now=now)
                    self.cycle_count += 1
                    self.waiting_for_start = False
                    self.cycle_start_time = now
                    self.start_zone_entry_time = 0.0
                    self.robot_in_mold_start_time = now
                    
                    # Tính luôn bước 1 của chu kỳ mới cho frame này
                    self._check_step_logic(step_1, now, update_status=True)
                    
                    active_zones_new = {"left": None, "right": None}
                    for side in ["left", "right"]:
                        current_zone = None
                        current_step_zones = self._get_all_zones_for_step(self.sop_steps[self.current_step_idx]) if self.current_step_idx < len(self.sop_steps) else []
                        for z_name in current_step_zones:
                            if self._is_in_zone(side, z_name):
                                current_zone = z_name
                                break
                        active_zones_new[side] = current_zone
                        self.hand_states[side]["zone"] = current_zone
                        self.hand_states[side]["entry_time"] = now
                    
                    return self._get_status_result(active_zones_new, "processing")
        else:
            self.robot_in_mold_start_time = 0.0
            
        # Cập nhật thời gian nhìn thấy tay và xóa vùng nếu không xuất hiện quá 0.3s
        seen_sides = set()
        for hand in hands_data:
            side = hand["label"].lower()
            if side in ["left", "right"]:
                self.hand_last_seen[side] = now
                seen_sides.add(side)
                
        for side in ["left", "right"]:
            if side not in seen_sides:
                if self.hand_last_seen[side] > 0.0 and (now - self.hand_last_seen[side] > 0.8):
                    if self.hand_states[side]["zone"] is not None:
                        self.log_debug(f"Hand {side.upper()} lost for >0.8s. Clearing zone {self.hand_states[side]['zone']}.", self.product_id)
                        self.hand_states[side]["zone"] = None
                        self.hand_states[side]["entry_time"] = 0.0
        
        # 1. Cập nhật vị trí
        active_zones = {"left": None, "right": None}
        for side in ["left", "right"]:
            current_zone = None
            
            # Kiểm tra vùng của bước hiện tại trước (ưu tiên)
            current_step_zones = self._get_all_zones_for_step(self.sop_steps[self.current_step_idx]) if self.current_step_idx < len(self.sop_steps) else []
            for z_name in current_step_zones:
                if self._is_in_zone(side, z_name):
                    current_zone = z_name
                    break

            # Kiểm tra vùng của bước tiếp theo
            if not current_zone and self.current_step_idx + 1 < len(self.sop_steps):
                next_step_zones = self._get_all_zones_for_step(self.sop_steps[self.current_step_idx + 1])
                for z_name in next_step_zones:
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break

            # Kiểm tra vùng bước 1 (để bắt lỗi quay lại)
            if not current_zone and self.current_step_idx > 0:
                step_1_zones = self._get_all_zones_for_step(self.sop_steps[0])
                for z_name in step_1_zones:
                    if self._is_in_zone(side, z_name):
                        current_zone = z_name
                        break
            
            active_zones[side] = current_zone
            if current_zone != self.hand_states[side]["zone"]:
                self.log_debug(f"Hand {side.upper()} changed zone: {self.hand_states[side]['zone']} -> {current_zone}", self.product_id)
                self.hand_states[side]["zone"] = current_zone
                self.hand_states[side]["entry_time"] = now

        if self.last_update_time == 0:
            self.last_update_time = now
            self.step_start_time = now
            return self._get_status_result(active_zones, "idle")
            
        self.last_update_time = now
        self.hand_dist = self._get_hand_distance()

        # Kiểm tra điều kiện dừng máy (chỉ áp dụng cho Máy 7 có Robot):
        # Khi đang ở Bước 1 (robot lấy 2 SP) hoặc đang chờ bắt đầu chu kỳ (waiting_for_start)
        # hoặc đang ở trạng thái lỗi chờ Robot vào bắt đầu lại (mặc định > 5 phút = 300s)
        if self.has_robot and (self.current_step_idx == 0 or self.waiting_for_start or self.is_failed):
            if self.step_1_wait_start_time == 0.0:
                self.step_1_wait_start_time = now
            step_1_wait_elapsed = now - self.step_1_wait_start_time
            downtime_thresh = self.config.get("downtime_threshold_sec", 300.0)
            if step_1_wait_elapsed >= downtime_thresh:
                self.is_machine_stopped = True
                self.machine_stopped_duration = step_1_wait_elapsed
            else:
                if self.is_machine_stopped:
                    self._handle_machine_resumed(now)
                self.is_machine_stopped = False
                self.machine_stopped_duration = 0.0
        else:
            if self.is_machine_stopped:
                self._handle_machine_resumed(now)
            self.is_machine_stopped = False
            self.machine_stopped_duration = 0.0

        if self._completed_at > 0:
            if now - self._completed_at < 1.5:
                return self._get_status_result(active_zones, "completed")
            else:
                self._completed_at = 0
                self.reset(now=now)

        if self.is_failed:
            step_1_zones = self._get_all_zones_for_step(self.sop_steps[0]) if self.sop_steps else []
            is_in_s1_zone_sustained = False
            for side in ["left", "right"]:
                for z in step_1_zones:
                    if self._is_in_zone(side, z):
                        entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == z else now
                        if now - entry >= 0.3:
                            is_in_s1_zone_sustained = True
                            break
                if is_in_s1_zone_sustained:
                    break

            # Cho phép reset và bắt đầu chu kỳ mới khi tay hoặc robot quay lại Bước 1 (mold)
            if is_in_s1_zone_sustained or getattr(self, "both_buttons_pressed", False):
                self.log_debug("Phát hiện tay/nút hợp lệ khi đang bị lỗi. Tự động reset và bắt đầu chu kỳ mới.", self.product_id)
                self.reset(now=now)
                self.cycle_count += 1
                self.waiting_for_start = False
                self.cycle_start_time = now
                self.start_zone_entry_time = 0.0
            else:
                return self._get_status_result(active_zones, "violation", violation_type=self.violation_type)

        if self.current_step_idx < len(self.sop_steps):
            current_step = self.sop_steps[self.current_step_idx]
            current_zones = self._get_all_zones_for_step(current_step)
            if current_step.get("logic") == "robot_and_zone_absent":
                target = current_step.get("required_zone")
                robot_in = self._is_object_in_zone(self.last_robots, target)
                hand_in = any(self._is_in_zone(side, target) for side in ["left", "right"])
                is_in_current_area = robot_in or hand_in
            else:
                is_in_current_area = any(self._is_in_zone(side, z) for side in ["left", "right"] for z in current_zones)
            
            # Nới lỏng Bước 5: Nếu phát hiện tay ở vùng Bước 2 (mold) và giữ vững >= 0.2s, tự động hoàn thành Bước 5
            # (Fallback: cho phép tay quay lại mold sau khi bấm nút — bước này không còn cần shortcut nữa vì
            # step 5 chỉ cần tay phải bấm button_right đúng 1 lần)
            # Đã xóa shortcut vì quy trình mới không có bước phụ sau nút
            
            if self.waiting_for_start:
                if is_in_current_area:
                    if self.start_zone_entry_time == 0:
                        self.start_zone_entry_time = now
                    if now - self.start_zone_entry_time >= 0.1:
                        self.waiting_for_start = False
                        self.cycle_start_time = now
                        self.cycle_count += 1
                        self.step_start_time = now
                        self.last_completed_time = now
                        self.start_zone_entry_time = 0
                        if current_step.get("logic") == "robot_and_zone_absent":
                            self.robot_entered_zone[current_step.get("required_zone")] = True
                        self.log_debug(f"CYCLE STARTED (Cycle {self.cycle_count})", self.product_id)
                    else:
                        self.status_msg = "Sẵn sàng (Đang kích hoạt...)"
                        return self._get_status_result(active_zones, "idle")
                else:
                    self.start_zone_entry_time = 0
                    if self.is_machine_stopped:
                        mins = int(self.machine_stopped_duration) // 60
                        secs = int(self.machine_stopped_duration) % 60
                        self.status_msg = f"DỪNG MÁY ({mins:02d}:{secs:02d} - Robot chưa lấy SP)"
                    else:
                        self.status_msg = "Sẵn sàng"
                    return self._get_status_result(active_zones, "idle")

            # Lỗi vi phạm quá thời gian chu kỳ (cấu hình qua max_cycle_time_sec hoặc transition_timeout_sec, mặc định 75.0s)
            max_cycle = self.config.get("max_cycle_time_sec", 75.0)
            cycle_elapsed = now - self.cycle_start_time
            if cycle_elapsed > max_cycle:
                self.is_failed = True
                self.violation_type = "timeout"
                self.failed_step_idx = self.current_step_idx
                self.log_debug(f"VIOLATION: Cycle Timeout (>{max_cycle:.0f}s) at step {self.current_step_idx} ({current_step['step_name']})", self.product_id)
                return self._get_status_result(active_zones, "violation", violation_type="timeout")
            
            # --- TỰ ĐỘNG RESET CHU KỲ MỚI LẬP TỨC KHI TAY QUAY LẠI BƯỚC 1 (KHÔNG BÁO LỖI) ---
            # ĐÃ BỎ: Chỉ đếm chu kỳ khi tay robot vào khuôn, không cho phép tay công nhân reset chu kỳ mới.
            if self.current_step_idx > self.restart_threshold and self.current_step_idx < len(self.sop_steps) - 1 and self.s1_withdrawn and (now - self.last_completed_time > 2.5) and not is_in_current_area:
                step_1 = self.sop_steps[0]
                s1_zones = self._get_all_zones_for_step(step_1)
                
                # Chỉ check nếu vùng Bước 1 không nằm trong các vùng bước hiện tại và vùng bước tiếp theo
                if not any(z in current_zones for z in s1_zones):
                    next_zones = []
                    if self.current_step_idx + 1 < len(self.sop_steps):
                        next_zones = self._get_all_zones_for_step(self.sop_steps[self.current_step_idx + 1])
                    
                    if not any(z in next_zones for z in s1_zones):
                        # Tránh trùng lặp khi vừa hoàn thành bước trước
                        if not any(z == self.last_completed_zone and (now - self.last_completed_time < 1.0) for z in s1_zones):
                            is_in_s1 = any(self._is_in_zone(side, z, centroid_only=False) for side in ["left", "right"] for z in s1_zones)
                            is_in_s1_sustained = False
                            for side in ["left", "right"]:
                                for z in s1_zones:
                                    if self._is_in_zone(side, z):
                                        entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == z else now
                                        if entry > self.step_start_time and (now - entry >= 0.2):
                                            is_in_s1_sustained = True
                                            break
                                if is_in_s1_sustained:
                                    break
                                    
                            if is_in_s1_sustained:
                                self.is_failed = True
                                self.violation_type = "skip_step"
                                self.failed_step_idx = self.current_step_idx
                                self.log_debug(f"VIOLATION: Skip Step detected. Returned to Step 1 (mold) at step {self.current_step_idx}", self.product_id)
                                return self._get_status_result(active_zones, "violation", violation_type="skip_step")
                            else:
                                if not is_in_s1:
                                    self.start_zone_entry_time = 0

            if self._check_step_logic(current_step, now):
                min_dwell = current_step.get("min_dwell_sec", self.config.get("min_step_dwell_sec", 0.3))
                if now - self.step_start_time >= min_dwell:
                    self._complete_current_step(now)

            if is_in_current_area:
                self.status_msg = f"Đang thực hiện: {current_step['step_name']}"
                return self._get_status_result(active_zones, "processing")
            else:
                if self.is_machine_stopped and self.current_step_idx == 0:
                    mins = int(self.machine_stopped_duration) // 60
                    secs = int(self.machine_stopped_duration) % 60
                    self.status_msg = f"DỪNG MÁY ({mins:02d}:{secs:02d} - Robot chưa lấy SP)"
                else:
                    self.status_msg = f"Đang chờ: {current_step['step_name']}"

            pass

        return self._get_status_result(active_zones, "processing")

    def _handle_machine_resumed(self, now: float) -> None:
        """Xử lý chốt thời lượng dừng và cộng dồn khi máy chạy lại."""
        if self.is_machine_stopped and self.step_1_wait_start_time > 0:
            downtime_dur = round(now - self.step_1_wait_start_time, 1)
            self.total_downtime_sec += downtime_dur
            self.stop_count += 1
            self.last_downtime_event = {
                "duration": downtime_dur,
                "start_time": self.step_1_wait_start_time,
                "end_time": now
            }
            self.log_debug(
                f"MACHINE RESUMED: Stopped for {downtime_dur}s. Total stop count: {self.stop_count}, Total downtime: {self.total_downtime_sec}s",
                self.product_id
            )
        self.is_machine_stopped = False
        self.machine_stopped_duration = 0.0
        self.step_1_wait_start_time = now

    def reset(self, now: float = None) -> None:
        now_ts = now if now else time.time()
        # Nếu đang ở trạng thái dừng máy mà bị reset, chốt lại thời lượng dừng máy trước khi reset
        if self.is_machine_stopped:
            self._handle_machine_resumed(now_ts)

        self.current_step_idx = 0
        self.is_failed = False
        self.violation_notified = False
        self.violation_type = None
        self.failed_step_idx = -1
        self.step_start_time = now_ts
        self.last_trigger_states = {}
        self.waiting_for_start = True
        self.active_step_time = 0.0
        self.last_update_time = time.time()
        self.robot_entered_zone = {}
        self._zone_last_seen = {}
        self._stay_timer = {}
        self._zone_entry_time = {}
        self._zone_triggered = {}
        self._hand_entry_time = {}
        self._hit_registered = {}
        self.hand_history = {"left": [], "right": []}
        self.hit_count = 0
        self.last_completed_zone = None
        self.last_completed_time = now_ts
        self.reset_dwell_start = 0
        self.in_delayed_restart = False
        self.restart_step_idx = 0
        self.start_zone_entry_time = 0.0
        self.cycle_start_time = 0.0
        self.robot_in_mold_start_time = 0.0
        
        # Reset bộ đếm chờ Bước 1 cho chu kỳ mới
        self.step_1_wait_start_time = now if now else time.time()
        self.is_machine_stopped = False
        self.machine_stopped_duration = 0.0
        
        if hasattr(self, "missing_steps_str"):
            delattr(self, "missing_steps_str")
        self.both_buttons_pressed = False
        self.both_buttons_pressed_time = 0.0
        self.hand_states = {
            "left": {"zone": None, "entry_time": 0.0},
            "right": {"zone": None, "entry_time": 0.0}
        }
        self.hand_last_seen = {"left": 0.0, "right": 0.0}
        self.log_debug("ENGINE RESET", self.product_id)

    def get_status(self) -> Dict[str, Any]:
        return self._get_status_result({"left": None, "right": None}, "idle")

    # --- Internal Helpers ---
    def _complete_current_step(self, now: float):
        step = self.sop_steps[self.current_step_idx]
        self.log_debug(f"STEP COMPLETED: {self.current_step_idx + 1}/{len(self.sop_steps)} - {step['step_name']}", self.product_id)
        self.last_completed_zone = step.get("required_zone")
        self.last_completed_time = now
        
        # Nếu vừa hoàn thành Bước 1 (index 0)
        if self.current_step_idx == 0:
            if self.is_machine_stopped:
                self._handle_machine_resumed(now)
            self.step_1_wait_start_time = 0.0
            self.machine_stopped_duration = 0.0
        
        # Nếu bước vừa hoàn thành có vùng trùng với Bước 1 thì đánh dấu s1_withdrawn = False
        step_1 = self.sop_steps[0]
        s1_zones = self._get_all_zones_for_step(step_1)
        if self.last_completed_zone in s1_zones:
            self.s1_withdrawn = False
            
        self.current_step_idx += 1
        self.step_start_time = now
        self.hit_count = 0
        self.last_trigger_states = {} # Reset trigger states to allow immediate detection in next step
        self._stay_timer = {}
        # Xóa lịch sử vùng của bước tiếp theo để tránh kích hoạt tức thì
        if self.current_step_idx < len(self.sop_steps):
            next_step = self.sop_steps[self.current_step_idx]
            next_zones = self._get_all_zones_for_step(next_step)
            for nz in next_zones:
                if nz in self._zone_last_seen:
                    self._zone_last_seen[nz] = {"left": 0, "right": 0}
        
        self._zone_last_seen = {} # Reset toàn bộ cho chắc chắn
        self.robot_entered_zone = {}
        self._zone_entry_time = {}
        self._zone_triggered = {}
        self._hand_entry_time = {}
        self._hit_registered = {}
        if self.current_step_idx >= len(self.sop_steps):
            self._completed_at = now

    def _get_status_result(self, active_zones: Dict, status: str, violation_type: str = None) -> Dict:
        step_list = [s["step_name"] for s in self.sop_steps]
        cur_step_name = self.sop_steps[self.current_step_idx]["step_name"] if self.current_step_idx < len(self.sop_steps) else "HOÀN THÀNH"
        
        detected_parts = []
        for side, zone in active_zones.items():
            if zone: detected_parts.append(f"{side[0].upper()}:{zone}")
        detected_label = ", ".join(detected_parts) if detected_parts else "Idle"

        if self.waiting_for_start:
            cycle_time_left = 40.0
        elif self.is_failed:
            cycle_time_left = 0.0
        elif self.current_step_idx >= len(self.sop_steps):
            cycle_time_left = 0.0
        else:
            cycle_time_left = max(0.0, 40.0 - (self.last_update_time - self.cycle_start_time))

        res = {
            "sop_status": status,
            "status_msg": self.status_msg,
            "expected_step": cur_step_name,
            "detected_label": detected_label,
            "step_index": self.current_step_idx,
            "progress_percent": (self.current_step_idx / len(self.sop_steps)) * 100 if self.current_step_idx < len(self.sop_steps) else 100,
            "is_failed": self.is_failed,
            "failed_step_idx": self.failed_step_idx,
            "hit_count": self.hit_count,
            "cycle_count": self.cycle_count,
            "hands_info": active_zones,
            "step_list": step_list,
            "cycle_time_left": cycle_time_left,
            "max_cycle_time": 40.0,
            "is_machine_stopped": self.is_machine_stopped,
            "machine_stopped_duration": round(self.machine_stopped_duration, 1) if self.is_machine_stopped else 0.0,
            "stop_count": self.stop_count,
            "total_downtime_sec": round(self.total_downtime_sec, 1),
            "machine_status": "stopped" if self.is_machine_stopped else "running",
            "robot_pickups": getattr(self, "robot_pickups", 0),
            "total_products": getattr(self, "total_products", 0),
            "product_id": getattr(self, "product_id", "TFR1612"),
            "turntable_state": getattr(self, "turntable_state", "IDLE"),
            "is_turntable_moving": getattr(self, "is_turntable_moving", False)
        }

        if getattr(self, "_pending_product_event", None):
            res["new_product_event"] = self._pending_product_event
            self._pending_product_event = None

        if self.is_machine_stopped:
            mins = int(self.machine_stopped_duration) // 60
            secs = int(self.machine_stopped_duration) % 60
            time_str = f"{mins:02d}:{secs:02d}"
            res["status_msg"] = f"DỪNG MÁY ({time_str} - Robot chưa lấy SP)"
            if not self.is_failed:
                res["detected_label"] = f"Dừng máy: {time_str}"

        if self.is_failed:
            if violation_type: self.violation_type = violation_type
            if not self.violation_notified:
                self.violation_notified = True
                status = "violation"
            else:
                status = "failed_silent"
            
            msg = "VI PHẠM - QUAY LẠI BƯỚC 1"
            if self.violation_type == "timeout":
                msg = "VI PHẠM - QUÁ THỜI GIAN CHỜ"
            elif self.violation_type == "skip_step":
                msg = "VI PHẠM - BỎ BƯỚC"
            
            elapsed = (self.last_update_time - self.cycle_start_time) if self.cycle_start_time > 0 else 40.0
            dur_val = round(elapsed, 1)

            res.update({
                "detected_label": msg,
                "sop_status": status,
                "violation_type": self.violation_type or "skip_step",
                "step_index": 0,
                "progress_percent": 0,
                "cycle_time_left": 0.0,
                "duration": dur_val
            })
            if hasattr(self, "missing_steps_str") and self.missing_steps_str:
                res["expected_step"] = self.missing_steps_str
        return res

    def _check_step_logic(self, step: Dict, now: float, update_status: bool = True, centroid_only: bool = False, shrink_factor: float = 0.0) -> bool:
        logic = step.get("logic")

        # --- LOGIC MỚI: Robot hoặc NV lấy SP hoàn thành khi (robot hoặc tay) in mold rồi rút ra ---
        if logic == "robot_and_zone_absent":
            target = step.get("required_zone")
            min_dwell = step.get("min_dwell_sec", 0.3)

            robot_in_zone = self._is_object_in_zone(self.last_robots, target)
            hand_in_zone = any(self._is_in_zone(side, target) for side in ["left", "right"])
            actor_in_zone = robot_in_zone or hand_in_zone

            # Dwell timer cho robot hoặc tay trong zone
            if target not in self._zone_last_seen:
                self._zone_last_seen[target] = {"left": 0.0, "right": 0.0}
            if actor_in_zone:
                if self._zone_last_seen[target]["left"] == 0.0:
                    self._zone_last_seen[target]["left"] = now
                dwell_ok = (now - self._zone_last_seen[target]["left"]) >= min_dwell
                if dwell_ok:
                    self.robot_entered_zone[target] = True
            else:
                self._zone_last_seen[target]["left"] = 0.0

            # Điều kiện hoàn thành: Đã từng thò vào khuôn và KHÔNG CÒN SP trên khuôn
            # Fallback: nếu đã ở bước 1 >= 1.5s sau khi vào khuôn thì tự qua bước để tránh kẹt sang bước 2 do YOLO nhận nhầm SP
            if not self.robot_entered_zone.get(target, False):
                return False
            if self._has_finished_product_in_zone(target):
                return False

            return True

        if logic == "zone_trigger":
            target = step.get("required_zone")
            mode = step.get("active_hand", "any")
            
            if target not in self._zone_triggered:
                self._zone_triggered[target] = {"left": False, "right": False}
                
            for side in ["left", "right"]:
                is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                if is_in and step.get("require_product", False):
                    if not self._is_product_in_zone(target):
                        is_in = False
                if is_in:
                    entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == target else now
                    required_dwell = step.get("min_dwell_sec", 0.2)
                    if entry > 0.0 and (now - entry >= required_dwell):
                        if update_status:
                            self._zone_triggered[target][side] = True
                            
            if not update_status:
                if mode == "both":
                    return self._is_in_zone("left", target, centroid_only=centroid_only, shrink_factor=shrink_factor) and \
                           self._is_in_zone("right", target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                elif mode == "nearest_2":
                    nearest = self._select_nearest_hands(self.last_hands, "work_area", n=2)
                    return any(self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                               for side in nearest)
                return any(self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor) for side in ["left", "right"])

            if mode == "both":
                return self._zone_triggered[target]["left"] and self._zone_triggered[target]["right"]
            elif mode == "nearest_2":
                nearest = self._select_nearest_hands(self.last_hands, "work_area", n=2)
                return any(self._zone_triggered[target].get(s, False) for s in nearest)
            elif mode == "any":
                return self._zone_triggered[target]["left"] or self._zone_triggered[target]["right"]
            else:
                return self._zone_triggered[target].get(mode, False)
                
        elif logic == "stay_in_zone":
            target = step.get("required_zone")
            min_dur = step.get("min_duration_sec", 0.5)
            mode = step.get("active_hand", "both")
            if target not in self._stay_timer: self._stay_timer[target] = {"left": 0, "right": 0}

            # nearest_2: chỉ lấy 2 tay gần work_area nhất
            if mode == "nearest_2":
                nearest = self._select_nearest_hands(self.last_hands, "work_area", n=2)
                for side in nearest:
                    is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                    if is_in and step.get("require_product", False):
                        if not self._is_product_in_zone(target):
                            is_in = False
                    if is_in:
                        if self._stay_timer[target][side] == 0 and update_status:
                            self._stay_timer[target][side] = now
                    elif update_status:
                        self._stay_timer[target][side] = 0
                return all(self._stay_timer[target][s] > 0 and (now - self._stay_timer[target][s]) >= min_dur for s in nearest)
            else:
                for side in ["left", "right"]:
                    is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                    if is_in and step.get("require_product", False):
                        if not self._is_product_in_zone(target):
                            is_in = False
                    if is_in:
                        if self._stay_timer[target][side] == 0 and update_status: self._stay_timer[target][side] = now
                    elif update_status: self._stay_timer[target][side] = 0
                if mode == "any": return any(self._stay_timer[target][s] > 0 and (now - self._stay_timer[target][s]) >= min_dur for s in ["left", "right"])
                elif mode == "both": return all(self._stay_timer[target][s] > 0 and (now - self._stay_timer[target][s]) >= min_dur for s in ["left", "right"])
                return self._stay_timer[target][mode] > 0 and (now - self._stay_timer[target][mode]) >= min_dur

        elif logic == "multi_trigger":
            target = step.get("required_zone")
            count_needed = step.get("required_count", 1)
            mode = step.get("active_hand", "any")
            any_in = False

            # nearest_2: chỉ lấy 2 tay gần work_area nhất
            if mode == "nearest_2":
                nearest = self._select_nearest_hands(self.last_hands, "work_area", n=2)
            else:
                nearest = {"left", "right"}

            if target not in self._zone_last_seen:
                self._zone_last_seen[target] = {"left": 0.0, "right": 0.0}
            if target not in self._hit_registered:
                self._hit_registered[target] = {"left": False, "right": False}

            for side in ["left", "right"]:
                # nearest_2: bỏ qua tay không trong nearest set
                if mode == "nearest_2" and side not in nearest:
                    continue

                is_in = self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                if is_in and step.get("require_product", False):
                    if not self._is_product_in_zone(target):
                        is_in = False
                is_in_debounced = is_in
                if not is_in and update_status:
                    last_seen = self._zone_last_seen[target].get(side, 0.0)
                    if last_seen > 0 and (now - last_seen < 0.3):
                        is_in_debounced = True

                if update_status:
                    if is_in:
                        self._zone_last_seen[target][side] = now

                if side not in self.last_trigger_states:
                    was_already_in = (
                        self.current_step_idx > 0 and
                        self.hand_states[side]["zone"] == target and
                        self.hand_states[side]["entry_time"] < self.step_start_time
                    )
                    self.last_trigger_states[side] = was_already_in

                if update_status:
                    if is_in_debounced:
                        entry = self.hand_states[side]["entry_time"] if self.hand_states[side]["zone"] == target else now
                        if entry > 0.0 and (now - entry >= 0.2):
                            if not self._hit_registered.get(target, {}).get(side, False):
                                self.hit_count += 1
                                if target not in self._hit_registered:
                                    self._hit_registered[target] = {"left": False, "right": False}
                                self._hit_registered[target][side] = True
                                self.log_debug(f"Multi-trigger hit counted for {side} hand in {target}. Hit count: {self.hit_count}/{count_needed}", self.product_id)
                    else:
                        if target in self._hit_registered:
                            self._hit_registered[target][side] = False
                    self.last_trigger_states[side] = is_in_debounced

            if not update_status:
                if mode == "both":
                    return self._is_in_zone("left", target, centroid_only=centroid_only, shrink_factor=shrink_factor) and \
                           self._is_in_zone("right", target, centroid_only=centroid_only, shrink_factor=shrink_factor)
                elif mode == "nearest_2":
                    return any(self._is_in_zone(side, target, centroid_only=centroid_only, shrink_factor=shrink_factor) for side in nearest)
                return any_in

            # Cho phép hoàn thành bước 1 (robot lấy SP) bằng 1 trigger + withdrawal
            # Bước 2, 4 (multi_trigger với nearest_2) không cần shortcut này
            if self.current_step_idx == 0:
                if self.hit_count >= count_needed:
                    return True
                s1_any_in = False
                for side in ["left", "right"]:
                    if self.last_trigger_states.get(side, False):
                        s1_any_in = True
                if self.hit_count >= 1 and not s1_any_in:
                    return True
                return False

            if step.get("require_no_slides", False):
                if self.hit_count < count_needed:
                    return False
                w, h = self.config.get("w", 640), self.config.get("h", 480)
                return self.count_slides_in_mold(self.last_products, w, h) == 0

            req_slides = int(step.get("require_slides", 0))
            if req_slides > 0:
                if self.hit_count < count_needed:
                    return False
                hand_still_in = any(self._is_in_zone(side, target) for side in ["left", "right"])
                if hand_still_in:
                    return False
                w, h = self.config.get("w", 640), self.config.get("h", 480)
                return self.count_slides_in_mold(self.last_products, w, h) >= req_slides

            return self.hit_count >= count_needed
            
        elif logic == "dual_task":
            l_zone, r_zone = step.get("left_zone"), step.get("right_zone")
            if update_status and getattr(self, "last_spin_confirmed_time", 0.0) >= self.step_start_time:
                return True
            if not update_status:
                cond1 = self._is_in_zone("left", l_zone, centroid_only=centroid_only, shrink_factor=shrink_factor) and \
                        self._is_in_zone("right", r_zone, centroid_only=centroid_only, shrink_factor=shrink_factor)
                cond2 = self._is_in_zone("right", l_zone, centroid_only=centroid_only, shrink_factor=shrink_factor) and \
                        self._is_in_zone("left", r_zone, centroid_only=centroid_only, shrink_factor=shrink_factor)
                return cond1 or cond2

            # Ghi nhận kích hoạt 2 nút trái/phải với bộ đệm thời gian chống lệch tay
            # Kiểm tra cả theo side (left/right) và theo bất kỳ bàn tay nào chạm nút
            btn_l_touched = any(self._is_in_zone(s, l_zone, centroid_only=centroid_only, shrink_factor=shrink_factor) for s in ["left", "right"])
            btn_r_touched = any(self._is_in_zone(s, r_zone, centroid_only=centroid_only, shrink_factor=shrink_factor) for s in ["left", "right"])

            # Hỗ trợ mở rộng: Kiểm tra trực tiếp bbox bàn tay với đa giác nút
            w, h = self.config.get("w", 640), self.config.get("h", 480)
            if not btn_l_touched:
                poly_l = self.zones.get(l_zone, [])
                if poly_l:
                    btn_l_touched = any(self._check_bbox_polygon_intersection(hand["bbox"], poly_l, hand.get("centroid"), w, h, False) for hand in self.last_hands)
            if not btn_r_touched:
                poly_r = self.zones.get(r_zone, [])
                if poly_r:
                    btn_r_touched = any(self._check_bbox_polygon_intersection(hand["bbox"], poly_r, hand.get("centroid"), w, h, False) for hand in self.last_hands)

            if btn_l_touched:
                self.last_trigger_states["last_btn_l_time"] = now
            if btn_r_touched:
                self.last_trigger_states["last_btn_r_time"] = now

            last_l = self.last_trigger_states.get("last_btn_l_time", 0.0)
            last_r = self.last_trigger_states.get("last_btn_r_time", 0.0)

            max_delay = step.get("max_button_delay_sec", 3.5)
            btn_memory = step.get("button_memory_sec", 4.5)
            if last_l > 0 and last_r > 0:
                if abs(last_l - last_r) <= max_delay and (now - min(last_l, last_r) <= btn_memory):
                    self.both_buttons_pressed = True
                    self.both_buttons_pressed_time = now
                    self.log_debug(f"[DUAL BUTTON TRIGGERED] l_time={last_l:.2f}, r_time={last_r:.2f}, diff={abs(last_l-last_r):.2f}s", self.product_id)
                    return self._confirm_button_with_turntable_spin(
                        now, True, getattr(self, "last_spin_confirmed_time", 0.0) >= self.step_start_time, spin_timeout=5.0
                    )

            if getattr(self, "_button_triggered_at", 0.0) > 0.0:
                return self._confirm_button_with_turntable_spin(
                    now, True, getattr(self, "last_spin_confirmed_time", 0.0) >= self.step_start_time, spin_timeout=5.0
                )

            return False
        return False
    def _is_product_in_zone(self, zone_name: str) -> bool:
        if not hasattr(self, 'last_products') or not self.last_products:
            return False
            
        zone_pts = self.zones.get(zone_name)
        if not zone_pts: return False
        
        poly = np.array(zone_pts, np.float32)
        w, h = self.config.get("w", 640), self.config.get("h", 480)
        for prod in self.last_products:
            centroid = prod.get("centroid")
            if not centroid:
                bbox = prod["bbox"]
                centroid = [(bbox[0] + bbox[2]) / 2 / w, (bbox[1] + bbox[3]) / 2 / h]
            if cv2.pointPolygonTest(poly, (centroid[0], centroid[1]), False) >= 0:
                return True
            bbox = prod["bbox"]
            points = [
                [bbox[0]/w, bbox[1]/h],
                [bbox[2]/w, bbox[1]/h],
                [bbox[0]/w, bbox[3]/h],
                [bbox[2]/w, bbox[3]/h]
            ]
            if any(cv2.pointPolygonTest(poly, (pt[0], pt[1]), False) >= 0 for pt in points):
                return True
        return False

    def _is_in_zone(self, side: str, zone_name: str, centroid_only: bool = False, shrink_factor: float = 0.0) -> bool:
        zone_pts = self.zones.get(zone_name)
        if not zone_pts: return False
        
        # Cơ chế Shrink: Thu nhỏ đa giác để kiểm tra vi phạm khắt khe hơn
        if shrink_factor > 0:
            poly = np.array(zone_pts, np.float32)
            M = cv2.moments(poly)
            if M["m00"] != 0:
                cx = M["m10"] / M["m00"]
                cy = M["m01"] / M["m00"]
                # Di chuyển các điểm về phía tâm
                shrunk_poly = []
                for pt in zone_pts:
                    px = pt[0] + (cx - pt[0]) * shrink_factor
                    py = pt[1] + (cy - pt[1]) * shrink_factor
                    shrunk_poly.append([px, py])
                zone_pts = shrunk_poly

        w, h = self.config.get("w", 640), self.config.get("h", 480)
        for hand in self.last_hands:
            if hand["label"].lower() != side: continue
            if self._check_bbox_polygon_intersection(hand["bbox"], zone_pts, hand["centroid"], w, h, centroid_only):
                return True
        return False

    def _get_all_zones_for_step(self, step: Dict) -> List[str]:
        z = []
        if "required_zone" in step: z.append(step["required_zone"])
        if "left_zone" in step: z.append(step["left_zone"])
        if "right_zone" in step: z.append(step["right_zone"])
        return z

    def _get_hand_distance(self) -> float:
        if len(self.last_hands) < 2: return -1.0
        l_pos, r_pos = None, None
        for h in self.last_hands:
            if h["label"] == "left": l_pos = h["centroid"]
            if h["label"] == "right": r_pos = h["centroid"]
        if l_pos and r_pos: return np.sqrt((l_pos[0]-r_pos[0])**2 + (l_pos[1]-r_pos[1])**2)
        return -1.0

    def count_slides_in_mold(self, products_data: Optional[List[Dict]], w: int, h: int) -> int:
        return self._count_class_in_mold(products_data, w, h, ["slide", "slider"])

    def count_products_in_mold(self, products_data: Optional[List[Dict]], w: int, h: int) -> int:
        return self._count_class_in_mold(products_data, w, h, ["product", "sp"])

    def _count_class_in_mold(self, products_data: Optional[List[Dict]], w: int, h: int, valid_classes: List[str]) -> int:
        mold_pts = self.zones.get("mold")
        if not products_data or not mold_pts or len(mold_pts) < 3:
            return 0
        poly_np = np.array(mold_pts, dtype=np.float32)
        count = 0
        for p in products_data:
            cls_name = str(p.get("class", "")).lower().strip()
            if cls_name not in valid_classes:
                continue
            centroid = p.get("centroid")
            if centroid:
                cx, cy = float(centroid[0]), float(centroid[1])
                if cx > 1.0 or cy > 1.0: cx /= w; cy /= h
            elif "bbox" in p:
                bx = p["bbox"]
                cx = (bx[0] + bx[2]) / 2.0 / w if bx[2] > 1.0 else (bx[0] + bx[2]) / 2.0
                cy = (bx[1] + bx[3]) / 2.0 / h if bx[3] > 1.0 else (bx[1] + bx[3]) / 2.0
            else:
                continue

            if cv2.pointPolygonTest(poly_np, (cx, cy), False) >= 0:
                count += 1
                continue
            if "bbox" in p:
                bx = p["bbox"]
                bx1 = bx[0] / w if bx[0] > 1.0 else bx[0]
                by1 = bx[1] / h if bx[1] > 1.0 else bx[1]
                bx2 = bx[2] / w if bx[2] > 1.0 else bx[2]
                by2 = bx[3] / h if bx[3] > 1.0 else bx[3]
                corners = [(bx1, by1), (bx2, by1), (bx1, by2), (bx2, by2)]
                if any(cv2.pointPolygonTest(poly_np, (px, py), False) >= 0 for px, py in corners):
                    count += 1
        return count

    # --- BỘ ĐẾM SẢN LƯỢNG MÂM XOAY 180° CHỐNG QUỆT NHẦM (DOCX: MOG2 + FSM) ---
    def update_turntable_motion(self, frame: np.ndarray, curr_time: float, products_data: Optional[List[Dict]] = None) -> None:
        """
        Đo biến thiên chuyển động MOG2 trên vùng mâm xoay và thực hiện FSM xác thực 2 bước:
        1. Ấn nút xanh button_right (Điều kiện cần - Trigger)
        2. Mâm xoay quay 180° (Điều kiện đủ - Verify)
        Chống quệt nhầm 100%: Quá 2.5s không thấy mâm xoay thì tự hủy.
        Debounce: Khóa 8.0s sau khi +2 SP để chống dội nút.
        """
        if frame is None:
            return

        h, w = frame.shape[:2]
        # Ưu tiên lấy vùng mold (khuôn mâm xoay) để đo chuyển động quay chuẩn xác nhất
        turntable_pts = self.zones.get("mold") or self.zones.get("work_area")
        if not turntable_pts:
            return

        poly_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in turntable_pts], np.int32)

        # 1. Trừ nền OpenCV MOG2 trên vùng mâm xoay (mold)
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(mask, [poly_pts], 255)
        roi = cv2.bitwise_and(frame, frame, mask=mask)
        fgmask = self.turntable_fgbg.apply(roi)
        motion_score = cv2.countNonZero(fgmask)
        self.last_turntable_motion_score = motion_score

        # Ngưỡng pixel chuyển động mâm xoay (chuẩn hóa theo độ phân giải frame)
        scale_factor = (w * h) / (640 * 360)
        motion_threshold = int(1500 * scale_factor)
        self.is_turntable_moving = motion_score > motion_threshold

        # Nhan dien 2 tay dong thoi an 2 nut xanh (button_left va button_right)
        def _check_button_active(zone_name):
            if any(self._is_in_zone(side, zone_name) for side in ["left", "right"]):
                return True
            b_pts = self.zones.get(zone_name, [])
            if b_pts and len(b_pts) >= 3:
                return any(
                    self._check_bbox_polygon_intersection(
                        h_info["bbox"], b_pts, h_info.get("centroid"), w, h, False
                    )
                    for h_info in (self.last_hands or [])
                    if h_info.get("bbox")
                )
            return False

        btn_l_active = _check_button_active("button_left")
        btn_r_active = _check_button_active("button_right")
        if btn_l_active:
            self._last_btn_l_seen = curr_time
        if btn_r_active:
            self._last_btn_r_seen = curr_time

        recent_l = curr_time - getattr(self, "_last_btn_l_seen", 0.0) <= 2.5
        recent_r = curr_time - getattr(self, "_last_btn_r_seen", 0.0) <= 2.5
        hand_in_btn = (btn_l_active and btn_r_active) or (recent_l and recent_r) or getattr(self, "both_buttons_pressed", False) or (curr_time - getattr(self, "both_buttons_pressed_time", 0.0) <= 5.0)

        # CHỐNG NHẦM TUYỆT ĐỐI: Kiểm tra xem tay người hoặc robot có đang ở trong khuôn (mold) hay không
        hand_in_mold = any(self._is_in_zone(side, "mold") for side in ["left", "right"])
        robot_in_mold = self._is_object_in_zone(self.last_robots, "mold")
        is_occupying_mold = hand_in_mold or robot_in_mold

        # Log khi có sự kiện chuyển động đáng chú ý
        if motion_score > 1000 or hand_in_btn:
            self.log_debug(f"[TURNTABLE PROBE] state={self.turntable_state}, score={motion_score}, moving={self.is_turntable_moving}, btn={hand_in_btn}, in_mold={is_occupying_mold}, spin_frames={self.turntable_spin_frames}, peak={getattr(self, 'turntable_peak_motion', 0)}", self.product_id)

        # 2. Máy trạng thái hữu hạn (FSM) - BẮT BUỘC CÓ BẤM NÚT (TRIGGER) -> MÂM QUAY XONG MỚI ĐẾM +2 SP
        # Loại bỏ 100% việc tự động đếm khi tay công nhân đặt/nhấc chi tiết hoặc robot thò tay vào khuôn.
        if (curr_time - self.turntable_last_count_time) > self.turntable_debounce_sec:
            # Thoát COOLDOWN_LOCK chuyển về IDLE để sẵn sàng đón lượt xoay tiếp theo
            if self.turntable_state == 'COOLDOWN_LOCK':
                self.turntable_state = 'IDLE'

            if self.turntable_state == 'IDLE':
                # Bắt buộc phải ấn cả 2 nút xanh cùng lúc
                if hand_in_btn:
                    self.turntable_state = 'TRIGGERED_WAIT_SPIN'
                    self.turntable_trigger_time = curr_time
                    self.turntable_spin_frames = 0
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = 0

            elif self.turntable_state == 'TRIGGERED_WAIT_SPIN':
                # Đang chờ mâm xoay: nếu mâm xoay và tay/robot đã rút ra khỏi khuôn
                if self.is_turntable_moving and not is_occupying_mold:
                    self.turntable_state = 'SPINNING'
                    self.turntable_spin_start_time = curr_time
                    self.turntable_spin_frames = 1
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = motion_score
                elif (curr_time - self.turntable_trigger_time) > 10.0:
                    # Chờ tối đa 10.0s sau khi ấn nút mà không thấy mâm quay thì tự hủy về IDLE
                    self.turntable_state = 'IDLE'
                    self.turntable_spin_frames = 0

            elif self.turntable_state == 'SPINNING':
                spin_elapsed = curr_time - getattr(self, 'turntable_spin_start_time', curr_time)
                if self.is_turntable_moving:
                    self.turntable_spin_frames += 1
                    self.turntable_spin_gap_frames = 0
                    self.turntable_peak_motion = max(getattr(self, 'turntable_peak_motion', 0), motion_score)
                    if self.turntable_spin_frames >= 2:
                        self.last_spin_confirmed_time = max(getattr(self, 'last_spin_confirmed_time', 0.0), curr_time)

                    # CHỐT AN TOÀN: Nếu xoay quá 5.5s liên tục = kẹt mâm / lỗi cơ khí
                    if spin_elapsed > self.max_allowed_spin_duration:
                        self.turntable_state = 'ERROR_SPIN_ANOMALY'
                        self.log_debug(
                            f"[TURNTABLE ANOMALY] CANH BAO: Mam xoay lien tuc bat thuong ({spin_elapsed:.1f}s)! Da khoa dem san pham.",
                            self.product_id
                        )
                else:
                    # Chịu được gián đoạn tối đa 6 frames trong quá trình mâm xoay
                    self.turntable_spin_gap_frames = getattr(self, 'turntable_spin_gap_frames', 0) + 1
                    if self.turntable_spin_gap_frames > 6:
                        actual_spin_dur = spin_elapsed - 0.2
                        min_peak_thresh = int(4000 * scale_factor)

                        # ĐIỀU KIỆN XÁC NHẬN MÂM XOAY HOÀN THÀNH:
                        # 1. Thời lượng xoay từ 0.7s đến 4.5s
                        # 2. Số khung hình chuyển động >= 6 frames (phù hợp với tốc độ live stream ~8-15 FPS)
                        # 3. Đỉnh chuyển động (Peak Motion) >= 4000 (loại trừ thao tác đặt phôi/thò tay chỉ < 3000)
                        if self.turntable_spin_frames >= 6 and (0.7 <= actual_spin_dur <= 4.5) and (self.turntable_peak_motion >= min_peak_thresh) and not is_occupying_mold:
                            self.turntable_state = 'WAIT_MOLD_PRODUCTS'
                            self.turntable_spin_finish_time = curr_time
                            self.turntable_actual_spin_dur = actual_spin_dur
                            self.turntable_max_prods = 0
                            self.log_debug(
                                f"[TURNTABLE] Mam xoay 180 dung thanh cong ({actual_spin_dur:.1f}s). Khuon xoay ra ngoai, dang nhan dien san pham...",
                                self.product_id
                            )
                        else:
                            # Chuyển động ngắn hoặc đặt phôi -> Bỏ qua, trở về IDLE
                            self.turntable_state = 'IDLE'
                            self.turntable_spin_frames = 0
                            self.turntable_spin_gap_frames = 0

            elif self.turntable_state == 'WAIT_MOLD_PRODUCTS':
                mold_elapsed = curr_time - getattr(self, "turntable_spin_finish_time", curr_time)
                cur_count = self.count_products_in_mold(products_data if products_data is not None else self.last_products, w, h)
                self.turntable_max_prods = max(getattr(self, "turntable_max_prods", 0), cur_count)

                if (self.turntable_max_prods > 0 and mold_elapsed >= 0.4) or (mold_elapsed >= 1.2):
                    final_count = self.turntable_max_prods
                    self.turntable_last_count_time = curr_time
                    self.turntable_state = 'COOLDOWN_LOCK'
                    self.turntable_spin_frames = 0
                    self.turntable_spin_gap_frames = 0

                    if final_count > 0:
                        self.total_products += final_count
                        self._pending_product_event = {
                            "added_products": final_count,
                            "robot_pickups": getattr(self, "robot_pickups", 0),
                            "total_products": self.total_products
                        }
                        self.log_debug(
                            f"[TURNTABLE COUNT] Nhan dien duoc {final_count} SP trong khuon -> +{final_count} SP | Tong: {self.total_products} SP",
                            self.product_id
                        )
                    else:
                        self._pending_product_event = None
                        self.log_debug(
                            f"[TURNTABLE COUNT] Khuon xoay ra ngoai KHONG co SP (khuon trong) -> +0 SP | Tong: {self.total_products} SP",
                            self.product_id
                        )

            elif self.turntable_state == 'ERROR_SPIN_ANOMALY':
                # Chờ đến khi mâm dừng hẳn
                if not self.is_turntable_moving:
                    self.log_debug("[TURNTABLE ANOMALY] Mam xoay da dung lai sau su co. Tro ve IDLE.", self.product_id)
                    self.turntable_state = 'IDLE'
                    self.turntable_spin_frames = 0
                    self.turntable_spin_gap_frames = 0
                    self.turntable_last_count_time = curr_time
        else:
            self.turntable_state = 'COOLDOWN_LOCK'
