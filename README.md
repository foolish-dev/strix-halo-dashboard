# Local AI Monitoring (strix-halo-dashboard fork)

A web dashboard for an AMD Strix Halo host that runs local LLMs with llama-server or Ollama.

> **This is a fork** of [netpub/strix-halo-dashboard](https://github.com/netpub/strix-halo-dashboard).
> The dashboard itself is upstream's work. This fork adds Ollama support and a few fixes, listed
> under [Differences from upstream](#differences-from-upstream).

![Local AI Monitoring: running models, GPU load, queue, and recent requests](docs/screenshot.jpg)

The dashboard shows which requests are running, how many are waiting, and how busy the machine is.
It is a FastAPI backend (`halo-dash`, Python 3.11+) with a React/Vite front end, built into one
container image and run as a rootless Podman Quadlet.

## Differences from upstream

Five commits on `main` that are not in `netpub/strix-halo-dashboard` `main`:

| Change | Where |
| --- | --- |
| Ollama backends: a backend with `type: ollama` watches the models Ollama has loaded (see [Ollama](#ollama)). | `src/halo_dash/ollama.py`, `collector.py`, `config.py`, `versions.py`, `tests/test_ollama.py` |
| Disk activity counts each disk once. Upstream also added every partition's line from `/proc/diskstats`, so I/O was counted twice. | `src/halo_dash/host.py` |
| An empty `litellm_url` (`""`) turns the LiteLLM version lookup off. Upstream fell back to `http://127.0.0.1:4000`. Only a missing key uses that default now. | `src/halo_dash/config.py`, `tests/test_config.py` |
| Header logo and browser-tab icon are `web/public/rog.png`, which replaces upstream's `logo-desktop.svg`. The file is original art, not the ASUS ROG trademark. | `web/src/App.tsx`, `web/index.html`, `web/public/rog.png` |

The disk and LiteLLM fixes also exist as the branches `fix/disk-partitions-counted-twice` and
`fix/blank-litellm-url`.

## What it shows

- The models loaded on each backend, and whether each one is idle, reading a prompt, or generating.
- Requests in progress and requests waiting in the queue.
- Recent requests with the question, model, token counts, speed, and duration. The list sorts by column.
- CPU, GPU load, GTT memory, temperature, power, and disk activity.
- Hostname, IP address, operating system, and the LiteLLM, llama-server, and Ollama versions.

The interface is in English or German, in light or dark mode.

## How it gets the data

- **Live requests:** llama-server's `/slots` and `/metrics` endpoints.
- **Hardware:** `/proc` and the amdgpu files in `/sys`.
- **Finished requests through LiteLLM:** LiteLLM's own `LiteLLM_SpendLogs` table. The dashboard only
  reads it and keeps no second copy of those prompts.
- **Requests sent straight to llama-server:** a short list in the dashboard's own SQLite file, since
  they never reach LiteLLM.

A llama-server in router mode serves several models from one port. The dashboard asks it only about
models that are already loaded. It never makes the router load or wake a model.

On Strix Halo, models live in GTT, the system memory the GPU shares. The VRAM figure is only the
small reserve set in the BIOS and is labeled that way.

## Requirements

- llama-server started with `--slots` and `--metrics`:

  ```bash
  llama-server --slots --metrics -m /models/model.gguf --host 127.0.0.1 --port 8080
  ```

- Or Ollama on the same host (see [Ollama](#ollama)).
- Optional: LiteLLM with its database in Postgres or SQLite, for finished requests and user names.
- Podman on the host, and a reverse proxy such as nginx in front. The dashboard has no login of its own.

## Configuration

Start from the example:

```bash
cp config.example.yaml config.yaml
```

The config file is `$HALO_CONFIG`, else `./config.yaml`, else `/config/config.yaml`.

| Key | Default | Meaning |
| --- | --- | --- |
| `listen` | `0.0.0.0:8787` | Address and port, `host:port`. |
| `language` | `en` | Default interface language, `en` or `de`. Each visitor can switch in the header. |
| `litellm_database_url` | none | LiteLLM database. A read-only Postgres user, or `sqlite:////path/to/litellm.db`. |
| `litellm_url` | `http://127.0.0.1:4000` | LiteLLM proxy, used only to show its version. `""` turns the lookup off. |
| `direct_history_path` | `data/direct.sqlite` | SQLite file for requests that bypass LiteLLM. Created on start. Use `/data/direct.sqlite` in the container. |
| `direct_history_limit` | `200` | Entries kept in that file. |
| `fixtures` | `false` | Serve sample data instead of polling real backends. |
| `poll_interval_s` | `1` | Backend and host poll interval. |
| `spend_poll_interval_s` | `2` | LiteLLM log poll interval. |
| `static_dir` | `web/dist` if present | Built front end to serve. |
| `backends` | empty | List of backends (below). |

Each entry under `backends` has a `name` and a base `url` without `/v1`:

```yaml
backends:
  - name: router
    url: http://127.0.0.1:8081
  - name: vision
    url: http://127.0.0.1:8082
```

Router mode needs nothing more. For a server that runs a single model, add `model` with the name
LiteLLM uses for it. That matches a live request to its LiteLLM log entry when the names differ.

### Ollama

To watch models that Ollama runs, add a backend with `type: ollama` (the default type is `llama`):

```yaml
backends:
  - name: ollama
    type: ollama
    url: http://127.0.0.1:11434
```

The dashboard asks Ollama which models are loaded (`/api/ps`) and which file each was built from
(`/api/show`). It then finds the llama-server Ollama started for that file in the process list and
reads that server's slots. It shows each loaded model, its context size, its state, and the output
speed. It only reads: it never loads a model and does not reset Ollama's unload timer.

Ollama's llama-server does not report the prompt text or a queue length, so those stay empty. The
dashboard must run on the same host as Ollama and be able to read `/proc`.

### Environment variables

These override the file:

| Variable | Overrides |
| --- | --- |
| `HALO_CONFIG` | Config file path. |
| `HALO_LISTEN` | `listen` |
| `HALO_LANGUAGE` | `language` |
| `HALO_LITELLM_DATABASE_URL` | `litellm_database_url` |
| `HALO_LITELLM_URL` | `litellm_url` |
| `HALO_DIRECT_HISTORY` | `direct_history_path` |
| `HALO_FIXTURES` | `fixtures` (`1`, `true`, `yes`, `on`) |
| `HALO_STATIC` | `static_dir` |
| `HALO_SYS_ROOT`, `HALO_PROC_ROOT` | Paths read for `/sys` and `/proc`. |

To add a language, copy `web/src/i18n/en.ts` to a new file such as `fr.ts`, translate it, and
register it in `web/src/i18n/index.tsx`.

## Run it on the Strix Halo host

Build the image and install it as a rootless Podman Quadlet:

```bash
podman build -t localhost/halo-dash:latest -f Containerfile .
mkdir -p ~/.config/halo-dash ~/.local/share/halo-dash ~/.config/containers/systemd
cp config.example.yaml ~/.config/halo-dash/config.yaml
cp deploy/halo-dash.container ~/.config/containers/systemd/halo-dash.container
systemctl --user daemon-reload
systemctl --user start halo-dash
```

Edit `~/.config/halo-dash/config.yaml` before the start. The dashboard then listens on port 8787.

The Quadlet (`deploy/halo-dash.container`) shares the host's network and process list, so the
container reaches backends on localhost and sees the real CPU load. It mounts `/sys` read-only for
the GPU values, and the host's `/etc/os-release` and `/etc/hostname` so it shows the machine instead
of the container. If LiteLLM uses SQLite, add that directory as another `Volume` line.

After an update, rebuild the image and run `systemctl --user restart halo-dash`.

## Security

The dashboard has no authentication and shows prompt text. Put it behind a reverse proxy with your
own authentication. Copy the `location` block from `deploy/nginx.conf.example` into nginx. It turns
off buffering so live updates arrive right away.

On the Strix Halo host, open port 8787 only for the nginx machine:

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="NGINX_IP" port port="8787" protocol="tcp" accept'
sudo firewall-cmd --reload
```

## Try it without a Strix Halo

With Python 3.11 or newer and Node.js, the dashboard runs on any machine with sample data:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
cd web && npm install && npm run build && cd ..
HALO_FIXTURES=1 .venv/bin/halo-dash
```

Then open `http://127.0.0.1:8787`.

## Development

There is no CI on this fork. Run the tests with pytest:

```bash
.venv/bin/pytest
```

The API is under `/api/` (`health`, `snapshot`, `requests`, and the `stream` live feed). Upstream's
changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License and upstream

Upstream: [netpub/strix-halo-dashboard](https://github.com/netpub/strix-halo-dashboard).

Copyright (C) 2026 network.publishing Möller-Westbunk GmbH. Author: Christoph Möller
<hallo@network-publishing.de>. Licensed under the GNU Affero General Public License v3.0.
See [LICENSE](LICENSE). This fork's changes are released under the same license.
