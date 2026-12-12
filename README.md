# hwassist

A read-only, local hardware information assistant for Linux. Ask questions in plain English and get answers grounded in actual system data from allow-listed tools.

## Highlights

- **Grounded answers:** hardware facts come from system tools and `/sys`/`/proc`, not model memory.
- **Multiple backends:** Ollama for local AI, Anthropic for cloud AI, or a rules-based backend with no model required.
- **Security-focused:** fixed allow-listed commands, `shell=False`, argument validation, output limits, audit logging, and a tightly scoped `sudo` rule.
- **Honest limitations:** missing tools, virtual machines, and unavailable privileged data are reported instead of guessed.
- **Zero required Python dependencies:** the base project uses the Python standard library.

## Example

```text
you> How much RAM do I have?
11.5 GB usable RAM, 11.0 GB currently available; swap 3 GB

you> Is my SSD NVMe?
No NVMe SSD was detected; the visible disks are listed as Virtual Disk devices.
```

## Supported Environment

hwassist is designed for Linux and should be run on a native Linux system or inside **WSL 2** on Windows.

Verified setup in this project:

- Ubuntu 26.04 inside WSL 2
- Python 3.14
- Ollama with `qwen2.5:7b`
- 51 passing tests

Native Windows is not supported by the CLI because its hardware commands and privilege model are Linux-specific.

## Requirements

### Required

- Linux or WSL 2
- Python 3.9 or newer
- `util-linux`, `pciutils`, `dmidecode`, and `procps`

### Optional

- Ollama and a compatible tool-calling model for natural-language chat
- Anthropic package and API key for the cloud backend

Ubuntu/Debian package installation:

```bash
sudo apt update
sudo apt install -y util-linux pciutils dmidecode procps python3 python3-venv python3-pip
```

## Installation

From the repository root:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

On Linux or WSL, activate the environment if desired:

```bash
source .venv/bin/activate
```

Install Ollama:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen2.5:7b
ollama serve
```

For a systemd-enabled environment, verify the Ollama service with:

```bash
curl http://127.0.0.1:11434/api/tags
```

## Usage

Run the system diagnostic:

```bash
python3 -m hwassist --doctor
```

Start interactive chat with the local Ollama model:

```bash
python3 -m hwassist --show-tools
```

Ask a one-time question:

```bash
python3 -m hwassist --ask "How much RAM do I have?"
python3 -m hwassist --ask "Is my SSD NVMe?"
python3 -m hwassist --ask "What CPU is installed?"
```

Use the rules backend without a local model:

```bash
python3 -m hwassist --backend rules --ask "How much RAM do I have?"
python3 -m hwassist --backend rules --show-tools
```

Select a model or backend explicitly:

```bash
python3 -m hwassist --backend ollama --model qwen2.5:7b --ask "What CPU do I have?"
python3 -m hwassist --no-sudo --ask "Can I add more RAM?"
```

CLI options:

| Option | Description |
|---|---|
| `--doctor` | Check tools, privileges, and the model backend |
| `--ask "QUESTION"` | Answer one question and exit |
| `--show-tools` | Display tool calls made by the agent |
| `--backend ollama\|anthropic\|rules` | Select the backend |
| `--model NAME` | Override the default model |
| `--no-sudo` | Do not attempt privileged commands |
| `--version` | Print the package version |

## Memory Slot Privilege

Detailed RAM slot and maximum capacity information requires `dmidecode -t memory`.
The application does not run as root. Instead, install a sudoers rule that permits only this exact command:

```bash
sudo scripts/install_sudoers.sh "$(whoami)"
```

Review the generated rule before use:

```bash
sudo cat /etc/sudoers.d/hwassist
```

Remove it at any time:

```bash
sudo rm /etc/sudoers.d/hwassist
```

Without the rule, the assistant may still report usable RAM but will mark RAM-slot details as unavailable.

## Anthropic Backend

Install the optional package and set your API key:

```bash
.venv/bin/python -m pip install -e ".[anthropic]"
export ANTHROPIC_API_KEY="your-key"
python3 -m hwassist --backend anthropic --ask "How much RAM do I have?"
```

The Anthropic backend sends hardware data to an external API. The CLI explicitly reports this privacy impact.

## Available Tools

| Tool | Data source | Privileged? |
|---|---|---|
| `get_system_overview` | `/etc/os-release`, DMI model fields, kernel | No |
| `get_cpu_info` | `lscpu -J`, `lscpu`, or `/proc/cpuinfo` | No |
| `get_memory_usage` | `free -b` or `/proc/meminfo` | No |
| `get_memory_slots` | `sudo -n dmidecode -t memory` | Yes |
| `get_storage_devices` | `lsblk -J -b` | No |
| `get_gpu_info` | `lspci -mm`, with optional `nvidia-smi` | No |
| `get_battery_info` | `/sys/class/power_supply` | No |
| `get_network_adapters` | `lspci -mm` | No |

## Architecture

```text
User question
      |
      v
Agent / conversation loop
      |
      +--> Ollama / Anthropic / rules backend
      |
      v
Allow-listed tool name and validated arguments
      |
      v
Tool registry
      |
      +--> Fixed Linux commands or read-only system files
      |
      v
Parsed and sanitized JSON
      |
      v
Grounded final answer
```

Main modules:

| Module | Responsibility |
|---|---|
| `cli.py` | Commands, REPL, doctor output |
| `agent.py` | Tool loop, step limit, conversation history |
| `llm.py` | Ollama, Anthropic, and rules backends |
| `tools.py` | Tool schemas, validation, sanitization, caching |
| `executor.py` | Fixed command allow-list and safe subprocess execution |
| `parsers.py` | Converts command output into normalized Python dictionaries |
| `prompts.py` | Grounding rules and available-tool information |
| `audit.py` | JSONL audit logging |

## Security

- The model cannot provide an arbitrary shell command.
- Fixed binary names are resolved only from `/usr/sbin`, `/usr/bin`, `/sbin`, and `/bin`.
- Subprocesses use `shell=False`, a minimal environment, timeout, output-size limit, and `/dev/null` stdin.
- Tool arguments are type-, pattern-, and enum-validated.
- Unknown tool names are rejected and logged.
- The agent cannot run indefinitely because it has a bounded step count and history limit.
- Audit events are written to `~/.local/state/hwassist/audit.log` by default.
- The source scan prevents `shell=True` and `os.system` from being introduced.

## Testing

Run the complete test suite:

```bash
.venv/bin/python -m pytest -q
```

Run the rules backend evaluation:

```bash
python3 eval/run_eval.py --backend rules
```

Run the Ollama evaluation:

```bash
python3 eval/run_eval.py --backend ollama
```

Evaluation results are written to `eval/results.md`.

Tests cover realistic hardware fixtures, parser behavior, allow-list security, argument validation, privilege handling, audit behavior, agent loops, caching, and source-level shell safety.

## WSL and Virtual Machines

WSL and virtual machines expose virtual storage and often do not expose physical DMI memory data. The assistant labels virtual disks and firmware-reported values rather than presenting them as guaranteed physical specifications.

Useful WSL verification commands:

```bash
lsblk -d -o NAME,SIZE,ROTA,TRAN,MODEL
systemd-detect-virt
```

Example output:

```text
wsl
```

This means the detected environment is WSL, not native Linux hardware.

## Troubleshooting

### `hwassist only supports Linux`

Run the project inside native Linux or WSL 2. Do not run the CLI directly in Windows PowerShell.

### Ollama is not reachable

Start the server:

```bash
ollama serve
```

Then verify:

```bash
curl http://127.0.0.1:11434/api/tags
ollama list
```

### Model is missing

```bash
ollama pull qwen2.5:7b
```

### A system tool is missing

Install it through your distribution package manager. On Ubuntu:

```bash
sudo apt install util-linux pciutils dmidecode procps
```

### RAM-slot details require privilege

Install the scoped sudo rule:

```bash
sudo scripts/install_sudoers.sh "$(whoami)"
```

### Windows mount permission errors

A WSL virtual-environment copy under `/mnt/c` can encounter Windows filesystem permission behavior. Use a native WSL copy for development:

```bash
cp -a /mnt/c/Users/your-user/Downloads/hw-assistant/hw-assistant ~/hw-assistant
cd ~/hw-assistant
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

## Limitations

- Firmware-reported maximum memory capacity can be incorrect for some laptop vendors.
- WSL and virtual machines may not expose full physical hardware details.
- Some local models do not select tools reliably.
- Storage and network data are normalized where available but may differ across Linux distributions.

## License

Add a license file before publishing or distributing the project.
