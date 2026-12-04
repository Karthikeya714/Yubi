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
* **Docker.** The `Dockerfile` and `.dockerignore` are written and statically checked by tests (pinned lock file,
  non-root user, default `demo` command), but the image was **never built or run**: the Docker daemon was not
  running on the development machine. Treat the Docker instructions as untested until `docker build -t voiceguard .`
  and `docker run --rm voiceguard` have been run.
* Linux and macOS: the commands are standard, but only Windows 11 was used.
* `requirements.lock` was produced on Windows; it contains `colorama`, which is harmless elsewhere, and a fresh
  `pip install -r requirements.txt` resolved one transitive package (`idna`) to a newer version than the lock
  (3.21 vs 3.20) without problems.
* Other Python versions: only 3.13.1 was tested (the project declares `>=3.11`).

## Re-verification at commit `baf5369` (after the generalisation fixes)
A second fresh clone (`C:gcleaninal2epo`), same method, every exit code checked:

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

Docker is still **not verified** (the daemon was not running).

