# Chromium memory footprint — measured

Measured on Docker Desktop, x86_64, 4 CPUs, ~1.96 GB VM RAM.
Image: `lscr.io/linuxserver/ungoogled-chromium:latest` (3.4 GB), Chrome 159.0.8154.58.

Flags in all runs: `--enable-low-end-device-mode --renderer-process-limit=1`.

## Headline

| Cap | Idle RSS | After 4 pages | `memory.events max` | Verdict |
|---|---|---|---|---|
| 512 MB | 393 MB | 512 MB (pinned) | **1,554,766** | Alive, unusable |
| 1 GB | — | 1,060 MB | 2,310 | Works |

`memory.events max` counts times the cgroup hit its ceiling and had to reclaim.
Zero means comfortable. 1.5 million means it spent the whole session evicting
pages to stay alive.

## Per-page, 512 MB

| Page | Current | Reclaim events | CDP responsive |
|---|---|---|---|
| idle | 406 MB | 8,617 | yes |
| example.com | 533 MB | 22,431 | yes |
| react.dev | 537 MB | 120,046 | yes |
| MDN docs | 537 MB | 605,144 | yes |
| YouTube | 537 MB | 1,554,766 | **no** (timeout) |

## Per-page, 1 GB

| Page | Current | Reclaim events |
|---|---|---|
| idle | 805 MB | 0 |
| example.com | 643 MB | 0 |
| react.dev | 733 MB | 0 |
| MDN docs | 771 MB | 0 |
| YouTube | 1,060 MB | 2,310 |

## Conclusions

1. **512 MB does not OOM-kill, it thrashes.** The container stays `running` with
   `oom_kill 0` the whole time. Any health check that only looks at process
   liveness will report green while the browser is unusable. Watch
   `memory.events`, not `State.OOMKilled`.

2. **1 GB is the practical floor** for a browser that loads real pages. It has
   headroom until video, which lands at 1.06 GB and starts reclaiming.

3. **1.5 GB is the safe number** for general use with video and a few tabs.

4. **Free PaaS (512 MB, 0.1 CPU) cannot host the worker.** It boots and serves
   the UI, but the first real page load puts it into permanent reclaim. The
   control plane is a different story — it is a few MB of Python.

5. **`--remote-debugging-address` is ignored** by modern Chrome. CDP always
   binds `127.0.0.1:9222`. To reach it from outside the container you must
   forward inside (a small TCP proxy) or use `--remote-debugging-pipe`.

## Reproducing

```bash
python bench/bench.py --list
python bench/bench.py --profile lowend --mem 1g
```

`bench/drive.py` is a dependency-free CDP client (raw websocket, no npm) used
for the page loads above. It runs inside the container because CDP is
loopback-bound.
