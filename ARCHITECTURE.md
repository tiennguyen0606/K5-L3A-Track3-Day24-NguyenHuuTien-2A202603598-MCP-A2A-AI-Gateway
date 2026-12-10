# Kiến trúc Day 24 · Track 3

## 1. Tổng quan

`day24 run` đọc từng case rồi gọi `solve_case`. Coordinator lấy mã đơn từ phạm vi đã khai báo và dùng lời khiếu nại để chọn miền cần điều tra. Specialist lấy dữ liệu qua MCP Evidence Gateway. Coordinator tập hợp kết quả, verifier kiểm điều kiện nhất quán, rồi CLI ghi output và hoàn tất trace. Quyết định dựa trên luật xác định và không cần LLM.

## 2. Phạm vi của từng agent

| Agent | Đầu vào | Công cụ MCP | Bàn giao |
|---|---|---|---|
| Coordinator | Case, dữ liệu chuyên môn | | Kết luận nháp và danh sách thực thể |
| Order | Mã đơn, mã seller từ item | `get_order`, `get_order_items`, `get_seller` | Trạng thái đơn, item, hạn bàn giao và seller |
| Payment | Mã đơn | `get_payments` | Các khoản đã capture và tham chiếu thanh toán |
| Shipment | Mã đơn | `get_shipment` | Mốc bàn giao, giao hàng và hãng vận chuyển |
| Refund | Mã đơn thuộc khiếu nại hoàn tiền | `get_refunds` | Trạng thái và các mốc xử lý refund |
| Policy | Chủ đề nghiệp vụ hoặc xung đột | `get_policy` | Quy tắc áp dụng theo chủ đề |
| Verifier | Kết luận nháp, dữ liệu và refs trong case | | Quyết định giữ kết luận hoặc chuyển kiểm tra thủ công |

## 3. Giao tiếp giữa các agent

Các vai trò chạy trong cùng tiến trình. Một lần giao việc gồm `case_id`, tool và đối số cần thiết. Trace ghi `task_assigned`, `tool_result_consumed` khi có evidence và `handoff` về coordinator. Mỗi nhánh chạy tuần tự đến khi đủ dữ liệu hoặc gặp lỗi không thể phục hồi. Handoff dùng mã trạng thái và ref để nối sự kiện mà không đưa lời khách hay dữ liệu cá nhân vào trace.

## 4. Vòng đời evidence

Client kiểm schema envelope ngay khi nhận kết quả qua MCP. Workflow chỉ lưu các envelope của case đang chạy, dùng dữ liệu trong quyết định và trích dẫn ref do server cấp. Chữ ký cache bao gồm mã case, tên tool và đối số. CLI xóa cache của case sau khi xử lý. Bước đóng gói và xác minh kiểm tra provenance của ref bằng audit.

## 5. Xử lý lỗi

| Tình huống | Hành vi | Dấu vết |
|---|---|---|
| Timeout, 5xx hoặc 429 | Gateway thử tối đa 3 lần, dùng backoff và jitter. Hết lượt thì CLI tạo fallback cho case. | Handoff lỗi và `FALLBACK_TOOL_TRANSIENT` |
| Đơn trả `found=false` | Giữ ref chứng minh nguồn không tìm thấy đơn và chuyển kiểm tra thủ công. | `EVIDENCE_NOT_FOUND` và verifier |
| Response sai contract | Gateway dừng và CLI tạo fallback. | `FALLBACK_TOOL_INVALID_RESPONSE` |
| Ngày giao lệch giữa order và shipment | Hỏi policy `data_sources`, ghi nguồn ưu tiên và áp ngày từ nguồn đó. | Evidence của hai nguồn, policy và `data_conflicts` |
| Dữ liệu thiếu hoặc kết luận bất nhất | Hoàn 0 BRL, confidence thấp, chuyển kiểm tra thủ công. | Verifier ghi kết quả kiểm tra |

## 6. Invariant của verifier

Verifier đối chiếu ref với các envelope đã nhận trong case, đối chiếu mã thực thể, tính lại tổng refund theo cent và kiểm tra quan hệ giữa trạng thái, số tiền, hành động và confidence. CLI kiểm schema của kết quả và xác nhận mã case trước khi ghi file. Xác minh bài nộp đối chiếu refs với audit theo mã sinh viên và mã case.

## 7. Tái lập

Dùng Python 3.11 trở lên và cài `.[dev]` theo khoảng phiên bản trong `pyproject.toml`. Workflow xử lý một case tại một thời điểm. Chạy `day24 build-world --olist data/olist` sau khi tải dữ liệu đúng phiên bản, rồi chạy `day24 validate-inputs`. Thí nghiệm dùng server local tại ba mức fault 0, 0.05 và 0.2. Lỗi tiêm có thành phần ngẫu nhiên nên số retry có thể đổi giữa các lần chạy. Lần cuối dùng fault 0, sau đó chạy `day24 package` và `day24 verify --mssv 2A202603598`.
