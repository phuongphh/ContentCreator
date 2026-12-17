# Checklist nghiệm thu đợt Dev — ContentCreator

**PR #237 — Sửa lọc/park kho truyện drama (đọc danh sách video một lần, giao dịch ghi ngắn, báo cáo chỉ xem = ghi)**

- **Đợt:** `dev-1f1c66a8da-33`, commit `98124705fde2`
- **PR trong đợt (1):** [#237](https://github.com/phuongphh/ContentCreator/pull/237)
- **Lập lúc:** 18/12/2026 02:26 (giờ Việt Nam), Claude viết từ PR của đợt, Fleet kiểm số PR
- **Đánh dấu:** điền ✅ hoặc ❌ vào cột *Kết quả* (sửa file ngay trên GitHub), ghi chú lỗi bên cạnh.

## Cách dùng danh sách này

Đợt này gồm 1 PR (#237), sửa công cụ dòng lệnh lọc/cất (park) kho truyện drama: đọc danh sách video một lần, ghi trong một giao dịch ngắn, và chế độ chỉ xem (dry-run) không ghi gì. Không có thay đổi nào trên giao diện web; PR này là công cụ chạy bằng lệnh nên chủ sản phẩm kiểm qua kết quả in ra và số liệu kho truyện. Không có PR hạ tầng thuần. Các mục có demo=true là mục nên thử trước.
Mục có **★** là mục nên thử trước.

- Cần quyền chạy lệnh trên máy chủ Dev (thư mục content-pipeline) với cơ sở dữ liệu Dev có kho truyện drama.
- Nên có dữ liệu mẫu: nhiều truyện drama trạng thái đã duyệt/chờ, một số có điểm upvote gốc thấp hơn ngưỡng, một số cao hơn, và vài truyện đã có video (bản nháp, và một video ở trạng thái failed).
- Nên sao lưu cơ sở dữ liệu Dev trước khi chạy với --apply.
- Không có lỗi đã biết nào được ghi nhận cho đợt này (không có PR nào trong danh sách ngoài đợt).

## Công cụ cất truyện drama (park) - chế độ chỉ xem (#237)

Chạy lệnh park không kèm --apply chỉ báo cáo, không ghi gì vào dữ liệu.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 1.1 | Chạy lệnh park không có --apply trên kho truyện drama Dev (ghi lại số lượng truyện theo nhóm trước đó). | Công cụ in bảng đếm 'Trước' và 'Sau' dự kiến, rồi dòng 'Chạy lại với --apply để ghi thay đổi.' Chạy xong nhanh, không treo. | ★ | #237 |  |
| 1.2 | Sau lệnh chỉ xem, kiểm lại số lượng truyện theo trạng thái trong kho. | Số liệu y hệt trước khi chạy: không truyện nào bị đổi trạng thái. | ★ | #237 |  |

## Công cụ cất truyện drama (park) - chế độ ghi thật (--apply) (#237)

Với --apply, truyện điểm thấp bị cất (parked), truyện đủ điểm được đặt lại về 'pending', truyện đang có video hiệu lực được bỏ qua.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 2.1 | Chạy lệnh park với --apply trên kho có nhiều truyện (vài trăm). | Chạy hoàn tất nhanh, không báo lỗi khoá cơ sở dữ liệu; bảng 'Sau' khớp với dự kiến của lần chạy chỉ xem trước đó. | ★ | #237 |  |
| 2.2 | Kiểm các truyện có điểm upvote gốc thấp hơn ngưỡng sau khi chạy. | Các truyện này có trạng thái 'parked'. |  | #237 |  |
| 2.3 | Kiểm các truyện đủ điểm sau khi chạy. | Trạng thái 'pending', không còn điểm rubric và nội dung viết lại (đã được xoá để làm lại). |  | #237 |  |
| 2.4 | Kiểm truyện đã có video ở trạng thái bản nháp (không phải failed/rejected). | Truyện giữ nguyên trạng thái cũ, không bị cất hay đặt lại; được liệt vào nhóm bỏ qua do có video. | ★ | #237 |  |
| 2.5 | Kiểm truyện chỉ có video ở trạng thái failed hoặc rejected. | Truyện vẫn được xử lý bình thường (cất hoặc đặt lại theo điểm), không bị bỏ qua. |  | #237 |  |
| 2.6 | Chạy lại lệnh park --apply lần thứ hai ngay sau đó. | Chạy ổn, không lỗi, không thay đổi thêm ngoài kết quả lần đầu. |  | #237 |  |

## Trường hợp lỗi khi đọc thông tin video (#237)

Nếu không đọc được video, công cụ phải dừng hẳn thay vì coi như 'không có video'.

| # | Làm gì | Kết quả mong đợi | Demo | PR | Kết quả |
| --- | --- | --- | --- | --- | --- |
| 3.1 | Tạo tình huống không đọc được video (ví dụ tạm đổi tên bảng videos trên bản sao cơ sở dữ liệu Dev, hoặc khoá cơ sở dữ liệu) rồi chạy park --apply. | Công cụ in dòng 'LỖI: Không đọc được thông tin video: ... Không ghi thay đổi nào.' và thoát với mã lỗi khác 0. **Lưu ý:** Chỉ thử trên bản sao, không thử trên dữ liệu Dev đang dùng. | ★ | #237 |  |
| 3.2 | Sau lỗi trên, kiểm số lượng truyện theo trạng thái. | Không truyện nào bị đổi trạng thái. |  | #237 |  |

---

_Fleet tự lập file này sau khi chủ nhân duyệt đợt; Dev chỉ được triển khai khi file đã có._
