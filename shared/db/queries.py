import logging
import time
import os
from typing import List, Dict, Any, Optional
from shared.db.db import db

logger = logging.getLogger(__name__)


class EventQueries:
    """
    Handles all database operations related to SOP events and violations.
    Uses MySQL (pymysql) with connection pool.
    """

    @staticmethod
    def _log_to_file(message: str):
        """Helper to log DB operations to a debug file. Clears after 24 hours."""
        log_dir = "data/logs"
        if not os.path.exists(log_dir): os.makedirs(log_dir)
        log_path = os.path.join(log_dir, "db_debug.txt")
        
        # Tự động xóa nếu file cũ hơn 1 ngày (86400 giây)
        mode = 'a'
        if os.path.exists(log_path):
            mtime = os.path.getmtime(log_path)
            if time.time() - mtime > 86400:
                mode = 'w' # Ghi đè (xóa cũ)
        
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        try:
            with open(log_path, mode, encoding='utf-8') as f:
                f.write(f"[{ts}] {message}\n")
        except:
            pass # Tránh làm crash app chính nếu lỗi file log

    @staticmethod
    def log_event(camera_id: str, violation_type: str,
                  step_detected: Optional[str] = None,
                  expected_step: Optional[str] = None,
                  sop_status: str = "violation",
                  confidence: float = 0.0,
                  clip_path: str = "",
                  duration: Optional[float] = None,
                  timestamp: Optional[str] = None) -> Optional[int]:
        """
        Ghi nhận một sự kiện vi phạm vào sop_events.
        Trả về event_id nếu thành công, None nếu lỗi.
        """
        conn = db.get_connection()
        if conn is None:
            logger.error("DB: Connection lost. Skipping event log.")
            return None
            
        cursor = conn.cursor()
        event_timestamp = timestamp or time.strftime('%Y-%m-%d %H:%M:%S')

        try:
            # Tìm camera_id (INT) và definition_id (Mã hàng hiện tại) từ station_id
            cursor.execute(
                "SELECT id, definition_id FROM sop_cameras WHERE station_id = %s",
                (camera_id,)
            )
            cam_row = cursor.fetchone()
            cam_db_id = cam_row["id"] if cam_row else None
            def_db_id = cam_row["definition_id"] if cam_row else None

            if cam_db_id is None:
                logger.warning(
                    f"DB: Camera '{camera_id}' not found in sop_cameras. "
                    f"Logging event without FK."
                )

            cursor.execute("""
                INSERT INTO sop_events (
                    camera_id, definition_id, timestamp, violation_type,
                    step_detected, expected_step, sop_status,
                    confidence, clip_path, duration
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                cam_db_id, def_db_id, event_timestamp, violation_type,
                step_detected or "N/A", expected_step,
                sop_status, confidence, clip_path, duration
            ))
            
            event_id = cursor.lastrowid

            # --- MỚI: Nếu có clip_path, ghi thêm vào bảng sop_clips để quản lý ---
            if clip_path and os.path.exists(clip_path):
                file_size = os.path.getsize(clip_path) / (1024 * 1024) # MB
                cursor.execute("""
                    INSERT INTO sop_clips (event_id, camera_id, file_path, file_size_mb, duration_sec)
                    VALUES (%s, %s, %s, %s, %s)
                """, (event_id, cam_db_id, clip_path, file_size, int(duration) if duration else 10))
            
            conn.commit()
            logger.info(
                f"DB: Logged violation '{violation_type}' for camera "
                f"{camera_id} (event_id={event_id}, clip_saved={bool(clip_path)})"
            )
            EventQueries._log_to_file(f"LOG_EVENT: Cam:{camera_id} (DBID:{cam_db_id}), Type:{violation_type}, Status:{sop_status}, Duration:{duration}, ID:{event_id}")
            return event_id

        except Exception as e:
            EventQueries._log_to_file(f"LOG_EVENT_ERROR: {e}")
            logger.error(f"DB Error logging event: {e}")
            return None
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def update_downtime_event(event_id: int, duration: float, clip_path: str = "") -> bool:
        """Chốt thời lượng và clip cho bản ghi dừng máy đã tạo lúc bắt đầu dừng."""
        conn = db.get_connection()
        if conn is None:
            logger.error("DB: Connection lost. Skipping downtime update.")
            return False
        cursor = conn.cursor()
        try:
            cursor.execute(
                """UPDATE sop_events
                   SET duration = %s,
                       step_detected = %s,
                       clip_path = CASE WHEN %s <> '' THEN %s ELSE clip_path END
                   WHERE id = %s""",
                (duration, f"Dừng máy {int(duration)}s (Robot > 5p)", clip_path, clip_path, event_id)
            )
            conn.commit()
            return cursor.rowcount == 1
        except Exception as e:
            logger.error(f"DB Error updating downtime event {event_id}: {e}")
            return False
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_recent_events(limit: int = 50) -> List[Dict[str, Any]]:
        """
        Truy vấn danh sách các vi phạm gần đây nhất từ sop_events.
        """
        conn = db.get_connection()
        if conn is None:
            return []
        cursor = conn.cursor()

        try:
            cursor.execute("""
                SELECT e.*, c.station_id 
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                WHERE e.sop_status = 'violation'
                ORDER BY e.timestamp DESC 
                LIMIT %s
            """, (limit,))
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting recent events: {e}")
            return []
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_violation_counts() -> Dict[str, int]:
        """Thống kê tổng số vi phạm theo loại (tất cả thời gian)."""
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT violation_type, COUNT(*) as cnt "
                "FROM sop_events WHERE sop_status = 'violation' "
                "GROUP BY violation_type"
            )
            rows = cursor.fetchall()
            counts = {}
            for row in rows:
                vtype = row["violation_type"]
                if vtype == "premature_restart":
                    vtype = "skip_step"
                counts[vtype] = counts.get(vtype, 0) + row["cnt"]
            return counts
        except Exception as e:
            logger.error(f"DB Error getting violation counts: {e}")
            return {}
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_machine_error_stats(target_date: Optional[str] = None) -> Dict[str, Any]:
        """Thống kê số lỗi vi phạm theo từng máy trong ngày (sắp xếp giảm dần)."""
        from datetime import datetime
        from shared.services.config_loader import ConfigLoader

        if not target_date:
            target_date = datetime.now().strftime('%Y-%m-%d')

        config = ConfigLoader.load_config() or {}
        config_cameras = config.get("cameras", [])

        # Map canonical station_id -> {id, name, count}
        machines_map: Dict[str, Dict[str, Any]] = {}
        alias_to_id: Dict[str, str] = {}
        for cam in config_cameras:
            cid = str(cam.get("id", "")).strip()
            if not cid:
                continue
            cname = cam.get("name") or cid
            machines_map[cid] = {"id": cid, "name": cname, "count": 0}
            clean_num = cid.replace("machine_", "").replace("station_", "").lstrip("0")
            alias_to_id[cid] = cid
            if clean_num:
                alias_to_id[clean_num] = cid
                alias_to_id[f"machine_{clean_num.zfill(2)}"] = cid
                alias_to_id[f"station_{clean_num.zfill(2)}"] = cid

        conn = db.get_connection()
        if conn is None:
            machines = sorted(machines_map.values(), key=lambda m: (-m["count"], m["name"]))
            return {"date": target_date, "total_today": 0, "machines": machines}

        cursor = conn.cursor()
        try:
            cursor.execute("""
                SELECT COALESCE(c.station_id, CAST(e.camera_id AS CHAR)) AS station_key,
                       MAX(c.name) AS cam_name,
                       COUNT(*) AS cnt
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                WHERE DATE(e.timestamp) = %s AND e.sop_status = 'violation'
                GROUP BY station_key
            """, (target_date,))
            rows = cursor.fetchall() or []

            total_today = 0
            for row in rows:
                skey = str(row.get("station_key") or "").strip()
                cnt = int(row.get("cnt") or 0)
                total_today += cnt
                canonical_id = alias_to_id.get(skey)
                if canonical_id and canonical_id in machines_map:
                    machines_map[canonical_id]["count"] += cnt
                elif skey:
                    machines_map[skey] = {
                        "id": skey,
                        "name": row.get("cam_name") or skey,
                        "count": cnt,
                    }

            machines = sorted(machines_map.values(), key=lambda m: (-m["count"], m["name"]))
            return {
                "date": target_date,
                "total_today": total_today,
                "machines": machines,
            }
        except Exception as e:
            logger.error(f"DB Error getting machine error stats: {e}")
            machines = sorted(machines_map.values(), key=lambda m: (-m["count"], m["name"]))
            return {"date": target_date, "total_today": 0, "machines": machines}
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_daily_summary(target_date: str, camera_id: Optional[str] = None, product_id: Optional[str] = None, start_hour: Optional[int] = None, end_hour: Optional[int] = None) -> Dict[str, Any]:
        """Lấy tổng lỗi, tỷ lệ tuân thủ, số chu kỳ làm đúng và tổng sản phẩm hoàn thành."""
        if camera_id == "undefined" or not camera_id:
            camera_id = None
        if product_id == "undefined" or not product_id:
            product_id = None
            
        conn = db.get_connection()
        if conn is None:
            return {
                "total_violations": 0,
                "total_completions": 0,
                "correct_cycles": 0,
                "total_products": 0,
                "robot_pickups": 0,
                "compliance_rate": 100.0,
                "total_downtime_count": 0,
                "total_downtime_sec": 0.0,
                "total_downtime_min": 0.0
            }
        cursor = conn.cursor()
        try:
            where_clause = "WHERE DATE(e.timestamp) = %s"
            params = [target_date]
            
            if camera_id:
                clean_id = str(camera_id).replace("machine_", "").replace("station_", "").lstrip("0")
                cam_m = f"machine_{clean_id.zfill(2)}" if clean_id else camera_id
                cam_s = f"station_{clean_id.zfill(2)}" if clean_id else camera_id
                where_clause += " AND (c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR e.camera_id = %s)"
                params.extend([camera_id, cam_m, cam_s, clean_id, camera_id])
            if product_id:
                if product_id == "TFF4040":
                    where_clause += " AND (d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)"
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clause += " AND (d.name LIKE %s)"
                    params.append("%626287%")
                else:
                    where_clause += " AND (d.name LIKE %s OR d.name = %s)"
                    params.extend([f"%{product_id}%", product_id])

            if start_hour is not None:
                where_clause += " AND HOUR(e.timestamp) >= %s"
                params.append(start_hour)
            if end_hour is not None:
                where_clause += " AND HOUR(e.timestamp) <= %s"
                params.append(end_hour)

            # Đếm lỗi
            cursor.execute(f"""
                SELECT COUNT(*) as cnt FROM sop_events e
                {"JOIN sop_cameras c ON e.camera_id = c.id" if camera_id else ""}
                {"LEFT JOIN sop_definitions d ON e.definition_id = d.id" if product_id else ""}
                {where_clause} AND e.sop_status = 'violation'
            """, tuple(params))
            violations = cursor.fetchone()["cnt"]

            # Đếm số chu kỳ làm đúng (completed)
            cursor.execute(f"""
                SELECT COUNT(*) as cnt,
                       COALESCE(SUM(CASE WHEN LOCATE('laprap', LOWER(COALESCE(d.name, ''))) > 0
                           OR (d.id IS NULL AND c.station_id = 'machine_08') THEN 1 ELSE 2 END), 0) as products
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                {where_clause} AND e.sop_status = 'completed'
            """, tuple(params))
            completion_row = cursor.fetchone()
            completions = completion_row["cnt"]
            total_products = int(completion_row["products"])

            total_cycles = violations + completions
            compliance = 100.0 if total_cycles == 0 else (completions / total_cycles) * 100.0

            # Đếm số lần dừng máy và tổng thời gian dừng (giây/phút)
            cursor.execute(f"""
                SELECT COUNT(*) as cnt, COALESCE(SUM(duration), 0) as total_sec FROM sop_events e
                {"JOIN sop_cameras c ON e.camera_id = c.id" if camera_id else ""}
                {"LEFT JOIN sop_definitions d ON e.definition_id = d.id" if product_id else ""}
                {where_clause} AND (e.sop_status = 'machine_stop' OR e.violation_type = 'machine_stop')
            """, tuple(params))
            downtime_row = cursor.fetchone()
            downtime_count = downtime_row["cnt"] if downtime_row else 0
            downtime_sec = float(downtime_row["total_sec"]) if downtime_row else 0.0

            # Đếm số lần robot thò tay lấy sản phẩm và tổng sản phẩm hoàn thành từ bộ đếm (product_pickup)
            cursor.execute(f"""
                SELECT COUNT(*) as cnt, COALESCE(SUM(duration), 0) as total_prod FROM sop_events e
                {"JOIN sop_cameras c ON e.camera_id = c.id" if camera_id else ""}
                {"LEFT JOIN sop_definitions d ON e.definition_id = d.id" if product_id else ""}
                {where_clause} AND (e.sop_status = 'product_pickup' OR e.violation_type = 'robot_pickup')
            """, tuple(params))
            prod_row = cursor.fetchone()
            robot_pickups = prod_row["cnt"] if prod_row else 0
            pickup_products = int(prod_row["total_prod"]) if prod_row else 0

            # NẾU trạm/camera có sự kiện từ bộ đếm sản phẩm (product_pickup / robot_pickup)
            # thì ưu tiên lấy chính xác số sản phẩm thực tế đó làm 'total_products'
            if pickup_products > 0 or robot_pickups > 0:
                total_products = pickup_products

            res = {
                "total_violations": violations,
                "total_completions": completions,
                "correct_cycles": completions,
                "total_products": total_products,
                "robot_pickups": robot_pickups,
                "compliance_rate": round(compliance, 1),
                "total_downtime_count": downtime_count,
                "total_downtime_sec": round(downtime_sec, 1),
                "total_downtime_min": round(downtime_sec / 60.0, 1)
            }
            EventQueries._log_to_file(f"GET_SUMMARY: Date:{target_date}, Cam:{camera_id}, Prod:{product_id}, Hours:{start_hour}-{end_hour} -> {res}")
            return res
        except Exception as e:
            EventQueries._log_to_file(f"GET_SUMMARY_ERROR: {e}")
            logger.error(f"DB Error getting daily summary: {e}")
            return {
                "total_violations": 0,
                "total_completions": 0,
                "correct_cycles": 0,
                "total_products": 0,
                "robot_pickups": 0,
                "compliance_rate": 100.0,
                "total_downtime_count": 0,
                "total_downtime_sec": 0.0,
                "total_downtime_min": 0.0
            }
        finally:
            if cursor:
                cursor.close()
            if conn:
                conn.close()

    @staticmethod
    def get_daily_distribution(target_date: str, camera_id: Optional[str] = None, product_id: Optional[str] = None, start_hour: Optional[int] = None, end_hour: Optional[int] = None) -> Dict[str, int]:
        """Phân bổ loại vi phạm trong một ngày cụ thể."""
        if camera_id == "undefined" or not camera_id:
            camera_id = None
        if product_id == "undefined" or not product_id:
            product_id = None
            
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()
        try:
            where_clause = "WHERE DATE(e.timestamp) = %s AND (e.sop_status = 'violation' OR e.violation_type = 'machine_stop')"
            params = [target_date]
            
            if camera_id:
                where_clause += " AND c.station_id = %s"
                params.append(camera_id)
            if product_id:
                if product_id == "TFF4040":
                    where_clause += " AND (d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)"
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clause += " AND (d.name LIKE %s)"
                    params.append("%626287%")
                else:
                    where_clause += " AND (d.name LIKE %s OR d.name = %s)"
                    params.extend([f"%{product_id}%", product_id])

            if start_hour is not None:
                where_clause += " AND HOUR(e.timestamp) >= %s"
                params.append(start_hour)
            if end_hour is not None:
                where_clause += " AND HOUR(e.timestamp) <= %s"
                params.append(end_hour)

            cursor.execute(f"""
                SELECT e.violation_type, COUNT(*) as cnt 
                FROM sop_events e
                {"JOIN sop_cameras c ON e.camera_id = c.id" if camera_id else ""}
                {"LEFT JOIN sop_definitions d ON e.definition_id = d.id" if product_id else ""}
                {where_clause}
                GROUP BY e.violation_type
            """, tuple(params))
            rows = cursor.fetchall()
            dist = {}
            for row in rows:
                vtype = row["violation_type"]
                if vtype == "premature_restart":
                    vtype = "skip_step"
                dist[vtype] = dist.get(vtype, 0) + row["cnt"]
            return dist
        except Exception as e:
            logger.error(f"DB Error getting daily distribution: {e}")
            return {}
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_weekly_trend(target_date: str, camera_id: Optional[str] = None, product_id: Optional[str] = None, start_hour: Optional[int] = None, end_hour: Optional[int] = None) -> List[Dict[str, Any]]:
        """Lấy xu hướng vi phạm 7 ngày (Thứ 2 -> Chủ Nhật) của tuần chứa target_date."""
        if camera_id == "undefined" or not camera_id:
            camera_id = None
        if product_id == "undefined" or not product_id:
            product_id = None
            
        import datetime
        try:
            dt = datetime.datetime.strptime(target_date, '%Y-%m-%d')
            start_of_week = dt - datetime.timedelta(days=dt.weekday())
            end_of_week = start_of_week + datetime.timedelta(days=6)
            
            conn = db.get_connection()
            if conn is None:
                return {}
            cursor = conn.cursor()
            
            where_clause = "WHERE DATE(e.timestamp) >= %s AND DATE(e.timestamp) <= %s AND e.sop_status = 'violation'"
            params = [start_of_week.strftime('%Y-%m-%d'), end_of_week.strftime('%Y-%m-%d')]
            
            if camera_id:
                where_clause += " AND c.station_id = %s"
                params.append(camera_id)
            if product_id:
                if product_id == "TFF4040":
                    where_clause += " AND (d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)"
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clause += " AND (d.name LIKE %s)"
                    params.append("%626287%")
                else:
                    where_clause += " AND (d.name LIKE %s OR d.name = %s)"
                    params.extend([f"%{product_id}%", product_id])

            if start_hour is not None:
                where_clause += " AND HOUR(e.timestamp) >= %s"
                params.append(start_hour)
            if end_hour is not None:
                where_clause += " AND HOUR(e.timestamp) <= %s"
                params.append(end_hour)

            # Lấy dữ liệu gộp theo ngày
            cursor.execute(f"""
                SELECT DATE(e.timestamp) as date, COUNT(*) as cnt 
                FROM sop_events e
                {"JOIN sop_cameras c ON e.camera_id = c.id" if camera_id else ""}
                {"LEFT JOIN sop_definitions d ON e.definition_id = d.id" if product_id else ""}
                {where_clause}
                GROUP BY DATE(e.timestamp)
            """, tuple(params))
            
            db_data = {str(row["date"]): row["cnt"] for row in cursor.fetchall()}
            
            # Build đủ 7 ngày kể cả ngày không có dữ liệu
            trend = []
            days_vn = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
            for i in range(7):
                current_day = start_of_week + datetime.timedelta(days=i)
                date_str = current_day.strftime('%Y-%m-%d')
                trend.append({
                    "day": days_vn[i],
                    "date": date_str,
                    "count": db_data.get(date_str, 0)
                })
            return trend
        except Exception as e:
            logger.error(f"DB Error getting weekly trend: {e}")
            return []
        finally:
            if 'cursor' in locals(): cursor.close()
            if 'conn' in locals(): conn.close()

    @staticmethod
    def get_hourly_stats(target_date: str, camera_id: Optional[str] = None, product_id: Optional[str] = None, start_hour: Optional[int] = None, end_hour: Optional[int] = None) -> List[Dict[str, Any]]:
        """Lấy số liệu vi phạm và hoàn thành theo từng giờ trong ngày target_date."""
        if camera_id == "undefined" or not camera_id:
            camera_id = None
        if product_id == "undefined" or not product_id:
            product_id = None
            
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()
        try:
            where_clause = "WHERE DATE(e.timestamp) = %s"
            params = [target_date]
            
            if camera_id:
                where_clause += " AND c.station_id = %s"
                params.append(camera_id)
            if product_id:
                if product_id == "TFF4040":
                    where_clause += " AND (d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)"
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clause += " AND (d.name LIKE %s)"
                    params.append("%626287%")
                else:
                    where_clause += " AND (d.name LIKE %s OR d.name = %s)"
                    params.extend([f"%{product_id}%", product_id])

            if start_hour is not None:
                where_clause += " AND HOUR(e.timestamp) >= %s"
                params.append(start_hour)
            if end_hour is not None:
                where_clause += " AND HOUR(e.timestamp) <= %s"
                params.append(end_hour)

            cursor.execute(f"""
                SELECT HOUR(e.timestamp) as hr,
                       SUM(CASE WHEN e.sop_status = 'violation' THEN 1 ELSE 0 END) as violations,
                       SUM(CASE WHEN e.sop_status = 'completed' THEN 1 ELSE 0 END) as completions,
                       SUM(CASE WHEN e.sop_status = 'completed' THEN
                           CASE WHEN LOCATE('laprap', LOWER(COALESCE(d.name, ''))) > 0
                               OR (d.id IS NULL AND c.station_id = 'machine_08') THEN 1 ELSE 2 END
                           ELSE 0 END) as products
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                {where_clause}
                GROUP BY HOUR(e.timestamp)
                ORDER BY hr
            """, tuple(params))
            
            db_data = {}
            for row in cursor.fetchall():
                v_cnt = int(row["violations"])
                c_cnt = int(row["completions"])
                p_cnt = int(row.get("products") or 0)
                db_data[row["hr"]] = {
                    "violations": v_cnt,
                    "completions": c_cnt,
                    "products": p_cnt
                }
            
            hourly = []
            start_h = start_hour if start_hour is not None else 0
            end_h = end_hour if end_hour is not None else 23
            for h in range(start_h, end_h + 1):
                data = db_data.get(h, {"violations": 0, "completions": 0, "products": 0})
                hourly.append({
                    "hour": f"{h:02d}:00",
                    "violations": data["violations"],
                    "completions": data["completions"],
                    "products": data["products"]
                })
            return hourly
        except Exception as e:
            logger.error(f"DB Error getting hourly stats: {e}")
            start_h = start_hour if start_hour is not None else 0
            end_h = end_hour if end_hour is not None else 23
            return [{"hour": f"{h:02d}:00", "violations": 0, "completions": 0} for h in range(start_h, end_h + 1)]
        finally:
            if 'cursor' in locals() and cursor: cursor.close()
            if 'conn' in locals() and conn: conn.close()

    @staticmethod
    def get_events_by_camera(camera_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        """
        Truy vấn vi phạm theo camera station_id.
        """
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()

        try:
            cursor.execute("""
                SELECT e.*, c.station_id FROM sop_events e
                JOIN sop_cameras c ON e.camera_id = c.id
                WHERE c.station_id = %s
                ORDER BY e.timestamp DESC
                LIMIT %s
            """, (camera_id, limit))
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting events for camera {camera_id}: {e}")
            return []
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_filtered_events(camera_id: Optional[str] = None,
                            product_id: Optional[str] = None,
                            date: Optional[str] = None,
                            hour: Optional[int] = None,
                            days: Optional[int] = 15,
                            page: int = 1,
                            limit: int = 50,
                            event_type: Optional[str] = "violation") -> Dict[str, Any]:
        """
        Truy vấn danh sách sự kiện được lọc theo camera, mã sản phẩm, ngày, giờ, phân trang và loại sự kiện.
        event_type: 'violation' (mặc định), 'downtime' / 'machine_stop', 'all'.
        """
        import math
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()
        try:
            where_clauses = []
            if event_type in ("downtime", "machine_stop"):
                where_clauses.append("(e.sop_status = 'machine_stop' OR e.violation_type = 'machine_stop')")
            elif event_type == "all":
                where_clauses.append("(e.sop_status = 'violation' OR e.sop_status = 'machine_stop' OR e.violation_type = 'machine_stop')")
            else:
                where_clauses.append("e.sop_status = 'violation'")

            params = []
            
            if camera_id and camera_id not in ("undefined", "null", "all", ""):
                clean_id = str(camera_id).replace("machine_", "").replace("station_", "").lstrip("0")
                cam_m = f"machine_{clean_id.zfill(2)}" if clean_id else camera_id
                cam_s = f"station_{clean_id.zfill(2)}" if clean_id else camera_id
                where_clauses.append("(c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR e.camera_id = %s)")
                params.extend([camera_id, cam_m, cam_s, clean_id, camera_id])

            if product_id and product_id not in ("undefined", "null", "all", ""):
                if product_id == "TFF4040":
                    where_clauses.append("(d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)")
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clauses.append("(d.name LIKE %s)")
                    params.append("%626287%")
                else:
                    where_clauses.append("(d.name LIKE %s OR d.name = %s)")
                    params.extend([f"%{product_id}%", product_id])

            if date and date != "":
                where_clauses.append("DATE(e.timestamp) = %s")
                params.append(date)
            elif days:
                where_clauses.append("e.timestamp >= DATE_SUB(NOW(), INTERVAL %s DAY)")
                params.append(int(days))

            if hour is not None and hour != "":
                where_clauses.append("HOUR(e.timestamp) = %s")
                params.append(int(hour))

            where_str = " WHERE " + " AND ".join(where_clauses)

            # 1. Đếm tổng số bản ghi và thống kê thời lượng dừng (nếu là mục downtime)
            stats_query = f"""
                SELECT COUNT(*) as total,
                       COALESCE(SUM(duration), 0) as total_duration_sec,
                       COALESCE(AVG(duration), 0) as avg_duration_sec
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                {where_str}
            """
            cursor.execute(stats_query, tuple(params))
            stats_row = cursor.fetchone()
            total_count = stats_row["total"] if stats_row else 0
            total_duration_sec = round(float(stats_row["total_duration_sec"]), 1) if stats_row else 0.0
            avg_duration_sec = round(float(stats_row["avg_duration_sec"]), 1) if stats_row else 0.0

            # 2. Truy vấn dữ liệu theo trang
            offset = max(0, (page - 1) * limit)
            query = f"""
                SELECT e.*, c.station_id, d.name as definition_name, cl.duration_sec as clip_duration
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                LEFT JOIN sop_clips cl ON cl.event_id = e.id
                {where_str}
                ORDER BY e.timestamp DESC LIMIT %s OFFSET %s
            """
            data_params = list(params) + [limit, offset]
            cursor.execute(query, tuple(data_params))
            events = cursor.fetchall()

            total_pages = math.ceil(total_count / limit) if limit > 0 else 1

            return {
                "events": events,
                "total": total_count,
                "page": page,
                "limit": limit,
                "total_pages": max(1, total_pages),
                "total_duration_sec": total_duration_sec,
                "avg_duration_sec": avg_duration_sec,
                "event_type": event_type
            }
        except Exception as e:
            logger.error(f"DB Error getting filtered events: {e}")
            return {
                "events": [], "total": 0, "page": 1, "limit": limit, "total_pages": 1,
                "total_duration_sec": 0.0, "avg_duration_sec": 0.0, "event_type": event_type
            }
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_export_downtime_events(target_date: Optional[str] = None,
                                   camera_id: Optional[str] = None,
                                   product_id: Optional[str] = None,
                                   start_hour: Optional[int] = None,
                                   end_hour: Optional[int] = None,
                                   days: Optional[int] = 15) -> List[Dict[str, Any]]:
        """
        Truy vấn tất cả sự kiện dừng máy để xuất báo cáo Excel/CSV.
        """
        conn = db.get_connection()
        if conn is None: return []
        cursor = conn.cursor()
        try:
            where_clauses = ["(e.sop_status = 'machine_stop' OR e.violation_type = 'machine_stop')"]
            params = []

            if camera_id and camera_id not in ("undefined", "null", "all", ""):
                clean_id = str(camera_id).replace("machine_", "").replace("station_", "").lstrip("0")
                cam_m = f"machine_{clean_id.zfill(2)}" if clean_id else camera_id
                cam_s = f"station_{clean_id.zfill(2)}" if clean_id else camera_id
                where_clauses.append("(c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR e.camera_id = %s)")
                params.extend([camera_id, cam_m, cam_s, clean_id, camera_id])

            if product_id and product_id not in ("undefined", "null", "all", ""):
                if product_id == "TFF4040":
                    where_clauses.append("(d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)")
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clauses.append("(d.name LIKE %s)")
                    params.append("%626287%")
                else:
                    where_clauses.append("(d.name LIKE %s OR d.name = %s)")
                    params.extend([f"%{product_id}%", product_id])

            if target_date and target_date != "":
                where_clauses.append("DATE(e.timestamp) = %s")
                params.append(target_date)
            elif days:
                where_clauses.append("e.timestamp >= DATE_SUB(NOW(), INTERVAL %s DAY)")
                params.append(int(days))

            if start_hour is not None and start_hour != "":
                where_clauses.append("HOUR(e.timestamp) >= %s")
                params.append(int(start_hour))
            if end_hour is not None and end_hour != "":
                where_clauses.append("HOUR(e.timestamp) <= %s")
                params.append(int(end_hour))

            where_str = " WHERE " + " AND ".join(where_clauses)
            query = f"""
                SELECT e.*, c.station_id, d.name as definition_name
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                {where_str}
                ORDER BY e.timestamp DESC
            """
            cursor.execute(query, tuple(params))
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting export downtime events: {e}")
            return []
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_export_events(target_date: str,
                          camera_id: Optional[str] = None,
                          product_id: Optional[str] = None,
                          start_hour: Optional[int] = None,
                          end_hour: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Truy vấn tất cả sự kiện để xuất dữ liệu ra file Excel.
        """
        conn = db.get_connection()
        if conn is None: return []
        cursor = conn.cursor()
        try:
            where_clauses = ["(e.sop_status = 'violation' OR e.violation_type = 'machine_stop')", "DATE(e.timestamp) = %s"]
            params = [target_date]

            if camera_id and camera_id != "":
                clean_id = str(camera_id).replace("machine_", "").replace("station_", "").lstrip("0")
                cam_m = f"machine_{clean_id.zfill(2)}" if clean_id else camera_id
                cam_s = f"station_{clean_id.zfill(2)}" if clean_id else camera_id
                where_clauses.append("(c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR c.station_id = %s OR e.camera_id = %s)")
                params.extend([camera_id, cam_m, cam_s, clean_id, camera_id])
            if product_id and product_id != "":
                if product_id == "TFF4040":
                    where_clauses.append("(d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s OR d.name LIKE %s)")
                    params.extend(["%TFF4040%", "%Reformed%", "%TEST MODEL%", "%Sản phẩm A%"])
                elif product_id == "626287":
                    where_clauses.append("(d.name LIKE %s)")
                    params.append("%626287%")
                else:
                    where_clauses.append("(d.name LIKE %s OR d.name = %s)")
                    params.extend([f"%{product_id}%", product_id])

            if start_hour is not None and start_hour != "":
                where_clauses.append("HOUR(e.timestamp) >= %s")
                params.append(int(start_hour))
            if end_hour is not None and end_hour != "":
                where_clauses.append("HOUR(e.timestamp) <= %s")
                params.append(int(end_hour))

            where_str = " WHERE " + " AND ".join(where_clauses)
            query = f"""
                SELECT e.*, c.station_id, d.name as definition_name, cl.duration_sec as clip_duration
                FROM sop_events e
                LEFT JOIN sop_cameras c ON e.camera_id = c.id
                LEFT JOIN sop_definitions d ON e.definition_id = d.id
                LEFT JOIN sop_clips cl ON cl.event_id = e.id
                {where_str}
                ORDER BY e.timestamp DESC
            """
            cursor.execute(query, tuple(params))
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting export events: {e}")
            return []
        finally:
            cursor.close()
            conn.close()


class CameraQueries:
    """
    Handles database operations for sop_cameras.
    """

    @staticmethod
    def upsert_camera(station_id: str, name: str, rtsp_url: str,
                      definition_id: Optional[int] = None) -> Optional[int]:
        """
        Thêm hoặc cập nhật camera. Trả về camera id.
        """
        conn = db.get_connection()
        if conn is None:
            return None
        cursor = conn.cursor()

        try:
            cursor.execute(
                "SELECT id FROM sop_cameras WHERE station_id = %s",
                (station_id,)
            )
            existing = cursor.fetchone()

            if existing:
                cursor.execute("""
                    UPDATE sop_cameras
                    SET name = %s, rtsp_url = %s, definition_id = %s, status = 'active'
                    WHERE station_id = %s
                """, (name, rtsp_url, definition_id, station_id))
                conn.commit()
                return existing["id"]
            else:
                cursor.execute("""
                    INSERT INTO sop_cameras (station_id, name, rtsp_url, definition_id)
                    VALUES (%s, %s, %s, %s)
                """, (station_id, name, rtsp_url, definition_id))
                conn.commit()
                cam_id = cursor.lastrowid
                logger.info(f"DB: Registered camera '{station_id}' (id={cam_id})")
                return cam_id

        except Exception as e:
            logger.error(f"DB Error upserting camera {station_id}: {e}")
            return None
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_all_cameras() -> List[Dict[str, Any]]:
        """Lấy danh sách tất cả camera SOP."""
        conn = db.get_connection()
        if conn is None:
            return []
        cursor = conn.cursor()
        try:
            cursor.execute("""
                SELECT c.*, d.name as definition_name
                FROM sop_cameras c
                LEFT JOIN sop_definitions d ON c.definition_id = d.id
                ORDER BY c.station_id
            """)
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting cameras: {e}")
            return []
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def update_status(station_id: str, status: str) -> None:
        """Cập nhật trạng thái camera."""
        conn = db.get_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE sop_cameras SET status = %s WHERE station_id = %s",
                (status, station_id)
            )
            conn.commit()
        except Exception as e:
            logger.error(f"DB Error updating camera status: {e}")
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def update_camera_definition(station_id: str, definition_id: int) -> None:
        """Cập nhật liên kết giữa camera và định nghĩa SOP mới."""
        conn = db.get_connection()
        if conn is None:
            return
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE sop_cameras SET definition_id = %s WHERE station_id = %s",
                (definition_id, station_id)
            )
            conn.commit()
            logger.info(f"DB: Updated camera '{station_id}' with definition_id={definition_id}")
        except Exception as e:
            logger.error(f"DB Error updating camera definition: {e}")
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_products_by_camera(station_id: str) -> List[Dict[str, Any]]:
        """Lấy danh sách các mã sản phẩm (definitions) liên kết hoặc từng chạy trên camera."""
        conn = db.get_connection()
        if conn is None:
            return []
        cursor = conn.cursor()
        try:
            cursor.execute("""
                SELECT DISTINCT d.id, d.name 
                FROM sop_definitions d
                JOIN sop_cameras c ON c.definition_id = d.id OR d.id IN (
                    SELECT DISTINCT e.definition_id 
                    FROM sop_events e 
                    WHERE e.camera_id = c.id
                )
                WHERE c.station_id = %s
                ORDER BY d.name
            """, (station_id,))
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting products for camera {station_id}: {e}")
            return []
        finally:
            cursor.close()
            conn.close()


class DefinitionQueries:
    """
    Handles database operations for sop_definitions and sop_steps.
    """

    @staticmethod
    def upsert_definition(name: str, description: str = "",
                          total_steps: int = 0) -> Optional[int]:
        """Thêm hoặc lấy definition. Trả về definition_id."""
        conn = db.get_connection()
        if conn is None:
            return None
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT id FROM sop_definitions WHERE name = %s", (name,)
            )
            existing = cursor.fetchone()
            if existing:
                return existing["id"]

            cursor.execute("""
                INSERT INTO sop_definitions (name, description, total_steps)
                VALUES (%s, %s, %s)
            """, (name, description, total_steps))
            conn.commit()
            def_id = cursor.lastrowid
            logger.info(f"DB: Created SOP definition '{name}' (id={def_id})")
            return def_id
        except Exception as e:
            logger.error(f"DB Error upserting definition: {e}")
            return None
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def sync_steps(definition_id: int, steps: List[Dict[str, Any]]) -> None:
        """
        Đồng bộ danh sách bước từ YAML vào DB.
        Xóa bước cũ, thêm bước mới.
        """
        conn = db.get_connection()
        if conn is None:
            return None
        cursor = conn.cursor()
        try:
            cursor.execute(
                "DELETE FROM sop_steps WHERE definition_id = %s",
                (definition_id,)
            )
            for step in steps:
                cursor.execute("""
                    INSERT INTO sop_steps
                    (definition_id, step_order, step_name, step_label, max_duration_ms, is_mandatory)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (
                    definition_id,
                    step.get("step_order", 0),
                    step.get("step_name", ""),
                    step.get("step_label", step.get("step_name", "")),
                    step.get("max_duration_ms"),
                    1 if step.get("is_mandatory", True) else 0,
                ))

            # Cập nhật total_steps
            cursor.execute(
                "UPDATE sop_definitions SET total_steps = %s WHERE id = %s",
                (len(steps), definition_id)
            )
            conn.commit()
            logger.info(
                f"DB: Synced {len(steps)} steps for definition_id={definition_id}"
            )
        except Exception as e:
            logger.error(f"DB Error syncing steps: {e}")
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_steps(definition_id: int) -> List[Dict[str, Any]]:
        """Lấy danh sách bước theo definition."""
        conn = db.get_connection()
        if conn is None:
            return []
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT * FROM sop_steps WHERE definition_id = %s "
                "ORDER BY step_order",
                (definition_id,)
            )
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting steps: {e}")
            return []
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def get_all_definitions() -> List[Dict[str, Any]]:
        """Lấy danh sách tất cả định nghĩa SOP (mã hàng)."""
        conn = db.get_connection()
        if conn is None:
            return []
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT id, name FROM sop_definitions ORDER BY name")
            return cursor.fetchall()
        except Exception as e:
            logger.error(f"DB Error getting all definitions: {e}")
            return []
        finally:
            cursor.close()
            conn.close()


class CameraZoneQueries:
    """Truy vấn đọc/ghi vùng ROI (zones) theo từng máy (station_id) và mã hàng (product_id)."""

    @staticmethod
    def _ensure_table(cursor) -> None:
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sop_camera_zones (
                id              INT AUTO_INCREMENT PRIMARY KEY,
                station_id      VARCHAR(64) NOT NULL,
                product_id      VARCHAR(128) NOT NULL DEFAULT 'ALL',
                zone_name       VARCHAR(64) NOT NULL,
                points_json     TEXT NOT NULL,
                updated_at      DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
                UNIQUE KEY uq_station_product_zone (station_id, product_id, zone_name)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

    @staticmethod
    def get_zones(station_id: str, product_id: Optional[str] = None) -> Dict[str, List[List[float]]]:
        """Lấy vùng từ DB: ưu tiên vùng riêng của (station_id, product_id), fallback về (station_id, 'ALL')."""
        if not station_id:
            return {}
        conn = db.get_connection()
        if conn is None:
            return {}
        cursor = conn.cursor()
        try:
            import json
            CameraZoneQueries._ensure_table(cursor)
            sid = str(station_id).strip()
            pid = str(product_id).strip() if product_id else None

            result: Dict[str, List[List[float]]] = {}
            # 1. Nạp vùng dùng chung ('ALL') trước
            cursor.execute(
                "SELECT zone_name, points_json FROM sop_camera_zones WHERE station_id = %s AND product_id = 'ALL'",
                (sid,)
            )
            for row in cursor.fetchall():
                try:
                    pts = json.loads(row["points_json"])
                    if isinstance(pts, list) and len(pts) >= 3:
                        result[row["zone_name"]] = pts
                except Exception:
                    continue

            # 2. Ghi đè bằng vùng riêng của product_id nếu có
            if pid and pid != "ALL":
                cursor.execute(
                    "SELECT zone_name, points_json FROM sop_camera_zones WHERE station_id = %s AND product_id = %s",
                    (sid, pid)
                )
                for row in cursor.fetchall():
                    try:
                        pts = json.loads(row["points_json"])
                        if isinstance(pts, list) and len(pts) >= 3:
                            result[row["zone_name"]] = pts
                    except Exception:
                        continue

            return result
        except Exception as e:
            logger.error(f"DB Error getting camera zones for {station_id}/{product_id}: {e}")
            return {}
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def save_zones(station_id: str, zones: Dict[str, List[List[float]]], product_id: str = "ALL") -> bool:
        """Lưu các vùng vào DB theo (station_id, product_id)."""
        if not station_id or not isinstance(zones, dict):
            return False
        conn = db.get_connection()
        if conn is None:
            return False
        cursor = conn.cursor()
        try:
            import json
            CameraZoneQueries._ensure_table(cursor)
            sid = str(station_id).strip()
            pid = str(product_id).strip() if product_id else "ALL"
            for zone_name, pts in zones.items():
                if not isinstance(pts, list) or len(pts) < 3:
                    continue
                pts_json = json.dumps(pts)
                cursor.execute(
                    """
                    INSERT INTO sop_camera_zones (station_id, product_id, zone_name, points_json)
                    VALUES (%s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE points_json = VALUES(points_json)
                    """,
                    (sid, pid, str(zone_name).strip(), pts_json)
                )
            conn.commit()
            return True
        except Exception as e:
            logger.error(f"DB Error saving camera zones for {station_id}/{product_id}: {e}")
            conn.rollback()
            return False
        finally:
            cursor.close()
            conn.close()

    @staticmethod
    def delete_zone(station_id: str, zone_name: str, product_id: str = "ALL") -> bool:
        """Xóa một vùng khỏi DB theo (station_id, product_id, zone_name)."""
        if not station_id or not zone_name:
            return False
        conn = db.get_connection()
        if conn is None:
            return False
        cursor = conn.cursor()
        try:
            CameraZoneQueries._ensure_table(cursor)
            sid = str(station_id).strip()
            pid = str(product_id).strip() if product_id else "ALL"
            cursor.execute(
                "DELETE FROM sop_camera_zones WHERE station_id = %s AND product_id = %s AND zone_name = %s",
                (sid, pid, str(zone_name).strip())
            )
            conn.commit()
            return True
        except Exception as e:
            logger.error(f"DB Error deleting zone {zone_name} for {station_id}/{product_id}: {e}")
            conn.rollback()
            return False
        finally:
            cursor.close()
            conn.close()
