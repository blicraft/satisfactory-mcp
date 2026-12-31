# belt-clips

Finds conveyor belts that clip foundation tiles. `agent/scripts/belt_clips.py` samples 41 points along each belt and can
miss a cut corner; this works out the overlap exactly. Written in [Blood](https://github.com/anomalyco/blood) 0.0.28
(pre-alpha, so a later version may need changes here).

Build and test, from this folder (Windows needs Clang, `lld-link`, the MSVC Build Tools and the Windows SDK):

```powershell
blood test
blood build belt_clips.main -o belt-clips.exe
```

Use, from `agent/` with the game running:

```powershell
python scripts/belt_clips.py TOKENFILE 4 --export scene.json
..\tools\belt-clips\belt-clips.exe scene.json
```

It prints a list like `[{"belt":0,"tile":3}]`: positions in the file's `belts` and `tiles` lists, counting from 0.
Every belt is compared with every exported tile, not only those near its own line.
