# Docker: tra cứu nhanh

Chạy lệnh tại thư mục dự án trên máy cần thao tác:

```bash
cd /home/admin/AI_Monitoring_Hub
```

Dùng đường dẫn khác nếu dự án trên máy nằm ở nơi khác. **Dừng, restart hoặc tạo lại container sẽ làm gián đoạn hệ thống.**

## Kiểm tra nhanh

```bash
docker compose ps                                  # Trạng thái
docker compose logs --tail=100 ai-monitoring       # 100 dòng log cuối
docker compose logs -f --tail=100 ai-monitoring    # Xem log liên tục; Ctrl+C để thoát
```

## Cần làm gì thì chọn lệnh đó

| Tình huống | Lệnh |
| --- | --- |
| Khởi động hệ thống | `docker compose up -d` |
| Dừng tạm | `docker compose stop` |
| Chạy lại sau khi dừng | `docker compose start` |
| Khởi động lại | `docker compose restart ai-monitoring` |
| Dừng và gỡ container | `docker compose down` |
| Sửa code được gắn từ máy hoặc `config/config.yaml` | `docker compose restart ai-monitoring` |
| Sửa `.env` | `docker compose up -d --force-recreate ai-monitoring` |
| Sửa `docker-compose.yml` | `docker compose up -d ai-monitoring` |
| Sửa `requirements.txt`, `Dockerfile` hoặc code nằm trong image | `docker compose up -d --build ai-monitoring` |

Code được gắn từ máy gồm `app/`, `projects/`, `shared/` và `main.py`. Build cần image nền `local-base:latest` có sẵn trên máy. Không thêm `-v` vào lệnh `down` khi chưa kiểm tra dữ liệu.

Sau khi cập nhật, chạy `docker compose ps`, xem log và kiểm tra dashboard/camera. Dashboard thường ở `http://localhost:5001/sop`; cổng thực tế phụ thuộc `APP_PORT`.

## Gặp lỗi thì kiểm tra

| Vấn đề | Kiểm tra đầu tiên |
| --- | --- |
| Container không chạy | `docker compose ps` rồi xem log ở trên. |
| Camera mất hình | Xem log, kiểm tra cấu hình và mạng tới camera. |
| Báo lỗi quyền ghi | Xem đường dẫn trong log và kiểm tra quyền thư mục đó; không đổi quyền hàng loạt. |
| Máy chậm | `docker stats --no-stream ai_monitoring_hub` |
| Ổ đĩa đầy | `df -h` và `docker system df`; kiểm tra trước khi xóa. |

`ai-monitoring` là tên dịch vụ Compose; `ai_monitoring_hub` là tên container. Không chia sẻ log có mật khẩu hoặc khóa truy cập.
