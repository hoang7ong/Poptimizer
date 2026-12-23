<img src="docs/logo.png" width="72" alt="">

# Poptimizer

Keeps Windows responsive when background apps hog the CPU.

- **Automatic:** lowers background apps that use too much CPU, then restores them.
- **Gaming mode:** reacts sooner while a game is running.
- **Per app:** priority, CPU threads, keep awake, block, free up RAM.
- **Charts:** CPU, RAM, smoothness and every CPU thread.
- **Memory:** see what fills your RAM and free it up.

[**Download**](../../releases/latest)

Poptimizer has no driver and never opens Windows, anti-cheat or known game processes. If it misses a game, set that app to **Game**. Administrator permission is only asked for when clearing standby or modified memory.

## Build

Requires Windows and Python 3.13.

```
pip install -r tools/requirements.txt
python tools/build.py
```
