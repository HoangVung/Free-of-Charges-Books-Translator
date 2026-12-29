# Chế bản và đối chiếu tại chỗ

## Từ bản thảo đến trang in

Chọn một trang văn xuôi, một trang dày công thức và một trang có hình hoặc nhiều cột để thử mẫu. Mở cả bản gốc và trang đã dàn ở cỡ đọc thực tế. Đối chiếu cách xuống dòng, khoảng trắng, số bài, chú thích và trang in với mẫu người dùng đưa. Giữ mẫu và tài nguyên cần thiết trong vùng làm việc của cuốn.

Có thể dùng một tệp văn bản UTF-8 cho mỗi trang. Ví dụ dưới đây là quy ước cho mã dàn trang do Codex viết tại chỗ. Ký hiệu đầu dòng không được lọt vào PDF.

```text
## Lớp 9 · Ngày thứ nhất
:9.1 Cho tam giác $ABC$ vuông tại $A$, có $AB=3$ và $AC=4$. Tính độ dài $BC$.
@72,250,490,525 1.0|Hình 1. Tam giác ABC
+9.1 Theo định lý Pythagore, ta có
=BC^2 = AB^2 + AC^2 = 3^2 + 4^2 = 25.
Vậy $BC=5$.
```

- `##` đánh dấu tiêu đề, `:` mở đề, `+` mở lời giải, `$…$` là công thức trong dòng và `=` mở công thức riêng dòng. Dấu `@` ghi hình bằng tọa độ trái, trên, phải, dưới trên ảnh tham chiếu, tiếp theo là hệ số hiển thị và chú thích. Lưu chiều rộng và cao thật của ảnh tham chiếu. Nếu nguồn tách đề và lời giải trên hai trang thì bản dịch cũng tách tương ứng.
- Chuyển từng tọa độ vào hệ tọa độ PDF bằng tỷ lệ chiều rộng và chiều cao tương ứng. Tính cả vùng cắt và phép xoay của trang. Kiểm khung trên ảnh trước khi cắt từ gốc, có thể dùng 400 DPI cho nét nhỏ. Giữ đủ đầu mũi tên, nét nhạt và tên điểm, tránh lấy lẫn dòng chữ sát hình. Với nhãn khó thay an toàn, giữ nguyên hình, đặt chú giải tiếng Việt kề hình.
- Dàn bằng thư viện PDF hỗ trợ phông Việt hoặc HTML/CSS in ngoại tuyến qua mã cục bộ, không mở giao diện và không nạp tài nguyên mạng. Dùng phông có đủ dấu, ký hiệu và kiểu nghiêng/đậm. Khai báo khổ từng loại trang. Giữ trang đôi, cột và khổ dài khi nguồn có. Đảm bảo mã dàn trang xử lý chữ nguồn như dữ liệu, loại trừ script và liên kết tài nguyên lạ.
- Nếu dùng KaTeX, dùng **cùng một cấu hình và bộ macro** khi kiểm, dàn và in. Báo lỗi với lệnh không hỗ trợ. Đếm công thức dự kiến và các khối đã hiện thật, kiểm cả kích thước, nội dung rỗng và ký hiệu thay thế. Đợi phông và ảnh tải xong trước khi đo. Ngắt công thức dài theo các dấu phép toán, căn nhiều dòng. Giới hạn CSS của bảng vào phần tử con trực tiếp để tránh làm biến dạng công thức lồng.
- Đo lề và vùng chữ sau khi in. Khi so bản thảo với lớp chữ PDF, chuẩn hóa Unicode NFC, quy đổi khoảng trắng không ngắt dòng và xem riêng ngắt dòng, gạch nối, công thức, đầu và chân trang. Giữ nguyên phép so chặt giữa PDF đơn và PDF sau ghép. So số liệu, hình, chữ mờ, ký hiệu thiếu và cấu trúc bảng bằng ảnh. Xem kỹ các trang bị co chữ nhiều. Nếu cần A4 dọc 300 DPI, kiểm ảnh ít nhất 2480 × 3508 px và đúng tỷ lệ. Không dùng ảnh xem nhanh để in.
- Ghi cho mỗi trang số vật lý, số in, ảnh nguồn, mã băm, bản thảo, phiên bản mẫu, phông, số công thức, khung hình, kết quả kiểm và lỗi còn lại. PNG xuất từ bản PDF đơn đã duyệt. Khi trang thay đổi, tạo lại các tệp phụ thuộc và cập nhật bằng chứng.

## Ghép và điều hướng

Lấy danh sách đã duyệt theo chỉ số nguồn. Chèn PDF từng trang vào tài liệu mới bằng thư viện cục bộ, chẳng hạn `Document.insert_pdf` của PyMuPDF. Lưu vào tệp tạm mới. Giữ nguyên bản đã giao cho đến khi kiểm xong bản mới.

- Giữ riêng chỉ số nguồn, số in và vị trí trong PDF đích. Ví dụ, khi chỉ dịch trang 91–100, trang 91 là trang thứ 1 trong tệp đích. Với PyMuPDF, chỉ số trang của liên kết bắt đầu từ 0, còn số trang của mục lục bắt đầu từ 1.
- Đặt ngôn ngữ PDF là `vi-VN`. Có thể dùng dấu trang theo năm, vòng và lớp hoặc chương, mục. Bảo toàn liên kết có ý nghĩa. Khi ghép trang rời, dựng lại liên kết nội bộ theo bản đồ đích sau khi đủ trang. Ghép cặp đề và lời giải theo năm, vòng, lớp, phương án và số bài. Nếu có nhiều đích khả dĩ, không tự đoán.
- Mở lại và so với danh sách liên kết dự kiến, gồm vùng bấm, trang đích và tọa độ. Thử tra cứu có dấu, bấm mục lục và đi hai chiều giữa một số đề và lời giải. Với sách dài, có thể thêm bảng tra cứu cục bộ liên kết đúng trang khi hữu ích hoặc được yêu cầu.

## Kiểm tra PDF

Chạy [kiem_tra_pdf.py](../scripts/kiem_tra_pdf.py) từ thư mục gốc repo bằng Python có PyMuPDF. Để kiểm thêm PNG, dùng Pillow và truyền cả hai đối số `--manifest` và `--images`. Ví dụ khi vùng làm việc là `output/sach` và đích tạm là `pdf/sach-V.pdf` trong đó, chạy lệnh sau.

```sh
python .agents/skills/dich-sach/scripts/kiem_tra_pdf.py output/sach/pdf/sach-V.pdf --source output/sach/source.pdf --parts output/sach/print --manifest output/sach/proof/pages.csv --images output/sach/images
```

- `--parts` chứa `0001.pdf`, `0002.pdf`, v.v. Với bộ ảnh gốc, thay `--source …` bằng `--count N`, trong đó `N` là tổng số ảnh **nguồn** đã chốt. Chỉ dùng `--first 91 --last 100` cho phạm vi được giao. Khi đó cần `0091.pdf` đến `0100.pdf` và CSV đúng đoạn. Mặc định kiểm toàn cuốn.
- CSV dùng UTF-8 và có ít nhất các cột `page,source,vietnamese,vietnamese_sha256`. Mỗi dòng ghi một số trang nguồn, tên ảnh nguồn, tên PNG Việt và SHA-256 của PNG đã duyệt. Ghi mã băm khi duyệt, trước khi sao chép hoặc đồng bộ. Giữ tên duy nhất, cho phép hai trang riêng có nội dung giống nhau.
- Mã kiểm chỉ đọc. Nó so số trang, khổ, chiều xoay, chữ NFC và ảnh kết xuất của từng trang sau ghép với PDF đơn tương ứng, bỏ qua lớp chú giải khi so ảnh. Nó đếm dấu trang, liên kết nội bộ và kiểm phạm vi đích trực tiếp. Nếu có CSV và thư mục PNG, nó còn so thứ tự, tên, mã băm và cấu trúc PNG. Mã thoát khác 0 báo lỗi. Sửa đúng chỗ rồi kiểm lại đến hết.
- Đọc kết quả JSON, so mã băm nguồn với bản chốt ban đầu. Nếu số trang có chữ thấp hơn tổng số trang, dùng mã cục bộ liệt kê các trang có lớp chữ rỗng, mở từng trang và đối chiếu với nguồn. Rà các đích điều hướng theo sổ đối chiếu. Kết quả trùng khớp chỉ chứng minh bản ghép khớp các trang đã duyệt ở những phép kiểm trên. Codex vẫn phải đối chiếu bản dịch, công thức, hình và bố cục trực tiếp với nguồn. Nếu thiếu thư viện hoặc cấu trúc khác, dùng mã cục bộ tương đương và ghi rõ mức đã kiểm.
