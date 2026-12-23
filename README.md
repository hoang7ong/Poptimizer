<img src="docs/logo.png" width="72" alt="">

# Poptimizer

Keeps Windows responsive when background apps hog the CPU.

- **Modes:** Auto, Working, Gaming, Idle or Off. Picking one scans the PC and lists what was decided.
- **Per app:** priority, CPU threads, keep awake, block, free up RAM.
- **Charts:** CPU, RAM, smoothness and every CPU thread.
- **Memory:** what fills your RAM, in plain words, and ways to free it.
- **This PC:** reads the hardware and points out RAM or a screen running below its rated speed.
- **GPU tuning (NVIDIA):** core clock, memory clock and power limit. Changes undo themselves after 20 seconds unless you keep them.

[**Download**](../../releases/latest)

Poptimizer installs no driver and never opens Windows, anti-cheat or known game processes. If it misses a game, set that app to **Game**. GPU tuning goes through NVML, the library that comes with the NVIDIA driver. Administrator permission is only asked for when tuning the GPU or clearing standby or modified memory.

Overclocking is at your own risk.

## Build

Requires Windows and Python 3.13.

```
pip install -r tools/requirements.txt
python tools/build.py
```
