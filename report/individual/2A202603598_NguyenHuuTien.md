# Báo cáo Day 26 · Track 3 · Nguyễn Hữu Tiến · 2A202603598

Fork hiện tại: https://github.com/tiennguyen0606/K5-L3A-Track3-Day24-NguyenHuuTien-2A202603598-MCP-A2A-AI-Gateway

## 0. Dự đoán trước thí nghiệm

Commit dự đoán: `c2a369b` (10:50:22 ngày 10/12/2026, UTC+7).

Giả sử khoảng 400 yêu cầu MCP cho 100 case, xác suất lỗi độc lập và tối đa 3 lần thử cho mỗi yêu cầu. Retry kỳ vọng xấp xỉ 400 × (F + F²), còn số yêu cầu hết lượt thử xấp xỉ 400 × F³. Nhiều yêu cầu lỗi có thể thuộc cùng case.

| Điều kiện | Dự đoán retries | Dự đoán fallback_cases |
|---|---:|---:|
| fault=0 | 0 | 0 |
| fault=0.05 | khoảng 21 | 0 |
| fault=0.2 | khoảng 96 | khoảng 3 |

Dự đoán khớp ở fault=0. Ở fault=0.05, đo được 22 retry so với khoảng 21 dự đoán và có 1 fallback thay vì 0. Case `L3A_MOCK_070` gặp 503 cả 3 lần khi gọi `get_order`. Ở fault=0.2, số fallback khớp dự đoán 3, còn số retry thấp hơn 14 lượt so với dự đoán 96. Lần này chỉ có 358 request so với 400 giả định, cộng với biến động do lỗi tiêm ngẫu nhiên.

## 1. Thí nghiệm độ bền

Số từ `results/runs.csv`. Ba điều kiện dùng chung workflow `1456a3b7d50c` và cùng bộ 100 case.

| note | workflow_sha | requests | server_calls | retries | failures | fallback_cases |
|---|---|---:|---:|---:|---:|---:|
| fault=0 | 1456a3b7d50c | 361 | 361 | 0 | 0 | 0 |
| fault=0.05 | 1456a3b7d50c | 358 | 380 | 22 | 1 | 1 |
| fault=0.2 | 1456a3b7d50c | 358 | 440 | 82 | 3 | 3 |
| final | 1456a3b7d50c | 361 | 361 | 0 | 0 | 0 |

- Ở fault=0.05, 99/100 case tránh được fallback do gateway. Ở fault=0.2, 97/100 case tránh được loại fallback này. Trong lần đo, fallback xuất hiện ngay từ fault=0.05.
- Với 0 cache hit ở cả hai mức có lỗi, retry làm số lượt gọi server vượt số request lần lượt 22 và 82 lượt ở fault=0.05 và fault=0.2.
- Ở fault=0.2, `L3A_MOCK_001` hết lượt gọi `get_order_items`, `L3A_MOCK_044` hết lượt gọi `get_policy`, và `L3A_MOCK_059` hết lượt gọi `get_payments`. CLI chuyển 3 case sang `insufficient_evidence` với confidence 0.2, hoàn 0 BRL và yêu cầu kiểm tra thủ công.
- Lần `development smoke (fault=0)` kiểm tra schema và độ bao phủ nhánh trong lúc phát triển. Sau lần thử, verifier được cập nhật để đối chiếu mã thực thể trực tiếp từ evidence. Ba mức lỗi và lần `final` đều dùng bản cập nhật. Lần `final` chạy lại với fault=0 để gói output và trace ổn định vào ZIP.

## 2. Naive so với resilient

Kết quả chạy `day26 simulate`. Cột Calls ghi tổng số lần gọi của từng chế độ theo kịch bản.

| Kịch bản | Naive | Calls | Resilient | Calls | Retry | Dedup | Provider |
|---|---|---:|---|---:|---:|---:|---|
| happy_path | OK | 4 | OK | 4 | 0 | 0 | — |
| transient_timeout | CRASH | 2 | OK | 3 | 1 | 0 | — |
| server_503_twice | CRASH | 1 | OK | 4 | 2 | 0 | — |
| hung_call | OK | 2 | OK | 3 | 1 | 0 | — |
| full_outage | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| not_found | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| bad_response | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| duplicate_calls | OK | 5 | OK | 2 | 0 | 3 | — |
| llm_primary_down | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_bad_json | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| llm_all_down | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Ở `server_503_twice`, naive dừng ngay ở lần gọi đầu tiên. `ResilientGateway` phân loại 503 là lỗi tạm thời và retry 2 lần, sau đó kịch bản hoàn tất với 4 lượt gọi tổng cộng. Ở `duplicate_calls`, cache và cơ chế gộp request cùng idempotency key giảm số lượt gọi từ 5 xuống 2.

## 3. Phân tích ba case

Các ref dưới đây lấy từ trace của lần `final`, có trong gói nộp. Workflow của lần nộp có SHA `1456a3b7d50c`.

### 3.1 L3A_MOCK_007 · Thiếu evidence

Khách báo đã thanh toán rồi không nhận được thông tin tiếp theo. Order agent gọi `get_order` và nhận `found=false` với ref `ev_MOCK_cLj1Sk9ju2jQuP-ExqikN2VCS-O6wE_P`. Thiếu bản ghi đơn để đối chiếu thanh toán, nên kết luận là `insufficient_evidence`, confidence 0.2, hoàn 0 BRL và chuyển kiểm tra thủ công.

### 3.2 L3A_MOCK_022 · Xung đột ngày giao

Khách báo giao trễ 11 ngày. Order agent gọi `get_order` (ref `ev_MOCK_0rOroMHbOBf31WCd_pvmpExHrAzW-sFH`) và `get_order_items` (ref `ev_MOCK_LTIPUfiGnyOI7tSmYZnhbdS1nukBFWk-`). Shipment agent gọi `get_shipment` (ref `ev_MOCK_ZB1ad4TEH36Yqgm4S3CnDZknpEzate3O`). Ngày giao ở hai nguồn khác nhau. Policy agent gọi `get_policy(late_delivery)` (ref `ev_MOCK_U_xZtxw1i9Jh3UHQ6Da0vcpWs4IWbkFn`) và `get_policy(data_sources)` (ref `ev_MOCK_DNe1lkro_y--Z_sgdHUeThKT4ETkVB1T`).

Ngày giao theo hãng vận chuyển là 18/05/2017, trễ 6 ngày lịch so với ngày hẹn 12/05/2017. Đơn bàn giao ngày 04/05/2017, sau hạn 26/04/2017 của item. Kết luận `late_delivery_seller` với confidence 0.90 và hoàn toàn bộ phí vận chuyển 32.65 BRL. `data_conflicts` ghi chọn `shipment` theo chính sách ưu tiên tracking.

### 3.3 L3A_MOCK_005 · Chưa xác định được bên chịu trách nhiệm

Khách báo hết hàng nhưng vẫn bị trừ tiền. Order agent gọi `get_order` (ref `ev_MOCK_cfiWuZUOzv6PKrCZCIspWM2hiEsM64hb`) và `get_order_items` (ref `ev_MOCK_zMF96qGylP0aws9-VXXZpSJchDm1sF-Q`). Payment agent xác nhận khoản capture 245.66 BRL qua `get_payments` (ref `ev_MOCK_qRxxj-fbQp-6ruhWwjXQg8aX_h3f537x`). Policy agent lấy quy tắc hoàn đủ tiền qua `get_policy(refund)` (ref `ev_MOCK_BSXKW71Ge8qEf_vnlhYBvjJM9f4YKCDa`).

Trạng thái `unavailable` và capture đủ để kết luận `unavailable_order_paid`, confidence 0.96 cho nhãn chính, và hoàn 245.66 BRL. Danh sách item rỗng nên bên chịu trách nhiệm giữ ở `unknown`. Muốn quy trách nhiệm cho một seller cụ thể cần evidence ghi nhận liên kết giữa đơn và seller.

## 4. Giới hạn

| Phần mô phỏng | Hệ quả |
|---|---|
| Dữ liệu dựa trên Olist và bổ sung các lỗi có chủ đích | Tần suất từng nhãn trên 100 case phản ánh cách thiết kế bộ bài, nên không dùng để ước tính tỷ lệ sự cố của sàn thật. |
| Lời khiếu nại sinh theo mẫu | Quy tắc định tuyến từ khóa có thể bỏ sót câu mơ hồ, khiếu nại nhiều vấn đề hoặc cách diễn đạt khác mẫu. |
| Gateway local với lỗi tiêm ngẫu nhiên | Retry ở ba mức fault chỉ đo phản ứng trong môi trường local. Số liệu không dự đoán được outage kéo dài hay giới hạn tải thật. |
| Scorer dùng đáp án định sẵn | Độ khớp nhãn và số tiền trong lab không đo trải nghiệm xử lý khiếu nại hoặc chất lượng quyết định của nhân viên. |

## 5. Ghi nhận hỗ trợ

Dùng OpenAI Codex để đọc yêu cầu, triển khai workflow, kiểm tra các chính sách qua MCP, chạy thí nghiệm và soạn báo cáo từ kết quả thực tế. Tài liệu tham khảo gồm `README.md`, `CHECKPOINTS.md`, `RULES.md`, `RUBRIC.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `docs/resilience.md` và schema trong `contracts/`.

Kiểm tra trên Windows: pytest ở chế độ UTF-8 có 64 test đạt và 1 test lỗi ở phép so khớp đường dẫn trong test audit. Test chờ dấu gạch chéo xuôi, còn Windows trả về dấu gạch chéo ngược. CLI vẫn xác minh thành công cả 9 mục của bài nộp.

## 6. Bonus

### MCP Apps · Duyệt hồ sơ

Xem [hướng dẫn chạy](../../advanced/mcp_apps/README.md). Demo trên Chrome qua host MCP Apps đi kèm, dùng MCP client để đọc resource và gọi tool. Đã duyệt `L3A_MOCK_001`, `L3A_MOCK_007` và `L3A_MOCK_022`, rồi đánh dấu `L3A_MOCK_022` với mã `DATA_CONFLICT`. Test in-process kiểm metadata, MIME, liên kết evidence, mã case sai định dạng và việc đánh dấu lặp lại.

![MCP Apps hiển thị hồ sơ L3A_MOCK_022 sau khi đánh dấu xung đột dữ liệu](../../advanced/mcp_apps/demo.png)

### AG-UI · Điều tra trực tiếp và hỏi tiếp

Xem [hướng dẫn chạy](../../advanced/ag_ui/README.md). Với gateway ở `fault=0.05`, demo `L3A_MOCK_022` hoàn tất sau 1 retry, ghi 18 sự kiện workflow và trả lời “Hoàn bao nhiêu?” với 32.65 BRL từ output của cùng phiên. Test kiểm thứ tự SSE, JSON Patch, hỏi tiếp và kết thúc bằng `RUN_ERROR` khi solver lỗi. Trace demo ghi riêng ở `traces/agui-trace.jsonl`.

![AG-UI hiển thị lần retry và câu trả lời về tiền hoàn](../../advanced/ag_ui/demo.png)

Dùng OpenAI Codex để triển khai và viết test cho hai bài bonus, dùng Playwright với Chrome để kiểm thử giao diện và chụp ảnh demo.
