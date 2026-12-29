# Hướng dẫn tác nhân AI trong repo

## Free-of-Charges-Books-Translator

- Bắt đầu từ [Đặc tả hệ thống dùng chung](docs/SYSTEM_SPEC.vi.md) để nắm chức năng và giao diện, kiến trúc, dữ liệu, vận hành, bố cục và đóng gói. Đối chiếu code theo SHA của checkout trước khi sửa; các tài liệu kế hoạch cũ không phải đặc tả phiên bản đang chạy.
- Khi dịch sách, tạp chí hoặc bộ đề từ PDF hay ảnh, kể cả dịch tiếp, kiểm tra hoặc xuất bản dịch, đọc [skill `dich-sach`](.agents/skills/dich-sach/SKILL.md). Codex trực tiếp đọc, dịch và hiệu đính, không dùng ứng dụng ngoài hay mô hình dịch khác. Dùng mã cục bộ để tách trang, dàn chữ, ghép và kiểm tra PDF. Khi tiếp tục, đối chiếu các tệp đã lưu của từng trang.
- Chỉ khi người dùng yêu cầu theo dõi hoặc khôi phục một lô của ứng dụng desktop, đọc [skill Batch Image Recovery](.agents/skills/batch-image-recovery/SKILL.md) trước khi thao tác. [JOB_COMPLETION.md](JOB_COMPLETION.md) mô tả phạm vi và cơ chế tự chạy lô của ứng dụng.
- Khi cần chọn test, dùng [hướng dẫn kiểm chứng](docs/VERIFICATION_GUIDE.vi.md) riêng.
