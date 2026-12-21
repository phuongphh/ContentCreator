# Checklist nghiệm thu đợt Dev — ContentCreator

**PR #242, #244 — Cách ly .env khi kiểm thử và cập nhật lịch Shorts AI/Drama**

- **Đợt:** `dev-d7fdc830a6-36`, commit `be3bd4fb5f74`
- **PR trong đợt (2):** [#242](https://github.com/phuongphh/ContentCreator/pull/242), [#244](https://github.com/phuongphh/ContentCreator/pull/244)
- **Lập lúc:** 22/12/2026 02:01 (giờ Việt Nam), Claude viết từ PR của đợt, Fleet kiểm số PR
- **Đánh dấu:** điền ✅ hoặc ❌ vào cột *Kết quả* (sửa file ngay trên GitHub), ghi chú lỗi bên cạnh.

## Cách dùng danh sách này

Đợt này gồm 2 PR. Cả 2 đều không có màn hình mới cho chủ sản phẩm: PR #242 là hạ tầng kiểm thử (cách ly file cấu hình khi chạy test), còn PR #244 đổi cách lên lịch đăng video (không bỏ trống Chủ nhật, kênh có thể đăng cả video dài lẫn Shorts trong cùng ngày, kế hoạch chuyên mục theo thứ ở kênh Drama) và chỉ thấy gián tiếp qua lịch đăng, báo cáo của bot và kết quả chạy xem trước trên trang Dev. Không có bước demo hiển thị bằng giao diện riêng, nhưng mục kiểm tra lịch đăng trong nhóm 1 là mục nên thử trước.
Mục có **★** là mục nên thử trước.

- Có quyền vào trang Dev và quyền xem bot/nhóm nhận báo cáo của kênh Drama và kênh AI.
- Cần có sẵn truyện Drama đã được duyệt (approved) thuộc nhiều chuyên mục (tinh_cam, gia_dinh, tra_dua, cong_so, ai_sai) để thử kế hoạch chuyên mục.
- Tính năng kế hoạch chuyên mục theo thứ chỉ chạy khi bật DRAMA_CATEGORY_PLAN_ENABLED=1; mặc định TẮT, cần nhờ Ốp Dev bật trên môi trường Dev trước khi thử các mục của nhóm 2.
- Các bước đăng và lên lịch chưa có màn hình trên trang Dev; việc kiểm tra dựa vào bằng chứng Ốp Dev ghi trong biên nhận triển khai.
- Không có lỗi đã biết nào được PR khác ngoài đợt này sửa (not_in_batch trống).

## Lịch đăng: không bỏ trống Chủ nhật, đăng cả video dài và Shorts (#244)

Lịch đăng của kênh Drama và kênh AI được cập nhật để Chủ nhật không còn bị bỏ trống; một ngày có thể tạo cả video dài và video ngắn, Shorts được làm trước.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 1.1 | Nhờ Ốp Dev cung cấp (hoặc mở) bằng chứng lịch đăng sắp tới của kênh drama_youtube và ai_youtube trong biên nhận triển khai. Xem các ngày trong 2 tuần tới. | Chủ nhật có video được lên lịch, không còn ngày trống cố định vào Chủ nhật ở cả hai kênh. | ★ | #244 |  |
| 1.2 | Xem lịch của một ngày bất kỳ trong tuần ở kênh AI. | Mỗi ngày có ít nhất một video ngắn (Shorts); không có ngày nào chỉ toàn video dài mà thiếu Shorts. | ★ | #244 |  |
| 1.3 | Nếu có ngày lịch ghi cả video dài và video ngắn, đối chiếu thứ tự tạo trong báo cáo của bot. | Video Shorts được tạo trước; nếu video dài lỗi thì Shorts của ngày đó vẫn được tạo bình thường. **Lưu ý:** Chỉ kiểm được khi Ốp Dev ghi nhận bằng chứng của một lần chạy thật. |  | #244 |  |
| 1.4 | Đọc tin báo cáo cuối lần chạy của bot sau khi một ngày được tạo video. | Báo cáo ghi đúng số video dài và số video ngắn đã tạo; nếu video dài lỗi thì có dòng lỗi "Long video creation failed", Shorts vẫn được tính. |  | #244 |  |
| 1.5 | Kiểm tra một ngày nghỉ (nếu lịch có ngày nghỉ khác Chủ nhật) trong lịch. | Ngày nghỉ vẫn không tạo video và báo cáo ghi 0 video dài, 0 video ngắn như trước đây. |  | #244 |  |

## Kênh Drama: chọn truyện theo chuyên mục của từng thứ trong tuần (#244)

Khi bật kế hoạch chuyên mục, mỗi video Drama lấy truyện điểm cao nhất thuộc chuyên mục của ngày đăng dự kiến (thứ 2: tinh_cam, thứ 3: gia_dinh, thứ 4: tra_dua, thứ 5: cong_so, thứ 6: ai_sai, thứ 7: gia_dinh, Chủ nhật: tinh_cam).

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 2.1 | Với DRAMA_CATEGORY_PLAN_ENABLED=1, cho kênh Drama dựng một video và xem ngày đăng dự kiến cùng chuyên mục của truyện được chọn. | Truyện được chọn thuộc đúng chuyên mục của thứ trong tuần của ngày đăng (ví dụ ngày đăng là thứ 4 thì truyện thuộc chuyên mục tra_dua) và là truyện điểm cao nhất trong chuyên mục đó. **Lưu ý:** Tính năng mặc định tắt; cần Ốp Dev bật trên môi trường Dev. | ★ | #244 |  |
| 2.2 | Giữ nguyên cấu hình, tạm không còn truyện đã duyệt của một chuyên mục (ví dụ nhờ Ốp Dev để kho chuyên mục ai_sai trống) rồi dựng video cho ngày thứ 6. | Hệ thống không bỏ qua ngày đó mà lấy truyện điểm cao nhất trong toàn bộ truyện đã duyệt, đồng thời có dòng báo cáo dạng "thiếu truyện chuyên mục ... ". | ★ | #244 |  |
| 2.3 | Tắt DRAMA_CATEGORY_PLAN_ENABLED (đặt 0) rồi dựng một video Drama. | Cách chọn truyện trở về như cũ (xoay vòng phong cách kể, chọn theo kho cũ), không còn chọn theo chuyên mục của thứ. **Lưu ý:** Dùng để chắc chắn tính năng mới không ảnh hưởng khi tắt. |  | #244 |  |
| 2.4 | Mở trang Dev, mục "Viết lại kịch bản (Dev)", bấm "Chạy xem trước". | Xem trước chạy xong và hiển thị kết quả xử lý kịch bản bình thường, không báo lỗi mới. **Lưu ý:** Câu trả lời của model được ghi sẵn: chỉ kiểm cách xử lý kết quả, không kiểm chất lượng văn. |  | #244 |  |

## Chạy thử không bị ảnh hưởng bởi file cấu hình .env của máy (#242)

Khi chạy bộ kiểm thử, ứng dụng không còn đọc file .env thật của máy, nên kết quả kiểm thử không phụ thuộc cấu hình từng máy; khi chạy ứng dụng thật vẫn đọc .env như cũ.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 3.1 | Mở trang Dev hoặc chạy bình thường một video Drama/giọng đọc trên môi trường Dev sau khi triển khai đợt này. | Giọng đọc, tốc độ đọc và các thiết lập lấy từ cấu hình thật của môi trường vẫn đúng như trước (không bị trở về giá trị mặc định). **Lưu ý:** Đây là kiểm gián tiếp để chắc chắn ứng dụng thật vẫn đọc .env. |  | #242 |  |

## Hạ tầng, không cần thử trên giao diện

- **#242** Make ContentCreator's test results independent of host .env files. On Dec 21 roughly nine Drama/voice-assignment tests failed because load_dotenv(over: Chỉ đổi cách chạy kiểm thử tự động (không đọc file .env thật của máy khi chạy test), không có màn hình hay thao tác mới; kiểm gián tiếp bằng kết quả CI xanh và việc ứng dụng thật trên Dev vẫn dùng đúng giọng/tốc độ đã cấu hình.

---

_Fleet tự lập file này sau khi chủ nhân duyệt đợt; Dev chỉ được triển khai khi file đã có._
