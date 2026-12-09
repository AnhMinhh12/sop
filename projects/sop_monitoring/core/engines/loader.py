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
        # Nếu có alias mapping hoặc ký tự đặc biệt, map về engine gốc tương ứng
        alias_map = {
            "TNA2269-F_VI-6M": "TNA2269",
            "TNK2154-F_VI-6M": "TNA2269",
            "TKS1176-C_VI": "TFF4040",
            "HF9C529": "TFF4040",
            "TFR1612-B_VI": "TFF4040",
            "TFF4057-B_VI": "TFF4040",
            "TFF4058-B_VI": "TFF4040",
            "TFF4040-B_VI": "TFF4040",
            "MW34590035-GPS": "TFF4040",
            "TFF4040-G_VI-K": "TFF4040",
            "MW34590049-GPS": "TFF4040",
            "MW34590050": "TFF4040",
            "JKNK1019-C_VI": "TFF4040",
            "JKNK1020-C_VI": "TFF4040",
            "QC9-0314-000": "TFF4040",
            "TFF4040-H_VI": "TFF4040",
            "1A006715-V0122": "1A007302-V0022",
            "479132-V0122": "1A007302-V0022",
            "27K-H2110-0002=1": "K1B-H2110-0000=1JK",
            "K1A-H2110-0000=1JK": "K1B-H2110-0000=1JK",
            "K0R-H2110-0000=1JK": "KOR-H2110",
            "TNK2178-B_VI": "TNK2178-B_VI",
            "35K-H2110-0001=1": "KOR-H2110",
            "H131-TBT-H612": "KOR-H2110",
            "626288": "626287",
        }
        target_product_id = alias_map.get(product_id, product_id)
        module_path = f"projects.sop_monitoring.core.engines.{target_product_id}_engine"
        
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
    def resolve_zones_for_camera(config: Dict[str, Any], camera_id: str = None, product_id: str = None) -> Dict[str, Any]:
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

        # Giữ zone fix cứng trên YAML làm mặc định; ưu tiên ghi đè bằng DB (mã cụ thể > ALL)
        if target_cam:
            try:
                from shared.db.queries import CameraZoneQueries
                db_zones = CameraZoneQueries.get_zones(str(target_cam).strip(), product_id=product_id)
                if db_zones:
                    base_zones = dict(resolved_config.get("zones") or {})
                    base_zones.update(db_zones)
                    resolved_config["zones"] = base_zones
                    logger.info(f"EngineLoader: Applied {len(db_zones)} DB zones for [{target_cam}/{product_id or 'ALL'}]")
            except Exception as e:
                logger.warning(f"EngineLoader: Could not load DB zones for [{target_cam}]: {e}")

        return resolved_config

    @staticmethod
    def create_engine(product_id: str, config: Dict[str, Any], camera_id: str = None) -> BaseEngine:
        """Khởi tạo một instance của engine với zones và product_id chính xác theo mã hàng."""
        resolved_config = EngineLoader.resolve_zones_for_camera(config, camera_id, product_id=product_id)
        if isinstance(resolved_config, dict):
            resolved_config["product_id"] = product_id
        engine_class = EngineLoader.get_engine_class(product_id)
        engine = engine_class(resolved_config)

        # Ghi đè product_id thực tế được chọn (tránh giữ tên alias cứng như TFF4040, TK_1A00-V0022, K1B...)
        old_pid = getattr(engine, "product_id", None)
        engine.product_id = product_id
        if hasattr(engine, "turntable_counter") and engine.turntable_counter is not None:
            engine.turntable_counter.product_id = product_id

        # Nếu product_id thực tế khác với tên alias mặc định của class -> load lại total_products đúng theo mã này
        if old_pid != product_id and getattr(engine, "station_id", None):
            try:
                import time
                from shared.db.queries import EventQueries
                today_str = time.strftime('%Y-%m-%d')
                db_summary = EventQueries.get_daily_summary(
                    today_str, camera_id=engine.station_id, product_id=product_id
                )
                real_total = int(db_summary.get("total_products", 0))
                engine.total_products = real_total
                if hasattr(engine, "turntable_counter") and engine.turntable_counter is not None:
                    engine.turntable_counter.total_products = real_total
            except Exception as e:
                logger.warning(f"EngineLoader: Could not reload total_products for {product_id}: {e}")

        return engine
