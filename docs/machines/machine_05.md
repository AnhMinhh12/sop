# Machine 05 — Máy 5

Hồ sơ quản lý và cấu hình trạm Máy 5.

---

## Thông tin chung

| Mục | Giá trị |
|---|---|
| **Mã máy** | `machine_05` |
| **Tên máy** | Máy 5 |
| **Vị trí** | Xưởng sản xuất HTMP |
| **IP camera (LAN)** | `192.168.103.22` |
| **RTSP URL (Sub-stream - 640x480)** | `rtsp://admin:Htmp%402019@192.168.103.22:554/Streaming/Channels/102` |
| **RTSP URL (Main-stream - Full HD)** | `rtsp://admin:Htmp%402019@192.168.103.22:554/Streaming/Channels/101` |
| **Trạng thái** | 🔧 Khảo sát / Setup |

---

## Sản phẩm & SOP

- **Mã sản phẩm**: *(Đang cập nhật)*
- **File SOP**: *(Chưa tạo)*
- **File Engine**: *(Chưa tạo)*
- **AI Model**: *(Chưa gán)*

---

## Cấu hình trong `config/config.yaml`

```yaml
- id: "machine_05"
  name: "Máy 5"
  illustration: "/static/illustration/may_5.png"
  rtsp_url: "rtsp://admin:Htmp%402019@192.168.103.22:554/Streaming/Channels/102"
  sop_file: ""
  engine_id: ""
  allowed_products: []
  yolo_model: ""
  resolution: [640, 480]
  fps_cap: 15
  conf_threshold: 0.35
```

---

## Các bước triển khai tiếp theo
1. **Quay video mẫu khảo sát (10–15 phút):**
   ```bash
   python scripts/record_rtsp.py --url "rtsp://admin:Htmp%402019@192.168.103.22:554/Streaming/Channels/101" --name "may_05_khao_sat" --duration 15min
   ```
2. **Xác định quy trình thao tác chuẩn (SOP):**
   - Viết file cấu hình `projects/sop_monitoring/config/<ma_sp>.yaml`.
3. **Hiệu chỉnh vùng làm việc (ROI/Zones):**
   - Chạy `python scripts/roi_draw.py` lấy tọa độ đa giác chuẩn hóa.
4. **Gán hoặc huấn luyện mô hình YOLO:**
   - Huấn luyện mô hình ONNX và đặt tại `shared/models/yolo/<ma_sp>.onnx`.
