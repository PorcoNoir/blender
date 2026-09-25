# Procedural Content Generation (PCG)

Blender-SML's PCG feature turns a small *generator spec* — shape, layout,
count, seed — into live, non-destructive content built with Geometry Nodes.
The generated host object carries one `PCG <name>` node group whose inputs
(**Seed, Count, Spacing, Jitter, Scale Variation, Rotation Variation, Area
Width/Depth**) stay editable on the modifier, so a scene regenerates from a
new seed or count without rebuilding anything.

Implementation: `scripts/startup/bl_ui/sysml_pcg.py` (pure Python on top of
the stock Geometry Nodes; no C++ changes).

## Entry points

| Where | What |
|---|---|
| 3D Viewport ▸ Add ▸ **Procedural Content…** | Dialog: shape, size, layout, count, spacing, jitter, seed, variation, surface, realize |
| 3D Viewport ▸ Add ▸ **Procedural Terrain…** | Dialog: size, relief height, feature size, resolution, detail, seed |
| 3D Viewport sidebar ▸ **PCG** tab | Generate, the active host's live inputs, **Reseed**, **Realize to Mesh**, instance count |
| SysML editor sidebar ▸ SysML ▸ **Procedural Content** | `node.sysml_pcg`: generate every PCG part of the tree's model |
| Python | `from bl_ui import sysml_pcg; sysml_pcg.generate(spec)` / `generate_from_source(text)` |
| blender-mcp | `blender_pcg_generate`, `blender_pcg_terrain`, `blender_sysml_pcg`, `blender_pcg_reseed`; `sysml_build_blender` runs PCG parts automatically |

Operators: `object.pcg_generate`, `object.pcg_terrain`, `object.pcg_reseed`,
`object.pcg_realize`, `node.sysml_pcg`.

## Layouts and shapes

| Layout | Points |
|---|---|
| `grid` | ceil(√count) columns, rows to fit, exact `count` (index < count), pitch `spacing` |
| `line` | `count` points along +X, pitch `spacing` |
| `radial` | `count` points on a circle whose circumference is `count × spacing` |
| `scatter` | random points on an `area_width × area_depth` rectangle, density `count / area` |
| `scatter` + `surface` | the same, distributed over another object's evaluated surface (a PCG terrain: `surface = "ground"` names the sibling part) |
| `terrain` | no instances: a noise-displaced ground `width × depth` with relief `height`, hills of `feature_size`, `resolution` vertices per side, `detail` octaves, `seed` |

Every layout then applies XY **jitter** (±jitter, seeded), a per-instance
**rotation** about Z (±rotation_variation, seed+1) and a uniform **scale**
(1 ± scale_variation, seed+2), and instances the shape with its base resting
on z = 0.

| Shape | Dimensions |
|---|---|
| `box` | width × depth × height |
| `cylinder`, `cone` | diameter × height |
| `sphere` | diameter |
| `conifer` | trunk + cone canopy: `diameter` = canopy width, `height` = total height (materials *PCG Trunk* / *PCG Canopy*) |
| `broadleaf` | trunk + round canopy, same parameters |
| `object` | any existing object (`source_object`), instanced as-is |

`material = "<name>"` assigns a material to the shape (created on first use;
*PCG Terrain*, *PCG Trunk*, *PCG Canopy*, *PCG Rock* have preset colours).

### Landscapes

`mcp-plugins/sysml-mcp/examples/landscape.sysml`: a `terrain` part plus
conifers, broadleaf trees and boulders scattered on it with `surface =
"ground"`. In the UI: Add ▸ Procedural Terrain…, then Add ▸ Procedural
Content… with Layout = Scatter and Surface = the terrain. Terrains are
generated before scatters so the surface exists when the scatter is built.

## SysML vocabulary

A part usage becomes PCG content when it carries a `layout` attribute. The
`part def` attributes are merged with the usage's redeclarations (same rule
as the MCP pipeline), and the usage multiplicity `[n]` is the default count.
Lengths are in the model's unit (mm by default).

```sysml
part def Bolt { attribute diameter = 6; attribute height = 20; }
part bolts : Bolt [36] {
    attribute layout = "grid";        // grid | line | radial | scatter
    attribute spacing = 25;
    attribute jitter = 1.5;
    attribute seed = 3;
    attribute scale_variation = 0.05; // fraction
    attribute rotation_variation = 8; // degrees about Z
    attribute area_width = 260;       // scatter only (defaults to a spacing-derived square)
    attribute area_depth = 160;
    attribute shape = "cylinder";     // optional; inferred from the dimensions otherwise
    attribute x = 0; attribute y = 250; // placement of the whole group (z too)
    attribute realize = false;        // bake to a real mesh
}
```

Because the native node import keeps only the model *structure*, `node.sysml_pcg`
re-reads the attribute values from the tree's source: its bound Text datablock
(`sysml_text`), the file it was imported from (`sysml_source_path`, stamped by
blender-mcp) or a file picked in the panel. The reader (`parse_sysml`) covers
the PCG subset: `part def` attributes, part usages with type, multiplicity
and redeclared attributes, nested bodies, comments and strings.

Example model: `mcp-plugins/sysml-mcp/examples/pcg_field.sysml` (grid of
bolts, fence line, cone ring, scattered rocks).

## Notes

* The host object is `PCG <name>`; regenerating with the same name rebuilds
  its node group in place (the spec is the source of truth, no duplicates).
  The spec is stored on the object as the `sysml_pcg` custom property.
* `Realize to Mesh` bakes the instances (applies the modifier) — do this
  before exporting to formats without instancing support (STL, PLY).
* Instance counts come from the evaluated depsgraph
  (`sysml_pcg.instance_count`), which is what the PCG panel shows.

## OpenCRG export

`scripts/startup/bl_ui/sysml_pcg_crg.py` writes any evaluated surface — a PCG
terrain, an OpenDRIVE road mesh, an arbitrary mesh — as an **OpenCRG** file
(Curved Regular Grid, the road-surface format used by vehicle-dynamics and
driving-simulation tools):

* heights z(u, v) sampled by ray casting onto the evaluated geometry, u along
  a reference line every `U Increment`, v across it every `V Increment`;
* the reference line is straight through the surface centre (terrains,
  meshes) or the road's own reference line (`pcg_refline`, stored by the
  OpenDRIVE builder) — curved lines emit the `reference line phi` column;
* ASCII format: `$CT` comment, `$ROAD_CRG` (start/end u, x, y, phi,
  increments, `LONG_SECTION_V_LEFT/RIGHT`), `$KD_Definition` with `#:LRFI`
  (10-character fields, 8 per line), then one record per u step;
* metres / radians in the file, converted with the scene unit scale.

Entry points: PCG tab ▸ **Export OpenCRG…** (`object.pcg_export_crg`),
`sysml_pcg_crg.export_crg(obj, path, refline_m=None, u_increment=0.5, ...)`,
`read_crg(path)` for round-trip checks, MCP `blender_pcg_export_crg`.

## Road networks from OpenDRIVE

`scripts/startup/bl_ui/sysml_pcg_roads.py` builds road networks from
**OpenDRIVE** (`.xodr`) descriptions:

| OpenDRIVE | Handling |
|---|---|
| `planView/geometry` | `line`, `arc`, `spiral` (Euler spiral, numeric integration), `poly3`, `paramPoly3` (arcLength / normalized) |
| `elevationProfile` | cubic z(s) |
| `lanes/laneOffset` | cubic lateral shift of the lane-0 border |
| `laneSection` left / right lanes, `width` records | one quad strip per lane, material by lane type (asphalt, sidewalk, shoulder, bike lane, median) |
| `roadMark` (solid / broken, white / yellow) | thin raised strips at lane borders, dashed for `broken` |
| `junction` | connecting roads are built like any road; the junction id is stored on each object |

One mesh object per road (`PCG <name>.road<id>`) under an empty `PCG <name>`.
Each road stores its sampled reference line and lane extents, so **Export
OpenCRG** on a road writes a CRG that follows the road. Road meshes are
valid `surface` targets for PCG scatter (street furniture, trees).

**Procedural networks** (`write_xodr(kind, path, ...)`, PCG tab ▸ *Roads…*,
`object.pcg_roads_example`, MCP `blender_pcg_roads(network=...)`) write valid
OpenDRIVE for `straight`, `curvy` (lines, spirals, arcs, a hill), `crossroads`
(four arms + all straight and turning connecting roads in a junction), `grid`
(m × n blocks with a junction at every intersection) and `ring`. Turning
connectors are `paramPoly3` Hermite curves between the lane centres. Example
files: `mcp-plugins/sysml-mcp/examples/roads/*.xodr`.

SysML: `part streets { attribute layout = "roads"; attribute network = "grid"; }`
or `attribute xodr = "path/to/file.xodr"` (plus `lanes_per_dir`, `lane_width`,
`sidewalk`, `ds`).

## Your own objects → OpenDRIVE / OpenCRG

Anything you draw in Blender can go out as simulation road data:

* **OpenDRIVE from curves** — select curve objects (Bezier / poly / NURBS),
  mesh edge chains or PCG roads and use PCG tab ▸ *Export OpenDRIVE (selected
  curves)…* (`object.pcg_export_xodr`, MCP `blender_export_xodr`). Each
  object becomes one road: sampled every *Sample Step*, joined by C1-smooth
  `paramPoly3` elements (`line` where straight), z → `elevationProfile`,
  lanes from the object's custom properties `xodr_lanes_per_dir`,
  `xodr_lane_width`, `xodr_sidewalk` (or the dialog defaults). Road ends
  within *Junction Radius* of each other are trimmed back and joined by a
  junction with all straight and turning connecting roads, so a T or a cross
  drawn as three or four curves meeting at a point exports as a real
  junction. `blender_add_road_curve` sketches such curves from coordinates.
* **OpenCRG along a curve** — *Export OpenCRG…* with a *Reference Curve*
  (`refline_object`) samples any surface along a path you drew instead of a
  straight line or a road's own reference line.

The Claude Code skill `opendrive-opencrg` (mcp-plugins/skills/) documents the
end-to-end workflow with the MCP tools.
