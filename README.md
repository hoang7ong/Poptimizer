<img src="docs/logo.png" width="72" alt="">

# Poptimizer

Keeps Windows responsive when background apps hog the CPU.

[**Download**](../../releases/latest)

![Apps page with CPU, RAM and smoothness charts](docs/apps.png)

- **Modes:** Auto, Working, Gaming, Idle or Off. Picking one scans the PC and lists what was decided.
- **Per app:** priority, CPU threads, keep awake, block, free up RAM.
- **Charts:** CPU, RAM, smoothness and every CPU thread.
- **Memory:** what fills your RAM, in plain words, and ways to free it.
- **This PC:** reads the hardware and points out RAM or a screen running below its rated speed.
- **GPU profiles (NVIDIA, AMD RX 5000 and newer, Intel Arc cards):** Default, Quiet, Balanced, Performance, or your own. Every overclock goes through a stress test, and Default is restored if it fails, the GPU gets too hot or the driver stops.
- **Overlay:** FPS, 1% low, frame time, CPU, GPU, RAM and VRAM over the game, as numbers or graphs, in four themes. Nothing is injected into the game.
- **Exit and keep optimizations:** closes Poptimizer completely and leaves the settings in place.

| Overlay | GPU | Memory |
| :---: | :---: | :---: |
| [![Overlay](docs/overlay.png)](docs/overlay.png) | [![GPU](docs/gpu.png)](docs/gpu.png) | [![Memory](docs/memory.png)](docs/memory.png) |

<sub>Screenshots use sample data.</sub>

Poptimizer installs no driver and never opens Windows, anti-cheat or known game processes. If it misses a game, set that app to **Game**. GPU tuning goes through the library that comes with the NVIDIA, AMD or Intel driver. Administrator permission is only asked for when tuning the GPU, allowing the FPS counter, or clearing standby or modified memory.

Overclocking is at your own risk. AMD and Intel support is experimental.

## Build

Requires Windows and Python 3.13.

```
pip install -r tools/requirements.txt
python tools/build.py
```
