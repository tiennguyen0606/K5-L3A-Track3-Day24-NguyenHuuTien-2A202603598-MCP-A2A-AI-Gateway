# AG-UI · Điều tra trực tiếp và hỏi tiếp

Từ thư mục gốc repo, dùng môi trường Python của bài lab và cài SDK bonus:

```powershell
python -m pip install -e ".[dev,advanced]"
day24 mock-server --fault-rate 0.05 --port 8020
```

Mở terminal thứ hai, dùng cùng môi trường Python và cùng `.env`:

```powershell
$env:MCP_ENDPOINT = "http://127.0.0.1:8020/mcp"
python -m advanced.ag_ui.server
```

Mở http://127.0.0.1:8022, chọn hồ sơ và bấm **Chạy điều tra**. Mỗi lần gateway retry, timeline hiển thị số retry của tool sau khi lời gọi kết thúc. Lỗi 5% được tiêm ngẫu nhiên nên có thể chạy lại vài lần để thấy retry. Khi đã có kết quả, hỏi **Hoàn bao nhiêu?**, **Ai chịu trách nhiệm?** hoặc **Bằng chứng nào?**

Endpoint `POST /run` nhận `RunAgentInput`. Để điều tra, đặt `forwardedProps.case_id`. Để hỏi tiếp, gửi một tin nhắn `user` với cùng `threadId`, `runId` mới và `forwardedProps` rỗng. Backend dùng AG-UI SDK để phát SSE, ghi trace vào `traces/agui-trace.jsonl` và giữ tối đa 128 kết quả gần nhất trong bộ nhớ của tiến trình. Khi browser ngắt kết nối giữa chừng, server hủy tác vụ điều tra. Khi khởi động lại server, cần chạy lại case trước khi hỏi tiếp.

```powershell
python -m pytest -q advanced/ag_ui
```

Test kiểm thứ tự sự kiện, áp dụng JSON Patch, đường đi của retry, hỏi tiếp dựa trên output và kết thúc bằng `RUN_ERROR` nếu workflow lỗi.
