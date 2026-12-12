FROM python:3.12-slim

# ffmpeg：解音訊、燒字幕；Noto Sans CJK：韓／日／中文字幕的字型
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# deno：yt-dlp 下載 YouTube 時要用它執行 YouTube 的播放器腳本
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY pipeline pipeline
COPY web web
COPY server.py .

ENV PYTHONUNBUFFERED=1
# Railway 會用 PORT 環境變數指定要監聽的埠
CMD ["sh", "-c", "exec uvicorn server:app --host 0.0.0.0 --port ${PORT:-8000}"]
