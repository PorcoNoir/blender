# Tutorial mode

Two guided tutorials share one engine (`scripts/startup/bl_ui/sysml_tutorial.py`;
others register with `register_tutorial`). A `.blend` picks its tutorial with the
scene property `sysml_tutorial_id` (`town` / `donut`) and enters the mode when
`sysml_tutorial_active` is set; Help ▸ *Town Tutorial* / *Donut Tutorial* starts
either in any file.

# Town Tutorial

`town_tutorial.blend` opens in **tutorial mode**: a guided, 13-step walkthrough
that builds a small town while covering Blender's core modelling toolkit.
The mode is implemented by `scripts/startup/bl_ui/sysml_tutorial.py`; the
file only carries the scene flags (`sysml_tutorial_active`,
`sysml_tutorial_step`), so progress is saved with it and any file can start
the tutorial from Help ▸ **Town Tutorial**.

What you see: a viewport overlay with the current step (green bar = done,
orange = pending) and the **Tutorial** tab in the 3D Viewport sidebar (N)
with the full instructions, keys, a progress row, **Back / Next**, **Do it
for me** (performs the step for you), **Restart** and **Exit**. Every step
has a live check that runs twice a second, so the panel turns green as soon
as the scene meets the goal.

| # | Step | Blender skills | Goal check |
|---|---|---|---|
| 1 | Welcome — look around | orbit / pan / zoom, numpad views, Home | — |
| 2 | Lay the roads | PCG ▸ Roads… (OpenDRIVE crossroads) | a `PCG town roads` network exists |
| 3 | Add the ground | Shift+A, F2 rename, S scale, G move | plane `Ground` ≥ 150 m |
| 4 | Block out a house | Shift+A cube, Item tab dimensions, G, Ctrl+A | `House` 8 × 6 × 3 m on the ground |
| 5 | Extrude a roof | Tab, face select, E, S Y 0, M merge | ≥ 12 verts, ≥ 4.2 m tall |
| 6 | Door and windows | I inset, E extrude inward | + 8 verts |
| 7 | Loop cut and bevel | Ctrl+R, edge select, Ctrl+B | + 4 verts |
| 8 | Materials | material slots, Assign, Material Preview | 2 material slots |
| 9 | A row of houses | Array modifier | Array count ≥ 3 |
| 10 | Second street | Shift+D, R Z 90, M ▸ new collection | collection `Buildings` with ≥ 2 house rows |
| 11 | Plant the trees | PCG ▸ Generate… scatter conifers on Ground | a PCG tree scatter exists |
| 12 | Light and camera | Sun, Camera, Ctrl+Numpad0 | a light and an active camera |
| 13 | Render your town | Cycles GPU (Metal), F12 | a Render Result |

Rebuild the starter file (headless):

```
Blender --background --python-expr "import bpy
bpy.ops.wm.read_homefile(use_empty=True)
sc = bpy.context.scene; sc.unit_settings.length_unit = 'METERS'
sc['sysml_tutorial_active'] = True; sc['sysml_tutorial_step'] = 0
bpy.ops.wm.save_as_mainfile(filepath='docs/tutorial/town_tutorial.blend')"
```

`town_tutorial_complete.blend` (produced by running **Do it for me** on every
step) is what the finished town looks like.

# Donut Tutorial

`donut_tutorial.blend` (`sysml_tutorial_donut.py`) follows the structure of the
classic Blender Guru beginner donut series (Blender 4.0 edition, 14 parts) as
18 steps with live checks and *Do it for me*, at real-world scale (10 cm
donut):

| Series part | Steps | Skills |
|---|---|---|
| 1 Introduction | Welcome · Add the torus · Save | navigation, Shift+A, Adjust Last Operation, Ctrl+S |
| 2 Basic modelling | Subdivision Surface & Shade Smooth · Proportional editing | Ctrl+2, Shade Smooth, O, Alt+S |
| 3 Modelling the icing | Model the icing · Solidify and snap the rim | face select, Shift+D, P, Solidify, snapping |
| 4 Sculpting | Sculpt the drips | Sculpt Mode Grab / Inflate / Smooth |
| 5 Shading | Shading | Principled BSDF, subsurface, Material Preview |
| 6–7 Geometry nodes | Sprinkles · Long sprinkles | Distribute Points on Faces, Instance on Points, Collection Info, Pick Instance, Random Value |
| 8 Rendering | Rendering | Cycles, GPU (Metal), denoise |
| 9 Layout | Layout | plate, table, camera, depth of field |
| 10 Lighting | Lighting | three-point Area lights |
| 11 Compositing | Compositing | Glare, Lens Distortion (5.x compositor node group) |
| 12 Animation | Animation | keyframes, parenting, linear interpolation |
| 13 Rendering | Render output | FFmpeg / PNG sequence, frame range |
| 14 Finale | Finale | F12 |

`donut_tutorial_complete.blend` (produced by running **Do it for me** on every
step) is the finished donut.
