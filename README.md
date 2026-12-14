# 影片字幕翻譯

貼上 Instagram 或 YouTube 的影片連結（或直接上傳影片檔）、選字幕語言，幾分鐘後拿到燒好翻譯字幕的影片。同一個輸入框，系統看網址自動判斷是哪個網站。預設韓文，也可選日文、英文、繁體中文。

打開網址就能用，不需要登入或權杖。

每支影片做完會有兩種成品：

- **觀看頁面**（`/w/<代碼>`）：一個可以傳給別人的連結。觀眾打開後自己選看中文或韓文字幕，也可以關掉。連結後面加 `?lang=ko` 或 `?lang=zh-TW` 可以指定預設語言。
- **下載影片**：把你選的那一種語言的字幕直接燒進畫面的 MP4，適合再上傳到別的平台。

## 怎麼運作

一個網站服務（`server.py`）同時提供頁面和 API，影片在背景一支一支處理：

```
download    yt-dlp 下載 IG／YouTube 影片（YouTube 最高取 1080p）
transcribe  faster-whisper 語音辨識（自動偵測語言）
translate   翻譯成中文、韓文和你選的語言（有 ANTHROPIC_API_KEY 用 Claude，否則用 Google 翻譯）
render      ffmpeg 把字幕燒進影片，另外輸出觀看頁面用的無字幕影片和各語言字幕檔
```

成品（包含觀看頁面的連結）保留 24 小時後自動刪除，可以用 `RETENTION_HOURS` 調整。

服務重新部署或重啟時，處理中的工作會中斷，重新送出即可。已完成的成品存在 `JOBS_DIR`（預設 `/tmp/ig-subtitle-jobs`）：這個位置在容器裡，重新部署就會消失，觀看連結也跟著失效。想讓連結撐過重新部署，要在 Railway 幫這個服務加一個 Volume（例如掛在 `/data`），再把 `JOBS_DIR` 設成 `/data/jobs`。

## 部署到 Railway

1. 在 Railway 專案裡按 **Create → GitHub Repo**，選 `NightZhe/ig-mp4-translator`。第一次要先授權 Railway 讀取這個 repo。
2. Railway 會照 `Dockerfile` 自動建置並啟動，之後每次推到 `main` 都會重新部署。
3. 到這個服務的 **Settings → Networking → Generate Domain**，產生的網址就是給同事用的網址。

語音辨識需要記憶體：服務會依主機的記憶體上限自動挑模型（3.5 GB 以上用 `large-v3-turbo`，1.5 GB 以上用 `small`，更少用 `base`）。模型越小辨識越不準，建議主機至少有 4 GB。

### 環境變數（都是選用）

在 Railway 服務的 **Variables** 設定：

| 名稱 | 用途 |
|---|---|
| `ANTHROPIC_API_KEY` | 設定後翻譯改用 Claude，會參考整支影片的上下文，口語自然很多。沒設定就用免金鑰的 Google 翻譯。 |
| `IG_COOKIES` | Instagram 有時會擋雲端主機的下載（要求登入）。遇到時把已登入 IG 的 cookies 以 Netscape `cookies.txt` 格式貼進來。建議用小帳號，不要用主帳號。 |
| `YT_COOKIES` | YouTube 常會擋雲端主機的下載（「Sign in to confirm you’re not a bot」），有年齡限制的影片也要登入。遇到時把已登入 YouTube 的 cookies 以 Netscape `cookies.txt` 格式貼進來。同樣建議用小帳號。 |
| `APP_PASSWORD` | 設定後，送出影片時要輸入這組通行碼。網址是公開的，不想讓外人用你的主機就設一組。 |
| `WHISPER_MODEL` | 指定語音辨識模型，不讓服務自動挑。 |
| `MAX_VIDEO_SECONDS` | 影片長度上限（秒），預設 `3600`（1 小時）。 |
| `MAX_UPLOAD_MB` | 上傳影片檔的大小上限，預設 `1024`（1 GB）。 |
| `RETENTION_HOURS` | 成品與觀看連結的保留時數，預設 `24`。 |
| `JOBS_DIR` | 成品存放的位置，預設 `/tmp/ig-subtitle-jobs`。放在 Volume 上，觀看連結才不會因為重新部署而失效。 |

### YouTube 下載被擋時：設定 `YT_COOKIES`

YouTube 常把雲端主機當成機器人，回「Sign in to confirm you’re not a bot」。服務會先自動換其他方式重試一次，還是不行就要提供一組已登入的 cookies。只有管理者要做一次，使用的人不需要做任何事。

1. 準備一個**不重要的 Google 小帳號**（這樣用有被 YouTube 停權的風險，不要用主帳號）。
2. 在電腦的 Chrome 安裝擴充功能「Get cookies.txt LOCALLY」，並在擴充功能設定裡允許它在無痕模式執行。
3. 開一個**無痕視窗**，登入 YouTube，然後在同一個分頁打開 `https://www.youtube.com/robots.txt`。
4. 點擴充功能 → **Export**，存下 `cookies.txt`。接著**直接關掉無痕視窗**（不要登出；之後也不要再用瀏覽器開這個登入階段，否則 cookies 會被換掉而失效）。
5. 用記事本打開 `cookies.txt`，全選複製。到 Railway 這個服務的 **Variables → New Variable**，名稱填 `YT_COOKIES`，值貼上整份內容，儲存後 Railway 會自動重新部署。

cookies 過一段時間會失效，到時候錯誤訊息會再出現，重做一次 3–5 即可。

## 限制

- 支援公開的 Instagram 影片（Reel／影片貼文）和 YouTube 影片（一般影片、Shorts、直播存檔），長度上限 1 小時。IG 多支影片的貼文只處理第一支；YouTube 播放清單連結只處理連結指到的那一支。
- 也可以上傳自己的影片檔（MP4、MOV 等，上限 1 GB、1 小時）：按「上傳影片檔」從手機相簿或電腦選檔，電腦上也可以把檔案拖進頁面。上傳完成前不要關掉頁面。
- 影片越長等越久：語音辨識和燒字幕都跟長度成正比，1 小時的影片可能要等半小時以上。超過 20 分鐘的影片，成品會縮到 720p 以縮短等待時間。
- 影片裡要有人說話；只有音樂的影片沒有內容可以翻。
- 一次處理一支，其他的排隊（最多 10 支在等）。
- 請只處理你有權使用的影片。

## 專案結構

```
server.py        網站服務：頁面、API、背景處理佇列
web/             前端（index.html、app.js、style.css）
pipeline/        四個處理步驟，每個一個模組：python -m pipeline <步驟>
tests/           單元測試：python -m unittest discover -s tests
Dockerfile       Railway 用的映像檔（Python、ffmpeg、Noto Sans CJK 字型）
railway.toml     Railway 的建置與健康檢查設定
.github/workflows/ci.yml   每次推送：建映像檔，在容器裡跑完整流程
```

## 在自己電腦上跑

用 Docker：

```bash
docker build -t igsub .
docker run -p 8000:8000 igsub      # 打開 http://localhost:8000
```

或直接跑（需要 Python 3.10+、ffmpeg、Noto Sans CJK 字型）：

```bash
pip install -r requirements.txt
uvicorn server:app --port 8000
```
