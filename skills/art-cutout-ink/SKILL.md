---
name: art-cutout-ink
description: Turn drawings or AI-generated art on a white background into clean transparent cutouts with an optional ink outline, for games, stickers or UI. Use when art needs to be cut out, cleaned of white fringe or leftover background, or outlined.
---

# Art cutout and ink outline

Run `scripts/cutout.py` from this skill folder. Needs `pip install numpy pillow scipy`.

```
python scripts/cutout.py art/*.png -o cutouts --outline 4
```

Source files are never modified. Re-running is safe: it always rebuilds from the source.

## Then look at the result
Composite it over a dark colour (for example 40,10,70), never white. White hides leftover fringe.

## Fixes
- **White left in an enclosed area** (between an arm and the body, behind a sign): the border fill cannot reach it. Add `--seed x,y` with a point inside it, in source pixels.
- **A ground slab or shadow baked under the object:** `--drop-below <row>`.
- **A wanted separate piece disappeared:** `--keep-all`.
- **White clothing or highlights got eaten:** raise `--threshold` (for example 248). Leaking background: lower it.

## Dead ends
- Lowering the threshold a lot to close small gaps leaks into light hair and clothes.
- Automatic rules for large white pockets also match white stripes and coats. Point at pockets by hand with `--seed`.
- Say it is fixed only after looking at the image, not at the log.
