Python script connect all Chinese LLM provider via MCP, use in Codex/Claude/Antigravity

## Kiểm tra credit Adaption

Trong Codex, gọi `railway_swarm.swarm_credits` không kèm tham số. Trên máy đã cài lệnh, chạy từ bất kỳ thư mục nào trong terminal.

```sh
swarm-credits
```

Mỗi dòng `Key N` tương ứng với `ADAPTION_API_KEY_N` trên Railway. Server gửi một yêu cầu độc lập cho mỗi key và đọc `available_credits` trong [chế độ ước tính của Adaption](https://docs.adaptionlabs.ai/api/resources/datasets/methods/invent). Yêu cầu luôn đặt `estimate: true`, không tạo dataset, không gọi worker và không trừ credit. Adaption trả số dư của tổ chức gắn với key. Lệnh giữ nguyên thứ tự các key và không cộng các số dư.

Nếu một key lỗi, các dòng còn lại vẫn hiện. Lệnh thoát với mã 1 nếu có lỗi. Kiểm tra quyền của key nếu gặp HTTP 401 hoặc 403. Chờ trước khi chạy lại nếu gặp HTTP 429. Lệnh không tự thử lại.

### Cài lệnh trên máy khác

Dùng Python 3.11 trở lên. Từ thư mục repo, chạy `install -Dm755 swarm-credits ~/.local/bin/swarm-credits` và đảm bảo `~/.local/bin` thuộc PATH. Lệnh đọc cấu hình `mcp_servers.railway_swarm` trong `$CODEX_HOME/config.toml` (mặc định là `~/.codex/config.toml`). Lệnh hỗ trợ cấu hình ví Linux `secret-tool` của Swarm hoặc `bearer_token_env_var = "SWARM_TOKEN"`. Chỉ server Railway cần các key Adaption.
