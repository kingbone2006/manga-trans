# MangaTrans

Ứng dụng desktop hỗ trợ dịch manga, manhua và webtoon trên Windows. Từ một thư mục ảnh, bạn có thể nhận diện vùng chữ, đọc lời thoại bằng OCR, dịch theo ngữ cảnh, sửa từng câu rồi chèn chữ trở lại trang truyện.

**[Tải bản mới nhất](https://github.com/kingbone2006/manga-trans/releases/latest) · [Hướng dẫn sử dụng](HUONG_DAN.md) · [Các định dạng xuất](EXPORT_FEATURES.md)**

## Chạy trên Windows

1. Cài [Python 3.12 64-bit](https://www.python.org/downloads/windows/) kèm Python Launcher (`py`). Chương trình cũng nhận Python 3.10 và 3.11.
2. Tải ZIP từ Releases, giải nén vào thư mục có quyền ghi, rồi mở `run.bat`.
3. Lần đầu, script tạo môi trường `venv` và tải thư viện. Một số mô hình sẽ tải thêm khi sử dụng. Cần Internet và nên dành vài GB dung lượng trống.
4. Từ Home, mở thư mục ảnh và thử một trang trước khi xử lý nhiều trang.

Đây là **bản chạy từ mã nguồn**, không kèm Python, môi trường ảo hay trọng số mô hình. Không bắt buộc có GPU. Nếu phát hiện NVIDIA, script sẽ thử cài PyTorch CUDA.

## Tính năng

| Công đoạn | Lựa chọn |
| --- | --- |
| Quản lý | Workspace theo loại truyện, tìm kiếm và ghim dự án gần đây |
| Phát hiện & OCR | YOLO + CRAFT hoặc RF-DETR; Manga OCR, EasyOCR và các tùy chọn mô hình khác |
| Dịch | Google, API tương thích OpenAI, mô hình cục bộ; hỗ trợ ngữ cảnh và bảng thuật ngữ |
| Biên tập | Sửa bản gốc và bản dịch, xóa chữ cũ, chọn phông và điều chỉnh cỡ chữ |
| Xuất | PNG, JPEG, WebP, PSD phẳng, PDF nhiều trang; văn bản gốc, dịch hoặc song ngữ dưới dạng TXT, DOCX, PDF |

## Phát triển

```powershell
git clone https://github.com/kingbone2006/manga-trans.git
cd manga-trans
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m unittest discover -s tests -v
.\venv\Scripts\python.exe main.py
```

`main.py` quản lý cửa sổ, máy chủ cục bộ và xuất tệp. `core.py` xử lý ảnh, OCR và dịch. Giao diện nằm trong `web/index.html`. Cấu hình cá nhân được lưu riêng trong `settings.json`; không chia sẻ tệp này.

## Giấy phép

Mã nguồn do dự án phát hành theo [MIT](LICENSE). Phông chữ đi kèm có giấy phép [SIL Open Font License trong thư mục fonts](fonts/). Thư viện, mô hình và dịch vụ bên thứ ba có điều khoản riêng; kiểm tra trước khi phân phối hoặc dùng thương mại.
