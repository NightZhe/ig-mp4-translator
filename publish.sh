#!/usr/bin/env bash
# 把 out/ 的內容（影片、字幕、meta.json）推成一個只有單一 commit 的結果分支，前端再用 GitHub API 取回。
# 需要的環境變數：JOB_ID、RESULTS_PREFIX、GH_TOKEN、GITHUB_REPOSITORY
set -euo pipefail

# job_id 會變成分支名稱，格式不對就不推
[[ "$JOB_ID" =~ ^([0-9]{14}-[a-z0-9]{8}|selftest)$ ]] || { echo "::error::job_id 格式不正確"; exit 1; }

python -m pipeline finish
cd out
rm -rf .git
git init -q -b result
git add -A
git -c user.name="github-actions[bot]" -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit -q -m "result ${JOB_ID}"
git push -q -f "https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" \
  "HEAD:refs/heads/${RESULTS_PREFIX}/${JOB_ID}"
echo "published ${RESULTS_PREFIX}/${JOB_ID}"
