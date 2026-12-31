Python script connect all Chinese LLM provider via MCP, use in Codex/Claude/Antigravity

## railway_swarm.dispatch_workers

Gửi nhiều việc song song cho worker. `tasks` nhận chuỗi thuần hoặc object có đúng một trong `tier` / `model`.

| Mức | Model mặc định | Token đầu ra tối đa | Dùng cho |
|---|---|---|---|
| light | `qwen4-35b-a3b` | 512 | tóm tắt |
| medium | `glm-5.3-flash` | 1024 | viết code |
| heavy | `deepseek-v4.1-flash-1017` | 2048 | debug |
| expert | `glm-5.3-flash` | 4096 | kiến trúc |

Khi dùng model ID rõ ràng, hệ thống chọn tier khớp đầu tiên theo thứ tự bảng, nên với 4096 output tokens thì chọn tier `expert`.

```json
{
  "tasks": [
    "Viết hàm Python is_palindrome(s) bỏ qua hoa/thường và khoảng trắng.",
    {
      "task": "Viết script bash đếm dòng, từ, ký tự từ stdin.",
      "tier": "light"
    },
    {
      "task": "Triển khai binary search trên mảng số nguyên đã sắp xếp, trả về chỉ số hoặc -1.",
      "model": "deepseek-v4.1-flash-1017"
    },
    {
      "task": "Cài đặt lớp LRU cache với get/put O(1) bằng dict + doubly linked list.",
      "tier": "expert"
    }
  ]
}
```

Các mô hình cho từng cấp được định nghĩa trong `swarm_status.tiers` và đặt qua biến môi trường `SWARM_MODEL_LIGHT`, `SWARM_MODEL_MEDIUM`, `SWARM_MODEL_HEAVY`, `SWARM_MODEL_EXPERT`. Chuỗi kế thừa `SWARM_MODEL` cũ vẫn hoạt động nhưng bị giới hạn 512 token, còn `SWARM_MODEL_MEDIUM` sẽ kế thừa `SWARM_MODEL` nếu không được ghi đè rõ ràng.

Mỗi task tối đa **2600 UTF-8 bytes** (đếm theo bytes, không phải số ký tự). Nếu `tier` và `model` cùng xuất hiện, hoặc `model` thiếu trong `swarm_status.tiers` → toàn bộ batch bị loại **trước khi tính phí**.

Kết quả trả về theo đúng thứ tự yêu cầu, gồm các trường `model`, `key_index` (khi dùng nhiều key), `elapsed_ms` và `tokens_in`/`tokens_out` nếu có.
Mỗi lần gọi đều tốn credit, không tự động thử lại, và tuyệt đối không gửi thông tin bí mật.

## Kiểm tra credit Adaption

Trong Codex, gọi `railway_swarm.swarm_credits` không kèm tham số. Trên máy đã cài lệnh, chạy từ bất kỳ thư mục nào trong terminal.

```sh
swarm-credits
```

Mỗi dòng `Key N` tương ứng với `ADAPTION_API_KEY_N` trên Railway. Server gửi một yêu cầu độc lập cho mỗi key và đọc `available_credits` trong [chế độ ước tính của Adaption](https://docs.adaptionlabs.ai/api/resources/datasets/methods/invent). Yêu cầu luôn đặt `estimate: true`, không tạo dataset, không gọi worker và không trừ credit. Adaption trả số dư của tổ chức gắn với key. Lệnh giữ nguyên thứ tự các key và không cộng các số dư.

Nếu một key lỗi, các dòng còn lại vẫn hiện. Lệnh thoát với mã 1 nếu có lỗi. Kiểm tra quyền của key nếu gặp HTTP 401 hoặc 403. Chờ trước khi chạy lại nếu gặp HTTP 429. Lệnh không tự thử lại.

### Cài lệnh trên máy khác

Dùng Python 3.11 trở lên. Từ thư mục repo, chạy `install -Dm755 swarm-credits ~/.local/bin/swarm-credits` và đảm bảo `~/.local/bin` thuộc PATH. Lệnh đọc cấu hình `mcp_servers.railway_swarm` trong `$CODEX_HOME/config.toml` (mặc định là `~/.codex/config.toml`). Lệnh hỗ trợ cấu hình ví Linux `secret-tool` của Swarm hoặc `bearer_token_env_var = "SWARM_TOKEN"`. Chỉ server Railway cần các key Adaption.
