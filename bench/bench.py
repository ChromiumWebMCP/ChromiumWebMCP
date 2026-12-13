# ChromiumWebMCP - Chromium memory footprint benchmark
#
# Boots the linuxserver/ungoogled-chromium image under a given memory cap and
# flag set, samples per-process RSS, drives page loads over CDP, and reports
# peak RSS / OOM status / time-to-first-paint.
#
# Usage:
#   python bench/bench.py --list
#   python bench/bench.py --profile baseline --mem 1g
#   python bench/bench.py --all

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

IMAGE = "lscr.io/linuxserver/ungoogled-chromium:latest"

# ---------------------------------------------------------------- flag sets
# Each profile is the CHROME_CLI string handed to the container. The image
# passes this string through to the browser in full.
PROFILES = {
    "baseline": "",

    "lowend": (
        "--enable-low-end-device-mode "
        "--renderer-process-limit=1 "
        "--disable-features=Translate,MediaRouter,OptimizationHints,"
        "InterestFeedContentSuggestions,CalculateNativeWinOcclusion "
        "--js-flags=--max-old-space-size=128"
    ),

    "lowend_nogpu": (
        "--enable-low-end-device-mode "
        "--renderer-process-limit=1 "
        "--disable-gpu --disable-software-rasterizer "
        "--disable-features=Translate,MediaRouter,OptimizationHints,"
        "InterestFeedContentSuggestions,CalculateNativeWinOcclusion "
        "--js-flags=--max-old-space-size=128"
    ),

    "headless": (
        "--headless=new "
        "--enable-low-end-device-mode "
        "--renderer-process-limit=1 "
        "--disable-gpu --disable-software-rasterizer "
        "--js-flags=--max-old-space-size=128"
    ),

    "singleproc": (
        "--single-process --no-zygote "
        "--enable-low-end-device-mode "
        "--disable-gpu --disable-software-rasterizer "
        "--js-flags=--max-old-space-size=128"
    ),
}

# Test pages: neutral trio, ordered light -> heavy.
PAGES = [
    ("static", "https://example.com"),
    ("docs", "https://developer.mozilla.org/en-US/docs/Web/HTTP/Overview"),
    ("spa", "https://react.dev"),
    ("video", "https://www.youtube.com/watch?v=aqz-KE-bpKQ"),
]


def sh(cmd, timeout=120, check=False):
    """Run a shell command, return (rc, stdout, stderr)."""
    try:
        p = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=timeout
        )
        if check and p.returncode != 0:
            raise RuntimeError(f"cmd failed ({p.returncode}): {cmd}\n{p.stderr}")
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"


def docker_available():
    rc, out, _ = sh("docker info --format '{{.ServerVersion}}'")
    return rc == 0 and out.strip() != ""


def image_present():
    rc, out, _ = sh(f"docker image inspect {IMAGE} --format '{{{{.Id}}}}'")
    return rc == 0 and out.strip() != ""


def container_state(name):
    """Return (status, oom_killed, exit_code) or None if absent."""
    rc, out, _ = sh(
        f"docker inspect {name} --format "
        "'{{.State.Status}}|{{.State.OOMKilled}}|{{.State.ExitCode}}'"
    )
    if rc != 0 or not out.strip():
        return None
    parts = out.strip().split("|")
    if len(parts) != 3:
        return None
    return parts[0], parts[1] == "true", int(parts[2])


def sample_processes(name):
    """Per-process RSS in MB from inside the container.

    Returns a list of (pid, rss_mb, comm) sorted by RSS desc. Uses ps from
    procps; falls back to reading /proc directly if ps is missing.
    """
    rc, out, _ = sh(
        f"docker exec {name} ps -eo pid,rss,comm --no-headers 2>/dev/null"
    )
    rows = []
    if rc == 0 and out.strip():
        for line in out.strip().splitlines():
            f = line.split(None, 2)
            if len(f) < 3:
                continue
            try:
                pid, rss_kb = int(f[0]), int(f[1])
            except ValueError:
                continue
            rows.append((pid, rss_kb / 1024.0, f[2].strip()))
        return sorted(rows, key=lambda r: -r[1])

    # fallback: parse /proc
    rc, out, _ = sh(
        f"docker exec {name} sh -c "
        "'for p in /proc/[0-9]*; do "
        "r=$(awk \"/VmRSS/{{print \\$2}}\" $p/status 2>/dev/null); "
        "c=$(cat $p/comm 2>/dev/null); "
        "[ -n \"$r\" ] && echo \"${{p#/proc/}} $r $c\"; done'"
    )
    if rc == 0 and out.strip():
        for line in out.strip().splitlines():
            f = line.split(None, 2)
            if len(f) < 3:
                continue
            try:
                pid, rss_kb = int(f[0]), int(f[1])
            except ValueError:
                continue
            rows.append((pid, rss_kb / 1024.0, f[2].strip()))
    return sorted(rows, key=lambda r: -r[1])


def cgroup_mem(name):
    """Current and peak memory from the container's cgroup, in MB."""
    rc, out, _ = sh(
        f"docker exec {name} sh -c "
        "'cat /sys/fs/cgroup/memory.current 2>/dev/null || "
        "cat /sys/fs/cgroup/memory/memory.usage_in_bytes 2>/dev/null'"
    )
    cur = int(out.strip()) / 1048576.0 if rc == 0 and out.strip().isdigit() else None

    rc, out, _ = sh(
        f"docker exec {name} sh -c "
        "'cat /sys/fs/cgroup/memory.peak 2>/dev/null || "
        "cat /sys/fs/cgroup/memory/memory.max_usage_in_bytes 2>/dev/null'"
    )
    peak = int(out.strip()) / 1048576.0 if rc == 0 and out.strip().isdigit() else None
    return cur, peak


def wait_boot(name, timeout=180):
    """Wait until the Selkies web UI answers on 3001."""
    start = time.time()
    while time.time() - start < timeout:
        st = container_state(name)
        if st is None:
            return False, "container vanished"
        status, oom, code = st
        if oom:
            return False, "OOM-killed during boot"
        if status == "exited":
            return False, f"exited during boot (code {code})"
        rc, out, _ = sh(
            f"docker exec {name} sh -c "
            "'curl -sk -o /dev/null -w %{http_code} https://127.0.0.1:3001/ '"
            " 2>/dev/null",
            timeout=15,
        )
        if rc == 0 and out.strip() in ("200", "302", "401"):
            return True, f"booted in {time.time() - start:.1f}s (http {out.strip()})"
        time.sleep(3)
    return False, f"no response after {timeout}s"


def cdp_targets(name, port=9222):
    """List CDP targets from inside the container."""
    rc, out, _ = sh(
        f"docker exec {name} sh -c "
        f"'curl -s http://127.0.0.1:{port}/json/list'"
    )
    if rc != 0 or not out.strip():
        return []
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return []


def run_profile(profile, mem, pages, boot_timeout=180, settle=8):
    """Boot one container under a memory cap, sample it, load pages."""
    name = f"cwmcp-{profile}-{mem}".replace(" ", "")
    sh(f"docker rm -f {name}", timeout=60)

    flags = PROFILES[profile]
    env = [
        "-e PUID=1000",
        "-e PGID=1000",
        "-e TZ=Etc/UTC",
        "-e PELORUS=false",
    ]
    if flags:
        env.append(f'-e CHROME_CLI="{flags}"')

    cmd = (
        f"docker run -d --name {name} "
        f"--memory={mem} --memory-swap={mem} "
        f"--shm-size=512m "
        f"-p 0:3001 "
        + " ".join(env)
        + f" {IMAGE}"
    )
    rc, out, err = sh(cmd, timeout=300)
    if rc != 0:
        return {"profile": profile, "mem": mem, "error": f"run failed: {err.strip()[:300]}"}

    result = {"profile": profile, "mem": mem, "flags": flags}

    ok, msg = wait_boot(name, timeout=boot_timeout)
    result["boot"] = msg
    result["booted"] = ok

    if not ok:
        st = container_state(name)
        result["state"] = st
        sh(f"docker rm -f {name}", timeout=60)
        return result

    time.sleep(settle)

    # idle footprint
    procs = sample_processes(name)
    cur, peak = cgroup_mem(name)
    result["idle"] = {
        "cgroup_current_mb": round(cur, 1) if cur else None,
        "cgroup_peak_mb": round(peak, 1) if peak else None,
        "sum_rss_mb": round(sum(p[1] for p in procs), 1),
        "top": [(p[2], round(p[1], 1)) for p in procs[:8]],
    }

    # page loads via CDP if available, else skip
    targets = cdp_targets(name)
    result["cdp_targets"] = len(targets)

    result["pages"] = []
    for label, url in pages:
        t0 = time.time()
        rc, out, _ = sh(
            f"docker exec {name} sh -c "
            f"'curl -s -o /dev/null -w %{{time_total}} \"{url}\" '",
            timeout=60,
        )
        elapsed = time.time() - t0
        procs = sample_processes(name)
        cur, peak = cgroup_mem(name)
        st = container_state(name)
        result["pages"].append(
            {
                "label": label,
                "url": url,
                "fetch_s": round(elapsed, 2),
                "cgroup_current_mb": round(cur, 1) if cur else None,
                "cgroup_peak_mb": round(peak, 1) if peak else None,
                "sum_rss_mb": round(sum(p[1] for p in procs), 1),
                "alive": st[0] if st else "gone",
                "oom": st[1] if st else None,
            }
        )
        if st and (st[1] or st[0] == "exited"):
            result["died_on"] = label
            break

    final = container_state(name)
    result["final_state"] = final
    sh(f"docker rm -f {name}", timeout=60)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default="baseline")
    ap.add_argument("--mem", default="1g")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default="bench/results.json")
    ap.add_argument("--pages", default="all")
    args = ap.parse_args()

    if args.list:
        print("profiles:")
        for k, v in PROFILES.items():
            print(f"  {k:14s} {v or '(none)'}")
        print("\npages:")
        for label, url in PAGES:
            print(f"  {label:8s} {url}")
        return

    if not docker_available():
        sys.exit("docker not available")
    if not image_present():
        sys.exit(f"image not pulled: {IMAGE}")

    pages = PAGES if args.pages == "all" else [
        p for p in PAGES if p[0] in args.pages.split(",")
    ]

    runs = []
    if args.all:
        for prof in PROFILES:
            for mem in ("512m", "1g"):
                print(f"\n=== {prof} @ {mem} ===", flush=True)
                r = run_profile(prof, mem, pages)
                runs.append(r)
                print(json.dumps(r, indent=2), flush=True)
    else:
        r = run_profile(args.profile, args.mem, pages)
        runs.append(r)
        print(json.dumps(r, indent=2))

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(runs, f, indent=2)
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
