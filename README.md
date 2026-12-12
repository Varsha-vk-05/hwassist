<div align="center">

# 🖥️ hwassist

### Ask your Linux machine about its hardware, in plain English.

A **local, read-only** chatbot whose LLM calls **allow-listed system tools** instead of guessing,
so every answer comes from real data.

![Python](https://img.shields.io/badge/python-3.9%2B-blue?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20WSL2-orange?logo=linux&logoColor=white)
![Dependencies](https://img.shields.io/badge/runtime%20deps-zero-brightgreen)
![Safety](https://img.shields.io/badge/shell-never%20(shell%3DFalse)-critical)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

[Demo](#-demo) · [Quick start](#-quick-start) · [How it works](#-how-it-works) · [Safety](#-safety-design) · [Tests](#-tests--evaluation)

</div>

---

## ✨ Highlights

| | |
|---|---|
| 🎯 **Grounded answers** | Facts come from `lscpu`, `lsblk`, `free`, `dmidecode`, `/sys` and `/proc`, not from model memory. |
| 🔒 **Read-only & allow-listed** | The model can only pick from 8 named tools. It never writes a shell command. |
| 🛡️ **Safe privilege handling** | The app never runs as root. One `sudoers` rule allows exactly `dmidecode -t memory`. |
| 🤝 **Honest** | Missing tool, no root access, or a virtual machine? It says so instead of making up specs. |
| 🏠 **Private** | Runs fully offline with a local model ([Ollama](https://ollama.com)). Cloud backend is optional and clearly flagged. |
| 📦 **Zero runtime dependencies** | Pure Python standard library. |

## 🎬 Demo

> **TODO:** add your demo video link or a screenshot/GIF here, for example
> `[▶ Watch the 2-minute demo](https://your-demo-link)`

Real output from my setup (Ubuntu on WSL2, local `qwen2.5:7b` via Ollama):

```text
you> How much RAM do I have?
  -> tool: get_memory_usage()
  <- get_memory_usage: ok
hw>  11.5 GB usable RAM, 11.0 GB currently available; swap 3 GB

you> Is my SSD NVMe?
  -> tool: get_storage_devices()
  <- get_storage_devices: ok
hw>  No NVMe SSD was detected. The visible disks are virtual disks (WSL),
     so the real drive type can't be determined from inside WSL.
```

The `->` / `<-` lines appear with `--show-tools` and show exactly which tool the model chose.

## 🚀 Quick start

> Works on native **Linux** or **WSL 2**. Native Windows/macOS is not supported (the tools are Linux-specific).

**1. Install system tools** (Ubuntu/Debian):

```bash
sudo apt update
sudo apt install -y util-linux pciutils dmidecode procps python3 python3-venv python3-pip
```

**2. Install the project:**

```bash
git clone https://github.com/Varsha-vk-05/hwassist.git
cd hwassist
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

**3. Get a local model** (private, works offline after download):

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen2.5:7b
```

**4. Check everything and chat:**

```bash
python3 -m hwassist --doctor        # verifies tools, privileges and the model
python3 -m hwassist --show-tools    # interactive chat that shows tool calls
python3 -m hwassist --ask "What CPU do I have?"
```

> No model yet? `python3 -m hwassist --backend rules` runs the same tools with a keyword router (no LLM).

<details>
<summary><b>Enable RAM-slot and max-capacity answers (one-time, optional)</b></summary>

Slot details need `dmidecode`, which requires root. Instead of running the app as root, install a rule that
allows **only** this exact command without a password:

```bash
sudo scripts/install_sudoers.sh "$(whoami)"
sudo cat /etc/sudoers.d/hwassist     # review the rule
sudo rm /etc/sudoers.d/hwassist      # remove it any time
```

Without it, the assistant still reports usable RAM and clearly marks slot details as unavailable.
</details>

<details>
<summary><b>Use a cloud model instead (optional)</b></summary>

```bash
pip install -e ".[anthropic]"
export ANTHROPIC_API_KEY="your-key"
python3 -m hwassist --backend anthropic --ask "How much RAM do I have?"
```

⚠️ This sends hardware details to an external API. The CLI warns you when this backend is active.
</details>

## ⌨️ CLI reference

| Option | What it does |
|---|---|
| `--doctor` | Check tools, privileges and the model backend |
| `--ask "QUESTION"` | Answer one question and exit |
| `--show-tools` | Show which tools the model calls |
| `--backend ollama\|anthropic\|rules` | Choose the backend (default: `ollama`) |
| `--model NAME` | Override the model |
| `--no-sudo` | Never attempt privileged commands |
| `--version` | Print the version |

In chat: `/tools` lists tools, `/reset` clears the conversation, `/quit` exits.

## 🧰 Tools

| Tool | Answers questions about | Source | Root? |
|---|---|---|:---:|
| `get_system_overview` | OS, kernel, machine model, BIOS | `/etc/os-release`, DMI (no serials) | – |
| `get_cpu_info` | CPU model, cores, threads, cache | `lscpu -J` → `lscpu` → `/proc/cpuinfo` | – |
| `get_memory_usage` | Usable / available RAM, swap | `free -b` → `/proc/meminfo` | – |
| `get_memory_slots` | Slots, installed modules, max RAM, upgrade estimate | `sudo -n dmidecode -t memory` | ✅ scoped |
| `get_storage_devices` | Disks, NVMe vs SSD vs HDD, partitions | `lsblk -J -b` | – |
| `get_gpu_info` | Integrated / discrete GPU, NVIDIA VRAM | `lspci -mm` (+ `nvidia-smi`) | – |
| `get_battery_info` | Charge, cycles, health | `/sys/class/power_supply` | – |
| `get_network_adapters` | Wi-Fi / Ethernet chips (no IP/MAC) | `lspci -mm` | – |

## 🧠 How it works

```mermaid
flowchart TD
    Q[User question] --> A[Agent loop]
    A <-->|tool schemas + results| L[LLM backend<br/>Ollama / Anthropic / rules]
    A --> R{Tool registry}
    R -->|unknown name| X[Rejected + logged]
    R -->|validate arguments| E[Safe executor<br/>fixed argv, shell=False]
    E --> C[lscpu · lsblk · free · lspci<br/>sudo -n dmidecode -t memory<br/>/sys · /proc]
    C --> P[Parser → compact JSON<br/>units + upgrade maths in code]
    P --> A
    A --> F[Final answer from tool data only]
```

<details>
<summary><b>Module map</b></summary>

| Module | Responsibility |
|---|---|
| `cli.py` | Commands, chat REPL, `--doctor` |
| `agent.py` | Tool loop, step limit, conversation history |
| `llm.py` | Ollama, Anthropic and rules backends behind one interface |
| `tools.py` | Tool schemas, argument validation, sanitising, caching, availability |
| `executor.py` | Command allow-list and safe subprocess execution |
| `parsers.py` | Raw command output → normalised dictionaries |
| `prompts.py` | Grounding rules and the list of tools present on this machine |
| `audit.py` | JSONL audit log of every command and tool call |
</details>

## 🛡️ Safety design

| Risk | How it is handled |
|---|---|
| Model tries to run arbitrary commands | No "run command" tool exists. Only named tools; unknown names are rejected and logged. |
| Shell injection (`;`, `&&`, `$()`) | `shell=False`, fixed argument lists. The one model-supplied value (`device`) is regex-validated and only filters parsed output. |
| Tampered `$PATH` | Binaries are resolved only from `/usr/sbin`, `/usr/bin`, `/sbin`, `/bin`, with a minimal environment. |
| Running an LLM app as root | Never. A single sudoers rule allows exactly `dmidecode -t memory`, called with `sudo -n` so it fails fast instead of hanging. |
| Hung or huge output | Timeout, output-size cap, `stdin=/dev/null`. |
| Prompt injection through hardware strings | Strings are sanitised (control characters stripped, length capped) and treated as data. |
| Leaking identifiers | Serial numbers, UUIDs, MAC and IP addresses are never read. |
| Runaway tool loops | Step limit per question and bounded history. |
| Accountability | Every command is logged to `~/.local/state/hwassist/audit.log` (JSONL). |

## 🎯 Avoiding made-up specs

1. The prompt forbids stating hardware facts from memory.
2. **All maths happens in code**: unit formatting, free slots, installed vs. maximum, "largest module you can add".
3. Errors are structured (`needs_privilege`, `missing_tool`, `no_dmi_data`, `timeout`) with a plain-language message and any honest fallback.
4. Caveats travel with the data: maximum RAM is *what the firmware reports*, soldered (LPDDR) memory is flagged, virtual disks are labelled as virtual.
5. Tools missing on the machine are hidden from the model and named in its prompt.

## 🧪 Tests & evaluation

```bash
python3 -m pytest -q                       # no hardware or model required
python3 eval/run_eval.py --backend ollama  # writes eval/results.md
```

The test suite covers realistic parser fixtures, the command allow-list, argument validation, `sudo` failure modes,
the agent loop (hallucinated tool names, caching, step limit, history trimming) and a source scan that fails if
`shell=True` or `os.system` ever appears. The evaluation questions and expected behaviour are in
[`eval/QUESTIONS.md`](eval/QUESTIONS.md).

### Tested on

| Environment | Status |
|---|---|
| Ubuntu on WSL 2, Python 3.14, Ollama `qwen2.5:7b` | ✅ Verified (virtual disks; physical RAM-slot / GPU / battery data not exposed by WSL) |
| Native Linux laptop (real RAM slots, GPU, battery) | ⬜ _TODO: add your result if you test it_ |

## ⚠️ Limitations

- Firmware-reported maximum RAM can be wrong on some laptop vendors, so answers say "the firmware reports".
- WSL and virtual machines don't expose physical hardware details; the assistant says so instead of guessing.
- Small local models sometimes choose the wrong tool. `--show-tools` makes this visible, and the `rules` backend is a deterministic baseline.
- Output formats differ slightly across distributions; parsers have fallbacks but cover x86 Linux best.

## 🔧 Troubleshooting

<details>
<summary><b>"hwassist only supports Linux"</b></summary>
Run it inside native Linux or WSL 2, not directly in Windows PowerShell.
</details>

<details>
<summary><b>Ollama is not reachable / model missing</b></summary>

```bash
ollama serve                         # start the server
curl http://127.0.0.1:11434/api/tags # verify it responds
ollama pull qwen2.5:7b               # download the model
```
</details>

<details>
<summary><b>A system tool is missing</b></summary>

```bash
sudo apt install util-linux pciutils dmidecode procps
```
</details>

<details>
<summary><b>RAM-slot details say "needs root access"</b></summary>
Install the scoped rule once: <code>sudo scripts/install_sudoers.sh "$(whoami)"</code>
</details>

<details>
<summary><b>Permission errors with a virtual environment under <code>/mnt/c</code> (WSL)</b></summary>

Use a copy on the native WSL filesystem:

```bash
cp -a /mnt/c/Users/<you>/Downloads/hw-assistant ~/hwassist
cd ~/hwassist && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```
</details>

## 🔮 Future work

- Post-answer verifier that checks every number in the reply appears in tool output
- Privileged helper daemon over a Unix socket (stronger isolation than `sudoers`)
- More tools (USB, sensors/thermals, displays) and a larger evaluation set per model
- Streaming responses and a Textual TUI

## 📄 License

MIT License

Copyright (c) 2026 Varsha S

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

---

<div align="center">
Built by <a href="https://github.com/Varsha-vk-05">Varsha S</a> · ⭐ star the repo if you find it useful
</div>
