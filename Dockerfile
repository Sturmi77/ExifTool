# syntax=docker/dockerfile:1
# ─────────────────────────────────────────────────────────────────────
# ExifTool GUI — Docker Image
# Now serves a FastAPI-based web UI instead of a Tkinter desktop via noVNC.
# Base: python:3.12-slim + ExifTool CLI + FastAPI + Uvicorn
# ─────────────────────────────────────────────────────────────────────
FROM python:3.12-slim

LABEL maintainer="Sturmi77" \
      description="ExifTool GUI — EXIF date & location editor (web UI)" \
      version="0.3.0"

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
        libimage-exiftool-perl \
        fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first (layer cache)
COPY requirements-web.txt .
RUN pip install --no-cache-dir -r requirements-web.txt

# Modell für die Drehungsprüfung (MIT-Lizenz, DuarteBarbosa/deep-image-orientation-detection)
# 755, weil die Rechte auch für den dabei angelegten Ordner gelten
ADD --chmod=755 --checksum=sha256:cffe911c1dff47fbfbbd90110aaab9c07134645c460d35b3ae8832079bea91ba \
    https://huggingface.co/DuarteBarbosa/deep-image-orientation-detection/resolve/9bc7687b9fd5152e220084ca23e13e7fa1daec38/orientation_model_v2_0.9882.onnx \
    models/orientation.onnx

# Copy application source (core logic + web modules)
COPY src/ ./src/
COPY templates ./templates
COPY static ./static

# UID 1026 = Michael auf Synology DS923+
# Config dir must exist in the image so a fresh named volume inherits ownership
# (otherwise the mount is root-owned and GapIndex cannot create gaps.sqlite).
RUN useradd -m -u 1026 -g users exifuser \
    && mkdir -p /home/exifuser/.config/exiftool-gui \
    && chown -R exifuser:users /home/exifuser/.config
USER exifuser

# FastAPI app entrypoint
ENV PYTHONUNBUFFERED=1

CMD ["uvicorn", "src.web.main:app", "--host", "0.0.0.0", "--port", "8000"]
