# HƯỚNG DẪN GIT THỰC CHIẾN (DÀNH CHO 2 NGƯỜI LÀM CHUNG)

> **Kho công ty:** `https://github.com/htmp-it/sop.git` (remote: `company`)  
> **Quy tắc vàng:**  
> - **`main`**: Nhánh chính của dự án. Không bao giờ gõ code trực tiếp trên `main`.  
> - **`minh`**: Nhánh riêng của bạn để làm việc.  
> - **`nam`** (hoặc tên đồng nghiệp): Nhánh riêng của đồng nghiệp.  
> - Luôn làm việc trên nhánh **`minh`** $\rightarrow$ Đẩy lên GitHub $\rightarrow$ Tạo **Pull Request (PR)** để gộp vào **`main`**.

---

## 📌 CÁC TÌNH HUỐNG HÀNG NGÀY (CHỌN CASE CẦN DÙNG)

---

### CASE 1: Bắt đầu làm việc / Lấy code mới nhất của đồng nghiệp về máy

> **Khi nào dùng:** Đầu ngày làm việc, hoặc khi đồng nghiệp vừa báo *"Tao vừa merge tính năng mới vào main rồi, mày kéo về đi"*.

```bash
# 1. Chuyển sang nhánh của mình
git switch minh

# 2. Lấy thông tin mới nhất từ GitHub công ty
git fetch company

# 3. Gộp code mới từ main vào nhánh minh của mình
git merge company/main --no-edit
```
*(Nếu màn hình báo `Already up to date.` nghĩa là code của bạn đã là mới nhất rồi).*

---

### CASE 2: Bạn vừa sửa code xong $\rightarrow$ Đưa lên GitHub và gộp vào `main`

> **Khi nào dùng:** Bạn vừa thêm mã hàng mới, sửa lỗi cam, vẽ lại vùng xong và muốn đưa code lên cho cả team dùng.

#### Cách 1: Bằng dòng lệnh CLI (Nhanh nhất - 10 giây)
```bash
# Bước 1: Lưu các file bạn đã sửa và đẩy lên nhánh minh
git add .
git commit -m "Mô tả việc bạn vừa làm (vd: fix cam 7, them ma hang moi)"
git push company minh

# Bước 2: Tạo PR và gộp luôn vào main
gh pr create --repo htmp-it/sop --base main --head minh --title "Mô tả ngắn" --body "Mô tả chi tiết"
gh pr merge --repo htmp-it/sop --merge
```

#### Cách 2: Qua giao diện web GitHub
1. Chạy lệnh đẩy code lên nhánh của bạn:
   ```bash
   git add .
   git commit -m "Mô tả việc vừa làm"
   git push company minh
   ```
2. Vào link: https://github.com/htmp-it/sop/pulls
3. Bấm **`New pull request`** $\rightarrow$ chọn: `base: main` $\leftarrow$ `compare: minh`.
4. Bấm **`Create pull request`** $\rightarrow$ Bấm tiếp **`Merge pull request`** $\rightarrow$ **`Confirm merge`**.

---

### CASE 3: Khi bị xung đột code (CONFLICT)

> **Khi nào xảy ra:** Cả bạn và đồng nghiệp cùng sửa vào **cùng một dòng** trong cùng 1 file (ví dụ cả 2 người cùng sửa file `config/config.yaml`), khi chạy `git merge company/main` sẽ báo: `CONFLICT (content)...`.

**Cách xử lý trong 3 bước:**
1. Mở file bị báo xung đột lên. Bạn sẽ thấy đoạn code dạng:
   ```text
   <<<<<<< HEAD (Code của bạn đang viết)
   rtsp_url: "rtsp://admin:Htmp%402019@10.0.7.210:554/Streaming/Channels/102"
   =======
   rtsp_url: "data/recordings/test.mp4"
   >>>>>>> company/main (Code của đồng nghiệp vừa đẩy lên)
   ```
2. **Sửa bằng tay:** Xóa các dòng rác `<<<<<<<`, `=======`, `>>>>>>>`, chỉ giữ lại đoạn code đúng chuẩn.
3. Chạy lệnh lưu lại:
   ```bash
   git add <tên_file_vừa_sửa>
   git commit -m "fix: resolve conflict"
   git push company minh
   ```

---

### CASE 4: Cập nhật code và khởi động lại trên Server Ubuntu (Production)

> **Khi nào dùng:** Code đã được merge vào nhánh `main` trên GitHub, giờ muốn server thực tế tại xưởng chạy code mới nhất.

```bash
# 1. Kéo code main mới nhất về server
git switch main
git pull company main

# 2. Khởi động lại Docker để nhận code mới
docker compose restart

# 3. Theo dõi log xem các camera và AI chạy mượt chưa
docker compose logs -f --tail 30
```
*(Bấm `Ctrl + C` để thoát màn hình xem log).*

---

### CASE 5: Đang code dở mà cần lấy gấp code mới về (`git stash`)

> **Khi nào dùng:** Bạn đang sửa dở dang chưa muốn commit, nhưng đồng nghiệp bảo cần cập nhật gấp code mới từ `main`.

```bash
# 1. Tạm cất code dở đi vào kho lưu tạm
git stash

# 2. Kéo code main mới về
git fetch company
git merge company/main --no-edit

# 3. Lấy lại code dở ra để làm tiếp
git stash pop
```

---

### CASE 6: Tải dự án về máy tính mới tinh (Chỉ làm 1 lần duy nhất)

> **Khi nào dùng:** Cài lại máy tính, hoặc dùng máy tính cá nhân/laptop mới.

```bash
# 1. Tải toàn bộ source code từ công ty về
git clone https://github.com/htmp-it/sop.git AI_Monitoring_Hub
cd AI_Monitoring_Hub

# 2. Đổi tên remote mặc định thành 'company'
git remote rename origin company

# 3. Chuyển sang nhánh 'minh' để làm việc
git fetch company
git switch --track company/minh
```

---

## 📋 BẢNG TRA CỨU NHANH CÁC LỆNH HAY DÙNG

| Bạn muốn làm gì? | Câu lệnh chạy |
| :--- | :--- |
| **Xem mình đang ở nhánh nào, sửa file gì** | `git status` |
| **Xem các dòng mình vừa sửa khác gì so với trước** | `git diff` |
| **Bỏ hết các chỉnh sửa chưa commit (quay về ban đầu)** | `git checkout <tên_file>` (hoặc `git restore .`) |
| **Xem 5 commit gần nhất** | `git log --oneline -n 5` |
| **Cấu hình không bao giờ bị bật màn hình `nano` khi merge** | `git config --global core.mergeoptions --no-edit` |
