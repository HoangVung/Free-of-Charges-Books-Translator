---
name: dich-sach
description: Dịch sách, tạp chí, bộ đề và lời giải từ PDF hoặc ảnh sang tiếng Việt hoàn toàn trong Codex, không dùng app ngoài. Dùng khi người dùng giao cả cuốn, một thư mục, một đoạn, yêu cầu dịch tiếp, tách trang, giữ hình và công thức, dàn trang, ghép PDF Việt hoặc kiểm tra bản dịch đã đủ và đúng thứ tự chưa.
---

# Dịch sách hoàn toàn trong Codex

**Codex tự đọc bản gốc, dịch, hiệu đính và xử lý trang khó.** Dùng mã do Codex chạy tại chỗ để đọc tệp, tách trang, cắt hình, dàn chữ, kết xuất, ghép và kiểm tra. Mục tiêu cho cả cuốn là PDF tiếng Việt có chữ chọn và tìm được, mỗi trang nguồn ứng với đúng một trang đích, cùng thứ tự.

- Không mở hay điều khiển app dịch của repo, ChatGPT Web, Gemini, Vung PDF Tools hoặc ứng dụng ngoài khác. Không dùng dịch vụ OCR, dịch máy, tạo ảnh, API hay mô hình khác để đọc hoặc dịch sách, kể cả mô hình cục bộ trên GPU. Không gọi gián tiếp qua script, không lập lịch chạy app và không chuyển sang các cách này khi sách dài hoặc gặp lỗi.
- Dùng thư viện cục bộ cho thao tác tệp và chế bản, chẳng hạn PyMuPDF, Pillow, phông chữ Việt và KaTeX ngoại tuyến. Codex tự đọc ảnh quét. Kết nối Drive hoặc kho tệp được phép chỉ để lấy nguồn, xem mẫu, lưu và kiểm tra kết quả. Không đổi quyền chia sẻ hay tự phát hành sách.
- Làm đúng khâu được giao. Nếu người dùng giao trọn cuốn, tiếp tục qua các nhóm trang đến khi kiểm xong và bàn giao. Không dừng ở bản mẫu hoặc yêu cầu chọn nhà cung cấp dịch.

## 1. Chốt đúng nguồn và mẫu

1. Phân biệt liên kết tới tệp, thư mục và tài liệu chỉ để tham khảo. Đọc đủ các trang danh sách trong phạm vi được giao. Đối chiếu ID, bìa, nhan đề, năm/số, ấn bản, số trang và SHA-256 của tệp nguồn. Giữ nguyên nguồn. Không tự tải bản khác thay thế.
2. Nếu đã chọn bản tổng hợp, chỉ dịch bản đó. Tránh xử lý trùng do nhiều liên kết trỏ cùng tệp. Với thư mục nhiều số, lập danh sách và vùng làm việc riêng cho từng số. Nếu còn mơ hồ giữa bản tổng hợp và các bản thành phần, xác minh phạm vi trước khi dịch trùng.
3. Nếu có bản Việt mẫu, mở các trang đại diện để xem cách viết, thuật ngữ, tiêu đề, màu, lề, cách trình bày bài giải, hình và chân trang. Áp dụng những điểm phù hợp với nguồn mới. Không đưa nội dung mẫu vào bản dịch.
4. Kiểm tra kết quả đã có tại đích và trên máy. Đối chiếu đúng nguồn trước khi dùng lại. Tránh hai tiến trình ghi cùng đầu ra, không ghi đè tệp gốc hay bản đã kiểm, không tự xóa dữ liệu.

## 2. Lập bản đồ trang và lưu tiến độ

- Lấy số thứ tự vật lý từ 1 trong PDF làm khóa. Ghi riêng số in, kể cả khi số in bắt đầu lại. Với bộ ảnh, xác định thứ tự thật theo số và lưu ánh xạ tới tên gốc. Giữ bìa, trang trắng đã xác nhận bằng mắt, trang ít chữ, trang đôi, khổ dài, trang lặp có chủ ý, phụ lục và trang cuối. Mỗi vị trí được xử lý một lần. Dịch đoạn nào thì giữ số gốc đoạn đó.
- Trong vùng riêng như `output/<ma-cuon>/`, lưu nhận dạng nguồn, phạm vi và bảng `source_pages.csv` gồm số trang, tên ảnh, kích thước, DPI và SHA-256. Tách ảnh đủ nét từ PDF. Lưu ảnh xem nhanh trong `ref/` và chữ trích xuất trong `txt/` để đọc song song. Nếu ảnh nhỏ, chữ sai bảng mã hoặc thiếu công thức, mở lại đúng trang và phóng vùng cần đọc từ nguồn. Không coi trang không trích được chữ là trang trắng.
- Lưu bản dịch UTF-8 từng trang trong `pages/0001.txt`, PDF đơn trang trong `print/0001.pdf`, PNG Việt trong `images/` và bằng chứng kiểm trong `proof/`. Có thể giữ cấu trúc sẵn có nếu ánh xạ rõ. Tách dữ liệu riêng của sách khỏi mã dùng lại. Không phụ thuộc đường dẫn hoặc tài nguyên của cuốn cũ.
- Sau mỗi nhóm nhỏ, lưu trang đã dịch, đã dàn, đã kiểm, lỗi còn lại và thuật ngữ. Khi tiếp tục, đọc bảng và kiểm tệp thực tế cùng mã băm. Chỉ làm bù phần thiếu hoặc sai. Nếu bản dịch đã đúng mà PDF lỗi, dựng lại từ bản dịch. Khi đổi mẫu, phông hoặc công thức, kiểm lại mọi trang bị ảnh hưởng và tệp ghép. Không dựa vào trí nhớ cuộc trò chuyện hoặc số tệp trong thư mục.

## 3. Dịch và chế bản từng trang

1. Đọc liền các trang trước và sau để nối câu, chú thích và lời giải. Dịch đầy đủ, tự nhiên, đúng giọng tác giả. Giữ tiêu đề, số bài, điều kiện, điểm số, đáp án, bảng, chú thích, đơn vị và thứ tự đọc các cột. Không tóm tắt, thêm lời giải, lặp đoạn nối hoặc cắt chữ để vừa trang. Dùng thuật ngữ nhất quán, chẳng hạn *continued fraction* là *liên phân số*, *symmedian* là *đường đối trung*.
2. So lại từng ký hiệu, chỉ số, dấu bất đẳng thức, phân số, căn, số mũ và tên điểm với hình gốc. Giữ nguyên công thức gốc. Khi dàn lại bằng ký hiệu toán, đối chiếu từng biểu thức với bản gốc. Nếu chưa thể tái hiện chính xác, dùng ảnh cắt từ chính nguồn. Cắt hình, đồ thị, bàn cờ, sơ đồ từ nguồn ở độ phân giải cao. Giữ nét, màu và nhãn, dịch chú thích. Không vẽ lại bằng AI. Đánh dấu rõ nghi vấn của bản gốc trong phần ghi chú tách biệt, không âm thầm sửa hoặc đoán chữ.
3. Dàn chữ Việt có dấu, nhúng phông, giữ phân cấp và tỷ lệ hình. Kiểm thử trên vài kiểu trang khó trước khi áp dụng rộng. Điều chỉnh ngắt dòng, cột, khoảng cách và khổ trang trước khi giảm cỡ chữ. Kiểm từng trang chỉ sinh một trang PDF. Xuất PNG từ chính trang đã dàn ở độ phân giải dùng để bàn giao. Xem [cách chế bản và đối chiếu](references/che-ban.md) khi tạo hoặc sửa bản dịch có hình, toán, nhiều cột hay điều hướng.
4. Đối chiếu bản dịch và trang đã dựng với nguồn. Rà lỗi mất đoạn, chữ nguồn còn sót, số liệu, dấu tiếng Việt, hình bị cắt, bảng tràn, công thức rỗng, chữ đè nhau và câu nối trang. Sửa tại bản thảo hoặc mẫu, kết xuất lại rồi kiểm lại. Ghi rõ từng trang chưa đọc được và tiếp tục các phần độc lập.

## 4. Ghép, kiểm và bàn giao

- So khớp từng chỉ số trong phạm vi với đúng bản dịch, PDF đơn và ảnh tương ứng. Ghép **PDF đơn trang theo thứ tự số** để giữ lớp chữ và hình. Không ép bản có chữ thành PDF toàn ảnh. Nếu chỉ được giao ghép PNG sẵn có, giữ nguyên chất lượng và báo rõ giới hạn tìm kiếm.
- Khôi phục hoặc tạo dấu trang theo cấu trúc sách. Nối mục lục, đề và lời giải theo vị trí thực khi xác định chắc chắn. Mở lại PDF cuối, so chữ và ảnh kết xuất với từng PDF đơn, kiểm phông, dấu trang, liên kết và thử tìm tiếng Việt. Dùng [mã kiểm PDF](scripts/kiem_tra_pdf.py) theo [hướng dẫn kiểm](references/che-ban.md#kiểm-tra-pdf) nếu phù hợp. Kiểm kỹ trang đầu, cuối, từng kiểu trang và mọi trang từng báo lỗi.
- Lưu `proof/pages.csv` theo từng trang và `proof/qa.json` cho toàn cuốn, gồm phạm vi, số lượng, mã băm, lỗi và kết quả kiểm. Ghi các điểm cần đối chiếu trong `doi-chieu.md` khi có. Chỉ công bố bản đủ khi đã kiểm đủ. Nếu còn chặn thật sự, giữ tiến độ, nêu số trang, nguyên nhân và khâu còn thiếu. Chỉ giao bản một phần khi người dùng yêu cầu.
- Ưu tiên đích và quy ước đã thống nhất. Với sách trên Drive, lưu cạnh PDF nguồn của đúng cuốn/số, dùng tên gốc bỏ `.pdf` rồi thêm `-RUS` cho thư mục ảnh Nga, `-ZH` cho ảnh Trung hoặc hậu tố ngôn ngữ tương ứng, `-V` cho thư mục ảnh Việt và `-V.pdf` cho PDF Việt. Ví dụ `1_001.jpg` ứng với `00001_00001VN.png`. Chỉ tạo thư mục cho phần đang làm. Chờ đồng bộ, mở lại và đối chiếu tên, số lượng, dung lượng và mã băm khi có. Giữ bản đã kiểm tại máy nếu đích chưa xác nhận.
- Bàn giao đường dẫn mở được, số trang đã kiểm trên tổng số, các ngoại lệ và phần chưa xác minh. Phân biệt kiểm đủ nội dung, kiểm hiển thị và kiểm chứng toán học độc lập. Chỉ báo những gì thực sự đã làm.
