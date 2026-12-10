# Báo cáo Day 26 · Track 3 · Nguyễn Hữu Tiến · 2A202603598

Fork hiện tại: https://github.com/tiennguyen0606/K5-L3A-Track3-Day24-NguyenHuuTien-2A202603598-MCP-A2A-AI-Gateway

## 0. Dự đoán trước thí nghiệm

Giả sử khoảng 400 yêu cầu MCP cho 100 case, xác suất lỗi độc lập và tối đa 3 lần thử cho mỗi yêu cầu. Retry kỳ vọng xấp xỉ 400 × (F + F²), còn số yêu cầu hết lượt thử xấp xỉ 400 × F³. Nhiều yêu cầu lỗi có thể thuộc cùng case.

| Điều kiện | Dự đoán retries | Dự đoán fallback_cases |
|---|---:|---:|
| fault=0 | 0 | 0 |
| fault=0.05 | khoảng 21 | 0 |
| fault=0.2 | khoảng 96 | khoảng 3 |
