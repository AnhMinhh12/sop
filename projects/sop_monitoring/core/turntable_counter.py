import time
import logging
import cv2
import numpy as np
from typing import Dict, List, Any, Optional

logger = logging.getLogger(__name__)

class TurntableCounter:
    """
    Module chung chuyên xử lý phát hiện và đếm sản lượng mâm xoay 180 độ (MOG2 + FSM).
    Hỗ trợ 2 chế độ đếm:
    1. Đếm theo lượt xoay cơ bản (spins_per_product: 1 hoặc 2)
    2. Đếm kết hợp xác thực sản phẩm nhô lên ở khung nhỏ (require_product_popup=True, dùng cho Máy 4 - TK_1A00-V0022).
       -> Sau khi mâm xoay dừng, theo dõi khung nhỏ (product_popup) xem sản phẩm nhựa đen có nhô lên không.
       -> Khi phát hiện sản phẩm nhô lên trong khung nhỏ thì mới chính thức chốt +1 sản phẩm!
    """

    def __init__(
        self,
        station_id: str = "04",
        product_id: str = "TK_1A00-V0022",
        products_per_cycle: int = 1,
        spins_per_product: int = 1,
        require_product_popup: bool = True,
        debounce_sec: float = 3.5,
        wait_spin_timeout_sec: float = 10.0,
        wait_popup_timeout_sec: float = 8.0,
        min_spin_duration: float = 0.7,
        max_spin_duration: float = 4.5,
        max_allowed_spin_sec: float = 5.5,
        min_spin_frames: int = 6,
        motion_threshold_base: int = 1500,
        peak_motion_base: int = 4000,
        auto_spin_trigger_base: int = 5000,
        popup_motion_threshold_base: int = 600
    ):
        self.station_id = station_id
        self.product_id = product_id
        self.products_per_cycle = products_per_cycle
        self.spins_per_product = spins_per_product
        self.require_product_popup = require_product_popup
        self.debounce_sec = debounce_sec
        self.wait_spin_timeout_sec = wait_spin_timeout_sec
        self.wait_popup_timeout_sec = wait_popup_timeout_sec
        self.min_spin_duration = min_spin_duration
        self.max_spin_duration = max_spin_duration
        self.max_allowed_spin_sec = max_allowed_spin_sec
        self.min_spin_frames = min_spin_frames
        self.motion_threshold_base = motion_threshold_base
        self.peak_motion_base = peak_motion_base
        self.auto_spin_trigger_base = auto_spin_trigger_base
        self.popup_motion_threshold_base = popup_motion_threshold_base

        # MOG2 Subtractor cho mâm xoay và cho khung nhỏ
        self.fgbg = cv2.createBackgroundSubtractorMOG2(history=20, varThreshold=50, detectShadows=False)
        self.fgbg_popup = cv2.createBackgroundSubtractorMOG2(history=25, varThreshold=45, detectShadows=False)

        # FSM State:
        # IDLE -> TRIGGERED_WAIT_SPIN -> SPINNING -> WAIT_MOLD_PRODUCTS -> COOLDOWN_LOCK -> ERROR_SPIN_ANOMALY
        self.state = 'IDLE'
        self.trigger_time = 0.0
        self.spin_start_time = 0.0
        self.spin_finish_time = 0.0
        self.actual_spin_dur = 0.0
        self.spin_frames = 0
        self.spin_gap_frames = 0
        self.peak_motion = 0
        self.last_count_time = 0.0
        self.last_spin_confirmed_time = 0.0
        self.last_motion_score = 0
        self.last_popup_score = 0
        self.is_moving = False
        self.is_turntable_moving = False
        self.is_popup_detected = False

        # Nhận diện sản phẩm trong khuôn sau khi mâm xoay dừng
        self.max_products_detected = 0
        self.detected_product_samples: List[int] = []

        # Thống kê sản lượng và lượt xoay
        self.current_date = time.strftime('%Y-%m-%d')
        self.total_products = 0
        self.cycle_rotations = 0
        self.spins_in_current_product = 0

        # Sự kiện đếm sản phẩm vừa hoàn thành
        self.pending_product_event: Optional[Dict[str, Any]] = None

        # Cờ vi phạm an toàn
        self.safety_violation: Optional[str] = None

    def count_products_in_mold(
        self,
        products_data: Optional[List[Dict]],
        mold_poly_normalized: List[List[float]],
        w: int = 640,
        h: int = 480
    ) -> int:
        """
        Nhận diện và đếm số lượng sản phẩm (class 'product' hoặc 'sp') nằm trong vùng khuôn (mold).
        """
        if not products_data or not mold_poly_normalized or len(mold_poly_normalized) < 3:
            return 0

        poly_np = np.array(mold_poly_normalized, dtype=np.float32)
        valid_classes = {"product", "sp"}
        count = 0

        for p in products_data:
            cls_name = str(p.get("class", "")).lower().strip()
            if cls_name not in valid_classes:
                continue

            # 1. Kiểm tra Centroid chuẩn hóa [0.0 - 1.0]
            centroid = p.get("centroid")
            if centroid:
                cx, cy = float(centroid[0]), float(centroid[1])
                if cx > 1.0 or cy > 1.0:
                    cx /= w
                    cy /= h
            elif "bbox" in p:
                bbox = p["bbox"]
                bx1, by1, bx2, by2 = bbox[:4]
                cx = (bx1 + bx2) / 2.0
                cy = (by1 + by2) / 2.0
                if cx > 1.0 or cy > 1.0:
                    cx /= w
                    cy /= h
            else:
                continue

            if cv2.pointPolygonTest(poly_np, (cx, cy), False) >= 0:
                count += 1
                continue

            # 2. Kiểm tra nếu bbox giao với khuôn
            if "bbox" in p:
                bbox = p["bbox"]
                bx1, by1, bx2, by2 = bbox[:4]
                if bx2 > 1.0 or by2 > 1.0:
                    bx1 /= w
                    by1 /= h
                    bx2 /= w
                    by2 /= h
                corners = [(bx1, by1), (bx2, by1), (bx1, by2), (bx2, by2)]
                if any(cv2.pointPolygonTest(poly_np, (float(px), float(py)), False) >= 0 for px, py in corners):
                    count += 1

        return count

    def trigger_button_pressed(self, curr_time: float) -> None:
        """Kích hoạt từ nút bấm bên ngoài."""
        if (curr_time - self.last_count_time) > self.debounce_sec:
            if self.state in ['IDLE', 'COOLDOWN_LOCK']:
                self.state = 'TRIGGERED_WAIT_SPIN'
                self.trigger_time = curr_time
                self.spin_frames = 0
                self.spin_gap_frames = 0
                self.peak_motion = 0
                self.max_products_detected = 0
                self.detected_product_samples = []

    def update(
        self,
        frame: np.ndarray,
        curr_time: float,
        turntable_poly_normalized: List[List[float]],
        popup_poly_normalized: Optional[List[List[float]]] = None,
        is_button_triggered: bool = False,
        is_hand_in_mold: bool = False,
        products_data: Optional[List[Dict]] = None
    ) -> Dict[str, Any]:
        """
        Cập nhật chuyển động mâm xoay và nhận diện sản phẩm trong khuôn khi mâm xoay xong.
        """
        if frame is None or not turntable_poly_normalized:
            return self.get_status()

        # Reset chỉ số ngày mới nếu qua 0h
        today = time.strftime('%Y-%m-%d')
        if hasattr(self, 'current_date') and today != self.current_date:
            self.current_date = today
            self.total_products = 0
            self.cycle_rotations = 0
            self.spins_in_current_product = 0

        h, w = frame.shape[:2]
        scale_factor = (w * h) / (640 * 360)

        # 1. Đo chuyển động mâm xoay lớn (mold)
        poly_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in turntable_poly_normalized], np.int32)
        mask = np.zeros((h, w), dtype=np.uint8)
        cv2.fillPoly(mask, [poly_pts], 255)
        roi = cv2.bitwise_and(frame, frame, mask=mask)
        fgmask = self.fgbg.apply(roi)
        motion_score = cv2.countNonZero(fgmask)
        self.last_motion_score = motion_score

        motion_threshold = int(self.motion_threshold_base * scale_factor)
        self.is_moving = motion_score > motion_threshold
        self.is_turntable_moving = self.is_moving

        # 2. Đo chuyển động ở khung nhỏ (popup_poly) nếu có
        popup_motion_score = 0
        if popup_poly_normalized:
            pop_pts = np.array([[int(p[0] * w), int(p[1] * h)] for p in popup_poly_normalized], np.int32)
            mask_pop = np.zeros((h, w), dtype=np.uint8)
            cv2.fillPoly(mask_pop, [pop_pts], 255)
            roi_pop = cv2.bitwise_and(frame, frame, mask=mask_pop)
            fg_pop = self.fgbg_popup.apply(roi_pop)
            popup_motion_score = cv2.countNonZero(fg_pop)
            self.last_popup_score = popup_motion_score

        popup_threshold = int(self.popup_motion_threshold_base * scale_factor)
        self.is_popup_detected = popup_motion_score > popup_threshold

        # 3. Cảnh báo an toàn: Đưa tay vào khuôn khi mâm đang quay thực sự (sau khi đã ấn nút kích hoạt)
        if self.is_moving and self.state == 'SPINNING' and is_hand_in_mold and self.trigger_time > 0:
            self.safety_violation = "hand_in_spinning_turntable"
            logger.warning(f"[{self.product_id}] CANH BAO NGUY HIEM: Tay cong nhan nam trong khuon khi mam dang quay!")
        else:
            self.safety_violation = None

        # 4. Máy trạng thái hữu hạn (FSM)
        if (curr_time - self.last_count_time) > self.debounce_sec:
            if self.state == 'COOLDOWN_LOCK':
                self.state = 'IDLE'

            if self.state == 'IDLE':
                # Chỉ kích hoạt chờ xoay khi có tín hiệu bấm nút khởi động (bước 3),
                # hoặc khi mâm xoay quay cực lớn (chuyển động toàn bộ mâm > 10.000 pixel) VÀ tay công nhân KHÔNG ở trong khuôn!
                if is_button_triggered:
                    self.state = 'TRIGGERED_WAIT_SPIN'
                    self.trigger_time = curr_time
                    self.spin_frames = 0
                    self.spin_gap_frames = 0
                    self.peak_motion = 0
                elif not is_hand_in_mold and motion_score > int(10000 * scale_factor):
                    self.state = 'SPINNING'
                    self.spin_start_time = curr_time
                    self.spin_frames = 1
                    self.spin_gap_frames = 0
                    self.peak_motion = motion_score

            elif self.state == 'TRIGGERED_WAIT_SPIN':
                # Khi đang chờ xoay sau khi ấn nút: mâm xoay chuyển động (và tay đã rút khỏi khuôn)
                if self.is_moving and not is_hand_in_mold:
                    self.state = 'SPINNING'
                    self.spin_start_time = curr_time
                    self.spin_frames = 1
                    self.spin_gap_frames = 0
                    self.peak_motion = motion_score
                elif (curr_time - self.trigger_time) > self.wait_spin_timeout_sec:
                    self.state = 'IDLE'
                    self.spin_frames = 0

            elif self.state == 'SPINNING':
                spin_elapsed = curr_time - self.spin_start_time
                if self.is_moving:
                    self.spin_frames += 1
                    self.spin_gap_frames = 0
                    self.peak_motion = max(self.peak_motion, motion_score)
                    if self.spin_frames >= 2:
                        self.last_spin_confirmed_time = max(self.last_spin_confirmed_time, curr_time)

                    if spin_elapsed > self.max_allowed_spin_sec:
                        self.state = 'ERROR_SPIN_ANOMALY'
                        logger.warning(f"[{self.product_id}] Mam xoay lien tuc bat thuong ({spin_elapsed:.1f}s) -> Khoa dem.")
                else:
                    self.spin_gap_frames += 1
                    if self.spin_gap_frames > 6:
                        actual_spin_dur = spin_elapsed - 0.2
                        min_peak_thresh = int(self.peak_motion_base * scale_factor)

                        # Xác nhận mâm xoay hoàn thành lượt xoay 180°
                        if (self.spin_frames >= self.min_spin_frames and 
                            (self.min_spin_duration <= actual_spin_dur <= self.max_spin_duration) and 
                            (self.peak_motion >= min_peak_thresh)):
                            
                            self.cycle_rotations += 1
                            self.spin_finish_time = curr_time
                            self.actual_spin_dur = actual_spin_dur

                            # Chuyển sang trạng thái nhận diện sản phẩm trong khuôn khi mâm xoay xong
                            self.state = 'WAIT_MOLD_PRODUCTS'
                            self.max_products_detected = 0
                            self.detected_product_samples = []
                            logger.info(
                                f"[{self.product_id}] Mam xoay 180 dung thanh cong ({actual_spin_dur:.2f}s). Khuon xoay ra ngoai, dang nhan dien san pham trong khuon..."
                            )
                        else:
                            self.state = 'IDLE'
                            self.spin_frames = 0
                            self.spin_gap_frames = 0

            elif self.state == 'WAIT_MOLD_PRODUCTS':
                # Khuôn đã xoay ra ngoài và dừng cố định -> Lấy mẫu nhận diện sản phẩm trong khuôn
                mold_elapsed = curr_time - self.spin_finish_time
                cur_count = self.count_products_in_mold(products_data, turntable_poly_normalized, w, h)
                self.max_products_detected = max(self.max_products_detected, cur_count)
                self.detected_product_samples.append(cur_count)

                # Cửa sổ nhận diện: 
                # - Nếu đã nhận diện được SP (>0) và quan sát tối thiểu 0.4s để ổn định, HOẶC
                # - Hết thời gian chờ tối đa (1.2s)
                if (self.max_products_detected > 0 and mold_elapsed >= 0.4) or (mold_elapsed >= 1.2):
                    final_count = self.max_products_detected
                    
                    # Fallback an toàn nếu có cấu hình popup và phát hiện nhô lên nhưng AI chưa bắt kịp box
                    if final_count == 0 and self.require_product_popup and getattr(self, "is_popup_detected", False):
                        final_count = 1

                    self._confirm_product_completed(curr_time, getattr(self, "actual_spin_dur", 1.5), product_count=final_count)

            elif self.state == 'WAIT_PRODUCT_POPUP':
                # Chờ sản phẩm nhô lên ở khung nhỏ trong vòng wait_popup_timeout_sec (legacy fallback)
                popup_elapsed = curr_time - self.spin_finish_time
                if not is_hand_in_mold and self.is_popup_detected:
                    logger.info(
                        f"[{self.product_id}][PRODUCT POP-UP DETECTED] Phat hien san pham nhua den nho len trong khung nho (score={popup_motion_score})!"
                    )
                    self._confirm_product_completed(curr_time, popup_elapsed, product_count=1)
                elif popup_elapsed > self.wait_popup_timeout_sec:
                    logger.info(f"[{self.product_id}] Khong co san pham nho len sau {popup_elapsed:.1f}s -> Bo qua, khong dem.")
                    self.state = 'IDLE'

            elif self.state == 'ERROR_SPIN_ANOMALY':
                if not self.is_moving:
                    self.state = 'IDLE'
                    self.spin_frames = 0
                    self.spin_gap_frames = 0
                    self.last_count_time = curr_time
        else:
            self.state = 'COOLDOWN_LOCK'

        return self.get_status()

    def _confirm_product_completed(self, curr_time: float, dur: float, product_count: int = 1):
        """Xác nhận hoàn tất chu kỳ sản phẩm và cộng đúng số sản phẩm nhận diện được trong khuôn."""
        self.spins_in_current_product += 1
        self.last_count_time = curr_time
        self.state = 'COOLDOWN_LOCK'
        self.spin_frames = 0
        self.spin_gap_frames = 0

        if product_count > 0:
            self.total_products += product_count
            self.pending_product_event = {
                "added_products": product_count,
                "rotations": self.cycle_rotations,
                "total_products": self.total_products,
                "duration": round(dur, 2)
            }
            logger.info(
                f"[{self.product_id}][MAM XOAY HOAN THANH] Nhan dien duoc {product_count} san pham trong khuon -> +{product_count} SP! | Tong san luong: {self.total_products} SP (Tong luot xoay: {self.cycle_rotations})"
            )
        else:
            self.pending_product_event = None
            logger.info(
                f"[{self.product_id}][MAM XOAY HOAN THANH] Khuon xoay ra ngoai KHONG co san pham (khuon trong) -> +0 SP. | Tong san luong: {self.total_products} SP (Tong luot xoay: {self.cycle_rotations})"
            )

    def pop_pending_product_event(self) -> Optional[Dict[str, Any]]:
        ev = self.pending_product_event
        self.pending_product_event = None
        return ev

    def has_spun_since(self, since_time: float) -> bool:
        """Kiểm tra mâm xoay đã thực sự quay (ít nhất 2 frames chuyển động) kể từ thời điểm since_time chưa."""
        if since_time <= 0.0:
            return self.state in ('SPINNING', 'WAIT_MOLD_PRODUCTS') or self.last_spin_confirmed_time > 0.0
        return self.last_spin_confirmed_time >= since_time

    def get_status(self) -> Dict[str, Any]:
        return {
            "turntable_state": self.state,
            "is_turntable_moving": self.is_moving,
            "motion_score": self.last_motion_score,
            "popup_score": getattr(self, "last_popup_score", 0),
            "is_popup_detected": getattr(self, "is_popup_detected", False),
            "total_products": self.total_products,
            "cycle_rotations": self.cycle_rotations,
            "spins_in_current_product": getattr(self, "spins_in_current_product", 0),
            "spins_per_product": self.spins_per_product,
            "safety_violation": self.safety_violation
        }
