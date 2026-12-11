# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Đỗ Đức Duẩn · MSSV: 2A202603590 · Máy đo (CPU, số lõi, OS, Python): Intel Core i5-12500H (12 lõi, 16 luồng), Windows 11 Home, Python 3.12.0

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT: 
  1. SLI (chỉ số mức dịch vụ) là tỉ lệ sự kiện tốt trên tổng sự kiện hợp lệ, đo ở chỗ người dùng cảm nhận được. Trong lab, chỗ đó là gateway.
  2. Tách TTFT và TPOT vì:
    * Người dùng cảm nhận hai thứ khác nhau.
      - TTFT là thời gian "chờ đến khi chữ đầu tiên hiện ra". Đây là lúc người dùng nghĩ "app có bị treo không?".
      - TPOT là tốc độ chữ chạy. Chỉ cần nhanh hơn tốc độ đọc là đủ.
    * Tổng thời gian phụ thuộc độ dài câu trả lời, không chỉ phụ thuộc sức khỏe hệ thống.Trong baseline: 32 token, TPOT khoảng 8,6 ms, nên total_ms khoảng 422 ms.Nếu max_tokens là 1000 thì total sẽ khoảng 8,7 s dù hệ thống hoàn toàn khỏe.Một SLO "latency tổng" sẽ báo động vì người dùng hỏi câu dài, không phải vì hệ thống có lỗi.

**A2.** p95 TTFT tự tính và so với `results/baseline.json`: 188 ms
 `results\baseline.requests.jsonl` , trước hết sắp xếp danh sách theo "ttft_ms" tăng dần. Sau đó lấy 137 (số mẫu) nhân 0.95 để xác định đúng vị trí p95 ,nếu kết quả là 1 số thập phân thì làm tròn lên. Kết quả cuối cùng p95 TTFT tự tính khớp với `results/baseline.json`.

**A3.** Error budget 30 ngày (phút, số request lỗi ở 300 req/phút): 432 phút (7,2 giờ), 129.600 request lỗi ở 300 req/phút.
  * Theo thời gian (phút):
    - Số phút trong 30 ngày : 30 × 24 × 60 = 43.200 phút 
    - Budget = 1 − SLO:	1 − 0,99 = 1%
    - Budget theo phút:	43.200 × 0,01=432 phút (7,2 giờ)
  * Theo số request, ở 300 req/phút:
    - Tổng request trong 30 ngày:	300 × 43.200=12.960.000 request
    - Số request lỗi được phép:	12.960.000 × 0,01=129.600 request

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook. Mỗi dòng là một lần chạy `lab.py chaos --out results/steps/<bước>/` ngay sau thay đổi đó (dòng sau cộng dồn dòng trước).

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---|---|---|
| starter (`results/before/chaos.json`) | 0,7681 / 156 / 1,0 | 0,0 / – / 1,0 | 0,8519 / 187 / 1,0 |
| `is_retryable` 5xx + `max_attempts=3`, chưa backoff (`steps/b1_retry_nobackoff`) | 0,9855 / 187 / 1,275 | 0,0 / – / **3,0** | 0,8519 / 188 / 1,0 |
| + `backoff_delay` full jitter, base 0,05 s, cap 0,25 s (`steps/b2_backoff_jitter`) | 1,0 / 234 / 1,29 | 0,0 / – / 3,0 | 0,8519 / 188 / 1,0 |
| + `fallback_model = fallback-small` (`steps/b3_fallback`) | 1,0 / 234 / 1,29 | 1,0 / 234 / **4,0** | 0,8519 / 188 / 1,148 |
| + `CircuitBreaker` 5 lỗi liên tiếp, mở 2 s (`steps/b4_breaker`) | 1,0 / 234 / 1,29 | 1,0 / 187 / **1,304** | 0,8519 / 187 / 1,074 |
| thử retry cả 429 theo `retry-after` (`steps/b5_retry429`, **không giữ**) | 1,0 / 219 / 1,29 | 1,0 / 218 / 1,304 | 0,9259 / **1141** / 1,457 |
| bản nộp, có cả phần C (`results/chaos.json`) | 1,0 / 234 / 1,29 | 1,0 / 172 / 1,261 | 0,8519 / 172 / 1,111 |

- Retry một mình cứu `errors` (lỗi 503 ngẫu nhiên, độc lập) nhưng ở `outage` chỉ nhân tải ×3 vào model đã chết mà success vẫn 0.
- Backoff cộng thêm ~47 ms vào p95 ở `errors` (187 → 234 ms) vì thời gian chờ tính vào TTFT. Chênh success 0,9855 → 1,0 chỉ là 1 request, nằm trong dao động ngẫu nhiên; giá trị thật của jitter là tránh retry đồng loạt khi provider quá tải, kịch bản này không đo được điều đó.
- Fallback cứu `outage` (success 1,0, `fallback_share` 1,0) nhưng amplification 4,0 = 3 lần gọi model chết + 1 lần fallback.
- Breaker đưa amplification `outage` về 1,304 ≤ 1,6: sau 5 lỗi liên tiếp, request đi thẳng sang fallback; phần dư là các lần gọi trước khi breaker mở và probe half-open mỗi 2 s.

**B2.** Retry `500, 502, 503, 504`: lỗi phía server hoặc timeout, có tính tạm thời; request chat không có tác dụng phụ nên gọi lại an toàn (idempotent, chỉ tốn token). Không retry:
- `400, 401, 403, 404, 422`: lỗi tất định do request hoặc key. Gọi lại cho cùng kết quả, chỉ tăng amplification. Trong gateway này mọi status khác 200 đều được `br.record(False)`, nên retry 4xx do một client gửi sai sẽ làm breaker mở và cắt model cho mọi tenant. Retry 401 liên tục còn giống tấn công dò key.
- `429`: xem B3.

**B3.** So `results/steps/b4_breaker/chaos.json` (không retry 429) với `results/steps/b5_retry429/chaos.json` (retry 429, chờ đúng `retry-after`):
- success 0,8519 → 0,9259, nhưng good_rate **0,8519 → 0,8025**, p95 TTFT **187 → 1141 ms**, p99 359 → 4125 ms, amplification 1,074 → 1,457.
- Cơ chế: `retry-after` luôn ≥ 1 s nên request được cứu chắc chắn trễ SLO 800 ms (thành công nhưng không "good"). Hạn mức ITPM theo key là cố định, nên request retry lấy token của request mới đến sau, khiến chúng nhận 429 thay vì được phục vụ nhanh: tổng request "good" giảm.
- Chọn: **không retry 429 trong gateway**, trả ngay 429 cho client (fail fast) để giữ SLO TTFT, và xử lý gốc ở quota (thêm key hoặc nâng ITPM, xem D3). `backoff_delay` vẫn tôn trọng `retry-after` nếu sau này bật retry 429. Nhược điểm còn lại: 429 trên `main-large` vẫn bị gateway thử sang `fallback-small` dùng chung key nên cũng 429 (amplification 1,111 ở bản nộp).

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Capacity provider: S = 6 slot, thời gian phục vụ W ≈ 0,40 s (trung bình `total_ms` = 399,5 ms ở tải thấp, `results/baseline.requests.jsonl`) → S/W ≈ 15 req/s.
- `tenant_rate_per_s = 10` ≈ 2/3 capacity: một tenant một mình không lấp đầy provider, luôn chừa ≥ 1/3 cho tenant khác; vẫn đủ cho `shop` 8 req/s (baseline thực tế 137 request / 15 s ≈ 9,1 req/s).
- `tenant_burst = 15` (1,5 s của rate): với burst 10, một request baseline bị chặn `tenant_rate_limit` (`results/steps/c3_burst10_baseline/baseline.json`: success 0,9927, một mã 429). Burst 15 không chặn request nào (`results/baseline.json`: success 1,0).
- `max_inflight = 12` (6 slot + ~6 đợi, chờ ≈ 6 × 0,40 / 6 = 0,4 s). Đã thử 10/12/14 (`results/steps/c2_inflight_*`): ở 28 req/s p95 TTFT 453 / 500 / 703 ms, goodput 16,17 / 16,83 / 17,17. Chọn 12 để còn khoảng cách tới 800 ms.

**C2.** `noisy` 30 req/s + `shop` 5 req/s:

| | shop good / p95 | noisy good | mã trạng thái |
|---|---|---|---|
| starter (`results/before/fairness.json`) | 0,1111 / 9922 ms | 0,059 | shop 3×504, noisy 10×504 |
| chỉ token bucket (`results/steps/c1_bucket/fairness.json`) | 1,0 / 625 ms | 0,3574 | noisy 195×429 |
| bucket + shedding (`results/fairness.json`) | **0,9722 / 422 ms** | 0,3443 | noisy 191×429 + 9×503, shop 1×503 |

Hàng đợi slot của provider là FIFO dùng chung: mỗi request xếp hàng cộng thời gian chờ cho mọi request sau nó, và request đằng nào cũng trễ vẫn chiếm slot. Starter để mọi request vào nên p95 ~9,9 s rồi timeout 504 ở 10 s, cả hai tenant đều thua. Trả 503/429 ngay tốn ~0 ms, không chiếm slot, client có thể thử lại sau, và giữ hàng đợi ngắn nên p95 của request được nhận bị chặn trên (625 → 422 ms khi thêm shedding). Shedding toàn cục làm `shop` mất 1 request (0,9722 thay vì 1,0) nhưng là thứ giữ goodput ở phần D, khi cả ba tenant cùng tăng tải mà không ai vượt bucket.

**C3.** Với 3 replica, mỗi replica có bucket riêng trong bộ nhớ nên giới hạn thật thành ~3 × 10 = 30 req/s mỗi tenant (lệch theo load balancer), `max_inflight` cũng thành 36 → provider quá tải trở lại. Bản production cần:
- bucket dùng chung trên Redis, một script Lua làm "nạp theo thời gian + lấy token" nguyên tử (GET rồi SET từ hai replica sẽ race), khoá theo tenant, có TTL;
- giới hạn theo **token** (input/output tokens per minute) chứ không theo request, vì provider tính quota theo token (kịch bản `ratelimit` trả 429 theo ITPM) và chi phí mỗi request khác nhau theo độ dài prompt;
- giới hạn đồng thời toàn cục theo provider/key, và chọn rõ fail-open hay fail-closed khi Redis lỗi.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Goodput (req/s) theo offered, `results/before/ramp.csv` và `results/ramp.csv`:

| offered | 4 | 8 | 12 | 16 | 20 | 24 | 28 |
|---|---|---|---|---|---|---|---|
| starter goodput / p95 | 3,5 / 157 | 6,33 / 203 | 11,83 / 406 | 16,0 / 828 | 6,83 / 1656 | 7,33 / 3375 | **3,0** / 5250 |
| bản nộp goodput / p95 | 3,5 / 156 | 6,33 / 219 | 11,83 / 406 | 16,33 / 484 | 16,33 / 484 | 16,33 / 516 | **16,83** / 516 |

Đầu gối ở ~16 req/s cho cả hai (`first_step_below_slo_rps` = 16 trong cả hai `ramp_meta.json`). Starter qua đầu gối thì goodput sụp (28 req/s còn 3,0 = 19% của max 16,0) vì hàng đợi phình làm mọi request trễ. Bản nộp giữ goodput phẳng sau đầu gối: 16,83 ở 28 req/s = 100% `max_goodput_rps` (16,83); phần vượt capacity bị shed (good_rate 0,5706) thay vì kéo trễ phần còn lại.

**D2.** S = 6, W = 0,3995 s (`results/baseline.requests.jsonl`) → thông lượng tối đa λ = S/W ≈ 15,0 req/s.
- Kiểm ở bậc 28 req/s: gateway luôn đầy nên L ≈ `max_inflight` = 12; λ thành công = 101 / 6 s = 16,8 req/s → W = L/λ ≈ 0,71 s. Đo trực tiếp: TTFT p50 437 ms + 31 × 8,53 ms (TPOT) ≈ 0,70 s. Khớp `L = λ·W`.
- `max_goodput_rps` 16,83 lớn hơn 15,0 vì lab chia số request tốt cho 6 s tải, trong khi các request đến cuối bậc còn hoàn thành thêm ~0,7 s sau đó: 101 / 6,7 s ≈ 15,1 req/s, đúng bằng S/W.

**D3.** 60 req/s trong SLO:
- Provider: mỗi replica `main-large` 6 slot tối đa ~15 req/s; để TTFT trong SLO mà không phải shed thì chạy ở ≤ 80%, ~12 req/s (bậc 12 req/s: good 1,0, p95 406 ms). 60 / 12 = **5 replica**, thêm 1 cho N+1 = 6.
- Quota: 60 req/s × 72 input token (`input_tokens` trong log) × 60 s = 259.200 token/phút, gấp 4,3 lần ITPM 60.000 mỗi key → cần ≥ 5 key hoặc nâng quota.
- Gateway: một tiến trình chịu 28 req/s offered với p95 516 ms mà không thành nút cổ chai; chọn **3 replica** (~20 req/s mỗi cái, mất một cái thì mỗi cái còn ~30 req/s, gần mức đã đo), bucket dùng chung trên Redis, `max_inflight` mỗi replica = 12 × số replica provider / số replica gateway.
- Giả định: prompt và độ dài output như lab (72 / 32 token), tải Poisson, scale tuyến tính, load balancer chia đều.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** `submission/alerts.json`, kết quả `results/alerts.json`. Một burn rate b kéo dài w phút tiêu b × w / 43.200 budget 30 ngày; cửa sổ ngắn ≈ 1/12 cửa sổ dài để tắt nhanh khi hết sự cố.

| Luật | Cửa sổ dài / ngắn | Burn | % budget tiêu trong cửa sổ dài | Kết quả |
|---|---|---|---|---|
| `page-fast` (page) | 60 / 5 phút | 14,4 | 14,4 × 60 / 43.200 = **2%** (hết budget trong ~2 ngày) | page `fast_burn` sau 34 phút |
| `page-slow` (page) | 360 / 30 phút | 6 | 6 × 360 / 43.200 = **5%** (hết budget trong 5 ngày) | page `slow_burn` sau 273 phút |
| `ticket-chronic` (ticket) | 4320 / 360 phút | 1 | 1 × 4320 / 43.200 = **10%** (đúng nhịp hết budget sau 30 ngày) | ticket `chronic` sau 2200 phút |

`summary`: `chronic_paged` false, `blip_paged` false, `noise_pages` 0. `blip` (30% trong 3 phút, tiêu 0,29% budget) vượt cửa sổ 5 phút nhưng burn 1 h chỉ khoảng 30 × 3 / 60 ≈ 1,5 nên không page; các spike 5% một phút (burn 5) dưới mọi ngưỡng page. Để so: luật starter `error-rate-5m` (5/5 phút, burn 1) page cả `blip` lẫn `chronic` và có 5 page nhiễu (`results/steps/e0_starter_alerts/alerts.json`).

**E2.** Runbook `page-fast` (burn > 14,4 ở cả 1 h và 5 phút: đang tiêu ≥ 2% budget mỗi giờ).
1. **Xác nhận (≤ 5 phút):** burn 1 h và 5 phút trên dashboard SLO; tỉ lệ `status` ≠ 200 trong log JSON của gateway. Nhóm theo `reason` (`provider_503`, `provider_504`, `breaker_open`, `shed`, `tenant_rate_limit`), `tenant`, `model`. Mở vài span theo `correlation_id`, xem `http.response.status_code`, `gen_ai.response.model`, `app.attempts`.
2. **Khoanh vùng:**
   - `provider_5xx` tăng, `attempts` cao, một model → provider lỗi hoặc sập;
   - 429 `provider_429` → hết ITPM;
   - một `tenant` chiếm phần lớn request, kèm `shed` hoặc `ttft_ms` tăng → noisy neighbour hoặc quá tải;
   - xuất hiện ngay sau deploy → nghi deploy.
3. **Giảm thiểu, theo thứ tự:**
   1. model chính lỗi: kiểm tra breaker đã mở và `fallback` = true đang phục vụ; nếu fallback bị tắt thì bật `fallback_model`;
   2. tenant ồn: hạ `tenant_rate_per_s` riêng tenant đó hoặc tạm khoá key;
   3. quá tải chung: giữ shedding, thêm replica provider, giảm `max_tokens` mặc định;
   4. 429 quota: chuyển sang key dự phòng, xin nâng ITPM;
   5. vừa deploy: rollback `policy.py` hoặc cấu hình về bản trước.
4. **Escalate:** sau 15 phút burn 5 phút chưa giảm; cả hai model cùng lỗi; hoặc đã tiêu > 5% budget → gọi incident commander và on-call của provider.
5. **Đóng:** burn 5 phút < 1 và burn 1 h < 14,4 liên tục 30 phút, `fallback_share` về mức nền. Ghi budget đã tiêu; sự cố tiêu > 2% budget thì viết postmortem.

**E3.** Postmortem: sự cố `fast_burn` (không đổ lỗi; nguyên nhân là giả định vì dữ liệu mô phỏng)

- **Tóm tắt:** Ngày 6 của cửa sổ SLO (phút 7800, 10:00), 25% request tới agent CSKH lỗi trong 60 phút. Luật `page-fast` page sau 34 phút; sự cố hết lúc 11:00.
- **Tác động:** tiêu 4,66% error budget 30 ngày (`budget_consumed` 0,0466 trong `results/alerts.json`), xảy ra giờ cao điểm (~300 req/phút) nên khoảng 1/4 khách hàng CSKH nhận lỗi trong 1 giờ. Không mất dữ liệu.
- **Timeline** (mốc 10:00, 10:34, 11:00 từ `results/alerts.json`; các bước xử lý ở giữa là giả định):
  - 10:00 tỉ lệ lỗi tăng từ nền 0,1% lên 25%;
  - 10:34 `page-fast` bắn (burn 1 h vượt 14,4), on-call nhận page;
  - 10:34–10:45 xác nhận theo runbook: `reason` = `provider_503`, tập trung ở `main-large`;
  - 10:45 bật fallback / siết bucket theo runbook;
  - 11:00 tỉ lệ lỗi về nền; 11:30 đóng cảnh báo sau 30 phút burn thấp.
- **Nguyên nhân gốc (giả định):** provider trả 503 cho 1/4 request do quá tải từng phần một vùng. Tỉ lệ lỗi một phần chưa đủ để breaker (5 lỗi *liên tiếp*) mở nên gateway không tự chuyển hẳn sang fallback, còn retry chỉ che được một phần.
- **Điều làm tốt:** cảnh báo nhiều cửa sổ page đúng sự cố mà không page nhầm `blip` hay spike (`noise_pages` 0); runbook giúp khoanh vùng theo `reason`/`model` nhanh.
- **Cần cải thiện:** 34 phút phát hiện là chậm với sự cố 60 phút (cửa sổ 1 h cần tích đủ burn); breaker chỉ đếm lỗi liên tiếp nên không phản ứng với tỉ lệ lỗi 25%.
- **Action item:**
  1. Thêm luật page cửa sổ ngắn hơn (ví dụ 30/2,5 phút, burn cao hơn), chạy lại `burn` để chứng minh không thêm nhiễu. Chủ sở hữu: SRE on-call lead.
  2. Breaker mở theo tỉ lệ lỗi trong cửa sổ trượt thay vì chỉ lỗi liên tiếp. Chủ sở hữu: nhóm gateway.
  3. Dashboard `fallback_share` và `reason` theo model. Chủ sở hữu: nhóm observability.
  4. Làm rõ SLA với provider về lỗi một phần. Chủ sở hữu: engineering manager.

## Ghi chú dùng AI

Công cụ: Claude Code (model Claude Opus 5.5), chạy trong repo này. 

- **Phần A:** học viên tự viết. AI giải thích khái niệm (SLI, TTFT/TPOT, cách tính percentile) và viết công cụ cá nhân `handle.py` (không nộp) để tự tính lại p95 và error budget. Số A2 được cập nhật 187 → 188 ms vì `results/baseline.json` đã sinh lại bằng policy cuối.
- **Phần B–C (`submission/policy.py`):** AI hướng dẫn học viên viết `is_retryable`, `backoff_delay` (full jitter, tôn trọng `retry-after`), `CircuitBreaker` ba trạng thái có khoá, `TokenBucket` có khoá, `should_shed` theo `inflight`, và các giá trị `CONFIG`. Mỗi bước được đo riêng bằng `lab.py ... --out results/steps/<bước>/`; `meta.policy_sha256` của từng thư mục khớp bản lưu policy từng bước. AI quyết định không retry 429 sau khi đo (B3), chọn `max_inflight` 12 sau khi thử 10/12/14, và nâng `tenant_burst` 10 → 15 sau khi thấy baseline bị chặn một request. AI dùng một script mô phỏng token bucket ngoại tuyến (không thuộc policy, không đọc tên kịch bản) để chọn rate/burst. Policy chỉ phản ứng theo tín hiệu gateway truyền vào.
- **Phần E (`submission/alerts.json`):** học viên viết ba luật theo SRE Workbook (14,4 / 6 / 1), chạy `lab.py burn`, rồi viết E1–E3. Nguyên nhân gốc và timeline sau phút 10:34 trong E3 là giả định minh hoạ, không có trong dữ liệu.
- **Chạy cuối:** AI chạy `lab.py all` và `python -m labkit`. AI không sửa tệp frozen; trên Windows `core.autocrlf` làm bản làm việc của tệp frozen thành CRLF nên labkit báo sai hash, AI đã khôi phục bản LF từ git, nội dung không đổi.

