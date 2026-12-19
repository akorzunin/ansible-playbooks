# Workstation dictation

GigaAM Multilingual-v2 RNN-T runs in the `gigaam` Docker Compose container on the GTX 1070. It keeps one model warm and serializes inference to share the GPU with Jellyfin. Compose publishes the API **only** on workstation loopback (`127.0.0.1:18765`). On the desktop, a user socket on `127.0.0.1:18766` opens an SSH `-W` connection per request. No public listener, reverse proxy, permanent SSH connection or desktop GPU is needed.

## Deploy

Run from the repository root with the private `hosts` inventory:

```sh
ansible-playbook -i hosts --vault-password-file=.ansible_pass playbooks/gigaam/deploy.yaml
ansible-playbook -i hosts --vault-password-file=.ansible_pass playbooks/gigaam/client.yaml
```

The first play targets `remote_workstation`. It requires Docker Compose v2, the [NVIDIA runtime](../nvidia-runtime/README.md), a CUDA 12.6-compatible driver, Ubuntu 22.04's `python3.10` with `venv`, and `/mnt/storage` mounted. Ansible deploys Compose and the API to `/srv/deploy/gigaam`. The small Python 3.10 image mounts the matching Python packages and verified weights read-only from `/mnt/storage/gigaam`. Keep the image and package ABI in sync. The installer cache and download staging also stay on the data disk, not under Docker's root. Do not upgrade to CUDA 12.8 wheels: they omit Pascal. Inference uses FP32. The decoded WAV is temporary and lives in a 256 MiB tmpfs.

The second play runs locally as the desktop user. Run it on each desktop and again if the workstation's SSH address changes. It uses inventory address, port and username, **not** the inventory password. The client needs a verified SSH host key and non-interactive key login as that user. `ssh -W` requires TCP forwarding. Install `whispers` and the Niri profile from `hyprconf/niri/gigaam/whispers.toml` to use Mod+Shift+W. Mod+W is the independent local fallback.

## Test from the desktop

```sh
whispers -c ~/.config/niri/gigaam/whispers.toml cloud check
curl -fsS http://127.0.0.1:18766/v1/audio/transcriptions \
  -H 'Authorization: Bearer loopback' \
  -F model=multilingual_v2_rnnt -F file=@clip.wav
```

Returns `{"text":"…"}`. WAV/FLAC, mono/stereo, 8–96 kHz, up to 5 minutes and 24 MiB per request. No streaming. Language is automatic per speech region; pause briefly between languages. The bearer value is a compatibility placeholder, **not** a password; do not expose either port to the network. Use port `18765` for a workstation-local client.

## Operations

- Desktop: `systemctl --user status gigaam-remote.socket` and `journalctl --user -u 'gigaam-remote@*'`. Disable with `systemctl --user disable --now gigaam-remote.socket`.
- Workstation: `cd /srv/deploy/gigaam` then `docker compose ps`, `docker compose logs --tail 50`, `docker stats gigaam` or `nvidia-smi`. `docker compose down` releases VRAM without deleting the model; `docker compose up -d --wait` starts it again. The health check calls `/v1/models` after CUDA loading. `unless-stopped` restarts exited processes, not unhealthy ones.
- Limits: 2 CPU cores, 6 GiB RAM, 64 MiB swap, 128 tasks, two 5 MiB Docker logs. PyTorch's allocator is limited to half the GTX 1070's memory (4 GiB). This is not a hard GPU quota: CUDA context and non-PyTorch allocations are separate.
- Grafana → **Nodes & Containers**: node `workstation`, container `gigaam`. Telegraf collects CPU, working set, network and health metrics. In Loki query `{service_name="gigaam"}` for model startup and inference timings/errors. No audio, file names or transcripts are included in these events.
