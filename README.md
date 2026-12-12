# IG 字幕翻譯

貼上 Instagram 影片連結、選字幕語言，幾分鐘後拿到燒好翻譯字幕的影片。目前預設韓文，也可選日文、英文、繁體中文。

## 怎麼運作

GitHub Pages 只能放靜態網頁，抓不了 IG 影片、也跑不了語音辨識，所以實際的處理交給 GitHub Actions：

```
網頁（ig-subtitle/，GitHub Pages：https://nightzhe.github.io/ig-subtitle/）
  │ ① 用存取權杖呼叫 GitHub API，觸發 ig-subtitle workflow
  ▼
GitHub Actions（.github/workflows/ig-subtitle.yml）
  download    yt-dlp 下載 IG 影片
  transcribe  faster-whisper 語音辨識（自動偵測語言）
  translate   翻譯（有 ANTHROPIC_API_KEY 用 Claude，否則用 Google 翻譯）
  render      ffmpeg 把字幕燒進影片
  publish     結果推到 ig-subtitle-results/<工作代碼> 分支
  │ ② 網頁輪詢進度，完成後從結果分支把影片抓回來播放／下載
  ▼
使用者下載 mp4 與 srt
```

一支一分鐘的影片大約 3–5 分鐘。結果保留 7 天後自動刪除。

## 第一次設定（管理者做一次）

1. **產生存取權杖**：到 GitHub 的 Settings → Developer settings → Fine-grained tokens 建一組：
   - Repository access：*Only select repositories*，只選 `nightzhe.github.io`
   - Permissions：**Actions → Read and write**、**Contents → Read-only**
2. 打開 https://nightzhe.github.io/ig-subtitle/ ，貼上權杖連線。之後在「設定」按 **複製給同事的邀請連結**，把連結傳給同事，他們打開就能直接用。

邀請連結裡含有權杖，拿到的人就能觸發這個 repo 的 workflow，請只傳給同事；要收回權限時到 GitHub 把那組權杖刪掉即可。
權杖存在瀏覽器的 localStorage，同一個網域（nightzhe.github.io）底下的其他頁面也讀得到，所以權杖的權限只開上面那兩項就好。

### 選用設定

到 repo 的 Settings → Secrets and variables → Actions：

| 類型 | 名稱 | 用途 |
|---|---|---|
| Secret | `ANTHROPIC_API_KEY` | 設定後翻譯改用 Claude，會參考整支影片的上下文，口語自然很多。沒設定就用免金鑰的 Google 翻譯。 |
| Secret | `IG_COOKIES` | Instagram 有時會擋雲端主機的下載（要求登入）。遇到時把已登入 IG 的 cookies 以 Netscape `cookies.txt` 格式貼進來。建議用小帳號，不要用主帳號。 |
| Variable | `WHISPER_MODEL` | 語音辨識模型，預設 `large-v3-turbo`。想更快可改 `small`（準確度較差）。 |
| Variable | `RETENTION_DAYS` | 結果保留天數，預設 `7`。 |

## 限制

- 只支援公開的 Instagram 影片（Reel／影片貼文），長度上限 10 分鐘。多支影片的貼文只處理第一支。
- 影片裡要有人說話；只有音樂的影片沒有內容可以翻。
- 這個 repo 是公開的，`ig-subtitle-results/*` 分支上的影片在保留期間內，知道網址的人都看得到。
- 請只處理你有權使用的影片。

## 專案結構

```
ig-subtitle/
  index.html app.js style.css config.js   前端
  pipeline/                               處理流程，每個步驟一個模組：python -m pipeline <步驟>
  publish.sh                              把成品推成結果分支
  tests/                                  單元測試：python -m unittest discover -s tests
.github/workflows/
  ig-subtitle.yml                         正式流程（由網頁觸發）
  ig-subtitle-selftest.yml                不靠 IG 的端對端檢查：合成語音影片跑完整流程
```

搬到別的 repo 時，改 `ig-subtitle/config.js` 裡的 `owner`／`repo`。

## 在自己電腦上跑流程

需要 Python 3.10+、ffmpeg、Noto Sans CJK 字型。

```bash
cd ig-subtitle
pip install -r requirements.txt
export VIDEO_URL="https://www.instagram.com/reel/XXXX/" TARGET_LANG=ko
python -m pipeline download
python -m pipeline transcribe
python -m pipeline translate
python -m pipeline render      # 成品在 work/output.mp4
```
