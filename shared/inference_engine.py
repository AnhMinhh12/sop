import onnxruntime as ort
import numpy as np
import cv2
import threading
import time
import logging
import os
from typing import Dict, Optional

logger = logging.getLogger(__name__)


class InferenceEngine:
    """
    Multiton class to handle centralized CPU inference for all cameras.
    Keeps one instance per model_path.
    Uses a threading lock per instance to serialize ONNX inference calls.
    Optimized for Intel Xeon processors using ONNX Runtime.
    """
    _instances = {}
    _lock = threading.Lock()

    def __new__(cls, model_path: Optional[str] = None, *args, **kwargs):
        if model_path is None:
            with cls._lock:
                if cls._instances:
                    first_key = list(cls._instances.keys())[0]
                    return cls._instances[first_key]
                return None

        abs_path = os.path.abspath(model_path)
        with cls._lock:
            if abs_path not in cls._instances:
                instance = super(InferenceEngine, cls).__new__(cls)
                instance._initialized = False
                cls._instances[abs_path] = instance
            return cls._instances[abs_path]

    @classmethod
    def get_instance(cls, model_path: Optional[str] = None) -> Optional["InferenceEngine"]:
        """Returns the instance for model_path, or the default first instance if not specified."""
        with cls._lock:
            if model_path is None:
                if cls._instances:
                    first_key = list(cls._instances.keys())[0]
                    return cls._instances[first_key]
                return None
            
            abs_path = os.path.abspath(model_path)
            return cls._instances.get(abs_path)

    def __init__(self, model_path: Optional[str] = None, num_threads: int = 4, input_size: int = 416):
        if self._initialized:
            return

        if model_path is None:
            logger.error("InferenceEngine: model_path is required for initialization")
            return

        self.model_path = os.path.abspath(model_path)
        if not os.path.exists(self.model_path):
            alt_path = self.model_path.replace("=", "-") if "=" in self.model_path else self.model_path.replace("-", "=")
            if os.path.exists(alt_path):
                logger.warning(f"InferenceEngine: {self.model_path} not found, fallback to {alt_path}")
                self.model_path = alt_path

        self.num_threads = num_threads
        self.input_size = input_size
        self._infer_lock = threading.Lock()

        # Cấu hình ONNX Runtime cho Intel Xeon
        sess_options = ort.SessionOptions()
        sess_options.intra_op_num_threads = num_threads
        sess_options.inter_op_num_threads = 1  # Chỉ 1 inter-op thread vì đã serialize bằng lock
        sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        try:
            logger.info(f"InferenceEngine: Loading model from {self.model_path}...")
            self.session = ort.InferenceSession(
                self.model_path, sess_options, providers=['CPUExecutionProvider']
            )
            # Lấy tên input và kích thước từ model
            input_info = self.session.get_inputs()[0]
            self.input_name = input_info.name
            # Model ONNX có kích thước cố định (640x640) — phải dùng đúng kích thước này
            if isinstance(input_info.shape[2], int):
                self.input_size = input_info.shape[2]
            
            logger.info(f"InferenceEngine: Model loaded. Input Size: {self.input_size}")
        except Exception as e:
            logger.error(f"InferenceEngine: Failed to load model: {e}")
            self.session = None

        self._initialized = True

    def infer(self, frame: np.ndarray) -> Optional[Dict]:
        """
        Runs synchronous inference on a single frame.
        Thread-safe via lock — only one inference runs at a time across all cameras.
        Returns: {"raw_output": list, "ratio": float, "pad": tuple, "latency_ms": float}
        """
        if self.session is None:
            return None

        with self._infer_lock:
            try:
                blob, ratio, pad = self._preprocess(frame)

                start_time = time.time()
                outputs = self.session.run(None, {self.input_name: blob})
                infer_time = (time.time() - start_time) * 1000

                return {
                    "raw_output": outputs,
                    "ratio": ratio,
                    "pad": pad,
                    "latency_ms": infer_time,
                }
            except Exception as e:
                logger.error(f"InferenceEngine: Inference error: {e}")
                return None

    def _preprocess(self, frame: np.ndarray) -> tuple:
        """
        Resize with Letterbox (keep aspect ratio) and normalize.
        Tối ưu: Dùng cv2.dnn.blobFromImage() để kết hợp resize+normalize+transpose
        trong 1 lệnh C++ duy nhất (nhanh hơn làm từng bước bằng Python).
        Returns: (processed_img, ratio, (pad_left, pad_top))
        """
        shape = frame.shape[:2]  # height, width
        r = min(self.input_size / shape[0], self.input_size / shape[1])

        new_unproc = (int(round(shape[1] * r)), int(round(shape[0] * r)))
        dw, dh = self.input_size - new_unproc[0], self.input_size - new_unproc[1]
        dw, dh = dw / 2, dh / 2  # split padding

        if shape[::-1] != new_unproc:
            img = cv2.resize(frame, new_unproc, interpolation=cv2.INTER_LINEAR)
        else:
            img = frame

        top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
        left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
        img = cv2.copyMakeBorder(img, top, bottom, left, right,
                                 cv2.BORDER_CONSTANT, value=(114, 114, 114))

        # Kết hợp BGR→RGB + normalize + HWC→CHW + thêm batch dim trong 1 lệnh tối ưu
        blob = cv2.dnn.blobFromImage(img, scalefactor=1.0/255.0, swapRB=True)

        return blob, r, (left, top)

    def stop(self):
        """Cleanup (no background thread to stop in synchronous mode)."""
        logger.info("InferenceEngine: Stopped.")
