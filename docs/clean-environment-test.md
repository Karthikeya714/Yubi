# Clean-environment test (Phase 9)

What was actually run to check that the committed repository works from scratch, with no files, secrets or
packages other than those in the repository and on PyPI.

## Method
* Cloned the **committed** repository (`git clone`, so untracked and ignored files cannot help) into an empty
  folder with a short path (`C:\vgclean\final\repo`, 16 characters), created a brand-new virtual environment, and ran
  the README commands literally. Every command's exit code was checked; each step was timed.
* Commit tested: `f29919b`. Machine: Windows 11, Python 3.13.1, home broadband, no API keys configured.

## Results (measured)
| Step | Exit code | Time |
|---|---|---|
| `git clone` + `python -m venv .venv` | 0 | ≈ 1 s |
| `pip install -r requirements.txt` (core) | 0 | 36 s |
| `pip install -e . --no-deps` | 0 | 17 s |
| `python -m voiceguard demo` | 0 (both checks PASS, 17 processed, 10 flagged) | ≈ 1 s |
| **Clone → finished demo (includes venv + all installs)** | | **71 s** |
| `python -m pytest` (core install) | 0 | 269 passed, 4 skipped (dashboard tests) in 24 s |
| `pip install -r requirements-dashboard.txt` | 0 | 108 s |
| `python -m pytest` (with dashboard extra) | 0 | **281 passed** in 34 s |
| `python -m voiceguard dashboard --port 8777` | server started | health endpoint `ok` after 1 s |

The assignment's three-minute limit is met with margin even if installation is counted (71 s end to end for the
core path; the demo alone takes about 1 s). With the optional dashboard extra the path from clone to a working
dashboard was roughly 3 minutes of mostly download time, so it is *not* inside three minutes if installation is
counted; the demo and the API do not need it.

## Problems this test found (and what was done)
1. **Streamlit failed to install in a deep folder.** At a 122-character project path pip stopped with
   `OSError: [Errno 2] No such file or directory` for Streamlit's deeply nested files (Windows' 260-character path
   limit) and the later test run failed at collection. My first run hid this by showing only the last lines of
   pip's output, so its timing was wrong; it was repeated with exit codes checked. Documented in the README
   (use a short path). The core install was not tested at long paths.
2. **The full install was slow (122 s, 378 MB)** because of the dashboard stack, although the demo needs none of it.
   Dependencies were split: core `requirements.txt` (36 s, 48 MB) and `requirements-dashboard.txt`. The demo, CLI and
   API no longer import pandas or Streamlit (a test enforces this), and dashboard tests skip when the extras are absent.
3. **Two tests only passed in my full environment** (they assumed Streamlit and an installed package). Found by running
   the suite in the core-only environment; fixed.

## Not verified
* **Docker on Linux/macOS hosts and bind mounts.** Docker was tested only on Windows 11 (Docker Desktop, Linux
  containers; see below). A bind-mounted host folder owned by another user may not be writable by the container user
  (uid 10001); named volumes were tested and work.
* Linux and macOS: the commands are standard, but only Windows 11 was used.
* `requirements.lock` was produced on Windows; it contains `colorama`, which is harmless elsewhere, and a fresh
  `pip install -r requirements.txt` resolved one transitive package (`idna`) to a newer version than the lock
  (3.21 vs 3.20) without problems.
* Other Python versions: only 3.13.1 was tested (the project declares `>=3.11`).

## Re-verification at commit `baf5369` (after the generalisation fixes)
A second fresh clone (C:/vgclean/final2/repo, a 15-character path), same method, every exit code checked:
epo`), same method, every exit code checked:

| Step | Result |
|---|---|
| `pip install -r requirements.txt` + `pip install -e . --no-deps` | exit 0 (42 s for the core install) |
| `python -m voiceguard demo` | exit 0, 2 PASS, 17 processed / 10 flagged |
| `python -m voiceguard evaluate` on a text transcript using `customer:` / `AI Agent:` labels | 1 conversation, flagged VG-001 (no recording disclosure), as expected |
| `python -m pytest`, core install | **355 passed, 4 skipped** |
| Live `python -m voiceguard serve`: `GET /health`, `POST /evaluate`, `GET /metrics/summary` | HTTP 200 / 201 / 200; the response flagged VG-001, VG-002, VG-003 (account number, high; e-mail, medium) and contained neither the account number nor the e-mail address |
| `pip install -r requirements-dashboard.txt` | exit 0 (92 s) |
| `python -m pytest`, with the dashboard extra | **370 passed** |
| `python -m voiceguard dashboard --port 8789` | health endpoint `ok` after 1 s |

## Docker (Docker Desktop 29.7.2, Linux containers on Windows 11), at commit `baf5369` plus test-skip changes
Docker Desktop was not running earlier; it was started and the image was built and exercised end to end.

| Step | Result |
|---|---|
| `docker build -t voiceguard .` | exit 0, 142 s (includes pulling `python:3.13-slim` and installing the pinned lock file); image 845 MB |
| `docker run --rm voiceguard` (default command = demo) | exit 0, about 3 s including container start; 17 processed / 10 flagged; both checks PASS |
| `docker run --rm --entrypoint id voiceguard` | uid 10001 (non-root) |
| API container, `-p 18000:8000 -v vgdata:/data`, `voiceguard serve --host 0.0.0.0` | `/health` ok; `POST /evaluate` 201 (VG-001, VG-002, VG-003 account number high and e-mail medium); response contained neither the raw account number nor the e-mail |
| `docker restart` of that container | `GET /results/<id>` returned the stored result (database survived in the volume); an identical re-POST returned 200 (duplicate) |
| Dashboard container, `voiceguard dashboard --host 0.0.0.0` | Streamlit health endpoint `ok` after 3 s; no errors in the log |
| `docker run -v <data folder>:/work:ro voiceguard evaluate /work/sample_transcript.txt` | 2 conversations evaluated, 2 flagged |
| `docker run -v <folder>:/app/output voiceguard demo` | `demo-report.json` and `demo.db` written on the host |
| Test suite inside the image (`--entrypoint python voiceguard -m pytest`) | **367 passed, 3 skipped** (three repository-packaging tests skip because the image has no `Dockerfile`, `requirements.txt` or `git`) |
| Rebuild after a test-only change | 13 s (dependency layers cached) |

The first in-image test run had **3 failures**: the three packaging tests above assumed a git checkout. They now skip with
an explicit reason when those files or git are absent, and still run (and pass) in a normal checkout.

Time from `docker build` to a finished demo: about 145 s on this machine and network (142 s build + 3 s run), which is inside the
three-minute limit but depends on network speed and on whether the base image is already cached.

### Docker build from a fresh clone, no cache (commit `93d5b58`)
To prove the image needs only committed files, the repository was cloned into an empty folder (60 tracked files, nothing else)
and built with `docker build --no-cache`:

| Step | Result |
|---|---|
| `docker build --no-cache -t voiceguard-clean .` | exit 0, **134 s** (the dependency install ran fresh; the only reused layer was `WORKDIR /app`; the `python:3.13-slim` base image was already on the machine, so its download is not included) |
| `docker run --rm voiceguard-clean` | exit 0, 3 s, both checks PASS |
| Build + run | **138 s**, inside the three-minute limit on this machine and network |
| Tests inside that image | 367 passed, 3 skipped |

