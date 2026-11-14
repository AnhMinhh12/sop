# Hướng dẫn Git cho 2 người làm chung

## 1. Các nhánh và kho dùng để làm gì?

Kho chính của công ty: https://github.com/htmp-it/sop.git. Trong các lệnh bên dưới, kho này có tên **`company`**.

| Nhánh | Ai dùng? | Mục đích |
| --- | --- | --- |
| `main` | Cả nhóm | Bản chung sau khi thay đổi được gộp; không sửa code trực tiếp trên nhánh này. |
| `minh` | Minh | Nhánh làm việc của Minh. |
| `nam` | Nam | Nhánh làm việc của Nam. |

Các nhánh `revert-...` nếu xuất hiện là nhánh phục vụ việc hoàn tác một thay đổi; không dùng làm nhánh làm việc hằng ngày. Có thể xem danh sách nhánh hiện có bằng `git fetch company` rồi `git branch -a`. Tên nhánh trên GitHub có thể thay đổi theo thời gian.

**Luồng làm việc:** mỗi người sửa trên nhánh của mình → đẩy nhánh đó lên `company` → tạo Pull Request (PR, yêu cầu gộp code) vào `main` → kiểm tra và gộp PR → người còn lại cập nhật `main` vào nhánh của mình.

Ví dụ: Minh chọn `base: main`, `compare: minh`; Nam chọn `base: main`, `compare: nam`. Code trên `minh` hoặc `nam` chỉ trở thành code chung sau khi PR được gộp vào `main`.

> Máy hiện tại còn có remote `origin` trỏ tới một kho khác. Các lệnh dưới đây dùng **`company`**, không dùng `origin`. Kiểm tra địa chỉ bằng `git remote -v`.

## 2. Mỗi ngày: lấy code chung mới nhất

Trước tiên mở terminal tại thư mục dự án và chạy `git status`. Nếu có file đang sửa dở, hãy commit hoặc cất tạm theo mục 5 trước khi cập nhật.

**Minh chạy:**

```bash
git switch minh
git fetch company
git merge company/main
```

**Nam chạy:**

```bash
git switch nam
git fetch company
git merge company/main
```

`fetch` lấy thông tin mới từ GitHub; `merge company/main` đưa code chung vào nhánh đang đứng. Nếu báo `Already up to date`, nhánh đang đứng đã có các commit hiện tại của `company/main`. Nếu báo conflict, xem mục 4.

## 3. Sửa xong: đưa code lên cho cả nhóm

Kiểm tra nhánh và file đã sửa bằng `git status`, xem nội dung bằng `git diff`. Chỉ thêm các file thực sự muốn chia sẻ; không đưa mật khẩu, khóa hoặc cấu hình riêng của máy lên Git.

**Minh chạy:**

```bash
git add <duong-dan-file>
git commit -m "Mo ta thay doi"
git push company minh
```

**Nam chạy:**

```bash
git add <duong-dan-file>
git commit -m "Mo ta thay doi"
git push company nam
```

Thay `<duong-dan-file>` bằng đường dẫn file thật; có thể thêm nhiều file bằng nhiều lệnh `git add`. Nếu Git báo nhánh trên GitHub có thay đổi chưa có trên máy, dừng lại và kiểm tra trước khi đồng bộ; không dùng `push --force` để ghi đè.

Sau đó mở [danh sách Pull Request](https://github.com/htmp-it/sop/pulls):

1. Chọn **New pull request**.
2. Chọn **base: `main`**, còn **compare: `minh`** nếu là Minh hoặc **compare: `nam`** nếu là Nam.
3. Xem lại danh sách thay đổi, viết mô tả rồi chọn **Create pull request**.
4. Sau khi kiểm tra và đáp ứng các yêu cầu duyệt/kiểm thử của kho, người có quyền chọn **Merge pull request** và xác nhận.
5. Báo người còn lại cập nhật theo mục 2. Việc đẩy nhánh hoặc tạo PR chưa tự cập nhật server.

## 4. Khi Git báo xung đột (conflict)

Xung đột có thể xảy ra khi hai thay đổi không thể tự gộp, chẳng hạn cùng sửa một đoạn file. Chạy `git status` để xem các file cần xử lý. Mở từng file và tìm các dấu:

```text
  <<<<<<< HEAD
Nội dung trên nhánh đang làm việc
  =======
Nội dung từ nhánh đang gộp vào
  >>>>>>> company/main
```

Trao đổi với người còn lại nếu chưa rõ cần giữ nội dung nào. Sửa file thành nội dung đúng và xóa các dòng dấu trên. Sau đó:

```bash
git add <duong-dan-file-da-sua>
git status
git merge --continue
```

Thêm tất cả file đã xử lý trước khi chạy `git merge --continue`; Git có thể mở trình soạn thảo để lưu thông điệp merge. Kiểm tra lại kết quả rồi tiếp tục làm việc hoặc đẩy nhánh theo mục 3. Nếu muốn hủy lần merge đang diễn ra, dùng `git merge --abort`.

## 5. Đang sửa dở nhưng cần cập nhật

Trên **nhánh của mình**, cất tạm thay đổi rồi lấy code chung:

```bash
git status
git stash push -u -m "Cong viec dang do"
git fetch company
git merge company/main
git stash pop
```

`-u` còn cất cả file mới chưa được Git theo dõi; file bị Git bỏ qua không được cất. Nếu bước merge báo conflict, xử lý xong theo mục 4 trước khi chạy `git stash pop`. Nếu `stash pop` báo conflict, sửa các file theo `git status` và chạy `git add` cho từng file; bản stash có thể vẫn còn, kiểm tra bằng `git stash list` trước khi xóa.

## 6. Cài dự án trên máy mới

Chạy một lần để tải kho công ty và đặt tên remote như tài liệu này:

```bash
git clone https://github.com/htmp-it/sop.git AI_Monitoring_Hub
cd AI_Monitoring_Hub
git remote rename origin company
git fetch company
```

Sau đó Minh chạy `git switch --track company/minh`; Nam chạy `git switch --track company/nam`. Lệnh này dành cho máy chưa có nhánh local tương ứng và nhánh đã tồn tại trên kho công ty. Nếu đã có nhánh local, dùng `git switch minh` hoặc `git switch nam`. Nếu Git báo không tìm thấy nhánh trên GitHub, kiểm tra tên với `git branch -a` và thống nhất trước khi tạo nhánh mới.

## 7. Cập nhật server

Chỉ cập nhật server sau khi PR đã được gộp và đã xác định đúng máy, thư mục triển khai và cách chạy của hệ thống. Kiểm tra `git status`, `git remote -v` và nhánh trên server trước; không ghi đè thay đổi riêng đang có trên server. Cách cập nhật và khởi động lại phụ thuộc cấu hình triển khai: `docker compose restart` không tự xây dựng lại image khi code nằm trong image. Thực hiện theo hướng dẫn triển khai đã xác nhận của hệ thống và kiểm tra ứng dụng sau cập nhật.

## 8. Lệnh kiểm tra nhanh

| Muốn xem | Lệnh |
| --- | --- |
| Nhánh hiện tại và trạng thái file | `git status` |
| Các nhánh local và nhánh remote đã biết | `git branch -a` |
| Địa chỉ các kho remote | `git remote -v` |
| Nội dung đã sửa chưa đưa vào vùng chờ | `git diff` |
| Nội dung đã đưa vào vùng chờ | `git diff --staged` |
| 5 commit gần nhất | `git log --oneline -n 5` |
