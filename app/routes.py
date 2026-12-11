import cv2
import os
import time
import base64
import threading
from datetime import datetime
import json
import psutil
import logging
from flask import render_template, Response, jsonify, request, send_from_directory

logger = logging.getLogger(__name__)
from app import app, socketio, processors, emit_step_update
from shared.services.config_loader import ConfigLoader
from shared.services.disk_monitor import DiskMonitor
from shared.services.machine_scheduler import machine_scheduler, get_all_cameras_from_config
from shared.db.db import db
from shared.db.queries import EventQueries, CameraQueries, DefinitionQueries

#xin chao
@app.route('/')
def index():
    """Trang chủ AI Monitoring Hub (Tổng hợp các dự án)."""
    return render_template('portal.html')


@app.route('/sop')
def sop_dashboard():
    """Trang lưới camera cho dự án SOP Monitoring."""
    return render_template('index.html')


@app.route('/station/<camera_id>')
def station(camera_id):
    """Trang chi tiết từng trạm camera."""
    return render_template('station.html', camera_id=camera_id)


@app.route('/history')
def history():
    """Trang lịch sử vi phạm."""
    return render_template('history.html')


@app.route('/stats')
def stats():
    """Trang thống kê quy trình."""
    return render_template('stats.html')


@app.route('/settings')
def settings():
    """Trang cài đặt và đặt lịch chạy tự động cho từng máy."""
    return render_template('settings.html')


def gen_frames(camera_id: str):
    """Máy phát luồng MJPEG cho trình duyệt — Tối ưu CPU."""
    last_loop_count = -1
    cached_bytes = None
    last_emitted_at = 0.0

    while True:
        # Nếu là camera ngoại vi tự push frame lên Hub (Aggregator mode)
        from app import external_frames
        if camera_id in external_frames:
            data = external_frames.get(camera_id, {})
            frame_bytes = data.get("frame") if isinstance(data, dict) else data
            if frame_bytes:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
            time.sleep(0.06)  # Giới hạn khoảng 15 FPS
            continue

        # Local AI mode - đọc từ FrameProcessor
        # Khóa nhẹ để tránh race condition khi đọc _loop_count và frame từ thread xử lý
        if camera_id in processors:
            proc = processors[camera_id]
            try:
                # Đọc loop_count + frame "trong cùng 1 nhịp" với lock nhẹ của processor
                frame = None
                with proc.frame_lock:
                    loop_count = proc._loop_count
                    if loop_count != last_loop_count:
                        frame = proc.current_processed_frame  # đã là bản copy an toàn vì được set tham chiếu
                        last_loop_count = loop_count

                if frame is not None:
                    # JPEG quality 75 (mượt hơn 60 nhưng vẫn nhẹ) + nâng FPS gửi
                    ok, buffer = cv2.imencode(
                        '.jpg', frame,
                        [int(cv2.IMWRITE_JPEG_QUALITY), 75]
                    )
                    if ok:
                        cached_bytes = buffer.tobytes()
            except AttributeError:
                # Fallback nếu processor chưa được thêm frame_lock (backward compat)
                loop_count = proc._loop_count
                if loop_count != last_loop_count:
                    frame = proc.get_latest_frame()
                    if frame is not None:
                        try:
                            ok, buffer = cv2.imencode(
                                '.jpg', frame,
                                [int(cv2.IMWRITE_JPEG_QUALITY), 75]
                            )
                            if ok:
                                cached_bytes = buffer.tobytes()
                                last_loop_count = loop_count
                        except Exception:
                            pass

            if cached_bytes:
                yield (b'--frame\r\n'
                       b'Content-Type: image/jpeg\r\n\r\n' + cached_bytes + b'\r\n')
                last_emitted_at = time.time()
        else:
            # Không có processor → in placeholder đen để báo cho client biết
            # (Tránh trình duyệt treo khi không có dữ liệu)
            pass

        # ~15 FPS nhưng nhanh hơn trước đây để giảm delay cảm nhận được
        time.sleep(0.06)


@app.route('/video_feed/<camera_id>')
def video_feed(camera_id):
    """Endpoint cho livestream."""
    return Response(
        gen_frames(camera_id),
        mimetype='multipart/x-mixed-replace; boundary=frame',
        headers={
            'Cache-Control': 'no-cache, no-store, must-revalidate',
            'Pragma': 'no-cache',
            'Expires': '0',
            'X-Accel-Buffering': 'no',  # tắt buffering nếu chạy sau nginx
            'Connection': 'keep-alive',
        }
    )


# --- LIVE GRID (XEM TẤT CẢ CAMERA) SOCKET.IO STREAMING ---
_live_grid_lock = threading.Lock()
_live_grid_viewers = {}  # {sid: set(camera_ids) | None}
_live_grid_thread_started = False


def _encode_grid_frame_b64(camera_id: str):
    """Lấy frame mới nhất của camera, resize nhẹ (max width 480) và encode JPEG base64 cho Live Grid."""
    from app import external_frames

    # 1. Aggregator mode (external push_frame)
    ext = external_frames.get(camera_id)
    if ext:
        frame_bytes = ext.get("frame") if isinstance(ext, dict) else ext
        if frame_bytes:
            return base64.b64encode(frame_bytes).decode('ascii')

    # 2. Local AI mode (FrameProcessor)
    proc = processors.get(camera_id)
    if proc is None:
        return None

    frame = None
    try:
        with proc.frame_lock:
            frame = proc.current_processed_frame
    except AttributeError:
        frame = proc.get_latest_frame()

    if frame is None:
        return None

    try:
        h, w = frame.shape[:2]
        if w > 480:
            new_h = max(1, int(h * (480.0 / w)))
            small = cv2.resize(frame, (480, new_h), interpolation=cv2.INTER_AREA)
        else:
            small = frame
        ok, buf = cv2.imencode('.jpg', small, [int(cv2.IMWRITE_JPEG_QUALITY), 60])
        if ok:
            return base64.b64encode(buf.tobytes()).decode('ascii')
    except Exception:
        pass
    return None


def _live_grid_broadcast_loop():
    """Luồng nền phát khung hình Live Grid (~5 FPS) chỉ khi có client đang mở chế độ Xem tất cả."""
    from app import external_frames

    while True:
        with _live_grid_lock:
            viewers_snapshot = {sid: (set(cams) if cams is not None else None) for sid, cams in _live_grid_viewers.items()}

        if not viewers_snapshot:
            time.sleep(0.5)
            continue

        all_available = set(processors.keys()) | set(external_frames.keys())
        needed_cams = set()
        for cams in viewers_snapshot.values():
            if cams is None:
                needed_cams.update(all_available)
            else:
                needed_cams.update(cams & all_available)

        encoded_cache = {}
        for cam_id in needed_cams:
            b64 = _encode_grid_frame_b64(cam_id)
            if b64:
                encoded_cache[cam_id] = b64

        if encoded_cache:
            for sid, cams in viewers_snapshot.items():
                target_cams = encoded_cache.keys() if cams is None else (cams & encoded_cache.keys())
                for cam_id in target_cams:
                    try:
                        socketio.emit('live_grid_frame', {
                            'camera_id': cam_id,
                            'image': encoded_cache[cam_id]
                        }, to=sid)
                    except Exception:
                        pass

        time.sleep(0.2)  # ~5 FPS cho lưới nhiều camera


def _ensure_live_grid_broadcaster():
    global _live_grid_thread_started
    with _live_grid_lock:
        if not _live_grid_thread_started:
            _live_grid_thread_started = True
            t = threading.Thread(target=_live_grid_broadcast_loop, daemon=True)
            t.start()


@socketio.on('view_all_cameras')
def handle_view_all_cameras(data):
    """Đăng ký hoặc hủy nhận khung hình Live Grid (Xem tất cả camera)."""
    sid = request.sid
    enabled = bool((data or {}).get('enabled', False))
    camera_ids = (data or {}).get('camera_ids')

    if enabled:
        _ensure_live_grid_broadcaster()
        with _live_grid_lock:
            if isinstance(camera_ids, list) and len(camera_ids) > 0:
                _live_grid_viewers[sid] = set(str(c) for c in camera_ids)
            else:
                _live_grid_viewers[sid] = None
    else:
        with _live_grid_lock:
            _live_grid_viewers.pop(sid, None)


@socketio.on('disconnect')
def handle_live_grid_disconnect():
    """Dọn dẹp viewer khi client ngắt kết nối."""
    sid = request.sid
    with _live_grid_lock:
        _live_grid_viewers.pop(sid, None)


@app.route('/api/station/<camera_id>/push_frame', methods=['POST'])
def push_frame(camera_id):
    """
    API endpoint để các Edge server đẩy frame đã vẽ và trạng thái FSM lên Hub.
    Yêu cầu X-API-Key header để xác thực.
    """
    import time
    from app import external_frames

    # 1. Validate API Key
    api_key = request.headers.get('X-API-Key')
    expected_key = os.getenv("HUB_API_KEY", "change-me-in-production")
    if api_key != expected_key:
        logger.warning(f"Unauthorized push_frame attempt from camera {camera_id}")
        return jsonify({"success": False, "error": "Unauthorized"}), 401

    # 2. Validate camera_id exists in config
    config = ConfigLoader.load_config()
    cameras = {c["id"] for c in config.get("cameras", [])}
    if camera_id not in cameras:
        logger.warning(f"Push frame from unregistered camera: {camera_id}")
        return jsonify({"success": False, "error": "Camera not registered"}), 403

    # 3. Validate image data
    if 'image' not in request.files:
        return jsonify({"success": False, "error": "No image file provided"}), 400

    file = request.files['image']
    img_bytes = file.read()

    # 4. Lưu vào cache với timestamp
    external_frames[camera_id] = {
        "frame": img_bytes,
        "timestamp": time.time()
    }

    # 5. Nhận trạng thái FSM và phát qua WebSocket
    status_json = request.form.get('status')
    hands_json = request.form.get('hands')

    if status_json:
        try:
            status_data = json.loads(status_json)
            hands_data = json.loads(hands_json) if hands_json else []
            emit_step_update(camera_id, status_data, hands_data)
        except Exception as e:
            logger.error(f"Error parsing external FSM status: {e}")

    return jsonify({"success": True})


@app.route('/api/shared/templates/<path:template_name>')
def get_shared_template(template_name):
    """API cho phép các server con lấy nội dung file giao diện chuẩn."""
    # Chỉ cho phép lấy các template an toàn
    allowed_templates = ['base.html', 'partials/sidebar.html', 'partials/header.html', 'partials/modals.html']
    
    if template_name not in allowed_templates:
        return jsonify({"error": "Template not found or not allowed"}), 404
        
    try:
        # Sử dụng đường dẫn tuyệt đối để tránh lỗi Errno 2 khi chạy từ thư mục khác
        template_path = os.path.join(app.root_path, app.template_folder, template_name)
        with open(template_path, 'r', encoding='utf-8') as f:
            content = f.read()
        return Response(content, mimetype='text/html')
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/shared/manifest')
def get_ui_manifest():
    """API trả về thông tin phiên bản giao diện hiện tại."""
    try:
        manifest_path = os.path.join(app.root_path, app.static_folder, 'ui_manifest.json')
        if os.path.exists(manifest_path):
            with open(manifest_path, 'r', encoding='utf-8') as f:
                import json
                return jsonify(json.load(f))
        return jsonify({"error": "Manifest not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/cameras')
def get_cameras():
    config = ConfigLoader.load_config()
    today_str = time.strftime('%Y-%m-%d')
    cameras = []
    for camera in config.get("cameras", []):
        item = dict(camera)
        processor = processors.get(camera.get("id"))
        item['monitoring_enabled'] = processor.monitoring_enabled if processor else None
        
        # Lấy thông tin mã sản phẩm đang chạy và sản lượng trong ngày
        active_product = None
        total_products = 0
        if processor and getattr(processor, 'engine', None):
            active_product = getattr(processor.engine, 'product_id', None)
            total_products = getattr(processor.engine, 'total_products', 0)
            if active_product:
                item['engine_id'] = active_product
                item['active_product'] = active_product
        else:
            active_product = camera.get("engine_id")
            try:
                summary = EventQueries.get_daily_summary(today_str, camera_id=camera.get("id"), product_id=active_product)
                total_products = int(summary.get("total_products", 0))
            except Exception:
                total_products = 0

        item['current_product'] = active_product or camera.get("engine_id")
        item['total_products'] = total_products
        cameras.append(item)
    return jsonify(cameras)


@app.route('/api/station/<camera_id>/monitoring', methods=['POST'])
def set_station_monitoring(camera_id):
    processor = processors.get(camera_id)
    if processor is None:
        return jsonify({"success": False, "error": "Máy chưa kết nối hoặc không hỗ trợ điều khiển giám sát từ đây"}), 404
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get('enabled'), bool):
        return jsonify({"success": False, "error": "Trạng thái giám sát không hợp lệ"}), 400
    processor.set_monitoring(data['enabled'])
    socketio.emit('monitoring_status_changed', {
        'camera_id': camera_id,
        'monitoring_enabled': processor.monitoring_enabled
    })
    return jsonify({"success": True, "monitoring_enabled": processor.monitoring_enabled})


@app.route('/api/events')
def get_events():
    limit = request.args.get('limit', 50, type=int)
    page = request.args.get('page', 1, type=int)
    camera_id = request.args.get('camera_id', None)
    product_id = request.args.get('product_id', None)
    date = request.args.get('date', None)
    hour = request.args.get('hour', None)
    event_type = request.args.get('event_type', request.args.get('type', 'violation'))
    
    days_param = request.args.get('days', 15)
    days = int(days_param) if (days_param and str(days_param).isdigit()) else 15
    if date:
        days = None # Nếu người dùng chọn ngày cụ thể, bỏ qua lọc 15 ngày mặc định

    res = EventQueries.get_filtered_events(
        camera_id=camera_id,
        product_id=product_id,
        date=date,
        hour=hour,
        days=days,
        page=page,
        limit=limit,
        event_type=event_type
    )

    # Chuyển datetime và BIGINT thành string để tránh lỗi precision ở Frontend JS
    events = res.get("events", [])
    for ev in events:
        if ev.get("id"):
            ev["id"] = str(ev["id"])
        if ev.get("camera_id"):
            ev["camera_id"] = str(ev["camera_id"])
        if ev.get("station_id"):
            ev["station_id"] = str(ev["station_id"])
        if ev.get("timestamp"):
            ev["timestamp"] = str(ev["timestamp"])

    if request.args.get('format') == 'list':
        return jsonify(events)

    return jsonify(res)


@app.route('/api/station/<camera_id>/products')
def get_station_products(camera_id):
    try:
        config = ConfigLoader.load_config()
        products_cfg = config.get("products", [])

        # Direct machine mapping as fallback
        static_machine_map = {
            "machine_06": ["TNA2269"],
            "machine_07": ["TFF4040", "626287"],
            "machine_08": ["laprap"]
        }

        # If camera_id is "all", empty, or undefined -> return all products
        if not camera_id or camera_id in ["all", "undefined", "null"]:
            return jsonify([{"id": p.get("id"), "name": p.get("name")} for p in products_cfg])

        camera = next((c for c in config.get("cameras", []) if c.get("id") == camera_id), None)
        if not camera:
            camera = next((c for c in get_all_cameras_from_config() if c.get("id") == camera_id), None)
        allowed_ids = None

        if camera and camera.get("allowed_products"):
            allowed_ids = set(camera.get("allowed_products", []))
        elif camera_id in static_machine_map:
            allowed_ids = set(static_machine_map[camera_id])

        if allowed_ids:
            res = [p for p in products_cfg if p.get("id") in allowed_ids]
            return jsonify([{"id": p.get("id"), "name": p.get("name")} for p in res])

        # Fallback to all products if machine is unknown
        return jsonify([{"id": p.get("id"), "name": p.get("name")} for p in products_cfg])
    except Exception as e:
        logger.error(f"Error in get_station_products: {e}")
        return jsonify([])


@app.route('/api/stats/summary')
def get_stat_summary():
    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)
    summary = EventQueries.get_daily_summary(target_date, camera_id=camera_id, product_id=product_id, start_hour=start_hour, end_hour=end_hour)
    return jsonify(summary)


@app.route('/api/stats/trend')
def get_stat_trend():
    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)
    trend = EventQueries.get_weekly_trend(target_date, camera_id=camera_id, product_id=product_id, start_hour=start_hour, end_hour=end_hour)
    return jsonify(trend)


@app.route('/api/stats/distribution')
def get_stat_distribution():
    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)
    dist = EventQueries.get_daily_distribution(target_date, camera_id=camera_id, product_id=product_id, start_hour=start_hour, end_hour=end_hour)
    return jsonify(dist)


@app.route('/api/stats/hourly')
def get_stat_hourly():
    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)
    hourly = EventQueries.get_hourly_stats(target_date, camera_id=camera_id, product_id=product_id, start_hour=start_hour, end_hour=end_hour)
    return jsonify(hourly)


@app.route('/api/stats/violations')
def get_violation_stats():
    """Thống kê vi phạm theo loại (Tổng tất cả)."""
    counts = EventQueries.get_violation_counts()
    return jsonify(counts)


@app.route('/api/machine_stats')
def get_machine_stats():
    """Thống kê xếp hạng số lỗi vi phạm theo từng máy trong ngày (cho Live Grid Sidebar)."""
    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    return jsonify(EventQueries.get_machine_error_stats(target_date))


def format_duration_vn(sec):
    """Quy đổi số giây sang định dạng giờ, phút, giây tiếng Việt."""
    try:
        sec = float(sec or 0)
    except (ValueError, TypeError):
        return str(sec)
    if sec <= 0:
        return "0s"
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(round(sec % 60))
    parts = []
    if h > 0:
        parts.append(f"{h} giờ")
    if m > 0:
        parts.append(f"{m} phút")
    if s > 0 or not parts:
        parts.append(f"{s} giây")
    return " ".join(parts)


@app.route('/api/stats/export_excel')
def export_stats_excel():
    """Xuất file Excel (CSV UTF-8 BOM) cho trang thống kê, bao gồm chỉ số tổng quan và danh sách chi tiết vi phạm / dừng máy."""
    import io
    import csv

    target_date = request.args.get('date', time.strftime('%Y-%m-%d'))
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)

    summary = EventQueries.get_daily_summary(
        target_date=target_date,
        camera_id=camera_id,
        product_id=product_id,
        start_hour=start_hour,
        end_hour=end_hour
    )

    events = EventQueries.get_export_events(
        target_date=target_date,
        camera_id=camera_id,
        product_id=product_id,
        start_hour=start_hour,
        end_hour=end_hour
    )

    output = io.StringIO()
    writer = csv.writer(output)

    # 1. Phần Tổng quan thống kê & Thông tin lọc
    writer.writerow(['BÁO CÁO THỐNG KÊ HIỆU SUẤT & VI PHẠM QUY TRÌNH SOP'])
    writer.writerow(['Ngày thống kê:', target_date])
    if camera_id:
        writer.writerow(['Mã trạm / Camera:', camera_id])
    if product_id:
        writer.writerow(['Mã sản phẩm / SOP:', product_id])
    if start_hour is not None or end_hour is not None:
        h_start = f"{start_hour:02d}:00" if start_hour is not None else "00:00"
        h_end = f"{end_hour:02d}:59" if end_hour is not None else "23:59"
        writer.writerow(['Khung giờ:', f"{h_start} - {h_end}"])

    writer.writerow([])
    writer.writerow(['--- CHỈ SỐ TỔNG QUAN TRONG NGÀY ---'])
    writer.writerow(['Vi phạm trong ngày:', summary.get('total_violations', 0)])
    writer.writerow(['Tỷ lệ tuân thủ:', f"{summary.get('compliance_rate', 100.0)}%"])
    total_comp = summary.get('correct_cycles', summary.get('total_completions', 0))
    total_prod = summary.get('total_products', 0)
    robot_picks = summary.get('robot_pickups', 0)
    writer.writerow(['Số chu kỳ làm đúng:', f"{total_comp} chu kỳ"])
    if robot_picks > 0:
        writer.writerow(['Tổng sản phẩm hoàn thành:', f"{total_prod}/4540"])
        writer.writerow(['Số lần robot lấy sản phẩm:', robot_picks])
    else:
        writer.writerow(['Tổng sản phẩm hoàn thành:', f"{total_prod}/4540"])

    downtime_cnt = summary.get('total_downtime_count', 0)
    downtime_sec = summary.get('total_downtime_sec', 0.0)
    writer.writerow(['Dừng máy trong ngày:', f"{downtime_cnt} lần ({format_duration_vn(downtime_sec)})"])
    writer.writerow([])

    # 2. Tiêu đề bảng chi tiết sự kiện
    writer.writerow(['--- DANH SÁCH CHI TIẾT SỰ KIỆN / VI PHẠM & DỪNG MÁY ---'])
    writer.writerow([
        'STT', 
        'Ngày', 
        'Giờ', 
        'Mã trạm', 
        'Mã sản phẩm / SOP', 
        'Loại sự kiện / Vi phạm', 
        'Chi tiết thao tác / Bước dự kiến', 
        'Thời lượng (giây)',
        'Quy đổi thời gian'
    ])

    cat_map = {
        'timeout': 'Lỗi quá giờ',
        'idle_timeout': 'Lỗi quá giờ chờ',
        'skip_step': 'Lỗi bỏ bước',
        'wrong_sequence': 'Lỗi sai thứ tự',
        'wrong_hand': 'Lỗi sai tay thao tác',
        'wrong_position': 'Lỗi vị trí linh kiện',
        'machine_stop': 'Dừng máy (> 5p)'
    }

    row_index = 1
    for ev in events:
        v_type = ev.get('violation_type', '')
        sop_status = ev.get('sop_status', '')
        if sop_status == 'completed' or v_type == 'success':
            continue

        ts = str(ev.get('timestamp', ''))
        date_str = ts.split(' ')[0] if ' ' in ts else ts
        time_str = ts.split(' ')[1] if ' ' in ts else ''

        status_vn = cat_map.get(v_type, 'Dừng máy (> 5p)' if (v_type == 'machine_stop' or sop_status == 'machine_stop') else 'Sai thao tác')

        dur = ev.get('duration')
        if dur is None or dur == '':
            dur = ev.get('clip_duration')
        
        dur_display = '-'
        time_converted = '-'
        if dur is not None and dur != '':
            try:
                dur_float = float(dur)
                dur_display = int(dur_float) if dur_float.is_integer() else round(dur_float, 1)
                time_converted = format_duration_vn(dur_float)
            except:
                dur_display = str(dur)

        step_info = ev.get('step_detected') if (v_type == 'machine_stop' or sop_status == 'machine_stop') else (ev.get('expected_step') or '-')
        if not step_info or step_info == 'N/A':
            step_info = ev.get('expected_step') or '-'

        writer.writerow([
            row_index,
            date_str,
            time_str,
            ev.get('station_id') or (f"Trạm {ev.get('camera_id')}" if ev.get('camera_id') else '-'),
            ev.get('definition_name') or ev.get('product_id') or '-',
            status_vn,
            step_info,
            dur_display,
            time_converted
        ])
        row_index += 1

    # Mã hóa utf-8-sig để Excel mở trực tiếp không bị lỗi tiếng Việt
    csv_bytes = output.getvalue().encode('utf-8-sig')
    filename = f"Thong_Ke_Hieu_Suat_{target_date}.csv"

    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.route('/api/events/export_downtime_excel')
def export_downtime_excel():
    """Xuất file Excel (CSV UTF-8 BOM) cho lịch sử dừng máy."""
    import io
    import csv

    target_date = request.args.get('date', '')
    camera_id = request.args.get('camera_id')
    product_id = request.args.get('product_id')
    start_hour = request.args.get('start_hour', type=int)
    end_hour = request.args.get('end_hour', type=int)
    days = 15 if not target_date else None

    events = EventQueries.get_export_downtime_events(
        target_date=target_date,
        camera_id=camera_id,
        product_id=product_id,
        start_hour=start_hour,
        end_hour=end_hour,
        days=days
    )

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(['BÁO CÁO LỊCH SỬ DỪNG MÁY'])
    if target_date:
        writer.writerow(['Ngày lọc:', target_date])
    else:
        writer.writerow(['Khoảng thời gian:', '15 ngày gần nhất'])
    if camera_id:
        writer.writerow(['Mã trạm / Máy:', camera_id])
    if product_id:
        writer.writerow(['Mã sản phẩm / SOP:', product_id])
    if start_hour is not None or end_hour is not None:
        h_start = f"{start_hour:02d}:00" if start_hour is not None else "00:00"
        h_end = f"{end_hour:02d}:59" if end_hour is not None else "23:59"
        writer.writerow(['Khung giờ:', f"{h_start} - {h_end}"])

    total_stops = len(events)
    total_dur_sec = sum([float(ev.get('duration') or 0) for ev in events])
    avg_dur_sec = (total_dur_sec / total_stops) if total_stops > 0 else 0.0

    writer.writerow([])
    writer.writerow(['--- TỔNG QUAN DỪNG MÁY ---'])
    writer.writerow(['Tổng số lần dừng:', f"{total_stops} lần"])
    writer.writerow(['Tổng thời gian dừng:', format_duration_vn(total_dur_sec)])
    writer.writerow(['Thời gian dừng trung bình / lần:', format_duration_vn(avg_dur_sec)])
    writer.writerow([])

    writer.writerow([
        'STT',
        'Ngày',
        'Thời điểm bắt đầu dừng',
        'Mã trạm / Máy',
        'Mã sản phẩm / SOP',
        'Nguyên nhân / Vị trí dừng',
        'Thời lượng dừng (giây)',
        'Quy đổi thời gian dừng',
        'Trạng thái'
    ])

    for idx, ev in enumerate(events, start=1):
        ts = str(ev.get('timestamp', ''))
        date_str = ts.split(' ')[0] if ' ' in ts else ts
        time_str = ts.split(' ')[1] if ' ' in ts else ''
        station = ev.get('station_id') or f"Trạm {ev.get('camera_id')}"
        prod_name = ev.get('definition_name') or '-'
        clean_prod = prod_name.replace(' (Auto)', '') if prod_name else '-'
        step_info = ev.get('step_detected') or 'Robot chưa lấy SP (> 5p)'
        dur = float(ev.get('duration') or 0)

        writer.writerow([
            idx,
            date_str,
            time_str,
            station,
            clean_prod,
            step_info,
            int(dur) if dur.is_integer() else round(dur, 1),
            format_duration_vn(dur),
            'Dừng máy'
        ])

    csv_bytes = output.getvalue().encode('utf-8-sig')
    filename = f"Lich_Su_Dung_May_{target_date or '15ngay'}.csv"

    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@app.route('/api/system/health')
def get_health():
    stats = DiskMonitor.get_system_stats()
    return jsonify(stats)


@app.route('/clip/<int:event_id>')
def get_clip_by_id(event_id):
    """Lấy đường dẫn clip từ sop_events và serve file."""
    conn = db.get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT clip_path FROM sop_events WHERE id = %s", (event_id,)
        )
        event = cursor.fetchone()
        
        # Thử nhiều cách để tìm file clip
        if event and event['clip_path']:
            clip_path = event['clip_path']
            filename = os.path.basename(clip_path)
            
            # Tính toán project root tuyệt đối dựa trên vị trí file routes.py hiện tại
            app_dir = os.path.dirname(os.path.abspath(__file__))
            project_root = os.path.dirname(app_dir)
            violations_dir = os.path.join(project_root, "data", "violations")
            
            # 1. Thử path tuyệt đối từ DB
            target_path = ""
            if os.path.exists(clip_path):
                target_path = os.path.abspath(clip_path)
            else:
                # 2. Thử tìm trong thư mục violations mặc định của project root
                full_path = os.path.join(violations_dir, filename)
                if os.path.exists(full_path):
                    target_path = os.path.abspath(full_path)
                else:
                    # 3. Thử tìm trong CWD hiện tại
                    cwd_path = os.path.abspath(os.path.join("data", "violations", filename))
                    if os.path.exists(cwd_path):
                        target_path = cwd_path

            if target_path:
                # Dùng send_file với conditional=True để hỗ trợ Range Requests (tua video)
                from flask import send_file
                return send_file(
                    target_path, 
                    mimetype='video/mp4',
                    as_attachment=False,
                    conditional=True
                )
                
        logger.warning(f"Clip not found for event_id={event_id}")
        return "Clip not found", 404
    finally:
        cursor.close()
        conn.close()


@app.route('/data/violations/<path:filename>')
def serve_violation_file(filename):
    """Serve trực tiếp file từ thư mục violations."""
    return send_from_directory(os.path.abspath("data/violations"), filename)
@app.route('/api/products')
def get_products():
    """Lấy danh sách mã sản phẩm từ config."""
    config = ConfigLoader.load_config()
    return jsonify(config.get("products", []))


def apply_station_product(camera_id: str, product_id: str):
    """Chuyển mã sản phẩm cho 1 máy và đồng bộ DB (dùng chung cho API & Scheduler)."""
    if camera_id not in processors:
        return False, "Camera not found", 0

    config = ConfigLoader.load_config()
    product = next((p for p in config.get("products", []) if p['id'] == product_id), None)
    if not product:
        return False, "Product not found in config", 0

    sop_def = ConfigLoader.load_yaml(product['sop_file'])
    if not sop_def:
        return False, "Failed to load SOP definition", 0

    success = processors[camera_id].switch_engine(product_id, sop_def)
    if not success:
        return False, "Engine failed to switch", 0

    def_name = f"{product['name']} (Auto)"
    def_id = DefinitionQueries.upsert_definition(def_name, total_steps=len(sop_def.get("steps", [])))
    if def_id:
        DefinitionQueries.sync_steps(def_id, sop_def.get("steps", []))
        CameraQueries.update_camera_definition(camera_id, def_id)

    today_str = datetime.now().strftime('%Y-%m-%d')
    prod_summary = EventQueries.get_daily_summary(today_str, camera_id=camera_id, product_id=product_id)
    prod_count = int(prod_summary.get("total_products", 0))
    return True, f"Switched to {product['name']}", prod_count


@app.route('/api/station/<camera_id>/switch_product', methods=['POST'])
def switch_product(camera_id):
    """Chuyển đổi mã sản phẩm cho 1 trạm cụ thể."""
    data = request.get_json(silent=True) or {}
    product_id = data.get('product_id')

    if camera_id not in processors:
        return jsonify({"success": False, "error": "Camera not found"}), 404

    ok, msg, prod_count = apply_station_product(camera_id, product_id)
    if ok:
        return jsonify({
            "success": True,
            "message": msg,
            "product_id": product_id,
            "total_products": prod_count
        })
    status_code = 400 if "config" in msg else 500
    return jsonify({"success": False, "error": msg}), status_code


@app.route('/api/station/<camera_id>/sop')
def get_station_sop(camera_id):
    """Lấy danh sách các bước SOP hiện tại của trạm."""
    # 1. Ưu tiên lấy SOP đang chạy từ FrameProcessor nếu có (đã switch product)
    if camera_id in processors and getattr(processors[camera_id], 'sop_config', None):
        steps = processors[camera_id].sop_config.get("steps", [])
        return jsonify(steps)

    config = ConfigLoader.load_config()
    camera = next((c for c in config.get("cameras", []) if c['id'] == camera_id), None)
    
    if not camera:
        return jsonify({"error": "Camera not found"}), 404
        
    sop_file = camera.get('sop_file')
    if not sop_file:
        return jsonify([])
        
    try:
        # Load trực tiếp từ file YAML để đảm bảo luôn có dữ liệu nạp cho Checklist
        sop_def = ConfigLoader.load_yaml(sop_file)
        steps = sop_def.get("steps", [])
        return jsonify(steps)
    except Exception as e:
        logger.error(f"Failed to load SOP file {sop_file}: {e}")
        return jsonify([])


def _is_stream_ready(camera_id: str) -> bool:
    """Kiểm tra máy đã bắt được luồng camera/video thực tế chưa."""
    from app import external_frames
    if camera_id in external_frames:
        return True
    proc = processors.get(camera_id)
    if not proc:
        return False
    if getattr(proc, "current_raw_frame", None) is not None:
        return True
    if getattr(proc, "current_processed_frame", None) is not None:
        return True
    if hasattr(proc, "get_latest_frame") and proc.get_latest_frame() is not None:
        return True
    return False


def _hot_reload_engine_zones(proc, zones_dict: dict) -> None:
    """Cập nhật nóng zones và sorted_zones cho engine đang chạy một cách an toàn thread."""
    import cv2
    import numpy as np
    if not proc or not getattr(proc, "engine", None):
        return
    clean_valid = {
        k: v for k, v in zones_dict.items()
        if isinstance(v, list) and len(v) >= 3
    }
    lock = getattr(proc, "_monitoring_lock", None)
    if lock:
        lock.acquire()
    try:
        engine = proc.engine
        engine.zones = dict(clean_valid)
        if hasattr(engine, "sorted_zones"):
            sorted_z = []
            for name, pts in engine.zones.items():
                poly = np.array(pts, np.float32)
                area = cv2.contourArea(poly)
                sorted_z.append({"name": name, "pts": pts, "area": area})
            sorted_z.sort(key=lambda x: x["area"])
            engine.sorted_zones = sorted_z
        if hasattr(proc, "sop_config") and isinstance(proc.sop_config, dict):
            proc.sop_config["zones"] = dict(engine.zones)
    finally:
        if lock:
            lock.release()


@app.route('/api/station/<camera_id>/snapshot', methods=['GET'])
def get_station_snapshot(camera_id):
    """Lấy 1 ảnh tĩnh gốc (chưa vẽ vùng) từ luồng camera hoặc video."""
    import cv2
    from flask import Response
    from app import external_frames

    frame = None
    if camera_id in external_frames:
        frame = external_frames[camera_id].get("frame")
    else:
        proc = processors.get(camera_id)
        if proc:
            frame = getattr(proc, "current_raw_frame", None)
            if frame is None and hasattr(proc, "stream") and proc.stream:
                frame = proc.stream.get_frame()
            if frame is None and hasattr(proc, "get_latest_frame"):
                frame = proc.get_latest_frame()

    if frame is None:
        return jsonify({"error": "Chưa có frame từ camera hoặc video"}), 404

    ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 92])
    if not ok:
        return jsonify({"error": "Lỗi mã hóa ảnh"}), 500

    return Response(
        buf.tobytes(),
        mimetype='image/jpeg',
        headers={'Cache-Control': 'no-store, no-cache, must-revalidate, max-age=0'}
    )


@app.route('/api/station/<camera_id>/zones', methods=['GET'])
def get_station_zones(camera_id):
    """Lấy danh sách vùng động từ config/steps + ưu tiên ghi đè từ DB (mã cụ thể > ALL)."""
    from shared.db.queries import CameraZoneQueries
    from projects.sop_monitoring.core.engines.loader import EngineLoader
    import os

    proc = processors.get(camera_id)
    stream_ready = _is_stream_ready(camera_id)
    product_id = request.args.get("product_id") or (getattr(proc.engine, "product_id", None) if proc and getattr(proc, "engine", None) else None)

    sop_config = getattr(proc, "sop_config", None) if proc else None
    if not sop_config:
        config = ConfigLoader.load_config()
        camera = next((c for c in config.get("cameras", []) if c['id'] == camera_id), None)
        if camera and camera.get("sop_file") and os.path.exists(camera["sop_file"]):
            try:
                sop_def = ConfigLoader.load_yaml(camera["sop_file"])
                sop_config = EngineLoader.resolve_zones_for_camera(sop_def, camera_id, product_id=product_id)
            except Exception as e:
                logger.warning(f"Could not resolve YAML zones for {camera_id}: {e}")

    sop_config = sop_config or {}
    current_zones = dict(sop_config.get("zones") or {})
    if proc and getattr(proc, "engine", None) and getattr(proc.engine, "zones", None):
        current_zones.update(proc.engine.zones)

    zone_names = list(current_zones.keys())
    for step in sop_config.get("steps", []):
        for key in ("required_zone", "source_zone", "target_zone"):
            z = step.get(key)
            if z and z not in zone_names:
                zone_names.append(z)

    db_zones = CameraZoneQueries.get_zones(camera_id, product_id=product_id)
    if db_zones:
        current_zones.update(db_zones)
        for z in db_zones.keys():
            if z not in zone_names:
                zone_names.append(z)

    return jsonify({
        "camera_id": camera_id,
        "product_id": product_id or "ALL",
        "stream_ready": stream_ready,
        "zone_names": zone_names,
        "zones": current_zones,
        "db_zones": db_zones
    })


@app.route('/api/station/<camera_id>/zones', methods=['POST'])
def save_station_zones(camera_id):
    """Lưu các vùng đã vẽ vào DB theo (camera_id, product_id) và hot-reload vào Engine."""
    from shared.db.queries import CameraZoneQueries

    if not _is_stream_ready(camera_id):
        return jsonify({"error": "Chưa bắt được luồng camera hoặc video, không thể lưu vùng!"}), 400

    data = request.get_json(silent=True) or {}
    zones = data.get("zones", {})
    product_id = str(data.get("product_id") or "ALL").strip()
    if not isinstance(zones, dict) or not zones:
        return jsonify({"error": "Dữ liệu vùng không hợp lệ"}), 400

    clean_zones = {}
    for z_name, pts in zones.items():
        if isinstance(pts, list) and len(pts) >= 3:
            clean_zones[str(z_name).strip()] = [
                [round(float(p[0]), 4), round(float(p[1]), 4)] for p in pts
            ]

    if not clean_zones:
        return jsonify({"error": "Mỗi vùng cần ít nhất 3 điểm"}), 400

    ok = CameraZoneQueries.save_zones(camera_id, clean_zones, product_id=product_id)
    if not ok:
        return jsonify({"error": "Lỗi lưu vùng vào Database"}), 500

    proc = processors.get(camera_id)
    if proc and getattr(proc, "engine", None):
        merged = dict(getattr(proc.engine, "zones", {}) or {})
        merged.update(clean_zones)
        _hot_reload_engine_zones(proc, merged)

    return jsonify({"status": "ok", "product_id": product_id, "saved_zones": list(clean_zones.keys())})


@app.route('/api/station/<camera_id>/zones/<zone_name>', methods=['DELETE'])
def delete_station_zone(camera_id, zone_name):
    """Xóa một vùng khỏi DB và khôi phục tọa độ mặc định từ YAML cho Engine."""
    from shared.db.queries import CameraZoneQueries
    from projects.sop_monitoring.core.engines.loader import EngineLoader
    import os

    product_id = str(request.args.get("product_id") or "ALL").strip()
    ok = CameraZoneQueries.delete_zone(camera_id, zone_name, product_id=product_id)
    if not ok:
        return jsonify({"error": "Không thể xóa vùng"}), 500

    proc = processors.get(camera_id)
    if proc and getattr(proc, "engine", None):
        cur_pid = getattr(proc.engine, "product_id", None)
        config = ConfigLoader.load_config()
        camera = next((c for c in config.get("cameras", []) if c['id'] == camera_id), None)
        if camera and camera.get("sop_file") and os.path.exists(camera["sop_file"]):
            sop_def = ConfigLoader.load_yaml(camera["sop_file"])
            resolved = EngineLoader.resolve_zones_for_camera(sop_def, camera_id, product_id=cur_pid)
            _hot_reload_engine_zones(proc, resolved.get("zones", {}))

    return jsonify({"status": "ok", "deleted": zone_name, "product_id": product_id})


# --- API ĐẶT LỊCH CHẠY TỰ ĐỘNG CHO TỪNG MÁY ---

@app.route('/api/schedules/cameras', methods=['GET'])
def list_schedule_cameras():
    return jsonify(get_all_cameras_from_config())


@app.route('/api/schedules', methods=['GET'])
def list_schedules():
    camera_id = request.args.get('camera_id')
    return jsonify(machine_scheduler.list_schedules(camera_id=camera_id))


@app.route('/api/schedules', methods=['POST'])
def create_schedule():
    data = request.get_json(silent=True) or {}
    ok, err, item = machine_scheduler.add_schedule(data)
    if not ok:
        status_code = 409 if "Trùng khung giờ" in err else 400
        return jsonify({"success": False, "error": err}), status_code
    return jsonify({"success": True, "schedule": item}), 201


@app.route('/api/schedules/<schedule_id>', methods=['PUT'])
def update_schedule(schedule_id):
    data = request.get_json(silent=True) or {}
    ok, err, item = machine_scheduler.update_schedule(schedule_id, data)
    if not ok:
        if "Không tìm thấy" in err:
            return jsonify({"success": False, "error": err}), 404
        status_code = 409 if "Trùng khung giờ" in err else 400
        return jsonify({"success": False, "error": err}), status_code
    return jsonify({"success": True, "schedule": item})


@app.route('/api/schedules/<schedule_id>', methods=['DELETE'])
def delete_schedule(schedule_id):
    deleted = machine_scheduler.delete_schedule(schedule_id)
    if not deleted:
        return jsonify({"success": False, "error": "Không tìm thấy lịch"}), 404
    return jsonify({"success": True})


@app.route('/api/schedules/preview', methods=['POST'])
def preview_schedules_excel():
    if 'file' not in request.files:
        return jsonify({"success": False, "error": "Vui lòng chọn file Excel (.xlsx) hoặc CSV."}), 400
    f = request.files['file']
    if not f or not f.filename:
        return jsonify({"success": False, "error": "Tên file không hợp lệ."}), 400
    result = machine_scheduler.preview_schedules_from_file(f.filename, f.read())
    status_code = 200 if result.get("success") else 400
    return jsonify(result), status_code


@app.route('/api/schedules/import', methods=['POST'])
def import_schedules_excel():
    if request.is_json:
        data = request.get_json(silent=True) or {}
        items = data.get("items") or []
        auto_stop = bool(data.get("auto_stop_on_end", True))
        if not items:
            return jsonify({"success": False, "error": "Không có dòng hợp lệ nào để lưu."}), 400
        result = machine_scheduler.bulk_add_schedules(items, auto_stop_on_end=auto_stop)
        return jsonify(result), 200 if result.get("success") else 400

    if 'file' not in request.files:
        return jsonify({"success": False, "error": "Vui lòng chọn file Excel (.xlsx) hoặc CSV."}), 400
    f = request.files['file']
    if not f or not f.filename:
        return jsonify({"success": False, "error": "Tên file không hợp lệ."}), 400
    auto_stop = str(request.form.get('auto_stop_on_end', 'true')).lower() != 'false'
    result = machine_scheduler.import_schedules_from_file(
        f.filename,
        f.read(),
        auto_stop_on_end=auto_stop,
    )
    status_code = 200 if result.get("success") else 400
    return jsonify(result), status_code


@app.route('/api/schedules/template', methods=['GET'])
def download_schedule_template():
    template_path = os.path.join(os.getcwd(), "docs", "file", "mau_lich_chay_may.xlsx")
    if os.path.exists(template_path):
        return send_from_directory(
            os.path.dirname(template_path),
            os.path.basename(template_path),
            as_attachment=True,
            download_name="mau_lich_chay_may.xlsx"
        )
    return jsonify({"success": False, "error": "Không tìm thấy file mẫu."}), 404
