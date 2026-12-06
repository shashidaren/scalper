#!/usr/bin/env bash
# Isolated incident diagnostic: no production mounts, credentials or network.
# This does not configure production, place orders or establish live readiness.
set -euo pipefail
umask 077

if [ "$#" -ne 6 ]; then
  echo 'Usage: mt5_offline_bridge_lab.sh IMAGE INSTALL_CONTAINER BRIDGE_CONTAINER CLIENT_IMAGE TERMINAL_SHA256 BRIDGE_SHA256' >&2
  exit 2
fi
image=$1
install_src=$2
bridge_src=$3
client_image=$4
terminal_sha=$5
bridge_sha=$6
for hash in "$terminal_sha" "$bridge_sha"; do
  [[ "$hash" =~ ^[0-9a-f]{64}$ ]] || { echo 'STOP: invalid SHA-256.' >&2; exit 1; }
done
install_dir=/tmp/isolated-prefix/drive_c/MT5
bridge_path=/opt/wineprefix/drive_c/mt5server.exe

for container in mt5 "$install_src" "$bridge_src"; do
  [ "$(docker inspect -f '{{.State.Running}}' "$container")" = false ] || {
    echo "STOP: $container is running." >&2; exit 1;
  }
done
production_id=$(docker inspect -f '{{.Id}}' mt5)
for container in "$install_src" "$bridge_src"; do
  [ "$(docker inspect -f '{{.Id}}' "$container")" != "$production_id" ] || {
    echo 'STOP: production container cannot be a lab source.' >&2; exit 1;
  }
done
for unit in scalper-bot scalper-btc-bot; do
  state=$(systemctl show -p ActiveState --value "$unit")
  case "$state" in inactive|failed) echo "$unit: $state";;
    *) echo "STOP: $unit is $state." >&2; exit 1;; esac
done

python3 - "$image" "$client_image" <<'PY'
import json, shutil, subprocess, sys
m = {}
with open('/proc/meminfo') as f:
    for line in f:
        p = line.split()
        if len(p) >= 2:
            m[p[0].rstrip(':')] = int(p[1])
available = m.get('MemAvailable', 0)
swap_used = m.get('SwapTotal', 0) - m.get('SwapFree', 0)
print(f'Available RAM: {available // 1024} MiB; swap used: {swap_used // 1024} MiB')
if available < 2097152 or swap_used > 262144:
    sys.exit('STOP: insufficient memory or swap pressure.')
info = json.loads(subprocess.check_output(['docker', 'info', '--format', '{{json .}}'], text=True))
if not all(info.get(k) is True for k in ('MemoryLimit', 'SwapLimit', 'CpuCfsQuota', 'PidsLimit')):
    sys.exit('STOP: Docker resource-limit support not confirmed.')
free = shutil.disk_usage(info['DockerRootDir']).free
print(f'Docker storage free: {free // (1024**2)} MiB')
if free < 4 * 1024**3:
    sys.exit('STOP: less than 4 GiB free in Docker storage.')
for image in sys.argv[1:]:
    img = json.loads(subprocess.check_output(['docker', 'image', 'inspect', image], text=True))[0]
    c = img.get('Config') or {}
    if c.get('Volumes'):
        sys.exit('STOP: an image declares volumes.')
    env = [e.split('=', 1) for e in (c.get('Env') or [])]
    sensitive = ('PASSWORD', 'PASSWD', 'TOKEN', 'SECRET', 'LOGIN', 'MT5_', 'API_KEY')
    if any(any(x in p[0].upper() for x in sensitive) or
           ('PROXY' in p[0].upper() and len(p) > 1 and p[1]) for p in env):
        sys.exit('STOP: potentially sensitive image environment.')
print('Host and image preflight: OK')
PY

check_hash() {
  local container=$1 path=$2 expected=$3 result
  result=$(docker cp "$container:$path" - | tar -xO | sha256sum)
  [ "${result%% *}" = "$expected" ] || { echo "STOP: hash mismatch for $path" >&2; exit 1; }
}
check_hash "$install_src" "$install_dir/terminal64.exe" "$terminal_sha"
check_hash "$bridge_src" "$bridge_path" "$bridge_sha"
echo 'Source executable hashes: OK'

# Inspect the stopped lab archive without extracting it to the host.
docker cp "$install_src:$install_dir" - | python3 -c '
import json, posixpath, shutil, subprocess, sys, tarfile
total = count = 0
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|*") as archive:
    for member in archive:
        name = posixpath.normpath(member.name)
        if ".." in member.name.split("/") or (name != "MT5" and not name.startswith("MT5/")):
            sys.exit("STOP: unexpected archive path.")
        if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
            sys.exit("STOP: archive contains a link or special file.")
        count += 1
        if count > 20000:
            sys.exit("STOP: too many archive entries.")
        if member.isfile():
            total += member.size
info = json.loads(subprocess.check_output(["docker", "info", "--format", "{{json .}}"], text=True))
free = shutil.disk_usage(info["DockerRootDir"]).free
print(f"Lab folder: {count} entries, {total // (1024**2)} MiB")
if total > 1536 * 1024**2 or free - total < 3 * 1024**3:
    sys.exit("STOP: insufficient storage headroom.")
'

out=$(mktemp -d /tmp/scalper-bridge-lab.XXXXXX)
suffix=${out##*.}
name="scalper-bridge-lab-$suffix"
client="scalper-bridge-client-$suffix"
lab_created=0
client_created=0
cleanup() {
  if [ "$client_created" = 1 ]; then docker stop -t 5 "$client" >/dev/null 2>&1 || true; fi
  if [ "$lab_created" = 1 ]; then docker stop -t 5 "$name" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM
echo "Private output: $out"
echo "Lab container: $name"

cat >"$out/run.sh" <<'SCRIPT'
#!/bin/sh
set -eu
export HOME=/tmp/isolated-home WINEPREFIX=/tmp/isolated-prefix DISPLAY=:88
export WINEDEBUG="-all,+err" WINEDLLOVERRIDES="mscoree="
[ ! -e "$HOME" ] && [ ! -e "$WINEPREFIX" ] || { echo 'STOP: prefix exists'; exit 1; }
[ -s /tmp/MT5/terminal64.exe ] && [ -s /tmp/mt5server.exe ] || { echo 'STOP: files missing'; exit 1; }
mkdir -m 700 "$HOME" "$WINEPREFIX"
Xvfb :88 -screen 0 1024x768x24 >/tmp/xvfb.log 2>&1 &
xvfb=$!
ready=no
for i in 1 2 3 4 5 6 7 8 9 10; do
  if kill -0 "$xvfb" 2>/dev/null && [ -S /tmp/.X11-unix/X88 ]; then ready=yes; break; fi
  sleep 1
done
[ "$ready" = yes ] || { echo 'DISPLAY_FAILED'; exit 1; }
echo 'DISPLAY_OK'
wine --version
exec 3<&0
if timeout -s KILL 60 wineboot -u <&3; then echo 'WINEBOOT_OK'; else echo 'WINEBOOT_FAILED'; exit 1; fi
if timeout -s KILL 40 wineserver -w <&3; then echo 'WINESERVER_WAIT_OK'; else echo 'WINESERVER_WAIT_FAILED'; exit 1; fi
[ -s "$WINEPREFIX/system.reg" ] || { echo 'PREFIX_REGISTRY_MISSING'; exit 1; }
mv /tmp/MT5 "$WINEPREFIX/drive_c/MT5"
wine 'C:\MT5\terminal64.exe' /portable <&3 &
sleep 10
wine /tmp/mt5server.exe --host 127.0.0.1 --port 18812 <&3 &
echo 'BRIDGE_LAUNCHED'
touch /tmp/bridge-launched
sleep 110
SCRIPT

docker create -it --name "$name" --restart no --network none --no-healthcheck \
  --memory 1536m --memory-swap 1536m --cpus 1 --pids-limit 192 \
  --entrypoint /bin/sh "$image" /tmp/run.sh >/dev/null
lab_created=1

docker inspect "$name" | python3 -c '
import json, sys
d=json.load(sys.stdin)[0]; h=d["HostConfig"]; c=d["Config"]
env=[e.split("=",1) for e in (c.get("Env") or [])]
sensitive=("PASSWORD","PASSWD","TOKEN","SECRET","LOGIN","MT5_","API_KEY")
unsafe=any(any(x in p[0].upper() for x in sensitive) or ("PROXY" in p[0].upper() and len(p)>1 and p[1]) for p in env)
ok=(h.get("NetworkMode")=="none" and h.get("Memory")==1610612736 and h.get("MemorySwap")==1610612736 and h.get("NanoCpus")==1000000000 and h.get("PidsLimit")==192 and not h.get("Privileged") and not h.get("Binds") and not h.get("Mounts") and not d.get("Mounts") and not h.get("PortBindings") and not h.get("PublishAllPorts") and c.get("Tty") is True and c.get("OpenStdin") is True and not unsafe)
print("Offline lab restrictions:", "OK" if ok else "NOT CONFIRMED")
if not ok: sys.exit("STOP: lab restrictions not confirmed.")
'
docker cp "$out/run.sh" "$name:/tmp/run.sh" >/dev/null
docker cp "$install_src:$install_dir" - | docker cp - "$name:/tmp" >/dev/null
docker cp "$bridge_src:$bridge_path" - | docker cp - "$name:/tmp" >/dev/null
check_hash "$name" /tmp/MT5/terminal64.exe "$terminal_sha"
check_hash "$name" /tmp/mt5server.exe "$bridge_sha"
echo 'Copied executable hashes: OK'

# Recheck immediately before launch; this cannot prevent a concurrent restart.
[ "$(docker inspect -f '{{.State.Running}}' mt5)" = false ] || { echo 'STOP: mt5 started during preflight.' >&2; exit 1; }
for unit in scalper-bot scalper-btc-bot; do
  state=$(systemctl show -p ActiveState --value "$unit")
  case "$state" in inactive|failed) :;; *) echo "STOP: $unit is $state." >&2; exit 1;; esac
done
docker start "$name" >/dev/null
# One bounded wait inside the lab; the server remains offline throughout.
if ! timeout -k 5 130 docker exec "$name" /bin/sh -c 'while [ ! -f /tmp/bridge-launched ]; do sleep 1; done'; then
  docker logs "$name" >"$out/server.log" 2>&1 || true
  echo "STOP: lab did not reach the bridge launch. Private log: $out/server.log" >&2
  exit 1
fi
echo 'Bridge launch attempted; allowing 20 seconds for startup.'
sleep 20

client_script=$(cat <<'PY'
import rpyc, sys
print('Client RPyC:', rpyc.__version__, flush=True)
stage = 'basic_connect'
try:
    basic = rpyc.connect('127.0.0.1', 18812, config={'sync_request_timeout': 5})
    stage = 'basic_ping'
    basic.ping(timeout=5)
    print('BASIC_PING: OK', flush=True)
    basic.close()
    # RPyC 6.0.2's classic module aliases ClassicService as SlaveService;
    # core.service.SlaveService alone does not install conn.modules.
    from rpyc.core.service import ClassicService
    stage = 'classic_connect'
    conn = rpyc.connect('127.0.0.1', 18812, service=ClassicService,
                        config={'sync_request_timeout': 15})
    print('CLASSIC_SERVICE_CONNECT: OK', flush=True)
    stage = 'mt5_module'
    mt5 = conn.modules.MetaTrader5
    print('MT5_MODULE: imported', flush=True)
    stage = 'mt5_initialize'
    ok = bool(mt5.initialize(r'C:\MT5\terminal64.exe', timeout=10000, portable=True))
    print('MT5_INITIALIZE:', 'OK' if ok else 'FAILED', flush=True)
    if not ok:
        error = mt5.last_error()
        print('MT5_ERROR_CODE:', error[0] if error else 'unknown', flush=True)
        sys.exit(1)
    stage = 'mt5_version'
    print('MT5_VERSION:', mt5.version(), flush=True)
except Exception as exc:
    print('BRIDGE_TEST_ERROR:', stage, type(exc).__name__, flush=True)
    sys.exit(1)
PY
)

docker create --name "$client" --restart no --network "container:$name" --no-healthcheck --read-only \
  --memory 128m --memory-swap 128m --cpus 0.25 --pids-limit 64 \
  --entrypoint /bin/sh "$client_image" -c 'exec timeout -s KILL 40 python3 -u -c "$1"' sh "$client_script" >/dev/null
client_created=1
target_id=$(docker inspect -f '{{.Id}}' "$name")
# Verify client restrictions without exposing its environment values.
docker inspect "$client" | python3 -c '
import json,sys
d=json.load(sys.stdin)[0]; h=d["HostConfig"]; c=d["Config"]
net=h.get("NetworkMode", "")
env=[e.split("=",1) for e in (c.get("Env") or [])]
sensitive=("PASSWORD","PASSWD","TOKEN","SECRET","LOGIN","MT5_","API_KEY")
unsafe=any(any(x in p[0].upper() for x in sensitive) or ("PROXY" in p[0].upper() and len(p)>1 and p[1]) for p in env)
ok=(net in ("container:"+sys.argv[1],"container:"+sys.argv[2]) and h.get("Memory")==134217728 and h.get("MemorySwap")==134217728 and h.get("NanoCpus")==250000000 and h.get("PidsLimit")==64 and h.get("ReadonlyRootfs") is True and not h.get("Privileged") and not h.get("Binds") and not h.get("Mounts") and not d.get("Mounts") and not unsafe)
print("Offline client restrictions:", "OK" if ok else "NOT CONFIRMED")
if not ok: sys.exit("STOP: client restrictions not confirmed.")
' "$name" "$target_id"

result=0
if timeout -k 5 50 docker start -a "$client"; then
  echo 'Isolated bridge check completed.'
else
  result=$?
  echo 'Isolated bridge check failed or timed out.' >&2
fi
docker logs "$name" >"$out/server.log" 2>&1 || true
echo "Private server log: $out/server.log"
echo "Lab containers will be stopped and preserved: $name, $client"
echo 'No credentials were supplied; the copied lab folder may contain account data. No order API was called.'
exit "$result"
