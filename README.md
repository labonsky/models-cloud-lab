# models-cloud-lab

Read-only model library for Debian 13. Browse by model or family, search filenames and filter variants by format, quantization, load status and size. The dashboard refreshes every ten seconds and remembers the view in your browser.

- Run `bash install.sh` as the regular lab user with sudo and Tailscale HTTPS enabled.
- If an install fails or is interrupted, the previous files, service state and Serve route are restored. Models are never touched. If rollback is incomplete, the message names a root-only directory under `/opt` with the previous files. After SIGKILL or power loss, look for `/opt/.models-cloud-lab.*`.
- Run `python3 -m unittest` for offline tests.
- [Installation, detection limits and rollback](https://labonsky.com/local-ai/model-library)
