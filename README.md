# models-cloud-lab

Read-only model library for Debian 13. Browse by model or family, search filenames and filter variants by format, quantization, load status and size. The dashboard refreshes every ten seconds and remembers the view in your browser.

Each variant shows its copies on LAB and Warm (`/mnt/nas/models-warm`). A check mark means available, a dash means missing and a question mark means unknown. Matching formats, relative file paths and individual sizes count once in the library total. The scanner checks headers and shard sets. Loaded status reflects LAB only.

Inventory requests check the optional Warm NFSv4 mount at most once per minute. A failed scan or a result two minutes old makes Warm unknown. The service journal records scan errors.

Cold holds the [model archive](https://labonsky.com/infrastructure/nas#model-archive). Dashboard requests never open the Cold mount, so they cannot trigger a Cold scan. Cold-only models and archive status are outside the live inventory.

- Run `bash install.sh` as the regular lab user with sudo and Tailscale HTTPS enabled.
- If an install fails or is interrupted, the installer tries to restore the previous files, service state and Serve route. Models are never touched. If rollback is incomplete, any root-only backup directory named under `/opt` holds only files still awaiting restoration. Restored files have already moved back, so the directory may be empty. After SIGKILL or power loss, look for `/opt/.models-cloud-lab.*`.
- Run `python3 -m unittest` for offline tests.
- [Installation, detection limits and rollback](https://labonsky.com/local-ai/model-library)
