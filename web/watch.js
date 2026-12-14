// 觀看頁面：播放沒有燒字幕的影片，字幕用瀏覽器內建的字幕軌，讓觀眾自己切換語言。
// 用內建字幕軌（而不是自己畫在影片上）是因為 iPhone 全螢幕播放時只顯示內建的字幕。

const LANG_KEY = "igsub.watch.lang";
const POLL_MS = 3000;
const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const jobId = location.pathname.split("/").filter(Boolean).pop();
const api = `../api/jobs/${encodeURIComponent(jobId)}`;

const TEXT = {
  missing: "這支影片不存在，或連結已經過期。 · 영상이 없거나 링크가 만료되었습니다.",
  working: "影片還在處理中，完成後會自動顯示。 · 영상을 처리하는 중입니다. 완료되면 자동으로 표시됩니다.",
  failed: "這支影片處理失敗，請向分享的人確認。 · 영상 처리에 실패했습니다. 공유한 분께 문의해 주세요.",
  offline: "連不上伺服器，正在重試… · 서버에 연결할 수 없습니다. 다시 시도하는 중…",
  off: "關閉 · 끄기",
};

function status(text) {
  $("status").textContent = text;
  $("status").hidden = false;
  $("player").hidden = true;
}

function preferred(tracks) {
  // 先看連結指定（?lang=ko）、再看這位觀眾上次選的、最後照瀏覽器語言猜
  const codes = tracks.map((t) => t.code);
  const match = (want) => want && codes.find((c) => c.toLowerCase() === want.toLowerCase() || c.split("-")[0] === want.toLowerCase().split("-")[0]);
  const asked = new URLSearchParams(location.search).get("lang");
  if (asked === "off") return "";
  const saved = localStorage.getItem(LANG_KEY);
  if (!asked && saved === "") return "";
  for (const want of [asked, saved, ...(navigator.languages || [navigator.language])]) {
    const hit = match(want);
    if (hit) return hit;
  }
  return codes[0] || "";
}

let selected = ""; // 目前要顯示的字幕語言代碼，空字串是關閉

function apply() {
  for (const track of $("video").textTracks) track.mode = track.language === selected ? "showing" : "disabled";
  for (const button of $("tracks").children) button.setAttribute("aria-pressed", String(button.dataset.code === selected));
}

function choose(code, remember) {
  selected = code;
  apply();
  if (remember) localStorage.setItem(LANG_KEY, code);
}

function play(job) {
  const video = $("video");
  const tracks = job.result.watchable ? job.result.tracks : [];
  // 舊的成品沒有無字幕版，就直接播燒好字幕的影片，不提供切換
  selected = preferred(tracks);
  video.replaceChildren(
    ...tracks.map((t) => Object.assign(document.createElement("track"), {
      kind: "subtitles", srclang: t.code, label: t.native, src: `${api}/subtitles/${t.code}.vtt`, default: t.code === selected,
    })),
  );
  video.src = `${api}/${job.result.watchable ? "clean" : "video"}`;

  $("tracks").replaceChildren(
    ...[...tracks.map((t) => [t.code, t.native]), ["", TEXT.off]].map(([code, label]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.code = code;
      button.textContent = label;
      button.addEventListener("click", () => choose(code, true));
      return button;
    }),
  );
  $("tracks").parentElement.hidden = tracks.length === 0;
  apply();
  // 瀏覽器載入影片時會照自己的規則重新挑一次字幕，等它挑完再套用一次我們的選擇
  video.addEventListener("loadedmetadata", () => {
    apply();
    // 之後觀眾也可能從播放器自己的字幕選單切換，按鈕要跟著變
    setTimeout(() => video.textTracks.addEventListener("change", () => {
      const showing = [...video.textTracks].filter((t) => t.mode === "showing").map((t) => t.language);
      if (showing.length > 1) return apply(); // 同時開兩條字幕會疊在一起，只留選定的那條
      selected = showing[0] || "";
      apply();
    }), 0);
  }, { once: true });

  $("title").textContent = job.title;
  document.title = job.title;
  if (job.expires_at) {
    const when = new Date(job.expires_at * 1000).toLocaleString(undefined, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
    $("expires").textContent = `連結有效至 ${when} · 링크 만료: ${when}`;
  }
  $("status").hidden = true;
  $("player").hidden = false;
}

async function main() {
  for (;;) {
    let res;
    try {
      res = await fetch(api, { cache: "no-store" });
    } catch {
      status(TEXT.offline);
      await sleep(POLL_MS * 2);
      continue;
    }
    if (res.status === 404) return status(TEXT.missing);
    if (!res.ok) {
      status(TEXT.offline);
      await sleep(POLL_MS * 2);
      continue;
    }
    const job = await res.json();
    if (job.state === "done") return play(job);
    if (job.state === "failed") return status(TEXT.failed);
    status(TEXT.working);
    await sleep(POLL_MS);
  }
}

main();
