# Checklist nghiệm thu đợt Dev — ContentCreator

**PR #254, #256 — Arctic Shift recovery and Drama Shorts covers**

- **Đợt:** `dev-4cbcb9e0ca-39`, commit `5ce9095a4fda`
- **PR trong đợt (2):** [#254](https://github.com/phuongphh/ContentCreator/pull/254), [#256](https://github.com/phuongphh/ContentCreator/pull/256)
- **Lập lúc:** 31/12/2026 17:31 (giờ Việt Nam), Claude viết từ PR của đợt, Fleet kiểm số PR
- **Đánh dấu:** điền ✅ hoặc ❌ vào cột *Kết quả* (sửa file ngay trên GitHub), ghi chú lỗi bên cạnh.

## Cách dùng danh sách này

Đợt này gồm 2 PR, cả hai đều thay đổi chủ yếu ở phía chạy ngầm (báo cáo Telegram buổi sáng, hàng đợi đăng video và ảnh bìa trên YouTube), không có màn hình mới trên trang Dev. PR #254 xử lý nguồn Arctic Shift (tạm ngừng khi hỏng, kiểm tra mỗi ngày, tự quay lại khi hoạt động). PR #256 thêm ảnh bìa cho video Drama Shorts mới đăng lên YouTube, mặc định TẮT. Không có PR hạ tầng thuần; các mục có demo=true là mục nên thử trước.
Mục có **★** là mục nên thử trước.

- Cần quyền xem báo cáo Telegram buổi sáng của pipeline Dev và xem kênh YouTube Drama dùng để thử.
- Thử #254: cần bật ARCTIC_ENABLED=1 trên Dev; nếu có dòng ARCTIC_ENABLED=0 thì mục Arctic sẽ không chạy gì (đúng thiết kế). Dòng ARCTIC_ENABLED=0 đang có trên Production từ 29/12 và phải gỡ sau khi triển khai thay đổi này.
- Thử #254: để thấy trường hợp nguồn hỏng và hồi phục, cần nhờ Ốp Dev mô phỏng hoặc chờ lúc nguồn Arctic Shift thực sự lỗi; nếu không thì chỉ kiểm được ngày thường (nguồn chạy tốt).
- Thử #256: cần bật DRAMA_COVER_ENABLED=1 trên Dev, kết nối Pexels và YouTube còn hoạt động, và có ít nhất một video Drama mới xếp hàng đăng sau khi bật cờ.
- Video Drama đã đăng hoặc đã xếp hàng trước khi bật cờ cover sẽ không được gắn ảnh bìa (không bù ngược) — đây là hành vi đúng, không phải lỗi.
- Không có lỗi đã biết nào của đợt này được PR khác sửa (not_in_batch trống).

## Arctic Shift: tạm ngừng khi hỏng, kiểm tra mỗi ngày, tự quay lại (#254)

Khi cả dịch vụ Arctic Shift sập, hệ thống ghi nhớ ngày hỏng, báo một lần trong báo cáo Telegram và không coi là lỗi của lượt chạy; mỗi ngày chỉ gửi một yêu cầu thăm dò nhỏ, khi có bài thật trả về thì tự thu thập lại.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 1.1 | Bật ARCTIC_ENABLED=1 trên Dev, chạy một lượt hằng ngày khi Arctic Shift hoạt động bình thường, rồi đọc báo cáo Telegram buổi sáng. | Báo cáo không có dòng báo Arctic hỏng; việc thu thập truyện từ Arctic chạy như trước. |  | #254 |  |
| 1.2 | Khi Arctic Shift đang sập (5xx, hết thời gian chờ hoặc bị giới hạn 429; nhờ Ốp Dev mô phỏng nếu cần), chạy lượt hằng ngày và đọc báo cáo Telegram. | Báo cáo ghi một lần rằng nguồn Arctic đang hỏng kèm ngày bắt đầu hỏng; lượt chạy không có dòng lỗi nào về Arctic. | ★ | #254 |  |
| 1.3 | Chạy lượt hằng ngày thêm một hoặc hai ngày nữa khi nguồn vẫn hỏng. | Báo cáo không lặp lại cảnh báo hỏng mỗi ngày; hệ thống chỉ thăm dò nhẹ một lần mỗi lượt, kể cả ngày bỏ qua thu thập vì đã đủ kho truyện. |  | #254 |  |
| 1.4 | Sau khi Arctic Shift sống lại và trả bài thật, chạy lượt hằng ngày kế tiếp và đọc báo cáo Telegram. | Báo cáo thông báo nguồn đã hoạt động lại; việc thu thập tiếp tục từ vị trí đã lưu, truyện mới từ Arctic xuất hiện trở lại. | ★ | #254 |  |
| 1.5 | Khi Arctic Shift trả lời được nhưng không có bài nào (rỗng), chạy lượt hằng ngày. | Không coi là đã hồi phục: báo cáo vẫn xem nguồn là đang hỏng, không báo 'hoạt động lại'. |  | #254 |  |
| 1.6 | Khi Arctic Shift từ chối yêu cầu (lỗi 4xx như 400 hoặc 403; nhờ Ốp Dev mô phỏng), chạy lượt hằng ngày. | Đây vẫn hiện như một lỗi nhìn thấy được trong báo cáo, không bị ghi nhận là 'nguồn tạm hỏng'. |  | #254 |  |
| 1.7 | Đặt ARCTIC_ENABLED=0 rồi chạy lượt hằng ngày. | Không thu thập và cũng không thăm dò Arctic; báo cáo không nhắc gì đến Arctic. **Lưu ý:** Production đang để ARCTIC_ENABLED=0 từ 29/12; cần gỡ dòng này sau khi triển khai. |  | #254 |  |

## Ảnh bìa cho video Drama Shorts trên YouTube (#256)

Video Drama mới đăng lên YouTube sẽ được gắn ảnh bìa lấy từ Pexels theo nội dung truyện, thực hiện sau khi YouTube xử lý xong video. Tính năng mặc định tắt (DRAMA_COVER_ENABLED).

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 2.1 | Giữ DRAMA_COVER_ENABLED ở mặc định (tắt), để một video Drama xếp hàng và đăng lên YouTube. | Video đăng bình thường với ảnh bìa mặc định của YouTube; không có thông báo Telegram về ảnh bìa và không có yêu cầu đặt ảnh bìa nào. |  | #256 |  |
| 2.2 | Bật DRAMA_COVER_ENABLED=1, xếp hàng một video Drama mới cho kênh YouTube Drama, đợi tới giờ đăng. | Video đăng thành công như bình thường; việc đặt ảnh bìa không làm đăng bị lỗi, bị đăng lại hay bị hoãn. | ★ | #256 |  |
| 2.3 | Sau khi video đăng, đợi YouTube xử lý xong video (có thể vài phút) rồi mở video đó trên YouTube hoặc YouTube Studio. | Video có ảnh bìa tuỳ chỉnh với ảnh nền từ Pexels sát nội dung truyện, đọc rõ trên cả điện thoại và máy tính; ảnh bìa chỉ được đặt một lần. | ★ | #256 |  |
| 2.4 | Đăng liên tiếp vài video Drama khác nhau rồi so sánh ảnh bìa. | Ảnh nền không lặp lại với các ảnh bìa gần nhất; mỗi video có hình nền khác nhau. |  | #256 |  |
| 2.5 | Kiểm tra video Drama đã đăng hoặc đã xếp hàng từ trước khi bật cờ. | Các video này không bị gắn ảnh bìa mới (không bù ngược). |  | #256 |  |
| 2.6 | Thử với kênh YouTube chưa được xác minh để đặt ảnh bìa tuỳ chỉnh (nhờ Ốp Dev mô phỏng nếu cần). | Video vẫn đăng bình thường; hệ thống báo qua Telegram cần xác minh kênh (liên kết youtube.com/verify) thay vì lặp lại thất bại vô hạn. **Lưu ý:** Chỉ kiểm được nếu kênh dùng thử chưa xác minh. |  | #256 |  |
| 2.7 | Thử khi Pexels hoặc YouTube lỗi tạm thời (nhờ Ốp Dev mô phỏng). | Việc đặt ảnh bìa tự thử lại tối đa vài lần trong 24 giờ sau khi đăng; không làm ảnh hưởng đến các video khác đang chờ đăng. |  | #256 |  |

---

_Fleet tự lập file này sau khi chủ nhân duyệt đợt; Dev chỉ được triển khai khi file đã có._
