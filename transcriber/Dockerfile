# TopTutor transcriber (build plan P1). Models are not in the image: they are mounted at /models
# (src/3D-Speaker, gipformer, models/sherpa, silero_vad.onnx) and the modelscope cache at /root/.cache/modelscope.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt constraints.txt ./
# torch from the CPU index; the rest is the exact set that ran on Linux on 2026-12-11/12, installed without
# resolving (the frozen set has one unused conflict pip refuses: kernels wants huggingface-hub>=1.32).
RUN pip install --no-cache-dir torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir --no-deps -r requirements.txt \
 && pip install --no-cache-dir -c constraints.txt "fastapi>=0.110" "uvicorn>=0.29" "httpx>=0.27" "pydantic>=2"
COPY runner.py service.py link.py ./
COPY chain ./chain
ENV ASR_HOME=/models THREADS=4 WORKERS=1 PYTHONUNBUFFERED=1
EXPOSE 8090
CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "8090"]
