# AGENTS.md — quy ước cho coding agent

File này phải dưới 8.000 byte: Fleet chỉ đưa cho agent 8 KB đầu của mỗi file ghi chú.
`CLAUDE.md` mô tả kiến trúc đầy đủ (hơn 100 KB) — chỉ xin đọc khi thật cần.
Code nằm trong `content-pipeline/`; mọi đường dẫn dưới đây tính từ thư mục đó.

## CI chạy gì

- `.github/workflows/ci.yml` chạy `unittest` discovery: `tests/test_*.py`, Python 3.11,
  `PYTHONPATH=.`. **Không có pytest.** Test viết kiểu pytest (hàm rời, fixture,
  `pytest.raises`, `monkeypatch`, `tmp_path`) KHÔNG được chạy hoặc lỗi import.
- Test mới phải là lớp `unittest.TestCase`, dùng `unittest.mock.patch`, `tempfile`.
- Test không được gọi mạng, không gọi API thật (Anthropic, Telegram, Reddit, HF, Pexels…),
  không cần file `.env`. Mọi lời gọi ngoài phải được patch.
- Test dùng DB: tạo SQLite tạm, patch `config.DB_PATH`, gọi `storage.migrate.migrate_up()`
  (xem cách làm trong `tests/test_stories.py`).
- Bạn không chạy được test. Vì vậy đọc file test có sẵn của module bạn sửa trước khi viết.

## Sửa module nào thì đọc và sửa test nào

Khi thay đổi làm đổi hành vi mặc định của một module, file test có sẵn của nó phải nằm
trong danh sách file bạn sửa NGAY TỪ KẾ HOẠCH (danh sách đó không mở rộng được về sau).

| Module (byte) | Test có sẵn (byte) |
| --- | --- |
| `main_drama.py` (32K) | `tests/test_main_drama.py` (37K) |
| `processors/drama_rewriter.py` (37K) | `tests/test_drama_rewriter.py` (47K), `tests/test_drama_quality.py` |
| `processors/drama_scorer.py` (13K) | `tests/test_drama_scorer.py`, `tests/test_drama_scorer_v2.py` |
| `processors/drama_compiler.py` (8K) | `tests/test_drama_compiler.py` |
| `storage/stories.py` (28K) | `tests/test_stories.py`, `tests/test_story_dedupe.py` |
| `storage/stock_filter.py` (7K) | `tests/test_stock_filter.py` |
| `storage/migrations/*.sql` | `tests/test_migrate.py` (15K) |
| `scheduler/post_scheduler.py` (32K) | `tests/test_post_scheduler.py` (22K) |
| `collectors/hf_drama_importer.py` (35K) | `tests/test_hf_drama_importer.py` (27K) |
| `collectors/arctic_drama_collector.py` (11K) | `tests/test_arctic_drama_collector.py` |
| `collectors/gsheet_drama_importer.py` (10K) | `tests/test_gsheet_drama_importer.py` |
| `notifier/review_bot.py` (20K) | `tests/test_review_bot.py` (19K) |
| `notifier/telegram_bot.py` (63K) | `tests/test_telegram_*.py`, `tests/test_bot_watchdog.py` |
| `video/drama_composer.py` (30K) | `tests/test_drama_composer.py` (32K) |
| `config.py` (58K) | `tests/test_config_flags.py` |

Module khác: tìm `tests/test_<tên module>.py`.

## Luật hay bị vấp

1. **Tính năng mới mặc định TẮT.** Hành vi mới đặt sau một cờ cấu hình có giá trị
   mặc định giữ hành vi cũ, trừ khi story nói rõ phải bật. Nhờ vậy test có sẵn không hỏng.
   Nếu story yêu cầu đổi mặc định, sửa luôn test có sẵn trong cùng PR (thường là ghim
   giá trị cũ bằng `patch.object` trong `setUp`).
2. **Cấu hình mới KHÔNG thêm vào `config.py`.** File đó 58 KB và bị đọc trọn mỗi lần có
   trong danh sách sửa. Cờ và ngưỡng mới của track Drama đặt trong `config_drama.py`
   (cùng thư mục; chưa có thì tạo, dòng đầu `import os` và `import config` để `.env` đã
   được nạp), đọc bằng `os.getenv` với mặc định. Code dùng `import config_drama`; test ghim
   bằng `patch.object(config_drama, ...)`. Cấu hình đã có trong `config.py` thì để nguyên.
3. **Code mới ưu tiên file mới** (module mới + `tests/test_<module>.py` mới). File cũ chỉ
   sửa ở chỗ nối vào.
4. **Thêm nguồn vào bước collect của `main_drama`**: thêm stub cho hàm đó trong
   `tests/test_main_drama.py`, lớp `TestRunDaily.setUp` (làm như
   `collect_all_arctic` ở đó: patch trả 0), nếu không test sẽ gọi mạng thật và hỏng.
5. **Migration**: file `storage/migrations/NNN_<tên>.sql` đi kèm `NNN_<tên>_down.sql`.
   Bản down phải gỡ MỌI thứ bản up thêm (index trước, rồi `ALTER TABLE ... DROP COLUMN`).
   `tests/test_migrate.py` chạy down rồi up lại. Số NNN tiếp theo số lớn nhất đang có.
6. **Prompt** nằm ở `prompts/<module>/<tên>.<version>.txt`, nạp qua
   `processors.prompt_loader.load_prompt`. Đổi prompt = thêm file version mới, không sửa
   file version cũ. CI so với nhánh gốc và báo đỏ khi một version đã phát hành bị sửa hay xoá.
7. **Gọi Claude** qua `claude_compat` (`request_options`, `reply_text`), không đọc
   `content[0].text`. Ghi token qua `processors.ai_usage.log_token_usage`. Quy token ra USD
   chỉ bằng `analytics.pricing.cost_usd`; không tự ghi giá model ở code hay biến cấu hình
   khác (`tests/test_model_prices.py` chặn). Giá bạn nhớ có thể đã cũ.
8. **Trạng thái story** (`stories.status`) chỉ cập nhật qua `storage.stories.update_status`
   với field trong allowlist của nó.
9. Chỉ dùng thư viện chuẩn và các gói đã có trong `requirements.txt`. Không thêm dependency.
10. Lỗi của một nguồn hay một story không được làm sập cả lần chạy: bắt lỗi, log, đi tiếp.

## Ngoài phạm vi của agent

- Không sửa `CLAUDE.md`, `AGENTS.md`, `README.md` ở gốc, `.github/**`, `ops/**`, và mọi
  file `.env` thật. Module mới cần ghi vào tài liệu thì liệt kê trong phần tóm tắt của PR.
- `content-pipeline/launchd/**` và `content-pipeline/.env.example` (file mẫu, không chứa bí mật)
  chỉ sửa khi story yêu cầu rõ việc đó.
- Không đổi lịch đăng (`CADENCE`), không đổi kênh trong `channels.py`, trừ khi story yêu cầu.

## Khi việc quá lớn

Nếu phải đọc hơn khoảng 100 KB file hoặc viết hơn khoảng 35.000 ký tự, đừng viết dở:
nói rõ cần chia ở đâu (theo file lớn, hoặc tách "thêm sau cờ tắt" khỏi "bật mặc định").
