# Tính năng xuất MangaTrans

## Xuất ảnh / dự án
- Tệp → Xuất dự án: xuất tất cả trang đang có trong workspace.
- Tệp → Xuất trang được chọn: xuất tập trang được chọn ở thanh bên.
- Định dạng: PNG, JPEG, WebP, PSD, PDF.
- Click một trang để chọn; Ctrl+click (Cmd+click trên macOS) để thêm/bỏ trang; Shift+click để chọn một dải liên tục.
- PDF tạo một tài liệu nhiều trang. PNG/JPEG/WebP/PSD tạo một file cho mỗi trang trong thư mục đã chọn.
- PSD là ảnh RGB 8-bit đã flatten, không có layer riêng cho từng vùng chữ.
- Nếu trang đã typeset, xuất bản đã typeset; nếu chưa có kết quả, xuất ảnh gốc.

## Xuất văn bản
- Tệp → Xuất text trang này: xuất nội dung của trang hiện tại.
- Tệp → Xuất tất cả text: gom nội dung của toàn workspace theo đúng thứ tự trang vào một file duy nhất.
- Cả hai lệnh đều có Raw Text / Translated Text / Bilingual và hỗ trợ TXT, DOCX, PDF.
- Raw lấy nội dung OCR trong cột Văn bản gốc; Translated lấy nội dung bản dịch; Bilingual ghép hai phần theo thứ tự vùng chữ.
- Xuất tất cả text giữ tiêu đề riêng cho từng trang; trang không có nội dung phù hợp được bỏ qua. Nếu không có trang nào có nội dung phù hợp, app hiển thị thông báo thay vì tạo file rỗng.
- Trước khi xuất toàn bộ, app lưu các chỉnh sửa OCR/bản dịch còn đang chờ autosave để tránh thiếu nội dung mới sửa.
- PDF dùng font Latin hỗ trợ tiếng Việt và font CID cho chữ Nhật/Hàn/Hán.

## Cài đặt
`run.bat` tự kiểm tra và cài `python-docx` + `reportlab` nếu môi trường hiện tại còn thiếu.
