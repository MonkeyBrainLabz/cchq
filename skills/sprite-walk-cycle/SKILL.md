---
name: sprite-walk-cycle
description: Build a 2D character walk cycle from a few drawn side-view frames - cut them out, line up head and feet, loop them and preview. Use when animating a character from drawings, or before reaching for 3D.
---

# Sprite walk cycle

Try sprites before 3D: a mesh, rig and walk animation usually costs far more and looks worse than good drawings.

## Drawings
1. Draw one base character in true side profile on plain white.
2. Make the other poses from that same drawing (or edit it with an image model, changing only the legs): left foot forward, passing (standing), right foot forward.
3. Keep every drawing at the same size and scale.

## Build
`pip install numpy pillow scipy`, then from this skill folder:

```
python scripts/walk.py left.png passing.png right.png -o walk --order 0,1,2,1 --fps 6
```

`--scale` if the drawings are different sizes. `--flip` for the other direction: mirror, do not redraw.

## Check before showing it
- Play `walk.gif`. Feet stay on one line, the head does not jitter, last frame flows into the first.
- In the game, move the character about 0.15 of its height per frame so feet do not slide. Start slow (around 5 to 6 frames per second); too fast reads as zooming.
- The standing pose is the passing frame.
- Thin faint things (steam, smoke) can vanish in the cut; they differ per drawing and would flicker anyway.
