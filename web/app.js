// 影片字幕翻譯前端：把連結送給 /api/jobs，輪詢進度，完成後播放／下載成品。

const JOBS_KEY = "igsub.jobs";
const PASSWORD_KEY = "igsub.password";
const POLL_MS = 2500;
const MAX_HISTORY = 20;

// key 對應 server.py 的 STAGES
const STAGES = [
  { key: "queue", label: "排隊中" },
  { key: "download", label: "下載影片" },
  { key: "transcribe", label: "語音辨識" },
  { key: "translate", label: "翻譯字幕" },
  { key: "render", label: "燒錄字幕" },
];

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let languages = [];
let retentionHours = 24;
let current = null; // 目前顯示在進度卡片上的工作
let pollToken = 0; // 每次切換工作就 +1，讓舊的輪詢迴圈自己停下來
let clockTimer = null;

// ---------- 儲存 ----------

const storage = {
  get jobs() {
    try { return JSON.parse(localStorage.getItem(JOBS_KEY)) || []; } catch { return []; }
  },
  saveJob(job) {
    const jobs = [job, ...this.jobs.filter((j) => j.id !== job.id)].slice(0, MAX_HISTORY);
    localStorage.setItem(JOBS_KEY, JSON.stringify(jobs));
  },
  removeJob(id) {
    localStorage.setItem(JOBS_KEY, JSON.stringify(this.jobs.filter((j) => j.id !== id)));
  },
};

// ---------- API ----------

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function api(path, { method = "GET", body, headers = {} } = {}) {
  let res;
  try {
    res = await fetch(`api${path}`, {
      method,
      cache: "no-store",
      headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...headers },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "連不上伺服器，請檢查網路後再試。");
  }
  if (!res.ok) {
    let detail = "";
    try { detail = (await res.json()).detail || ""; } catch { /* 沒有 JSON 內容 */ }
    throw new ApiError(res.status, typeof detail === "string" && detail ? detail : `伺服器回應錯誤（${res.status}）`);
  }
  return res.json();
}

// ---------- 小工具 ----------

function toast(text) {
  const el = $("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2600);
}

function looksSupported(raw) {
  // 只擋明顯貼錯的東西；網址細節由伺服器判斷並回覆具體原因
  try {
    const url = new URL(/^https?:\/\//i.test(raw.trim()) ? raw.trim() : `https://${raw.trim()}`);
    return /(^|\.)(instagram\.com|instagr\.am|youtube\.com|youtu\.be)$/i.test(url.hostname) && url.pathname.length > 1;
  } catch { return false; }
}

const SITE_NAMES = { ig: "Instagram", yt: "YouTube" };

const langLabel = (code) => languages.find((l) => l.code === code)?.label || code;

function formatElapsed(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function formatWhen(ts) {
  return new Date(ts).toLocaleString("zh-TW", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ---------- 畫面 ----------

function show(view) {
  // view: compose | job
  $("compose").hidden = view !== "compose";
  $("job").hidden = view !== "job";
  renderHistory();
}

function stageStates(job) {
  // 伺服器只回報四個處理步驟；「排隊中」由工作狀態推出來
  const queue = job.state === "queued" ? "active" : "done";
  return { queue, ...job.stages };
}

function renderStages(job) {
  const states = stageStates(job);
  $("stages").replaceChildren(
    ...STAGES.map(({ key, label }) => {
      const li = document.createElement("li");
      li.dataset.state = states[key] || "pending";
      const dot = document.createElement("span");
      dot.className = "dot";
      const text = document.createElement("span");
      text.textContent = key === "queue" && job.queue_position > 0 ? `排隊中（前面還有 ${job.queue_position} 支）` : label;
      li.append(dot, text);
      return li;
    }),
  );
}

function renderHistory() {
  const jobs = storage.jobs.filter((j) => j.id !== current?.id || $("job").hidden);
  $("history").hidden = jobs.length === 0;
  $("history-list").replaceChildren(
    ...jobs.map((job) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      const title = document.createElement("span");
      title.className = "h-title";
      title.textContent = `${job.code} · ${langLabel(job.target_lang)}`;
      const meta = document.createElement("span");
      meta.className = "h-meta";
      const status = { done: "完成", failed: "失敗" }[job.state] || "處理中";
      meta.textContent = `${formatWhen(job.created_at * 1000)} · ${status}`;
      meta.dataset.state = job.state;
      button.append(title, meta);
      button.addEventListener("click", () => openJob(job));
      li.append(button);
      return li;
    }),
  );
}

function startClock(job) {
  clearInterval(clockTimer);
  const tick = () => {
    const end = job.finished_at ? job.finished_at * 1000 : Date.now();
    $("job-clock").textContent = formatElapsed(end - job.created_at * 1000);
  };
  tick();
  if (!job.finished_at) clockTimer = setInterval(tick, 1000);
}

function renderJob(job) {
  $("job-title").textContent = `${job.code} → ${langLabel(job.target_lang)}字幕`;
  $("job-sub").textContent = SITE_NAMES[job.site] || "";
  renderStages(job);
  startClock(job);
  const finished = job.state === "done" || job.state === "failed";
  $("new-job").hidden = !finished;
  $("job-error").hidden = !job.error;
  $("job-error").textContent = job.error || "";
  if (job.state === "done") showResult(job);
}

function showResult(job) {
  if (!$("result").hidden && $("result").dataset.job === job.id) return;
  const name = `${job.site || "video"}-${job.code}-${job.target_lang}`;
  const videoUrl = `api/jobs/${job.id}/video`;
  $("result").dataset.job = job.id;
  $("video").src = videoUrl;
  $("download-video").href = videoUrl;
  $("download-video").download = `${name}.mp4`;
  $("download-srt").href = `api/jobs/${job.id}/srt`;
  $("download-srt").download = `${name}.srt`;

  const engine = { claude: "Claude", google: "Google 翻譯", none: "原文" }[job.result.engine] || job.result.engine;
  const mb = (job.result.size / 1e6).toFixed(1);
  $("result-note").textContent = `共 ${job.result.cue_count} 句字幕 · ${engine} · ${mb} MB · 成品保留 ${retentionHours} 小時`;
  $("result").hidden = false;
  prepareShare(job, videoUrl, `${name}.mp4`);
}

async function prepareShare(job, videoUrl, filename) {
  // 手機上要用系統分享面板才能把影片「儲存到相簿」。分享必須在點擊當下立刻呼叫，所以先把檔案抓好。
  $("share-video").hidden = true;
  if (!navigator.canShare || job.result.size > 100e6) return; // 大檔整個讀進記憶體會撐爆手機瀏覽器
  try {
    const blob = await (await fetch(videoUrl)).blob();
    const file = new File([blob], filename, { type: "video/mp4" });
    if (current?.id !== job.id || !navigator.canShare({ files: [file] })) return;
    $("share-video").onclick = () => navigator.share({ files: [file] }).catch(() => {});
    $("share-video").hidden = false;
  } catch { /* 抓不到就只留下載按鈕 */ }
}

// ---------- 工作流程 ----------

function openJob(job) {
  current = job;
  const mine = ++pollToken;
  $("result").hidden = true;
  $("result").dataset.job = "";
  $("video").removeAttribute("src");
  $("video").load();
  show("job");
  renderJob(job);
  window.scrollTo({ top: 0, behavior: "smooth" });
  track(job.id, () => mine === pollToken);
}

async function track(id, alive) {
  let misses = 0;
  while (alive()) {
    let job;
    try {
      job = await api(`/jobs/${id}`);
      misses = 0;
    } catch (e) {
      if (!alive()) return;
      if (e.status === 404) {
        storage.removeJob(id);
        $("job-error").textContent = e.message;
        $("job-error").hidden = false;
        $("new-job").hidden = false;
        clearInterval(clockTimer);
        return;
      }
      // 斷線或伺服器暫時沒回應不代表工作失敗，繼續等
      if (++misses === 3) {
        $("job-error").textContent = "暫時連不上伺服器，會自動重試…";
        $("job-error").hidden = false;
      }
      await sleep(POLL_MS * 2);
      continue;
    }
    if (!alive()) return;
    current = job;
    storage.saveJob(job);
    renderJob(job);
    if (job.state === "done" || job.state === "failed") return;
    await sleep(POLL_MS);
  }
}

async function submit() {
  const url = $("url-input").value.trim();
  if (!looksSupported(url)) {
    throw new ApiError(400, "請貼上 Instagram 或 YouTube 的影片連結。");
  }
  const password = $("password-input").value;
  const job = await api("/jobs", {
    method: "POST",
    headers: password ? { "X-App-Password": password } : {},
    body: {
      url,
      target_lang: $("lang-select").value,
      source_lang: $("source-select").value,
      bilingual: $("bilingual").checked,
      style: $("style-select").value,
      position: $("position-select").value,
    },
  });
  if (password) localStorage.setItem(PASSWORD_KEY, password);
  storage.saveJob(job);
  $("url-input").value = "";
  openJob(job);
}

// ---------- 啟動 ----------

async function init() {
  try {
    const config = await api("/config");
    languages = config.languages;
    retentionHours = config.retention_hours;
    $("password-row").hidden = !config.password_required;
    $("password-input").value = localStorage.getItem(PASSWORD_KEY) || "";
  } catch (e) {
    languages = [{ code: "ko", label: "韓文" }];
    toast(e.message);
  }
  $("lang-select").replaceChildren(...languages.map((l) => new Option(l.label, l.code)));

  $("paste").hidden = !navigator.clipboard?.readText;
  $("paste").addEventListener("click", async () => {
    try {
      $("url-input").value = (await navigator.clipboard.readText()).trim();
      $("form-error").hidden = true;
    } catch { toast("瀏覽器不允許讀取剪貼簿，請手動貼上"); }
  });
  $("url-input").addEventListener("input", () => { $("form-error").hidden = true; });

  $("job-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const button = $("submit");
    button.disabled = true;
    button.textContent = "送出中…";
    $("form-error").hidden = true;
    try {
      await submit();
    } catch (e) {
      if (e.status === 401) localStorage.removeItem(PASSWORD_KEY);
      $("form-error").textContent = e.message;
      $("form-error").hidden = false;
    } finally {
      button.disabled = false;
      button.textContent = "產生字幕影片";
    }
  });

  $("new-job").addEventListener("click", () => {
    pollToken++;
    current = null;
    clearInterval(clockTimer);
    show("compose");
    $("url-input").focus();
  });

  const unfinished = storage.jobs.find((j) => j.state === "queued" || j.state === "running");
  if (unfinished) openJob(unfinished); else show("compose");
}

init();
