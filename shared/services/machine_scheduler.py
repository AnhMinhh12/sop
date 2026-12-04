import csv
import io
import json
import logging
import os
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("MachineScheduler")

SCHEDULES_FILE = os.path.join("config", "machine_schedules.json")


def get_all_cameras_from_config(config_path: str = os.path.join("config", "config.yaml")) -> List[Dict[str, Any]]:
    """
    Parse all cameras under `cameras:` in config.yaml, including commented-out entries.
    Returns list of dicts: {id, name, engine_id, allowed_products, is_active}.
    """
    if not os.path.exists(config_path):
        return []
    cameras: List[Dict[str, Any]] = []
    in_cameras = False
    in_allowed_products = False
    current: Optional[Dict[str, Any]] = None

    with open(config_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            stripped = raw_line.strip()
            # Top-level section detection (non-indented, non-commented key)
            if raw_line and not raw_line[0].isspace() and not stripped.startswith("#"):
                if stripped.startswith("cameras:"):
                    in_cameras = True
                    continue
                elif in_cameras:
                    break

            if not in_cameras or not stripped:
                continue

            is_commented = stripped.startswith("#")
            clean = re.sub(r"^#+\s?", "", stripped).strip()

            # New camera item: `- id: "machine_02"`
            m_id = re.match(r'^-\s+id:\s*["\']?([^"\'#]+)["\']?', clean)
            if m_id:
                if current:
                    cameras.append(current)
                current = {
                    "id": m_id.group(1).strip(),
                    "name": m_id.group(1).strip(),
                    "engine_id": None,
                    "allowed_products": [],
                    "is_active": not is_commented,
                }
                in_allowed_products = False
                continue

            if not current:
                continue

            if clean.startswith("allowed_products:"):
                in_allowed_products = True
                continue

            if in_allowed_products:
                m_prod = re.match(r'^-\s+["\']?([^"\'#]+)["\']?', clean)
                if m_prod:
                    current["allowed_products"].append(m_prod.group(1).strip())
                    continue
                else:
                    in_allowed_products = False

            m_name = re.match(r'^name:\s*["\']?([^"\'#]+)["\']?', clean)
            if m_name:
                current["name"] = m_name.group(1).strip()
                continue

            m_eng = re.match(r'^engine_id:\s*["\']?([^"\'#]+)["\']?', clean)
            if m_eng:
                current["engine_id"] = m_eng.group(1).strip()
                continue

    if current:
        cameras.append(current)
    return cameras


def _parse_hhmm(time_str: str) -> Optional[int]:
    """Convert 'HH:MM' to minutes since midnight (0..1439)."""
    if not isinstance(time_str, str) or ":" not in time_str:
        return None
    parts = time_str.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except ValueError:
        return None
    return None


def _expand_schedule_intervals(dates: List[str], start_min: int, end_min: int) -> Dict[str, List[Tuple[int, int]]]:
    """
    Expand a schedule's dates and [start_min, end_min) into per-date minute intervals.
    Handles overnight windows (start_min > end_min) by splitting across date D and D+1.
    """
    per_date: Dict[str, List[Tuple[int, int]]] = {}
    for d_str in dates:
        try:
            d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
        except ValueError:
            continue
        if start_min < end_min:
            per_date.setdefault(d_str, []).append((start_min, end_min))
        else:
            # Overnight: [start_min, 1440) on d_str, [0, end_min) on next day
            per_date.setdefault(d_str, []).append((start_min, 1440))
            next_d = (d_obj + timedelta(days=1)).strftime("%Y-%m-%d")
            if end_min > 0:
                per_date.setdefault(next_d, []).append((0, end_min))
    return per_date


class MachineScheduler:
    """Manages per-machine scheduled product switching and monitoring."""

    def __init__(self, storage_path: str = SCHEDULES_FILE):
        self.storage_path = storage_path
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._applied_windows: set = set()
        self._ended_windows: set = set()
        self._schedules: List[Dict[str, Any]] = self._load_from_disk()

    def _load_from_disk(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.storage_path):
            return []
        try:
            with open(self.storage_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, list) else []
        except Exception as e:
            logger.error(f"Failed to load schedules from {self.storage_path}: {e}")
            return []

    def _save_to_disk(self) -> None:
        os.makedirs(os.path.dirname(self.storage_path) or ".", exist_ok=True)
        with open(self.storage_path, "w", encoding="utf-8") as f:
            json.dump(self._schedules, f, ensure_ascii=False, indent=2)

    @staticmethod
    def _is_schedule_expired(schedule: Dict[str, Any], now: datetime) -> bool:
        """Return True if all scheduled date windows have completely ended (<= now)."""
        start_min = _parse_hhmm(schedule.get("start_time", ""))
        end_min = _parse_hhmm(schedule.get("end_time", ""))
        dates = schedule.get("dates") or []
        if start_min is None or end_min is None or not dates:
            return False

        latest_end: Optional[datetime] = None
        for d_str in dates:
            try:
                d_obj = datetime.strptime(d_str, "%Y-%m-%d")
            except ValueError:
                continue
            end_dt = d_obj + timedelta(minutes=end_min)
            if start_min > end_min:
                end_dt += timedelta(days=1)
            if latest_end is None or end_dt > latest_end:
                latest_end = end_dt

        return latest_end is not None and now >= latest_end

    def _prune_expired(self, now: datetime) -> int:
        with self._lock:
            before = len(self._schedules)
            self._schedules = [s for s in self._schedules if not self._is_schedule_expired(s, now)]
            removed = before - len(self._schedules)
            if removed > 0:
                self._save_to_disk()
                logger.info(f"[Scheduler] Auto-deleted {removed} expired schedule(s).")
            return removed

    def list_schedules(self, camera_id: Optional[str] = None) -> List[Dict[str, Any]]:
        now = datetime.now()
        self._prune_expired(now)
        with self._lock:
            items = [dict(s) for s in self._schedules if not camera_id or s.get("camera_id") == camera_id]
        for item in items:
            item["is_active_now"] = self._is_schedule_active_at(item, now)[0]
        return items

    def validate_schedule(self, payload: Dict[str, Any], exclude_id: Optional[str] = None) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        camera_id = str(payload.get("camera_id", "")).strip()
        product_id = str(payload.get("product_id", "")).strip()
        raw_dates = payload.get("dates") or []
        start_time = str(payload.get("start_time", "")).strip()
        end_time = str(payload.get("end_time", "")).strip()
        enabled = bool(payload.get("enabled", True))
        auto_stop_on_end = bool(payload.get("auto_stop_on_end", True))

        if not camera_id:
            return False, "Vui lòng chọn máy.", None
        if not product_id:
            return False, "Vui lòng chọn mã sản phẩm.", None

        clean_dates = sorted({str(d).strip() for d in raw_dates if str(d).strip()})
        if not clean_dates:
            return False, "Vui lòng chọn ít nhất 1 ngày cụ thể.", None
        for d in clean_dates:
            try:
                datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                return False, f"Ngày không hợp lệ: {d}", None

        start_min = _parse_hhmm(start_time)
        end_min = _parse_hhmm(end_time)
        if start_min is None or end_min is None:
            return False, "Khung giờ không hợp lệ (định dạng HH:MM).", None
        if start_min == end_min:
            return False, "Giờ bắt đầu và giờ kết thúc không được trùng nhau.", None

        normalized = {
            "id": exclude_id or str(uuid.uuid4())[:8],
            "camera_id": camera_id,
            "product_id": product_id,
            "dates": clean_dates,
            "start_time": f"{start_min // 60:02d}:{start_min % 60:02d}",
            "end_time": f"{end_min // 60:02d}:{end_min % 60:02d}",
            "enabled": enabled,
            "auto_stop_on_end": auto_stop_on_end,
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        if self._is_schedule_expired(normalized, datetime.now()):
            return False, "Không thể đặt lịch cho ngày hoặc giờ đã qua.", None

        if enabled:
            new_intervals = _expand_schedule_intervals(clean_dates, start_min, end_min)
            with self._lock:
                for existing in self._schedules:
                    if existing.get("id") == exclude_id or not existing.get("enabled", True):
                        continue
                    if existing.get("camera_id") != camera_id:
                        continue
                    ex_start = _parse_hhmm(existing.get("start_time", ""))
                    ex_end = _parse_hhmm(existing.get("end_time", ""))
                    if ex_start is None or ex_end is None:
                        continue
                    ex_intervals = _expand_schedule_intervals(existing.get("dates", []), ex_start, ex_end)
                    for d_key, intervals_a in new_intervals.items():
                        intervals_b = ex_intervals.get(d_key)
                        if not intervals_b:
                            continue
                        for a_s, a_e in intervals_a:
                            for b_s, b_e in intervals_b:
                                if a_s < b_e and b_s < a_e:
                                    return (
                                        False,
                                        f"Trùng khung giờ ngày {d_key} với mã {existing.get('product_id')} "
                                        f"({existing.get('start_time')} - {existing.get('end_time')}) trên cùng máy.",
                                        None,
                                    )

        return True, "", normalized

    def add_schedule(self, payload: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        ok, err, item = self.validate_schedule(payload)
        if not ok or item is None:
            return False, err, None
        item["created_at"] = item["updated_at"]
        with self._lock:
            self._schedules.append(item)
            self._save_to_disk()
        return True, "", item

    def update_schedule(self, schedule_id: str, payload: Dict[str, Any]) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
        with self._lock:
            existing = next((s for s in self._schedules if s.get("id") == schedule_id), None)
        if not existing:
            return False, "Không tìm thấy lịch.", None

        merged = dict(existing)
        merged.update(payload)
        ok, err, item = self.validate_schedule(merged, exclude_id=schedule_id)
        if not ok or item is None:
            return False, err, None
        item["created_at"] = existing.get("created_at", item["updated_at"])

        with self._lock:
            for idx, s in enumerate(self._schedules):
                if s.get("id") == schedule_id:
                    self._schedules[idx] = item
                    break
            # Clear window memory for this schedule so updated times can take effect
            self._applied_windows = {w for w in self._applied_windows if w[1] != schedule_id}
            self._ended_windows = {w for w in self._ended_windows if w[1] != schedule_id}
            self._save_to_disk()
        return True, "", item

    @staticmethod
    def _normalize_camera_id(raw_cam: Any, known_cameras: List[Dict[str, Any]]) -> str:
        s = str(raw_cam or "").strip()
        if not s:
            return ""
        # Exact match by id or name (case-insensitive)
        s_lower = s.lower()
        for c in known_cameras:
            if c["id"].lower() == s_lower or c.get("name", "").lower() == s_lower:
                return c["id"]
        # Normalize machine_4 / station_4 / Máy 4 / 4 -> machine_04
        m = re.match(r"^(?:machine_|station_|máy\s*|may\s*)?(\d+)$", s_lower)
        if m:
            num = int(m.group(1))
            candidate = f"machine_{num:02d}"
            for c in known_cameras:
                if c["id"].lower() == candidate:
                    return c["id"]
            return candidate
        return s

    @staticmethod
    def _parse_excel_dates(raw_val: Any) -> List[str]:
        if raw_val is None:
            return []
        if isinstance(raw_val, datetime):
            return [raw_val.strftime("%Y-%m-%d")]
        if hasattr(raw_val, "strftime"):
            return [raw_val.strftime("%Y-%m-%d")]
        # Excel serial date number (e.g. 46359)
        if isinstance(raw_val, (int, float)) and raw_val > 20000:
            base = datetime(1899, 12, 30)
            return [(base + timedelta(days=int(raw_val))).strftime("%Y-%m-%d")]

        s = str(raw_val).strip()
        # Check if stringified Excel serial number
        if re.fullmatch(r"\d{5}(?:\.0+)?", s):
            base = datetime(1899, 12, 30)
            return [(base + timedelta(days=int(float(s)))).strftime("%Y-%m-%d")]

        results: List[str] = []
        for part in re.split(r"[,;\n]+", s):
            token = part.strip()
            if not token:
                continue
            parsed = None
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%Y/%m/%d", "%d-%m-%Y", "%d-%m-%y"):
                try:
                    parsed = datetime.strptime(token, fmt).strftime("%Y-%m-%d")
                    break
                except ValueError:
                    continue
            if not parsed:
                raise ValueError(f"Định dạng ngày không hợp lệ: '{token}'")
            if parsed not in results:
                results.append(parsed)
        return results

    @staticmethod
    def _parse_excel_time(raw_val: Any) -> str:
        if raw_val is None:
            return ""
        if hasattr(raw_val, "hour") and hasattr(raw_val, "minute"):
            return f"{raw_val.hour:02d}:{raw_val.minute:02d}"
        if isinstance(raw_val, timedelta):
            total_mins = int(round(raw_val.total_seconds() / 60.0)) % 1440
            return f"{total_mins // 60:02d}:{total_mins % 60:02d}"
        if isinstance(raw_val, (int, float)) and 0 <= float(raw_val) <= 1.0:
            total_mins = int(round(float(raw_val) * 1440)) % 1440
            return f"{total_mins // 60:02d}:{total_mins % 60:02d}"

        s = str(raw_val).strip()
        # Stringified Excel fractional time (including scientific notation like 8.3333E-2, 0, 1)
        try:
            fval = float(s)
            if 0.0 <= fval <= 1.0:
                total_mins = int(round(fval * 1440)) % 1440
                return f"{total_mins // 60:02d}:{total_mins % 60:02d}"
        except ValueError:
            pass
        # HH:MM:SS or HH:MM
        m = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", s)
        if m:
            h, mi = int(m.group(1)), int(m.group(2))
            if 0 <= h <= 23 and 0 <= mi <= 59:
                return f"{h:02d}:{mi:02d}"
        return s

    @staticmethod
    def _read_rows_from_xlsx(file_bytes: bytes) -> List[List[Any]]:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True)
            ws = wb.active
            return [list(row) for row in ws.iter_rows(values_only=True)]
        except ImportError:
            pass

        # Pure-Python fallback using zipfile + ElementTree
        with zipfile.ZipFile(io.BytesIO(file_bytes), "r") as zf:
            shared_strings: List[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                for si in root.findall("main:si", ns):
                    texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(texts))

            sheet_name = "xl/worksheets/sheet1.xml"
            if sheet_name not in zf.namelist():
                sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
                if not sheets:
                    return []
                sheet_name = sheets[0]

            root = ET.fromstring(zf.read(sheet_name))
            rows: List[List[Any]] = []
            for row_el in root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_dict: Dict[int, Any] = {}
                max_col = -1
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    col_letters = "".join(ch for ch in ref if ch.isalpha())
                    col_idx = 0
                    for ch in col_letters:
                        col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                    col_idx = max(0, col_idx - 1) if col_letters else (max_col + 1)
                    max_col = max(max_col, col_idx)

                    cell_type = c_el.attrib.get("t", "")
                    val = None
                    if cell_type == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t") or t.tag == "t")
                    else:
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            if cell_type == "s":
                                idx = int(v_el.text)
                                val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                            else:
                                val = v_el.text
                    row_dict[col_idx] = val
                if max_col >= 0:
                    rows.append([row_dict.get(i) for i in range(max_col + 1)])
            return rows

    @staticmethod
    def _read_rows_from_csv(file_bytes: bytes) -> List[List[Any]]:
        text = None
        for enc in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
            try:
                text = file_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            return []
        reader = csv.reader(io.StringIO(text))
        return [row for row in reader]

    def preview_schedules_from_file(self, filename: str, file_bytes: bytes) -> Dict[str, Any]:
        ext = os.path.splitext(filename or "")[1].lower()
        if ext in (".xlsx", ".xlsm"):
            rows = self._read_rows_from_xlsx(file_bytes)
        elif ext == ".csv":
            rows = self._read_rows_from_csv(file_bytes)
        else:
            return {"success": False, "error": "Chỉ hỗ trợ file .xlsx hoặc .csv", "rows": []}

        non_empty = [r for r in rows if any(str(c).strip() for c in r if c is not None)]
        if len(non_empty) < 2:
            return {"success": False, "error": "File không có dữ liệu lịch.", "rows": []}

        headers = [str(h or "").strip().lower() for h in non_empty[0]]

        def _find_col(candidates: Tuple[str, ...]) -> Optional[int]:
            for idx, h in enumerate(headers):
                if any(k in h for k in candidates):
                    return idx
            return None

        col_cam = _find_col(("máy", "may", "machine", "camera"))
        col_prod = _find_col(("mã", "ma", "product", "code"))
        col_date_start = _find_col(("ngày bắt đầu", "ngay bat dau", "thời gian", "thoi gian", "ngày", "ngay", "date"))
        col_date_end = _find_col(("ngày kết thúc", "ngay ket thuc"))
        col_start = _find_col(("giờ bắt đầu", "gio bat dau", "từ giờ", "tu gio", "start_time", "start time"))
        col_end = _find_col(("giờ kết thúc", "gio ket thuc", "đến giờ", "den gio", "end_time", "end time"))

        if None in (col_cam, col_prod, col_date_start, col_start, col_end):
            return {
                "success": False,
                "error": "Thiếu cột bắt buộc. File cần có các cột: Máy, Mã, Ngày bắt đầu (hoặc Thời gian), Giờ bắt đầu, Giờ kết thúc.",
                "rows": [],
            }

        known_cameras = get_all_cameras_from_config()
        known_cam_ids = {c["id"] for c in known_cameras}
        preview_rows: List[Dict[str, Any]] = []
        # Track virtual intervals from earlier valid rows in the same file
        virtual_existing: List[Dict[str, Any]] = []

        for row_num, row in enumerate(non_empty[1:], start=2):
            def _cell(idx: int) -> Any:
                return row[idx] if idx < len(row) else None

            raw_cam = str(_cell(col_cam) or "").strip()
            raw_prod = str(_cell(col_prod) or "").strip()
            raw_date = str(_cell(col_date_start) or "").strip()
            raw_start = str(_cell(col_start) or "").strip()
            raw_end = str(_cell(col_end) or "").strip()

            try:
                cam_id = self._normalize_camera_id(_cell(col_cam), known_cameras)
                dates = self._parse_excel_dates(_cell(col_date_start))
                if col_date_end is not None and len(dates) == 1:
                    end_dates = self._parse_excel_dates(_cell(col_date_end))
                    if len(end_dates) == 1 and end_dates[0] > dates[0]:
                        d_cur = datetime.strptime(dates[0], "%Y-%m-%d").date()
                        d_end = datetime.strptime(end_dates[0], "%Y-%m-%d").date()
                        # If overnight (e.g. 16:00 -> 00:00 next day), keep start_date only; otherwise expand range
                        start_t_tmp = self._parse_excel_time(_cell(col_start))
                        end_t_tmp = self._parse_excel_time(_cell(col_end))
                        s_m = _parse_hhmm(start_t_tmp)
                        e_m = _parse_hhmm(end_t_tmp)
                        if not (s_m is not None and e_m is not None and s_m > e_m and (d_end - d_cur).days == 1):
                            expanded = []
                            while d_cur <= d_end:
                                expanded.append(d_cur.strftime("%Y-%m-%d"))
                                d_cur += timedelta(days=1)
                            dates = expanded
                start_t = self._parse_excel_time(_cell(col_start))
                end_t = self._parse_excel_time(_cell(col_end))

                if cam_id not in known_cam_ids:
                    ok, err, norm = False, f"Máy '{cam_id or raw_cam}' chưa có trong cấu hình.", None
                else:
                    ok, err, norm = self.validate_schedule({
                        "camera_id": cam_id,
                        "product_id": raw_prod,
                        "dates": dates,
                        "start_time": start_t,
                        "end_time": end_t,
                        "enabled": True,
                    })

                # Also check overlap against earlier valid rows in the same uploaded file
                if ok and norm:
                    s_min = _parse_hhmm(norm["start_time"])
                    e_min = _parse_hhmm(norm["end_time"])
                    new_iv = _expand_schedule_intervals(norm["dates"], s_min, e_min)
                    for prev in virtual_existing:
                        if prev["camera_id"] != norm["camera_id"]:
                            continue
                        p_iv = _expand_schedule_intervals(prev["dates"], _parse_hhmm(prev["start_time"]), _parse_hhmm(prev["end_time"]))
                        for d_key, ivs_a in new_iv.items():
                            for ivs_b in [p_iv.get(d_key, [])]:
                                for a_s, a_e in ivs_a:
                                    for b_s, b_e in ivs_b:
                                        if a_s < b_e and b_s < a_e:
                                            ok = False
                                            err = f"Trùng khung giờ ngày {d_key} với dòng {prev['row']} trong file ({prev['product_id']})."
                                            break
                                if not ok:
                                    break
                            if not ok:
                                break
                        if not ok:
                            break

                if ok and norm:
                    virtual_existing.append({**norm, "row": row_num})
                    preview_rows.append({
                        "row": row_num,
                        "camera_id": norm["camera_id"],
                        "product_id": norm["product_id"],
                        "dates": norm["dates"],
                        "start_time": norm["start_time"],
                        "end_time": norm["end_time"],
                        "valid": True,
                        "error": "",
                    })
                else:
                    preview_rows.append({
                        "row": row_num,
                        "camera_id": cam_id or raw_cam,
                        "product_id": raw_prod,
                        "dates": dates if dates else ([raw_date] if raw_date else []),
                        "start_time": start_t or raw_start,
                        "end_time": end_t or raw_end,
                        "valid": False,
                        "error": err,
                    })
            except Exception as e:
                preview_rows.append({
                    "row": row_num,
                    "camera_id": raw_cam,
                    "product_id": raw_prod,
                    "dates": [raw_date] if raw_date else [],
                    "start_time": raw_start,
                    "end_time": raw_end,
                    "valid": False,
                    "error": str(e),
                })

        return {
            "success": True,
            "rows": preview_rows,
            "valid_count": sum(1 for r in preview_rows if r["valid"]),
            "error_count": sum(1 for r in preview_rows if not r["valid"]),
        }

    def bulk_add_schedules(self, items: List[Dict[str, Any]], auto_stop_on_end: bool = True) -> Dict[str, Any]:
        imported: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        for idx, raw in enumerate(items, start=1):
            payload = dict(raw)
            payload.setdefault("auto_stop_on_end", auto_stop_on_end)
            payload.setdefault("enabled", True)
            ok, err, item = self.add_schedule(payload)
            if ok and item:
                imported.append(item)
            else:
                errors.append({"row": raw.get("row", idx), "error": err})
        return {
            "success": len(imported) > 0 or len(errors) == 0,
            "imported_count": len(imported),
            "error_count": len(errors),
            "errors": errors,
        }

    def import_schedules_from_file(
        self,
        filename: str,
        file_bytes: bytes,
        auto_stop_on_end: bool = True,
    ) -> Dict[str, Any]:
        preview = self.preview_schedules_from_file(filename, file_bytes)
        if not preview.get("success"):
            return {
                "success": False,
                "error": preview.get("error", "Không thể đọc file."),
                "imported_count": 0,
                "errors": [],
            }
        valid_items = [r for r in preview["rows"] if r.get("valid")]
        invalid_errors = [{"row": r["row"], "error": r["error"]} for r in preview["rows"] if not r.get("valid")]
        res = self.bulk_add_schedules(valid_items, auto_stop_on_end=auto_stop_on_end)
        res["errors"] = invalid_errors + res.get("errors", [])
        res["error_count"] = len(res["errors"])
        return res

    def delete_schedule(self, schedule_id: str) -> bool:
        with self._lock:
            before = len(self._schedules)
            self._schedules = [s for s in self._schedules if s.get("id") != schedule_id]
            if len(self._schedules) < before:
                self._applied_windows = {w for w in self._applied_windows if w[1] != schedule_id}
                self._ended_windows = {w for w in self._ended_windows if w[1] != schedule_id}
                self._save_to_disk()
                return True
        return False

    @staticmethod
    def _is_schedule_active_at(schedule: Dict[str, Any], now: datetime) -> Tuple[bool, Optional[str]]:
        if not schedule.get("enabled", True):
            return False, None
        start_min = _parse_hhmm(schedule.get("start_time", ""))
        end_min = _parse_hhmm(schedule.get("end_time", ""))
        if start_min is None or end_min is None:
            return False, None

        now_min = now.hour * 60 + now.minute
        today_str = now.strftime("%Y-%m-%d")
        yesterday_str = (now.date() - timedelta(days=1)).strftime("%Y-%m-%d")
        dates = set(schedule.get("dates", []))

        if start_min < end_min:
            if today_str in dates and start_min <= now_min < end_min:
                return True, f"{today_str}@{schedule['start_time']}"
        else:
            # Overnight schedule
            if today_str in dates and now_min >= start_min:
                return True, f"{today_str}@{schedule['start_time']}"
            if yesterday_str in dates and now_min < end_min:
                return True, f"{yesterday_str}@{schedule['start_time']}"
        return False, None

    def start(
        self,
        processors: Dict[str, Any],
        apply_product_fn: Callable[[str, str], Tuple[bool, str, int]],
        socketio: Any = None,
        poll_interval: float = 5.0,
    ) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()

        def _loop():
            logger.info("MachineScheduler background worker started.")
            while not self._stop_event.is_set():
                try:
                    self._tick(processors, apply_product_fn, socketio)
                except Exception as e:
                    logger.error(f"MachineScheduler tick error: {e}")
                self._stop_event.wait(poll_interval)

        self._thread = threading.Thread(target=_loop, name="MachineScheduler", daemon=True)
        self._thread.start()

    def _tick(
        self,
        processors: Dict[str, Any],
        apply_product_fn: Callable[[str, str], Tuple[bool, str, int]],
        socketio: Any,
    ) -> None:
        now = datetime.now()
        with self._lock:
            schedules_snapshot = [dict(s) for s in self._schedules]

        active_by_cam: Dict[str, Tuple[Dict[str, Any], str]] = {}
        for sched in schedules_snapshot:
            is_active, win_key = self._is_schedule_active_at(sched, now)
            if is_active and win_key:
                active_by_cam[sched["camera_id"]] = (sched, win_key)

        # 1. Activate scheduled windows (only once per window to allow manual override!)
        for cam_id, (sched, win_key) in active_by_cam.items():
            proc = processors.get(cam_id)
            if proc is None:
                continue
            token = (cam_id, sched["id"], win_key)
            if token in self._applied_windows:
                continue

            self._applied_windows.add(token)
            target_product = sched["product_id"]
            current_product = getattr(getattr(proc, "engine", None), "product_id", None)

            if current_product != target_product:
                ok, msg, total_prods = apply_product_fn(cam_id, target_product)
                logger.info(f"[Scheduler] {cam_id}: Switched product {current_product} -> {target_product} (ok={ok}, {msg})")
                if ok and socketio:
                    socketio.emit("product_switched", {
                        "camera_id": cam_id,
                        "product_id": target_product,
                        "total_products": total_prods,
                        "by_schedule": True,
                    })

            if not getattr(proc, "monitoring_enabled", False):
                proc.set_monitoring(True)
                logger.info(f"[Scheduler] {cam_id}: Auto-enabled monitoring for schedule {sched['id']}")
                if socketio:
                    socketio.emit("monitoring_status_changed", {
                        "camera_id": cam_id,
                        "monitoring_enabled": True,
                        "by_schedule": True,
                    })

        # 2. Auto-stop when an applied window ends (if no other schedule is active for that camera)
        for token in list(self._applied_windows):
            cam_id, sched_id, win_key = token
            if cam_id in active_by_cam:
                continue
            if token in self._ended_windows:
                continue
            sched = next((s for s in schedules_snapshot if s.get("id") == sched_id), None)
            if not sched:
                self._ended_windows.add(token)
                continue
            self._ended_windows.add(token)
            if sched.get("auto_stop_on_end", True):
                proc = processors.get(cam_id)
                if proc is not None and getattr(proc, "monitoring_enabled", False):
                    proc.set_monitoring(False)
                    logger.info(f"[Scheduler] {cam_id}: Auto-disabled monitoring after schedule {sched_id} ended.")
                    if socketio:
                        socketio.emit("monitoring_status_changed", {
                            "camera_id": cam_id,
                            "monitoring_enabled": False,
                            "by_schedule": True,
                        })


        # 3. Auto-delete schedules that have completely finished
        self._prune_expired(now)


machine_scheduler = MachineScheduler()
