# Hướng dẫn MangaTrans

## 1. Chuẩn bị

Làm theo [các bước cài đặt](README.md#chạy-trên-windows). Dùng một thư mục mới cho mỗi bản phát hành. Không chép đè lên môi trường `venv` cũ. Giữ một bản ảnh gốc riêng và chọn thư mục khác để xuất kết quả.

## 2. Dịch trang đầu tiên

1. Mở `run.bat`. Từ Home, mở thư mục ảnh hoặc tạo workspace Manga, Webtoon hay Manhua. Chọn ngôn ngữ nguồn và đích, ví dụ Nhật → Việt.
2. Chọn một trang có vài bóng thoại. Để thiết bị và OCR ở chế độ tự động nếu chưa biết nên chọn gì. Chạy phát hiện vùng chữ và OCR.
3. So sánh cột **Văn bản gốc** với ảnh. Sửa tên riêng, dấu câu và những dòng OCR đọc sai trước khi dịch. Nếu thiếu chữ, thử đổi bộ phát hiện hoặc chọn rõ ngôn ngữ nguồn.
4. Chọn dịch vụ dịch. Khi dịch nhiều câu liên tiếp, hãy kiểm tra đại từ và tên nhân vật trong bản dịch. Dùng bảng thuật ngữ để giữ cách gọi nhất quán giữa các trang.
5. Sau khi sửa bản dịch, chạy xóa chữ và chèn chữ. Thử phông Mali hoặc Itim nếu chữ tiếng Việt bị thiếu dấu. Kiểm tra các bóng thoại hẹp trước khi xuất.
6. Chọn **Tệp → Xuất trang được chọn** và thử PNG. Nếu ảnh xuất vẫn là bản gốc, kiểm tra xem trang đã chèn chữ chưa. Dùng **Tệp → Xuất dự án** để xuất toàn bộ.

Để hiệu đính bên ngoài, chọn **Tệp → Xuất tất cả text → Bilingual**, rồi chọn DOCX. [Xem cách chọn nhiều trang và xuất PDF](EXPORT_FEATURES.md).

## 3. Mô hình và dữ liệu cá nhân

- Dịch trực tuyến có thể gửi lời thoại, hoặc ảnh khi dùng mô hình thị giác, tới nhà cung cấp. Chỉ dùng dịch vụ phù hợp với quyền riêng tư của nội dung.
- Với API tương thích OpenAI, nhập địa chỉ API, tên mô hình và khóa nếu cần. Ví dụ địa chỉ cục bộ: `http://127.0.0.1:11434/v1`. Cần tự chạy máy chủ và tải mô hình trước.
- Chế độ Google Browser tùy chọn đọc biến môi trường `MANGATRANS_GOOGLE_BROWSER_KEY` khi khởi động. Nếu không đặt, ứng dụng bỏ qua chế độ này và dùng các phương thức dự phòng. Không đưa khóa vào mã nguồn.
- `settings.json` có thể chứa khóa và đường dẫn máy cá nhân. Không gửi tệp này hoặc bộ nhớ đệm bản dịch khi báo lỗi.

## 4. Xử lý lỗi

| Hiện tượng | Cách kiểm tra |
| --- | --- |
| Không tìm thấy Python | Chạy `py -3.12 --version` trong PowerShell. Nếu thiếu, cài Python và Launcher rồi mở lại cửa sổ. `run.bat` cũng thử cài Python qua winget. |
| Tải mô hình bị ngắt | Kiểm tra kết nối và dung lượng trống, sau đó thử lại trên một trang. |
| NVIDIA chưa được nhận | Cập nhật driver, chạy `run.bat` ít nhất một lần rồi mở `enable_gpu.bat`. Tìm dòng `CUDA san sang: True`. |
| Hết bộ nhớ GPU | Chọn CPU hoặc mô hình nhỏ hơn và thử lại trên một trang. |
| Dịch qua API thất bại | Kiểm tra máy chủ, địa chỉ, tên mô hình, khóa và hạn mức của dịch vụ. |
