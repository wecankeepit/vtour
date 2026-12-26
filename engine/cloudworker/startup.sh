#!/bin/bash
# A cloud render worker's startup script (engine/cloudrender.py fills in the bucket and the job): runs as root on a Spot L4 VM made
# from a Deep Learning VM image. No key on this machine: the attached service account is its only credential.
set -eu
export HOME=/root DEBIAN_FRONTEND=noninteractive
bucket=gs://@BUCKET@
job=@JOB@
exec > >(tee -a /var/log/vtour-worker.log /dev/ttyS0) 2>&1
name=$(curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/name)
diag() {
  echo "--- diagnostics"; node --version; google-chrome --version; ls -la /root/remote | head -30
  echo "--- vite.log"; tail -n 40 /var/log/vite.log; echo "--- vulkan"; vulkaninfo --summary 2>&1 | head -25
  cat > /tmp/gl.html <<'HTML'
<script>const g=document.createElement('canvas').getContext('webgl2');document.write(g?'GL '+g.getParameter(g.RENDERER):'no webgl2')</script>
HTML
  for flags in "--enable-features=Vulkan --use-angle=vulkan --enable-gpu" "--use-angle=gl-egl --use-gl=angle --enable-gpu" "--use-angle=swiftshader --enable-unsafe-swiftshader --disable-gpu"; do
    echo "--- webgl with: $flags"
    timeout 60 google-chrome --headless=new --no-sandbox --ignore-gpu-blocklist $flags --enable-logging=stderr --dump-dom file:///tmp/gl.html 2>&1 | grep -iE "^GL|webgl|no webgl2|gpu|vulkan|angle|egl" | grep -v dbus | head -8
  done
}
trap 'rc=$?; echo "VTOUR_EXIT $rc $(date -u +%T)"; if [ "$rc" != 0 ]; then diag || true; fi; gcloud storage cp /var/log/vtour-worker.log "$bucket/logs/$name.log" || true' EXIT
worker=$(echo "$name" | sed -E 's/^vtour-w-[a-z0-9]+-([0-9]+).*/\1/')
mkdir -p /root/remote
cd /root/remote
echo "VTOUR_START $(date -u +%T) $name job $job"
gcloud storage cp -r "$bucket/bundle/*" /root/remote/
gcloud storage cp "$bucket/job.json" /root/remote/job.json
if ! nvidia-smi; then /opt/deeplearning/install-driver.sh; fi
nvidia-smi
curl -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -o /tmp/chrome.deb
apt-get update -qq
apt-get install -y -qq /tmp/chrome.deb ffmpeg libvulkan1 vulkan-tools libegl1 libgles2 libglvnd0 libx11-6 libxext6 fonts-dejavu-core
# The Deep Learning VM image ships the NVIDIA driver for compute only (no Vulkan/GL userspace, so Chrome would fall back to the CPU):
# add the graphics libraries of exactly the driver version that is loaded (measured 2026-12-02: libnvidia-gl-580-server 580.178.04).
drv=$(cat /sys/module/nvidia/version)
series=$(dpkg-query -W -f='${Package}
' 'libnvidia-compute-*' | head -1 | sed 's/^libnvidia-compute-//')
full=$(apt-cache madison "libnvidia-gl-$series" | awk -v v="$drv" 'index($3, v) {print $3; exit}')
echo "VTOUR_GL driver $drv series $series package $full"
apt-get install -y -qq --no-install-recommends "libnvidia-gl-$series=$full" "libnvidia-common-$series=$full"
vulkaninfo --summary 2>/dev/null | grep -q "NVIDIA L4" || { echo "VTOUR_NO_GPU_VULKAN: refusing to render on the CPU"; exit 3; }
curl -fsSL https://nodejs.org/dist/v22.15.0/node-v22.15.0-linux-x64.tar.xz | tar -xJ -C /tmp
export PATH=/tmp/node-v22.15.0-linux-x64/bin:$PATH
(cd player && npm ci --no-audit --no-fund)
export QUOTA_PROJECT=$(python3 -c "import json;print(json.load(open('/root/remote/job.json'))['quotaProject'])")
python3 relay.py &
sleep 1
# no root request here: every root request is a counted session (the PC debited exactly one for this VM); the page makes it
curl -fsS -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token >/dev/null
(cd player && node node_modules/vite/bin/vite.js --config vite.worker.config.js > /var/log/vite.log 2>&1 &)
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:4175/mesh.html -o /dev/null && break; sleep 1; done
echo "VTOUR_RENDER $(date -u +%T)"
python3 worker.py --job /root/remote/job.json --worker "$worker" --root /root/remote
echo "VTOUR_DONE $(date -u +%T)"
sleep 5
shutdown -h now
