# MCP Apps · Duyệt hồ sơ

Chạy từ gốc repo sau khi có `outputs/` và `traces/trace.jsonl` do `day26 run` tạo:

```powershell
python -m uvicorn advanced.mcp_apps.host:app --host 127.0.0.1 --port 8021
```

Mở http://127.0.0.1:8021. Chọn một hồ sơ để xem kết luận, bên chịu trách nhiệm, dòng tiền, xung đột dữ liệu và trace. Chọn lý do rồi bấm **Đánh dấu**. Server chỉ ghi đánh dấu vào `review/flags.jsonl`. Mỗi cặp mã hồ sơ và lý do được ghi một lần khi chạy một tiến trình server.

Host demo dùng MCP client in-process, đọc HTML từ `ui://case-review/review.html`, rồi mở trong iframe sandbox. Host chuyển các thông báo JSON-RPC Tool Input và Tool Result vào iframe và cho iframe gọi `flag_case`. Để dùng từ host MCP Apps khác, cấu hình lệnh stdio `python -m advanced.mcp_apps.server` với thư mục làm việc là gốc repo. Tool `review_case` có nội dung text cho client chỉ hỗ trợ MCP cơ bản. Host đọc cờ `visibility=["app"]` để giới hạn tool đánh dấu đến app UI.

```powershell
python -m pytest -q advanced/mcp_apps
```

Test dùng `Client(server)` để kiểm metadata, MIME, liên kết ref, từ chối mã case sai định dạng và tính idempotent của đánh dấu.
