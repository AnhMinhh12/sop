import importlib
import logging
import os
from typing import Dict, Any, Type
from projects.sop_monitoring.core.engines.base_engine import BaseEngine

logger = logging.getLogger(__name__)

class EngineLoader:
    """
    Tiện ích nạp động các file engine cho từng mã sản phẩm.
    """
    ENGINES_DIR = "projects/sop_monitoring/core/engines"

    @staticmethod
    def get_engine_class(product_id: str) -> Type[BaseEngine]:
        """
        Nạp file Python tương ứng với product_id và trả về class engine.
        File phải được đặt trong core/engines/<product_id>_engine.py
        Class bên trong phải được đặt tên là 'ProductEngine'
        """
        module_path = f"projects.sop_monitoring.core.engines.{product_id}_engine"
        
        try:
            # Import động module
            module = importlib.import_module(module_path)
            # Reload để đảm bảo lấy code mới nhất nếu có thay đổi (optional)
            importlib.reload(module)
            
            if hasattr(module, "ProductEngine"):
                return getattr(module, "ProductEngine")
            else:
                raise AttributeError(f"Module {module_path} does not have 'ProductEngine' class.")
                
        except ImportError as e:
            logger.error(f"EngineLoader: Could not find engine file for product '{product_id}': {e}")
            raise
        except Exception as e:
            logger.error(f"EngineLoader: Error loading engine for '{product_id}': {e}")
            raise

    @staticmethod
    def resolve_zones_for_camera(config: Dict[str, Any], camera_id: str = None) -> Dict[str, Any]:
        """
        Tự động bốc đúng vùng ROI (zones) theo từng Camera nếu file cấu hình có khai báo 'camera_zones'.
        Ưu tiên:
          1. camera_zones[camera_id] (ví dụ: machine_06, machine_07, station_06, 06...)
          2. zones (vùng mặc định)
        """
        if not config or not isinstance(config, dict):
            return config

        resolved_config = dict(config)
        cam_zones = config.get("camera_zones", {})

        target_cam = camera_id or config.get("station_id") or config.get("camera_id")
        if target_cam:
            resolved_config["station_id"] = str(target_cam).strip()
        if cam_zones and target_cam:
            target_str = str(target_cam).strip()
            # Tìm kiếm key khớp: machine_06, station_06, 06...
            matched_zones = None
            for k, v in cam_zones.items():
                k_clean = str(k).replace("machine_", "").replace("station_", "").strip()
                t_clean = target_str.replace("machine_", "").replace("station_", "").strip()
                if str(k).lower() == target_str.lower() or k_clean.lower() == t_clean.lower():
                    matched_zones = v
                    logger.info(f"EngineLoader: Matched camera_zones for [{target_cam}] -> key '{k}'")
                    break

            if matched_zones:
                resolved_config["zones"] = matched_zones

        return resolved_config

    @staticmethod
    def create_engine(product_id: str, config: Dict[str, Any], camera_id: str = None) -> BaseEngine:
        """Khởi tạo một instance của engine với zones tự động chọn theo camera."""
        resolved_config = EngineLoader.resolve_zones_for_camera(config, camera_id)
        engine_class = EngineLoader.get_engine_class(product_id)
        return engine_class(resolved_config)
