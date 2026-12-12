// IG 字幕翻譯：純靜態前端。
// 送出時呼叫 GitHub API 觸發 subtitle workflow，輪詢進度，完成後從 results/<job_id> 分支把影片抓回來。

const CFG = window.APP_CONFIG;
const API = CFG.apiBase || "https://api.github.com";
const REPO = `${CFG.owner}/${CFG.repo}`;
const TOKEN_KEY = `igsub.token.${REPO}`;
const JOBS_KEY = `igsub.jobs.${REPO}`;
const POLL_MS = CFG.pollMs || 4000;
const MAX_HISTORY = 20;
// 與 .github/workflows/subtitle.yml 的 RESULTS_PREFIX 一致
const resultRef = (job) => encodeURIComponent(`results/${job.id}`);

// 與 pipeline/common.py 的 LANGS 一致
const TARGET_LANGS = [
  { code: "ko", label: "韓文 한국어" },
  { code: "ja", label: "日文 日本語" },
  { code: "en", label: "英文 English" },
  { code: "zh-TW", label: "繁體中文" },
];

// key 對應 .github/workflows/subtitle.yml 的步驟名稱
const STAGES = [
  { key: "prepare", label: "準備環境" },
  { key: "download", label: "下載影片" },
  { key: "transcribe", label: "語音辨識" },
  { key: "translate", label: "翻譯字幕" },
  { key: "render", label: "燒錄字幕" },
  { key: "publish", label: "輸出影片" },
];

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ---------- 儲存 ----------

const storage = {
  get token() { return localStorage.getItem(TOKEN_KEY) || ""; },
  set token(v) { v ? localStorage.setItem(TOKEN_KEY, v) : localStorage.removeItem(TOKEN_KEY); },
  get jobs() {
    try { return JSON.parse(localStorage.getItem(JOBS_KEY)) || []; } catch { return []; }
  },
  saveJob(job) {
    const jobs = [job, ...this.jobs.filter((j) => j.id !== job.id)].slice(0, MAX_HISTORY);
    localStorage.setItem(JOBS_KEY, JSON.stringify(jobs));
  },
};

// ---------- GitHub API ----------

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function gh(path, { method = "GET", body, raw = false } = {}) {
  let res;
  try {
    res = await fetch(`${API}/repos/${REPO}${path}`, {
      method,
      cache: "no-store", // GitHub 的回應帶 max-age=60，不關快取會一直輪詢到舊狀態
      headers: {
        Authorization: `Bearer ${storage.token}`,
        Accept: raw ? "application/vnd.github.raw+json" : "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        ...(body ? { "Content-Type": "application/json" } : {}),
      },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "網路連線失敗，請檢查網路後再試。");
  }
  if (!res.ok) {
    let detail = "";
    try { detail = (await res.json()).message || ""; } catch { /* 沒有 JSON 內容 */ }
    throw new ApiError(res.status, detail || `HTTP ${res.status}`);
  }
  return res;
}

function explainApiError(e) {
  if (e.status === 401) return "存取權杖無效或已過期，請到「設定」重新輸入。";
  if (e.status === 403 && /rate limit/i.test(e.message)) return "GitHub API 暫時被限流，請過幾分鐘再試。";
  if (e.status === 403) return "這組權杖的權限不足（需要 Actions：Read and write、Contents：Read-only）。";
  if (e.status === 404) return "找不到處理主機，請確認權杖有勾選正確的 repo。";
  return e.message || "發生未知的錯誤。";
}

// ---------- 小工具 ----------

function toast(text) {
  const el = $("toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 2600);
}

function newJobId() {
  const stamp = new Date().toISOString().replace(/\D/g, "").slice(0, 14); // UTC yyyymmddHHMMSS
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  const rand = Array.from(bytes, (b) => "abcdefghijklmnopqrstuvwxyz0123456789"[b % 36]).join("");
  return `${stamp}-${rand}`;
}

function parseIgUrl(raw) {
  let url;
  try { url = new URL(/^https?:\/\//i.test(raw.trim()) ? raw.trim() : `https://${raw.trim()}`); } catch { return null; }
  if (!/^((www|m)\.)?instagram\.com$|^instagr\.am$/i.test(url.hostname)) return null;
  const parts = url.pathname.split("/").filter(Boolean);
  if (!parts.length) return null;
  const marker = parts.findIndex((p) => ["reel", "reels", "p", "tv"].includes(p));
  const code = marker >= 0 && parts[marker + 1] ? parts[marker + 1] : parts[parts.length - 1];
  return { url: `https://www.instagram.com${url.pathname}`, code };
}

const langLabel = (code) => (TARGET_LANGS.find((l) => l.code === code)?.label || code).split(" ")[0];

function formatElapsed(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function formatWhen(ts) {
  return new Date(ts).toLocaleString("zh-TW", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ---------- 畫面 ----------

let current = null; // 目前顯示在進度卡片上的工作
let pollToken = 0; // 每次切換工作就 +1，讓舊的輪詢迴圈自己停下來
let videoUrl = null;
let clockTimer = null;

function show(view) {
  // view: setup | compose | job
  $("setup").hidden = view !== "setup";
  $("compose").hidden = view !== "compose";
  $("job").hidden = view !== "job";
  $("open-settings").hidden = view === "setup";
  renderHistory();
}

function renderStages(states = {}) {
  const list = $("stages");
  list.replaceChildren(
    ...STAGES.map(({ key, label }) => {
      const li = document.createElement("li");
      li.dataset.state = states[key] || "pending";
      const dot = document.createElement("span");
      dot.className = "dot";
      const text = document.createElement("span");
      text.textContent = label;
      li.append(dot, text);
      return li;
    }),
  );
}

function renderHistory() {
  const jobs = storage.jobs.filter((j) => j.id !== current?.id || $("job").hidden);
  $("history").hidden = !storage.token || jobs.length === 0;
  $("history-list").replaceChildren(
    ...jobs.map((job) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      const title = document.createElement("span");
      title.className = "h-title";
      title.textContent = `${job.code} · ${langLabel(job.lang)}`;
      const meta = document.createElement("span");
      meta.className = "h-meta";
      const status = { done: "完成", failed: "失敗", running: "處理中" }[job.state] || "處理中";
      meta.textContent = `${formatWhen(job.createdAt)} · ${status}`;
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
  const tick = () => { $("job-clock").textContent = formatElapsed((job.finishedAt || Date.now()) - job.createdAt); };
  tick();
  if (!job.finishedAt) clockTimer = setInterval(tick, 1000);
}

function resetJobCard(job) {
  if (videoUrl) { URL.revokeObjectURL(videoUrl); videoUrl = null; }
  $("video").removeAttribute("src");
  $("video").load();
  $("result").hidden = true;
  $("job-error").hidden = true;
  $("new-job").hidden = true;
  $("run-link").hidden = !job.runUrl;
  if (job.runUrl) $("run-link").href = job.runUrl;
  $("job-title").textContent = `${job.code} → ${langLabel(job.lang)}字幕`;
  $("job-sub").textContent = job.url.replace(/^https:\/\/www\./, "");
  renderStages(job.stages);
  startClock(job);
}

function finishJob(job, state, error) {
  job.state = state;
  job.error = error || null;
  job.finishedAt = job.finishedAt || Date.now();
  storage.saveJob(job);
  if (current?.id !== job.id) return;
  startClock(job);
  $("new-job").hidden = false;
  if (error) {
    $("job-error").textContent = error;
    $("job-error").hidden = false;
  }
}

// ---------- 工作流程 ----------

async function submitJob(parsed) {
  const job = {
    id: newJobId(),
    url: parsed.url,
    code: parsed.code,
    lang: $("lang-select").value,
    createdAt: Date.now(),
    state: "running",
    stages: { prepare: "active" },
  };
  const inputs = {
    url: job.url,
    job_id: job.id,
    target_lang: job.lang,
    source_lang: $("source-select").value,
    bilingual: String($("bilingual").checked),
    style: $("style-select").value,
    position: $("position-select").value,
  };
  const repo = await (await gh("")).json();
  await gh(`/actions/workflows/${CFG.workflow}/dispatches`, {
    method: "POST",
    body: { ref: repo.default_branch, inputs },
  });
  storage.saveJob(job);
  openJob(job);
}

function openJob(job) {
  current = job;
  const mine = ++pollToken;
  show("job");
  resetJobCard(job);
  window.scrollTo({ top: 0, behavior: "smooth" });
  track(job, () => mine === pollToken).catch((e) => {
    if (mine !== pollToken) return;
    if (e.status === 401) return forgetToken(explainApiError(e));
    // 這裡是「查不到進度」，不是工作本身失敗：狀態不動，之後從「最近的影片」點開會接著查
    $("job-error").textContent = `${explainApiError(e)}（工作可能仍在處理，稍後可從「最近的影片」再開啟）`;
    $("job-error").hidden = false;
    $("new-job").hidden = false;
  });
}

async function findRun(job, alive) {
  // dispatch 不會回傳 run id，用 run-name 裡的 job_id 對出來
  for (let i = 0; i < 45 && alive(); i++) {
    const data = await (await gh(`/actions/workflows/${CFG.workflow}/runs?event=workflow_dispatch&per_page=30`)).json();
    const run = data.workflow_runs.find((r) => (r.display_title || r.name || "").includes(job.id));
    if (run) return run;
    await sleep(POLL_MS);
  }
  return null;
}

function stageStates(steps) {
  const byName = Object.fromEntries(steps.map((s) => [s.name, s]));
  const states = {};
  for (const { key } of STAGES) {
    const step = byName[key];
    if (key === "prepare") {
      const started = byName.download && byName.download.status !== "queued" && byName.download.status !== "pending";
      const failedEarly = steps.some((s) => s.conclusion === "failure" && !STAGES.some((st) => st.key === s.name));
      states[key] = failedEarly ? "failed" : started ? "done" : "active";
    } else if (!step) {
      states[key] = "pending";
    } else if (step.status === "in_progress") {
      states[key] = "active";
    } else if (step.status === "completed") {
      states[key] = { success: "done", failure: "failed" }[step.conclusion] || "skipped";
    } else {
      states[key] = "pending";
    }
  }
  return states;
}

async function track(job, alive) {
  if (job.state !== "done" && job.state !== "failed") {
    if (!job.runId) {
      const run = await findRun(job, alive);
      if (!alive()) return;
      if (!run) throw new ApiError(0, "工作已送出，但還沒排到執行");
      job.runId = run.id;
      job.runUrl = run.html_url;
      storage.saveJob(job);
      $("run-link").href = run.html_url;
      $("run-link").hidden = false;
    }
    let misses = 0;
    while (alive()) {
      let data;
      try {
        data = await (await gh(`/actions/runs/${job.runId}/jobs`)).json();
        misses = 0;
      } catch (e) {
        // 斷線或 GitHub 暫時出錯不代表工作失敗，繼續等；連續太多次才放棄這一輪
        const transient = e.status === 0 || e.status >= 500;
        if (!transient || ++misses > 30) throw e;
        await sleep(POLL_MS);
        continue;
      }
      if (!alive()) return;
      const runJob = data.jobs[0];
      if (runJob) {
        job.stages = stageStates(runJob.steps || []);
        storage.saveJob(job);
        renderStages(job.stages);
        if (runJob.status === "completed") break;
      }
      await sleep(POLL_MS);
    }
  }
  if (!alive()) return;
  await loadResult(job, alive);
}

async function fetchMeta(job) {
  // 分支剛推上去時 API 可能還查不到，多試幾次
  for (let i = 0; i < 5; i++) {
    try {
      return await (await gh(`/contents/meta.json?ref=${resultRef(job)}`, { raw: true })).json();
    } catch (e) {
      if (e.status !== 404) throw e;
      if (job.state === "done" || job.state === "failed") break; // 舊工作：結果已經被清掉
      await sleep(2000);
    }
  }
  return null;
}

async function downloadBlob(path, job, onProgress) {
  const res = await gh(`/contents/${path}?ref=${resultRef(job)}`, { raw: true });
  const total = Number(res.headers.get("Content-Length")) || 0;
  if (!res.body || !total) return res.blob();
  const reader = res.body.getReader();
  const chunks = [];
  let received = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    chunks.push(value);
    received += value.length;
    onProgress(received / total);
  }
  return new Blob(chunks);
}

async function loadResult(job, alive) {
  const meta = await fetchMeta(job);
  if (!alive()) return;
  if (!meta) {
    const expired = job.state === "done";
    return finishJob(job, job.state === "done" ? "done" : "failed",
      expired ? "這支影片的結果已超過保留期限被清除了，請重新送出一次。" : "處理失敗，而且沒有留下錯誤訊息，請點「查看處理記錄」。");
  }
  if (meta.status !== "ok") {
    return finishJob(job, "failed", meta.error?.message || "處理失敗。");
  }

  $("result-note").textContent = "正在載入影片…";
  $("result").hidden = false;
  $("video").hidden = true;
  document.querySelector("#result .actions").hidden = true;
  const blob = await downloadBlob(meta.files.video, job, (p) => {
    if (alive()) $("result-note").textContent = `正在載入影片… ${Math.round(p * 100)}%`;
  });
  if (!alive()) return;

  const name = `ig-${job.code}-${job.lang}`;
  const file = new File([blob], `${name}.mp4`, { type: "video/mp4" });
  videoUrl = URL.createObjectURL(file);
  $("video").src = videoUrl;
  $("video").hidden = false;
  $("download-video").href = videoUrl;
  $("download-video").download = file.name;

  const srt = await (await gh(`/contents/${meta.files.srt}?ref=${resultRef(job)}`, { raw: true })).blob();
  if (!alive()) return;
  $("download-srt").href = URL.createObjectURL(new Blob([srt], { type: "application/x-subrip" }));
  $("download-srt").download = `${name}.srt`;

  // 手機上用系統分享面板才能直接「儲存影片」到相簿
  const canShare = navigator.canShare?.({ files: [file] });
  $("share-video").hidden = !canShare;
  $("share-video").onclick = () => navigator.share({ files: [file] }).catch(() => {});

  document.querySelector("#result .actions").hidden = false;
  const engine = { claude: "Claude", google: "Google 翻譯", none: "原文" }[meta.engine] || meta.engine;
  const mb = (blob.size / 1e6).toFixed(1);
  $("result-note").textContent = `共 ${meta.cue_count} 句字幕 · ${engine} · ${mb} MB · 結果保留 7 天`;
  job.stages = Object.fromEntries(STAGES.map((s) => [s.key, "done"]));
  renderStages(job.stages);
  finishJob(job, "done");
}

// ---------- 權杖 ----------

async function connect(token) {
  storage.token = token.trim();
  try {
    await gh(`/actions/workflows/${CFG.workflow}`);
  } catch (e) {
    storage.token = "";
    throw e;
  }
}

function forgetToken(message) {
  pollToken++;
  storage.token = "";
  current = null;
  show("setup");
  $("token-error").textContent = message || "";
  $("token-error").hidden = !message;
}

// ---------- 事件 ----------

function init() {
  $("repo-name").textContent = REPO;
  $("settings-repo").textContent = REPO;
  const pat = new URL("https://github.com/settings/personal-access-tokens/new");
  pat.search = new URLSearchParams({
    name: "IG 字幕翻譯", description: `觸發 ${REPO} 的字幕 workflow`, target_name: CFG.owner,
    expires_in: "90", actions: "write", contents: "read",
  });
  $("pat-link").href = pat;

  $("lang-select").replaceChildren(...TARGET_LANGS.map((l) => new Option(l.label, l.code)));

  // 邀請連結：#token=… 只存在網址的 # 後面，不會送到伺服器；讀完就從網址列拿掉
  const hash = new URLSearchParams(location.hash.slice(1));
  if (hash.get("token")) {
    storage.token = hash.get("token");
    history.replaceState(null, "", location.pathname + location.search);
  }

  $("token-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const button = ev.target.querySelector("button");
    button.disabled = true;
    $("token-error").hidden = true;
    try {
      await connect($("token-input").value);
      $("token-input").value = "";
      show("compose");
      toast("已連線");
    } catch (e) {
      $("token-error").textContent = e.status === 401 ? "這組權杖無效或已過期，請確認後重新貼上。" : explainApiError(e);
      $("token-error").hidden = false;
    } finally {
      button.disabled = false;
    }
  });

  $("paste").hidden = !navigator.clipboard?.readText;
  $("paste").addEventListener("click", async () => {
    try {
      $("url-input").value = (await navigator.clipboard.readText()).trim();
      $("url-error").hidden = true;
    } catch { toast("瀏覽器不允許讀取剪貼簿，請手動貼上"); }
  });

  $("url-input").addEventListener("input", () => { $("url-error").hidden = true; });

  $("job-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const parsed = parseIgUrl($("url-input").value);
    $("url-error").hidden = Boolean(parsed);
    if (!parsed) {
      $("url-error").textContent = "請貼上 Instagram 影片的連結，例如 https://www.instagram.com/reel/XXXX/";
      return;
    }
    const button = $("submit");
    button.disabled = true;
    button.textContent = "送出中…";
    try {
      await submitJob(parsed);
      $("url-input").value = "";
    } catch (e) {
      if (e.status === 401) forgetToken(explainApiError(e));
      else { $("url-error").textContent = explainApiError(e); $("url-error").hidden = false; }
    } finally {
      button.disabled = false;
      button.textContent = "產生字幕影片";
    }
  });

  $("new-job").addEventListener("click", () => { pollToken++; current = null; show("compose"); $("url-input").focus(); });
  $("open-settings").addEventListener("click", () => $("settings").showModal());
  $("copy-invite").addEventListener("click", async () => {
    const link = `${location.origin}${location.pathname}#token=${encodeURIComponent(storage.token)}`;
    try { await navigator.clipboard.writeText(link); toast("已複製邀請連結"); } catch { prompt("複製這個連結給同事：", link); }
  });
  $("forget-token").addEventListener("click", () => { $("settings").close(); forgetToken(); });

  if (!storage.token) return show("setup");
  const unfinished = storage.jobs.find((j) => j.state === "running" && Date.now() - j.createdAt < 60 * 60 * 1000);
  if (unfinished) openJob(unfinished); else show("compose");
}

init();
