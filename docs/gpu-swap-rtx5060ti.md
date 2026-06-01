# GPU swap: AMD RX → NVIDIA RTX 5060 Ti

Step-by-step guide for replacing the existing AMD Polaris card (RX 470/480/570/580) with a **Zotac GeForce RTX 5060 Ti Twin Edge 16GB** on **Ubuntu 24.04 LTS (Noble)**.

This guide assumes a **one-for-one swap** (old card removed, new card only). You reuse the **existing EVGA modular PCI-E cable**; the 5060 Ti needs **one 8-pin** connector.

---

## Hardware summary

| Item | Details |
|------|---------|
| PSU | EVGA 850 GT (850 W) — sufficient |
| GPU power | 1× 8-pin PCI-E (included cable from PSU, **not** from GPU box) |
| Monitor | Plug into **5060 Ti** DisplayPort or HDMI after swap |
| Old GPU resale | Polaris Ellesmere; typical used value ~$40–65 (see notes at end) |

**Do not** use SATA/Molex-to-PCIe adapters. **Do not** mix modular PSU cables from other brands or other EVGA models.

---

## Overview

```
Phase 1  Pre-install NVIDIA driver (AMD still in machine, display still works)
Phase 2  Power off, swap cards, reconnect monitor to NVIDIA
Phase 3  Boot, verify nvidia-smi, confirm desktop
Phase 4  (Optional) Install Ollama for local LLM / NL→SQL experiments
```

Install the driver **before** the physical swap so you are not stuck with a blank screen on first boot with only the new card.

---

## Phase 1 — Pre-install NVIDIA driver (before opening the case)

Run these while the **AMD card is still installed** and your monitor works.

### 1.1 Confirm system

```bash
lsb_release -a
uname -r
lspci -nn | grep -i vga
```

Expected: **Ubuntu 24.04.x**, kernel **6.17.x-generic** (or similar), AMD **Ellesmere** VGA entry.

### 1.2 Update packages

```bash
sudo apt update
sudo apt upgrade -y
```

### 1.3 See what Ubuntu recommends (optional)

With no NVIDIA GPU present, this may show little or nothing — that is normal.

```bash
ubuntu-drivers devices
```

### 1.4 Install proprietary NVIDIA driver

RTX 5060 Ti (Blackwell) needs a **recent** driver. On Noble 24.04, use **570 or newer**; **580** is a good default:

```bash
sudo apt install -y nvidia-driver-580
```

Alternative if you prefer the slightly older stack:

```bash
sudo apt install -y nvidia-driver-570
```

The installer may pull in `linux-modules-nvidia-*` matched to your running kernel. If it prompts about **MOK / Secure Boot**, either:

- **Disable Secure Boot** in BIOS (simplest for a desktop), or  
- Enroll the MOK key when prompted after install (`sudo reboot`, then follow the blue MOK screen).

### 1.5 Reboot

```bash
sudo reboot
```

### 1.6 Verify packages (NVIDIA GPU not required yet)

After reboot, with the **AMD card still driving the display**:

```bash
dpkg -l 'nvidia-driver-*' | grep ^ii
lsmod | grep nvidia || echo "nvidia module not loaded yet (expected until NVIDIA GPU is installed)"
```

`nvidia-smi` will likely **fail** until the 5060 Ti is physically installed. That is expected. The driver files are on disk for the first boot with the new card.

### 1.7 Optional safety net — enable SSH

If the GUI fails after swap, you can fix drivers from another machine:

```bash
sudo apt install -y openssh-server
sudo systemctl enable --now ssh
```

Note your IP: `hostname -I`

---

## Phase 2 — Physical swap

### 2.1 Prepare

- Shut down fully (do not sleep/hibernate).
- Unplug PSU from wall.
- Press power button once to discharge residual power.
- Anti-static: touch case metal before handling cards.

### 2.2 Remove AMD card

1. Unplug the **PCI-E power cable** from the AMD card (the EVGA 6+2 pin cable).
2. Remove the card’s rear bracket screw(s).
3. Release the PCIe slot latch; pull the card straight out.

You can leave the slot empty or store the old card in anti-static bag.

### 2.3 Install RTX 5060 Ti

1. Seat the card in the **top PCIe x16 slot** (closest to CPU on most boards).
2. Secure bracket screw(s); confirm the slot latch clicked.
3. Connect the **same EVGA PCI-E cable** (8-pin portion) to the 5060 Ti.
4. Connect monitor to **5060 Ti** — DisplayPort or HDMI (**not** the old AMD ports).

### 2.4 Double-check before power on

- [ ] Monitor cable on **5060 Ti**
- [ ] One **8-pin** power connected
- [ ] No loose screws in case
- [ ] PSU switch on, cable to wall

---

## Phase 3 — First boot with new GPU

### 3.1 Boot and log in

Power on. Ubuntu should reach the login screen or desktop using the **NVIDIA** driver.

If the screen stays black:

1. **Ctrl+Alt+F3** — text login (TTY).
2. Log in with your username/password.
3. Run:

```bash
nvidia-smi
```

If `nvidia-smi` works in TTY but not the GUI, the driver is fine — the issue is display manager/config (see troubleshooting).

If `nvidia-smi` fails:

```bash
sudo apt install --reinstall nvidia-driver-580
sudo reboot
```

### 3.2 Verify GPU

```bash
nvidia-smi
lspci -nn | grep -i vga
```

You should see **NVIDIA** / GeForce RTX 5060 Ti and driver version **570+**.

### 3.3 Clean up old AMD driver stack (optional)

Ubuntu often keeps `amdgpu` for integrated/unused hardware; usually harmless. If you removed the AMD card entirely, you do **not** need to purge `amdgpu` unless you have conflicts. Only remove AMD-specific config if something breaks.

### 3.4 Confirm resolution and refresh

Open **Settings → Displays**. Set native resolution. If only low resolutions appear, reboot once more after `nvidia-smi` succeeds.

---

## Phase 4 — Optional: Ollama for local LLM

Useful for NL→SQL experiments discussed for vote4ohio. Store models on **`/gaia`** (2 TB NVMe, mounted at `/dev/nvme0n1p1`) — keep root and `/nvme1` for OS and existing workloads:

```bash
# Install Ollama (see https://ollama.com/download/linux for current one-liner)
curl -fsSL https://ollama.com/install.sh | sh

# Point model storage at /gaia (add to ~/.profile or ~/.bashrc)
export OLLAMA_MODELS=/gaia/ollama-models
mkdir -p "$OLLAMA_MODELS"

# Test
ollama pull sqlcoder:7b
ollama run sqlcoder:7b "Write a MySQL SELECT count(*) FROM voters LIMIT 1;"
```

Verify Ollama uses the GPU:

```bash
nvidia-smi
# In another terminal, run a model; GPU memory usage should increase
```

---

## Troubleshooting

| Symptom | What to try |
|---------|-------------|
| Black screen after swap | TTY **Ctrl+Alt+F3** → `nvidia-smi` → reinstall driver → reboot |
| `nvidia-smi`: command not found | `sudo apt install nvidia-driver-580` |
| `NVIDIA-SMI has failed` | Secure Boot blocking module — disable Secure Boot or enroll MOK |
| Wrong resolution | Reboot; check cable (DP often more reliable than HDMI on Linux) |
| Nouveau vs proprietary conflict | `sudo apt purge nvidia-*` then reinstall `nvidia-driver-580` (last resort) |
| Kernel updated after driver install | Reboot; if broken, `sudo apt install --reinstall nvidia-driver-580` |

**Do not** install drivers from NVIDIA’s `.run` installer unless apt packages fail — apt is easier to maintain on Ubuntu.

---

## Checklist (print-friendly)

**Before swap**

- [ ] `sudo apt update && sudo apt upgrade`
- [ ] `sudo apt install -y nvidia-driver-580`
- [ ] Reboot successful
- [ ] (Optional) SSH enabled

**Swap day**

- [ ] Power off, unplug PSU
- [ ] Remove AMD card
- [ ] Install 5060 Ti in top PCIe slot
- [ ] Connect **existing EVGA 8-pin** cable
- [ ] Monitor on **5060 Ti** port
- [ ] Boot → `nvidia-smi` shows RTX 5060 Ti

**After swap**

- [ ] Display resolution correct
- [ ] (Optional) Ollama + test model on GPU

---

## Old GPU notes

- PCI ID `1002:67df` (Ellesmere) covers RX 470/480/570/580 — check **4GB vs 8GB** on the sticker for resale (~$40–65 used in the US).
- The GPU box does **not** include PSU cables; keep the EVGA cable with the PSU.

---

## References

- [Ubuntu NVIDIA drivers (community wiki)](https://help.ubuntu.com/community/BinaryDriverHowto/Nvidia)
- [Ollama Linux install](https://ollama.com/download/linux)
- vote4ohio AI / NL→SQL planning — see project chat history; bench harness not yet in repo

## Storage layout (this machine)

| Mount | Size | Typical use |
|-------|------|-------------|
| `/` | ~915 GB | OS, home, apps |
| `/nvme1` | ~938 GB | Existing data / workloads |
| `/gaia` | ~1.9 TB | Large datasets, moved archives (`doj`, `emails`), **Ollama models** |
