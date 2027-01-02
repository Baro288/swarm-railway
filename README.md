# Railway Swarm

Railway Swarm là MCP server riêng trên Railway. Kết nối theo luồng **Codex hoặc client MCP → Railway Swarm → Adaption**. Máy khách cần `SWARM_TOKEN`, còn API key Adaption chỉ nằm trên Railway. Worker chỉ nhận văn bản và không truy cập repository, filesystem hay công cụ của Codex. Mỗi việc gửi tới Adaption có thể tốn credit.

## Yêu cầu

- Tài khoản GitHub. Mọi người đều có thể fork repo công khai này.
- Tài khoản Railway có quyền tạo project và service từ repository GitHub.
- API key Adaption.
- Codex CLI nếu muốn kết nối từ terminal.

## Từ bản fork đến lần kiểm tra đầu tiên

1. **Fork repo.** Mở [github.com/Baro288/swarm-railway](https://github.com/Baro288/swarm-railway), bấm **Fork** về tài khoản của bạn.
2. **Tạo project Railway.** Chọn **New Project → Deploy from GitHub repo**, rồi chọn bản fork. Repo đã có Dockerfile, không cần tự build.
3. **Thêm Variables trước khi deploy.** Thêm `SWARM_TOKEN` và `ADAPTION_API_KEY_1`. Chỉ tạo `SWARM_TOKEN` một lần bằng lệnh ở mục sau. Lấy Adaption key riêng từ Adaption, không tự tạo key đó. Thêm các key tiếp theo liên tục nếu cần. Không dán token thật vào README, issue hoặc log.
4. **Deploy.** Railway tự nhận Dockerfile. App đọc biến `PORT` Railway cấp, không hardcode port. Giữ một replica để bộ giới hạn request trong tiến trình hoạt động nhất quán. Trong **Settings → Networking**, chọn **Generate Domain** để tạo domain `*.up.railway.app`.
5. Dùng MCP URL `https://<RAILWAY-DOMAIN>/mcp`.

Kiểm tra health bằng `https://<RAILWAY-DOMAIN>/health`. Endpoint trả JSON `{"ok":true}` và không yêu cầu bearer token. Health chỉ xác nhận server phản hồi, không kiểm tra kết nối MCP hay quyền gọi model.

Tham khảo [Railway Quick Start](https://docs.railway.com/quick-start) và [Railway Variables](https://docs.railway.com/variables). `RAILWAY-DOMAIN` là hostname do Railway cấp, không thêm `/mcp` vào biến URL domain.

## Biến môi trường

Tạo token bearer ngẫu nhiên trên máy của bạn. Trên Windows dùng `py`, còn trên macOS/Linux dùng `python3`:

```powershell
py -c "import secrets; print(secrets.token_urlsafe(32))"
```

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```

Chép giá trị vừa sinh vào Railway Variables dưới tên `SWARM_TOKEN`. Không dùng lại Adaption key làm token. Server yêu cầu token dài 32–128 ký tự, chỉ gồm chữ ASCII, số, `_` hoặc `-`.

Đặt các key Adaption liên tiếp từ `ADAPTION_API_KEY_1`. Nếu dùng key thứ tư thì phải có đủ `_1`, `_2`, `_3`, `_4`. Chỉ thêm key bạn được phép sử dụng.

| Biến | Bắt buộc | Giá trị mặc định / ý nghĩa |
|---|---:|---|
| `SWARM_TOKEN` | Có | Token bearer riêng để bảo vệ `/mcp`. |
| `ADAPTION_API_KEY_1` | Có | Key Adaption thứ nhất. |
| `ADAPTION_API_KEY_2` | Không | Key thứ hai nếu dùng. |
| `ADAPTION_API_KEY_3` | Không | Key thứ ba nếu dùng. |
| `ADAPTION_API_KEY_4` | Không | Key thứ tư nếu dùng. |
| `SWARM_MODEL` | Không | `glm-5.3-flash`, model mặc định và model medium mặc định. |
| `SWARM_MODEL_LIGHT` | Không | `qwen4-35b-a3b`. |
| `SWARM_MODEL_MEDIUM` | Không | Mặc định lấy từ `SWARM_MODEL`. |
| `SWARM_MODEL_HEAVY` | Không | `deepseek-v4.1-flash-1017`. |
| `SWARM_MODEL_EXPERT` | Không | `glm-5.3-flash`. |
| `SWARM_SHARED_LIMIT` | Không | `1` mặc định: các key dùng chung bộ giới hạn trong một tiến trình. Đặt `0` nếu các key thật sự có hạn mức độc lập. |
| `SWARM_JOBS` | Không | `4` mặc định. Nhận giá trị `1` đến `8` cho số việc đồng thời trên mỗi key. |

Chọn model mà mọi key đang cấu hình đều có quyền gọi. Khi key thuộc cùng một tổ chức Adaption, số dư credit là số dư tổ chức chung. Không cộng số dư của từng key. `SWARM_SHARED_LIMIT=1` phù hợp với trường hợp đó. Nếu đặt `0`, hãy xác nhận trước rằng các key có hạn mức độc lập.

## Kết nối Codex CLI

### Cài đặt và khởi chạy Codex

Cài Codex CLI theo [hướng dẫn cài đặt](https://learn.chatgpt.com/docs/codex/cli). Bắt đầu kết nối sau khi Railway đã chạy. Máy khách chỉ cần `SWARM_TOKEN`, không cần API key Adaption. Các lệnh dưới đây chạy trong cùng terminal sẽ chạy Codex.

### Đặt `SWARM_TOKEN` trên máy chạy Codex

Dùng đúng `SWARM_TOKEN` đã nhập trên Railway. Token này được đặt cục bộ trên máy dùng Codex, không phải Adaption key. Không dán token vào config TOML.

PowerShell 7:

```powershell
$env:SWARM_TOKEN = Read-Host 'SWARM_TOKEN' -MaskInput
```

macOS/Linux (shell hiện tại):

```sh
read -rs SWARM_TOKEN
export SWARM_TOKEN
```

Sau đó thêm mục sau vào `config.toml` của Codex. Mặc định, Codex CLI đọc `~/.codex/config.toml`. Trên Windows thường là `%USERPROFILE%\.codex\config.toml`. Nếu dùng `CODEX_HOME`, đặt file trong thư mục đó.

```toml
[mcp_servers.railway_swarm]
url = "https://<RAILWAY-DOMAIN>/mcp"
bearer_token_env_var = "SWARM_TOKEN"
startup_timeout_sec = 60
tool_timeout_sec = 240
```

Thay `<RAILWAY-DOMAIN>` bằng domain Railway của bạn rồi lưu `config.toml`. Trong cùng terminal, chạy `codex mcp list` để kiểm tra server. Sau đó chạy `codex`, đăng nhập nếu được hỏi, gõ `/mcp` để xác nhận `railway_swarm` đã kết nối, rồi gọi `swarm_status` để kiểm tra cấu hình. `swarm_status` chỉ đọc cấu hình và không gọi model. Đọc [hướng dẫn MCP trong Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) để biết thêm về cấu hình MCP từ xa.

### Dùng railway-swarm trong ChatGPT

Trong ChatGPT, thêm MCP server từ xa tại nơi cấu hình Apps/Connectors/MCP của sản phẩm hoặc workspace, nếu tính năng này được bật. Dùng URL `https://<RAILWAY-DOMAIN>/mcp`. Client phải hỗ trợ xác thực bằng bearer token hoặc header `Authorization`. Một số giao diện chỉ hỗ trợ OAuth hoặc không cho cấu hình xác thực tùy chỉnh. Nếu không có bearer token, dùng Codex CLI. Không tắt xác thực trên server. Đặt token vào trường secret dành riêng cho header/token và không dán secret vào ô hướng dẫn hay hội thoại. Sau khi kết nối, làm mới danh sách tools nếu vừa đổi schema và xác nhận `swarm_status`, `swarm_credits`, `dispatch_workers` xuất hiện. Xem [hướng dẫn MCP server từ xa](https://developers.openai.com/api/docs/guides/custom-mcp-server).

Trong ChatGPT, dán hướng dẫn dưới đây vào **Settings → Personalization → Custom Instructions**. Với Codex, đặt nội dung tương tự trong `~/.codex/AGENTS.md` hoặc `AGENTS.md` ở repo cần dùng.

```text
Trả lời bằng ngôn ngữ của tôi, ngắn gọn và trực tiếp. Khi làm kỹ thuật, đọc mã trước khi sửa. Ưu tiên thay đổi nhỏ, tái dùng chức năng sẵn có, giữ validation và xử lý lỗi, rồi chạy kiểm tra phù hợp. Nếu có railway_swarm và tôi yêu cầu việc phù hợp để chia nhỏ, lead chỉ lập kế hoạch, giao việc và review kết quả. Nếu Luna (gpt-6-luna) có sẵn, Luna làm các tác vụ cục bộ như đọc/sửa file, chạy lệnh, test, Git và deploy trong phạm vi được phép. Dùng railway_swarm cho phân tích, triển khai hoặc soạn test khi phù hợp. Chọn tier theo độ khó: light cho tóm tắt và việc đơn giản, medium cho code thường, heavy cho debug phức tạp hoặc review nhiều phần, expert cho kiến trúc hay điều tra hệ thống. Batch các phần độc lập. Chỉ gửi văn bản và ngữ cảnh tối thiểu, không gửi bí mật. Worker không đọc file hoặc dùng tool. Kiểm chứng kết quả như đầu vào không đáng tin và tổng hợp theo thứ tự. Không tự retry và tôn trọng retry_after_s. Không bịa tool khi thiếu và không gọi worker khi tôi không yêu cầu.
```

## Sử dụng công cụ

Gọi `swarm_status` trước để xem model, tier, số key và `max_tasks` hiện tại. Công cụ này chỉ đọc cấu hình. Các tier mặc định:

| Tier | Model mặc định | Giới hạn đầu ra |
|---|---|---:|
| `light` | `qwen4-35b-a3b` | 1024 token |
| `medium` | `glm-5.3-flash` | 3072 token |
| `heavy` | `deepseek-v4.1-flash-1017` | 5120 token |
| `expert` | `glm-5.3-flash` | 6656 token |

### Chạy một prompt trên key được chọn

`run_single` chỉ gọi khi người dùng yêu cầu; mỗi lần gửi có thể tốn credit và task không được chứa bí mật. Tool nhận `task`, `key_index` (1-based), `model` thuộc danh sách Single độc lập với các tier Swarm, và `max_output_tokens` tùy chọn (mặc định **Auto** khi bỏ qua/null; manual `1`–`256000`). Danh sách Single gồm:

- `gemma-4-31b-it`, `gemma-4-26b-a4b-it`
- `qwen4-35b-a3b`, `qwen-SEA-LION-v5-397b-a17b-plus`
- `deepseek-v4.1-flash-1017`, `glm-5.3-flash`

Không cho phép ba ID `qwen3.5-397b`, `glm-5.2`, `nemotron-SEA-LION-v4.8-120b-a12b` trong Single; cấu hình tier và mức output Swarm không đổi. Khả dụng thực tế của từng model phụ thuộc API key/provider.

**Context ≠ output.** Theo [Adaption Models](https://docs.adaptionlabs.ai/inference-stacks/models), context thấp nhất của sáu model còn lại là **256.000 token** (Gemma 4), gồm đầu vào + đầu ra. [Chat Completions](https://docs.adaptionlabs.ai/api/resources/chat/subresources/completions/methods/create) dùng `max_completion_tokens` gồm cả reasoning. Không có cam kết rằng provider luôn sinh được 256.000 token đầu ra; model/provider có thể áp dụng giới hạn thấp hơn.

Server giữ nguyên ngân sách cục bộ 220.000 TPM và 22 RPM (thận trọng hơn Free 250.000 TPM/25 RPM theo docs, áp dụng theo tổ chức). **Auto** là mặc định: server đặt ngân sách output theo phần còn lại trong local token window, không cố định 25k. Công thức bảo thủ là `max(0, min(256000, local TPM còn lại) - UTF-8 bytes(task + system prompt) - 1024)`. Phần TPM còn lại đã trừ các reservation cục bộ của request khác; request vẫn đang chạy quá một phút giữ ngân sách đến khi kết thúc (và giữ thêm cửa sổ cho completion dài). Task không còn hard cap 64 KiB cũ, nhưng phải vừa ngân sách và MCP body tối đa 524.288 byte. Ví dụ, khi local budget còn đầy và task/system ngắn, output có thể gần 219k, không phải 256k. Auto gửi cap đó cho provider, model có thể kết thúc sớm hơn; manual cap nhỏ hơn luôn tùy chọn để tiết kiệm credit.

Single reserve nguyên tử trước khi submit: không xếp hàng chờ implicit, không tự retry. Nếu input không chừa output hoặc manual vượt trần, server từ chối trước khi gọi model, trả `max_output_tokens_available` và ước lượng/trần; nếu thiếu budget tức thời hoặc RPM/429, có thể kèm `retry_after_s` để người dùng tự quyết định. Không âm thầm cắt, không né limit. Khi các key chung tổ chức (`SWARM_SHARED_LIMIT=1`), một Auto có thể book gần hết budget cửa sổ; các request khác phải dùng ngân sách còn lại, ví dụ đặt manual thấp khi cần nhiều job song song. Server chỉ biết usage/reservation của tiến trình này, không biết usage từ client khác cùng tổ chức; giới hạn provider/429 vẫn quyết định thực tế. Đây là ước tính theo byte, không phải tokenizer chính thức; provider có thể áp giới hạn thấp hơn.

Tool trả `job_id` ngay kèm `max_output_tokens` đã chọn và `budget_mode` Auto/manual; dùng `single_status(job_id)` đọc trạng thái và kết quả. `cancel_single(job_id)` đánh dấu yêu cầu hủy. Nếu request đã bắt đầu, server chờ nó kết thúc rồi mới nhả key; thao tác này không hủy request ở provider. Single giữ timeout provider 600 giây; một completion lớn có thể hết thời gian hoặc chạm giới hạn provider. Phản hồi tối đa 4 MiB và kết quả lưu tối đa 100 job/16 MiB (job cũ có thể bị loại), không đảm bảo sinh hết ngân sách. Khi finish_reason là length, kết quả có `truncated: true`.

`swarm_status` có thêm `single_models`, `single_context_limit`, `single_default_budget_mode=auto`, `single_default_max_output_tokens=null`, `single_local_tpm` (đọc cấu hình, không tốn credit); `key_states` vẫn hiển thị `key_index`, số job swarm đang chạy hoặc xếp hàng, `single_reserved`, và `retry_after_s` khi key bị chặn bởi 429. Một key chỉ chạy single khi không có job swarm đang chạy/xếp hàng; job swarm cũng bỏ qua key đang reserve. Nếu không thể reserve thì request không được gửi. Trạng thái và kết quả job chỉ ở bộ nhớ của tiến trình; dùng một replica Railway và khởi động lại sẽ làm mất các job đang theo dõi. Cập nhật Single-Mode-Codex CLI tương ứng; server cũ khi bỏ tham số output vẫn áp mặc định 25k cũ, chưa có Auto.

`dispatch_workers` nhận từ 1 đến `max_tasks` phần việc khác nhau. Mỗi phần việc có thể là chuỗi thuần (model mặc định, tối đa 512 token đầu ra) hoặc object có đúng một trường chọn tier/model:

```json
{
  "tasks": [
    "Tóm tắt 3 rủi ro chính của REST.",
    {"task": "Viết hàm Python nhận chuỗi và trả về chuỗi đảo ngược.", "tier": "light"},
    {"task": "Giải thích CAP theorem bằng một ví dụ ngắn.", "model": "deepseek-v4.1-flash-1017"},
    {"task": "Thiết kế chiến lược retry có giới hạn cho webhook, bao gồm backoff và xử lý HTTP 429.", "tier": "expert"}
  ]
}
```

`tier` và `model` không được xuất hiện cùng nhau. Model chỉ hợp lệ nếu có trong `swarm_status.tiers`. Nếu cùng model xuất hiện ở nhiều tier, ID model chọn tier trùng đầu tiên theo thứ tự `light`, `medium`, `heavy`, `expert`. Ví dụ `glm-5.3-flash` khớp `medium` trước `expert`. Mỗi task tối đa **2600 byte UTF-8**. Chia việc chỉ khi có thể xử lý độc lập. Kết quả trả theo thứ tự đầu vào.

Bạn có thể yêu cầu bằng ngôn ngữ tự nhiên: “Dùng `dispatch_workers` chạy song song 4 việc độc lập: tóm tắt rủi ro REST, viết hàm đảo chuỗi, giải thích CAP theorem, và thiết kế retry webhook.”

Mỗi kết quả có thể chứa `answer`, `error`, `truncated`, `model`, `elapsed_ms`, `tokens_in`, `tokens_out` và `key_index` (khi có nhiều key). Xem `error` và `truncated` trước khi dùng câu trả lời.

Mỗi lần gọi model có thể trừ credit. Không gửi thông tin bí mật hoặc dữ liệu không được phép chuyển tới Adaption. Worker không có file hay tool để tự xác minh câu trả lời. Coi kết quả là đầu vào cần kiểm tra. Khi có `error`, không retry tự động. Với HTTP 429, xem `retry_after_s` trước khi tự quyết định gửi lại.

`swarm_credits` gọi Adaption ở chế độ estimate để đọc số credit khả dụng theo từng key. Công cụ không gửi việc cho worker và không trừ credit. Các key cùng tổ chức hiển thị cùng một số dư, vì vậy không cộng các dòng.

## Lệnh `swarm-credits`

Repo cũng có script `swarm-credits` để kiểm tra credit từ terminal. Script cần Python 3.11 trở lên và đọc cấu hình Codex `mcp_servers.railway_swarm`. Script hỗ trợ `bearer_token_env_var = "SWARM_TOKEN"`.

Trên Linux/macOS, từ thư mục repo:

```sh
mkdir -p ~/.local/bin
install -m 755 swarm-credits ~/.local/bin/swarm-credits
```

Đảm bảo `~/.local/bin` có trong `PATH`, rồi chạy:

```sh
swarm-credits
```

Hoặc chạy trực tiếp không cài đặt:

```sh
python3 ./swarm-credits
```

Trên Windows, dùng Python launcher từ thư mục repo: `py .\swarm-credits`.

Lệnh giữ thứ tự key, báo lỗi riêng nếu một key thất bại và không tự retry. HTTP 401/403 thường cần kiểm tra quyền key. Sau 429, chờ trước lần gọi tiếp theo.

## Khắc phục sự cố

| Dấu hiệu | Kiểm tra / cách xử lý |
|---|---|
| `401 Unauthorized` | So khớp token cục bộ `SWARM_TOKEN` với biến Railway rồi khởi động lại Codex. |
| `404 Not Found` | MCP URL phải kết thúc bằng `/mcp`. Health URL bằng `/health`. |
| `403 Browser access denied` | Server từ chối request có header `Origin` theo thiết kế. Dùng client MCP không gửi `Origin`. Không tắt xác thực hoặc kiểm tra này. |
| Health check lỗi hoặc server không khởi động | Xem Railway deployment logs. Kiểm tra `SWARM_TOKEN` hợp lệ và `ADAPTION_API_KEY_1` đã được đặt. Health endpoint không yêu cầu bearer token nhưng không xác nhận quyền model. |
| Không thấy tool sau khi đổi schema | Refresh tools trong client rồi mở phiên mới. |
| Model hoặc key bị từ chối | Kiểm tra mọi key đang cấu hình có quyền gọi model trong `swarm_status.tiers`. Tên key phải liên tục từ `_1`. |
| HTTP 429 | Chờ theo `retry_after_s`. Server không tự retry. |
| `truncated: true` | Chia task nhỏ hơn hoặc yêu cầu câu trả lời ngắn hơn. |

