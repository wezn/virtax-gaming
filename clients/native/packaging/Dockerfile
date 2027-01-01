# Everything needed to compile and pack the Linux app. The app itself never runs in a container.
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates gcc libc6-dev libavcodec-dev libavutil-dev libopus-dev libsdl2-dev libswscale-dev \
      pkg-config python3 python3-packaging python3-pil && rm -rf /var/lib/apt/lists/*
