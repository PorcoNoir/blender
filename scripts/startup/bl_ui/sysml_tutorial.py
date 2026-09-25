# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Tutorial mode: build a small town, step by step.

A guided walkthrough that lives in the 3D Viewport: a *Tutorial* sidebar tab
with the current step, its instructions and progress, plus a viewport overlay
that repeats the step so it is always visible. Every step has a live *check*
(evaluated on a timer, so the panel turns green the moment the scene meets
the goal), a **Do it for me** button that performs the step for the user, and
Back / Next.

The steps assemble a small town — roads, ground, a box-modelled house with a
roof, door and windows, materials, an Array of houses, a second street of
houses in a collection, procedural trees, a sun and a camera, a render —
and along the way exercise the core modelling toolkit: navigation, Shift+A,
G/R/S, Tab + face select, E extrude, I inset, Ctrl+R loop cut, Ctrl+B bevel,
materials, modifiers, Shift+D, M (collections), lights, camera, F12.

A .blend enters tutorial mode when its scene has `sysml_tutorial_active`
set (docs/tutorial/*.blend); `sysml_tutorial_id` picks the tutorial (the
town build here, the donut in sysml_tutorial_donut.py — other modules add
theirs with `register_tutorial`). Help ▸ *<tutorial>* starts one in any
file. Progress (`sysml_tutorial_step`) is saved with the file.
"""

import json
import math

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from mathutils import Vector

_draw_handle = None
_timer_registered = False
_status = {"ok": False, "step": -1}

HOUSE_NAME = "House"
STREET_NAME = "Second Street"
GROUND_NAME = "Ground"
FOLIAGE_NAME = "town trees"
ROADS_NAME = "town roads"


# --------------------------------------------------------------------------- #
# Step definitions                                                              #
# --------------------------------------------------------------------------- #

def _mesh(name):
    o = bpy.data.objects.get(name)
    return o if o is not None and o.type == 'MESH' else None


def _house():
    return _mesh(HOUSE_NAME)


def _vcount(o):
    return len(o.data.vertices) if o is not None else 0


def _baseline(context, key):
    raw = context.scene.get("sysml_tutorial_baseline", "{}")
    try:
        return json.loads(raw).get(key)
    except Exception:
        return None


def _set_baseline(context, key, value):
    raw = context.scene.get("sysml_tutorial_baseline", "{}")
    try:
        data = json.loads(raw)
    except Exception:
        data = {}
    data[key] = value
    context.scene["sysml_tutorial_baseline"] = json.dumps(data)


# -- checks --------------------------------------------------------------------

def check_navigate(context):
    return True     # free step: Next moves on


def check_roads(context):
    root = bpy.data.objects.get("PCG " + ROADS_NAME)
    return root is not None and len(root.children) > 0


def check_ground(context):
    g = _mesh(GROUND_NAME)
    if g is None:
        return False
    return max(g.dimensions.x, g.dimensions.y) >= 150.0


def check_house_block(context):
    h = _house()
    if h is None or _vcount(h) < 8:
        return False
    d = h.dimensions
    return 4.0 <= d.x <= 14.0 and 3.0 <= d.y <= 12.0 and 2.4 <= d.z <= 4.5 and h.location.z > -0.01


def check_roof(context):
    # 8 base verts + 4 extruded (or 2 after merging the ridge) and a taller house
    h = _house()
    return h is not None and _vcount(h) >= 10 and h.dimensions.z >= 4.2


def check_openings(context):
    h = _house()
    base = _baseline(context, "openings") or 10
    return h is not None and _vcount(h) >= base + 8


def check_detail(context):
    h = _house()
    base = _baseline(context, "detail") or 20
    return h is not None and _vcount(h) >= base + 4


def check_materials(context):
    h = _house()
    if h is None or len(h.data.materials) < 2:
        return False
    return all(m is not None for m in h.data.materials)


def check_array(context):
    h = _house()
    return h is not None and any(m.type == 'ARRAY' and m.count >= 3 for m in h.modifiers)


def check_street(context):
    coll = bpy.data.collections.get("Buildings")
    if coll is None:
        return False
    houses = [o for o in coll.all_objects if o.type == 'MESH' and o.name.startswith(HOUSE_NAME)]
    return len(houses) >= 2


def check_foliage(context):
    for o in bpy.data.objects:
        spec = o.get("sysml_pcg")
        if not spec:
            continue
        try:
            d = json.loads(spec)
        except Exception:
            continue
        if d.get("shape") in ("conifer", "broadleaf") and d.get("count", 0) > 0:
            return True
    return False


def check_light_camera(context):
    sc = context.scene
    has_light = any(o.type == 'LIGHT' for o in sc.objects)
    return has_light and sc.camera is not None


def check_render(context):
    img = bpy.data.images.get("Render Result")
    if img is not None and img.has_data:
        return True
    return bool(context.scene.get("sysml_tutorial_rendered", False))


# -- solvers (Do it for me) ------------------------------------------------------

def _deselect_all():
    for o in bpy.context.view_layer.objects:
        o.select_set(False)


def _activate(o):
    _deselect_all()
    o.select_set(True)
    bpy.context.view_layer.objects.active = o


def solve_navigate(context):
    area = next((a for a in context.screen.areas if a.type == 'VIEW_3D'), None)
    if area:
        with context.temp_override(area=area, region=next(r for r in area.regions if r.type == 'WINDOW')):
            bpy.ops.view3d.view_all(center=True)


def solve_roads(context):
    from bl_ui import sysml_pcg
    sysml_pcg.generate_roads({"name": ROADS_NAME, "network": "crossroads", "lane_width": 3.5,
                              "lanes_per_dir": 1, "sidewalk": 2.0, "ds": 1.0})


def solve_ground(context):
    g = _mesh(GROUND_NAME)
    if g is None:
        bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0, 0, -0.05))
        g = context.active_object
        g.name = GROUND_NAME
    g.scale = (260.0, 260.0, 1.0)
    from bl_ui import sysml_pcg
    mat = sysml_pcg.material("PCG Terrain")
    if not g.data.materials:
        g.data.materials.append(mat)


def solve_house_block(context):
    h = _house()
    if h is None:
        bpy.ops.mesh.primitive_cube_add(size=1.0)
        h = context.active_object
        h.name = HOUSE_NAME
    h.dimensions = (8.0, 6.0, 3.0)
    h.location = (14.0, 16.0, 1.5)
    h.rotation_euler = (0, 0, 0)
    context.view_layer.update()
    _activate(h)
    bpy.ops.object.transform_apply(scale=True)


def _bmesh_edit(h, fn):
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(h.data)
    bm.faces.ensure_lookup_table()
    fn(bm)
    bm.to_mesh(h.data)
    bm.free()
    h.data.update()


def solve_roof(context):
    import bmesh
    h = _house()
    if h is None:
        solve_house_block(context)
        h = _house()
    if _vcount(h) >= 12:
        return

    def fn(bm):
        top = max(bm.faces, key=lambda f: f.calc_center_median().z)
        res = bmesh.ops.extrude_face_region(bm, geom=[top])
        new_verts = [g for g in res["geom"] if isinstance(g, bmesh.types.BMVert)]
        bmesh.ops.translate(bm, verts=new_verts, vec=(0, 0, 2.0))
        # gable: collapse the new top face along Y to a ridge
        cy = sum(v.co.y for v in new_verts) / len(new_verts)
        for v in new_verts:
            v.co.y = cy
        bmesh.ops.remove_doubles(bm, verts=new_verts, dist=1e-4)
    _bmesh_edit(h, fn)


def solve_openings(context):
    import bmesh
    h = _house()
    if h is None:
        solve_roof(context)
        h = _house()
    _set_baseline(context, "openings", _vcount(h))

    def fn(bm):
        # front face: the vertical face with the lowest y (facing -Y)
        walls = [f for f in bm.faces if abs(f.normal.z) < 0.5]
        front = min(walls, key=lambda f: f.calc_center_median().y)
        res = bmesh.ops.inset_individual(bm, faces=[front], thickness=0.5, depth=0.0)
        inner = [f for f in bm.faces if f.select] or [front]
        # inset again for a door + push it in
        res2 = bmesh.ops.inset_individual(bm, faces=[front], thickness=1.2, depth=0.0)
        bmesh.ops.translate(bm, verts=list(front.verts), vec=(0, 0.25, 0))
    _bmesh_edit(h, fn)


def solve_detail(context):
    import bmesh
    h = _house()
    if h is None:
        solve_openings(context)
        h = _house()
    _set_baseline(context, "detail", _vcount(h))

    def fn(bm):
        # loop cut equivalent: bisect the walls at mid height; bevel the ridge
        geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
        bmesh.ops.bisect_plane(bm, geom=geom, plane_co=(0, 0, 1.5), plane_no=(0, 0, 1), dist=1e-4)
        bm.edges.ensure_lookup_table()
        zmax = max(v.co.z for v in bm.verts)
        ridge = [e for e in bm.edges if all(abs(v.co.z - zmax) < 1e-3 for v in e.verts)]
        if ridge:
            bmesh.ops.bevel(bm, geom=ridge, offset=0.25, segments=2, affect='EDGES')
    _bmesh_edit(h, fn)


def solve_materials(context):
    h = _house()
    if h is None:
        solve_detail(context)
        h = _house()
    wall = bpy.data.materials.get("Wall") or bpy.data.materials.new("Wall")
    roof = bpy.data.materials.get("Roof") or bpy.data.materials.new("Roof")
    for m, rgba in ((wall, (0.80, 0.72, 0.58, 1.0)), (roof, (0.45, 0.14, 0.10, 1.0))):
        m.use_nodes = True
        m.diffuse_color = rgba
        b = m.node_tree.nodes.get("Principled BSDF")
        if b:
            b.inputs["Base Color"].default_value = rgba
    h.data.materials.clear()
    h.data.materials.append(wall)
    h.data.materials.append(roof)
    for p in h.data.polygons:
        p.material_index = 1 if (p.normal.z > 0.3 and p.center.z > 2.9) else 0


def solve_array(context):
    h = _house()
    if h is None:
        solve_materials(context)
        h = _house()
    mod = next((m for m in h.modifiers if m.type == 'ARRAY'), None)
    if mod is None:
        mod = h.modifiers.new("Street", 'ARRAY')
    mod.count = 4
    mod.use_relative_offset = True
    mod.relative_offset_displace = (1.6, 0.0, 0.0)


def solve_street(context):
    h = _house()
    if h is None:
        solve_array(context)
        h = _house()
    coll = bpy.data.collections.get("Buildings")
    if coll is None:
        coll = bpy.data.collections.new("Buildings")
        context.scene.collection.children.link(coll)
    if h.name not in coll.objects:
        for c in h.users_collection:
            c.objects.unlink(h)
        coll.objects.link(h)
    if not any(o.name.startswith(HOUSE_NAME) and o is not h for o in coll.objects):
        dup = h.copy()
        dup.data = h.data.copy()
        dup.name = HOUSE_NAME + ".street2"
        dup.location = (-16.0, 14.0, h.location.z)
        dup.rotation_euler = (0, 0, math.radians(90))
        coll.objects.link(dup)


def solve_foliage(context):
    from bl_ui import sysml_pcg
    g = _mesh(GROUND_NAME)
    if g is None:
        solve_ground(context)
        g = _mesh(GROUND_NAME)
    sysml_pcg.generate({"name": FOLIAGE_NAME, "layout": "scatter", "shape": "conifer", "count": 90,
                        "diameter": 4.0, "height": 9.0, "surface_object": g.name,
                        "area_width": 260.0, "area_depth": 260.0, "scale_variation": 0.35,
                        "rotation_variation": 180.0, "seed": 7})


def solve_light_camera(context):
    sc = context.scene
    if not any(o.type == 'LIGHT' for o in sc.objects):
        ld = bpy.data.lights.new("Sun", 'SUN')
        ld.energy = 4.0
        sun = bpy.data.objects.new("Sun", ld)
        sc.collection.objects.link(sun)
        sun.rotation_euler = (math.radians(50), math.radians(15), math.radians(35))
    if sc.camera is None:
        cd = bpy.data.cameras.new("Camera")
        cam = bpy.data.objects.new("Camera", cd)
        sc.collection.objects.link(cam)
        cam.location = (90.0, -110.0, 60.0)
        cam.rotation_euler = (Vector((0, 0, 0)) - cam.location).to_track_quat('-Z', 'Y').to_euler()
        cd.clip_end = 2000.0
        sc.camera = cam
    if sc.world is None:
        w = bpy.data.worlds.new("World")
        w.use_nodes = True
        sc.world = w
    try:
        bg = sc.world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs[0].default_value = (0.55, 0.70, 0.95, 1.0)
    except Exception:
        pass


def solve_render(context):
    sc = context.scene
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 64
    sc.cycles.device = 'GPU'
    try:
        prefs = context.preferences.addons['cycles'].preferences
        for t in ('METAL', 'OPTIX', 'CUDA', 'HIP', 'ONEAPI'):
            try:
                prefs.compute_device_type = t
                if prefs.get_devices_for_type(t):
                    break
            except TypeError:
                continue
        for d in prefs.devices:
            d.use = True
    except Exception:
        pass
    sc.render.resolution_x, sc.render.resolution_y = 1280, 800
    bpy.ops.render.render(write_still=False)
    sc["sysml_tutorial_rendered"] = True


TOWN_STEPS = [
    {"title": "Welcome — look around",
     "lines": ["This tutorial builds a small town while you learn Blender's core tools.",
               "Orbit: middle-mouse drag · Pan: Shift + middle-mouse · Zoom: wheel",
               "Numpad 1 / 3 / 7 = front / side / top view · Home = frame everything",
               "Press Next when you're comfortable moving around."],
     "keys": "MMB · Shift+MMB · Wheel · Numpad · Home",
     "check": check_navigate, "solve": solve_navigate},
    {"title": "Lay the roads",
     "lines": ["Sidebar (N) ▸ PCG tab ▸ Roads…  (or Add ▸ Procedural Road Network…)",
               "Choose Network = Crossroads and confirm. Name it '%s' or leave 'crossroads'." % ROADS_NAME,
               "The town grows around this junction."],
     "keys": "N · PCG ▸ Roads…",
     "check": check_roads, "solve": solve_roads},
    {"title": "Add the ground",
     "lines": ["Shift+A ▸ Mesh ▸ Plane. Rename it '%s' (F2)." % GROUND_NAME,
               "Scale it up: S, type 260, Enter — the town needs ~260 m of ground.",
               "Move it a little down so the roads sit on top: G Z -0.05 Enter."],
     "keys": "Shift+A · F2 · S · G",
     "check": check_ground, "solve": solve_ground},
    {"title": "Block out a house",
     "lines": ["Shift+A ▸ Mesh ▸ Cube and rename it '%s'." % HOUSE_NAME,
               "In the sidebar Item tab set Dimensions to 8 × 6 × 3 m.",
               "Move it beside a road: G X 14, G Y 16, G Z 1.5 (so it stands on the ground).",
               "Ctrl+A ▸ Scale applies the size for the next steps."],
     "keys": "Shift+A · N ▸ Item · G · Ctrl+A",
     "check": check_house_block, "solve": solve_house_block},
    {"title": "Extrude a roof",
     "lines": ["Tab into Edit Mode, press 3 for face select and click the top face.",
               "E extrudes: pull it up 2 m (type 2, Enter).",
               "Make a gable: S Y 0 Enter flattens the new top into a ridge, then M ▸ By Distance merges it.",
               "Tab back to Object Mode."],
     "keys": "Tab · 3 · E · S Y 0 · M",
     "check": check_roof, "solve": solve_roof},
    {"title": "Door and windows — Inset",
     "lines": ["Edit Mode, face select. Click the front wall (the face toward -Y).",
               "I insets a border: type 0.5, Enter. Press I again for the door: 1.2, Enter.",
               "E extrude the inner face inward by -0.25 to recess it.",
               "Tab back to Object Mode."],
     "keys": "Tab · I · E",
     "check": check_openings, "solve": solve_openings},
    {"title": "Loop cut and bevel",
     "lines": ["Edit Mode. Ctrl+R over a wall adds a loop cut: click, then right-click to keep it centred.",
               "Select the roof ridge edge (2 = edge select), Ctrl+B bevels it: drag, scroll for segments.",
               "Tab back to Object Mode."],
     "keys": "Ctrl+R · 2 · Ctrl+B",
     "check": check_detail, "solve": solve_detail},
    {"title": "Materials",
     "lines": ["Properties ▸ Material tab ▸ New. Name it 'Wall' and set a Base Color.",
               "Add a second slot (+), New ▸ 'Roof'. In Edit Mode select the roof faces and press Assign.",
               "Viewport Shading ▸ Material Preview (Z) shows the colours."],
     "keys": "Material tab · + · Assign · Z",
     "check": check_materials, "solve": solve_materials},
    {"title": "A row of houses — Array modifier",
     "lines": ["Properties ▸ Modifiers (wrench) ▸ Add Modifier ▸ Generate ▸ Array.",
               "Count 4, Relative Offset X = 1.6 — four houses along the street, non-destructively."],
     "keys": "Wrench ▸ Array",
     "check": check_array, "solve": solve_array},
    {"title": "Second street — duplicate and collect",
     "lines": ["Shift+D duplicates the house row; R Z 90 turns it; move it to the crossing street (G).",
               "Select both rows, press M ▸ New Collection ▸ 'Buildings' to organise them."],
     "keys": "Shift+D · R Z 90 · G · M",
     "check": check_street, "solve": solve_street},
    {"title": "Plant the trees — procedural foliage",
     "lines": ["PCG tab ▸ Generate… : Shape = Conifer Tree, Layout = Scatter, Surface = %s," % GROUND_NAME,
               "Count 90, Size X = 4 (canopy) / Z = 9 (height), Scale Variation 0.35.",
               "Change the Seed on the modifier for a different forest."],
     "keys": "PCG ▸ Generate…",
     "check": check_foliage, "solve": solve_foliage},
    {"title": "Light and camera",
     "lines": ["Shift+A ▸ Light ▸ Sun, tilt it (R X 50).",
               "Shift+A ▸ Camera, place it with G / R, or Ctrl+Numpad0 makes the active camera and",
               "View ▸ Align View ▸ Align Active Camera to View frames what you see."],
     "keys": "Shift+A · Ctrl+Numpad0",
     "check": check_light_camera, "solve": solve_light_camera},
    {"title": "Render your town",
     "lines": ["Properties ▸ Render: Engine = Cycles, Device = GPU (Metal on this Mac).",
               "Press F12 to render; Image ▸ Save As keeps it.",
               "Done! Try changing seeds, adding a second road network, or exporting a road to OpenCRG."],
     "keys": "F12",
     "check": check_render, "solve": solve_render},
]


# --------------------------------------------------------------------------- #
# Registry: several tutorials share this engine                                #
# --------------------------------------------------------------------------- #

TUTORIALS = {
    "town": {"title": "Town Tutorial", "label": "Build a small town",
             "description": "Roads, ground, box-modelled houses, materials, modifiers, foliage, light, camera, render.",
             "steps": TOWN_STEPS},
}
DEFAULT_TUTORIAL = "town"


def register_tutorial(ident, title, label, description, steps):
    TUTORIALS[ident] = {"title": title, "label": label, "description": description, "steps": steps}


def tutorial_id(context):
    ident = context.scene.get("sysml_tutorial_id", DEFAULT_TUTORIAL)
    return ident if ident in TUTORIALS else DEFAULT_TUTORIAL


def steps_of(context):
    return TUTORIALS[tutorial_id(context)]["steps"]


# --------------------------------------------------------------------------- #
# State                                                                         #
# --------------------------------------------------------------------------- #

def is_active(context):
    return bool(context.scene.get("sysml_tutorial_active", False))


def current_step(context):
    return max(0, min(int(context.scene.get("sysml_tutorial_step", 0)), len(steps_of(context)) - 1))


def set_step(context, index):
    context.scene["sysml_tutorial_step"] = max(0, min(index, len(steps_of(context)) - 1))
    _status["step"] = -1
    _tag_redraw()


def evaluate(context):
    i = current_step(context)
    try:
        ok = bool(steps_of(context)[i]["check"](context))
    except Exception:
        ok = False
    changed = (ok != _status["ok"]) or (i != _status["step"])
    _status["ok"], _status["step"] = ok, i
    return ok, changed


def _tag_redraw():
    wm = bpy.context.window_manager
    if wm is None:
        return
    for win in wm.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


def _timer():
    try:
        if not is_active(bpy.context):
            return 1.0
        ok, changed = evaluate(bpy.context)
        if changed:
            _tag_redraw()
    except Exception:
        pass
    return 0.5


# --------------------------------------------------------------------------- #
# Overlay                                                                       #
# --------------------------------------------------------------------------- #

def _draw_overlay():
    context = bpy.context
    if context.space_data is None or context.space_data.type != 'VIEW_3D' or not is_active(context):
        return
    i = current_step(context)
    steps = steps_of(context)
    step = steps[i]
    ok = _status["ok"] if _status["step"] == i else False
    region = context.region
    scale = context.preferences.system.ui_scale
    font = 0
    pad = 12 * scale
    x0, y_top = 70 * scale, region.height - 110 * scale
    width = min(region.width - x0 - 20 * scale, 720 * scale)
    lines = ["%s · Step %d / %d · %s" % (TUTORIALS[tutorial_id(context)]["title"], i + 1, len(steps), step["title"])] + step["lines"] + \
            ["Keys: " + step["keys"], "✓ Done — press Next in the Tutorial tab" if ok else "… waiting for this step (or use Do it for me)"]
    blf.size(font, int(13 * scale))
    line_h = 20 * scale
    height = pad * 2 + line_h * len(lines) + 6 * scale

    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    verts = [(x0, y_top), (x0 + width, y_top), (x0 + width, y_top - height), (x0, y_top - height)]
    batch = batch_for_shader(shader, 'TRI_FAN', {"pos": verts})
    shader.bind()
    shader.uniform_float("color", (0.08, 0.09, 0.11, 0.82))
    batch.draw(shader)
    accent = (0.30, 0.75, 0.40, 1.0) if ok else (0.95, 0.65, 0.20, 1.0)
    bar = batch_for_shader(shader, 'TRI_FAN', {"pos": [(x0, y_top), (x0 + 5 * scale, y_top),
                                                        (x0 + 5 * scale, y_top - height), (x0, y_top - height)]})
    shader.uniform_float("color", accent)
    bar.draw(shader)
    gpu.state.blend_set('NONE')

    y = y_top - pad - 14 * scale
    for n, text in enumerate(lines):
        if n == 0:
            blf.size(font, int(16 * scale))
            blf.color(font, 1.0, 1.0, 1.0, 1.0)
        elif n == len(lines) - 1:
            blf.size(font, int(13 * scale))
            blf.color(font, *accent)
        else:
            blf.size(font, int(13 * scale))
            blf.color(font, 0.88, 0.88, 0.90, 1.0)
        blf.position(font, x0 + pad + 6 * scale, y, 0)
        blf.draw(font, text)
        y -= line_h if n else line_h + 4 * scale


# --------------------------------------------------------------------------- #
# Start / stop                                                                  #
# --------------------------------------------------------------------------- #

def start(context, reset=False, tutorial=None):
    global _draw_handle, _timer_registered
    if tutorial and tutorial in TUTORIALS and tutorial != context.scene.get("sysml_tutorial_id"):
        context.scene["sysml_tutorial_id"] = tutorial
        reset = True
    if "sysml_tutorial_id" not in context.scene:      # ID properties have no setdefault()
        context.scene["sysml_tutorial_id"] = DEFAULT_TUTORIAL
    context.scene["sysml_tutorial_active"] = True
    if reset or "sysml_tutorial_step" not in context.scene:
        context.scene["sysml_tutorial_step"] = 0
        context.scene["sysml_tutorial_baseline"] = "{}"
    if _draw_handle is None:
        _draw_handle = bpy.types.SpaceView3D.draw_handler_add(_draw_overlay, (), 'WINDOW', 'POST_PIXEL')
    if not _timer_registered and not bpy.app.background:
        bpy.app.timers.register(_timer, first_interval=0.5, persistent=True)
        _timer_registered = True
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.spaces.active.show_region_ui = True
    _status["step"] = -1
    _tag_redraw()


def stop(context):
    global _draw_handle
    context.scene["sysml_tutorial_active"] = False
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
        _draw_handle = None
    _tag_redraw()


@bpy.app.handlers.persistent
def _on_load(dummy=None):
    scene = bpy.context.scene
    if scene is not None and scene.get("sysml_tutorial_active", False):
        try:
            start(bpy.context)
        except Exception:
            pass
    elif _draw_handle is not None:
        stop(bpy.context)


# --------------------------------------------------------------------------- #
# Operators / UI                                                                #
# --------------------------------------------------------------------------- #

def _tutorial_items(self, context):
    return [(k, v["title"], v["description"]) for k, v in TUTORIALS.items()]


class WM_OT_tutorial_start(bpy.types.Operator):
    """Start (or restart) a guided tutorial in this file"""
    bl_idname = "wm.sysml_tutorial_start"
    bl_label = "Start Tutorial"
    bl_options = {'REGISTER', 'UNDO'}

    reset: bpy.props.BoolProperty(name="Restart from step 1", default=False)
    tutorial: bpy.props.StringProperty(name="Tutorial", default="",
                                       description="Tutorial id (empty = the file's current one)")

    def execute(self, context):
        start(context, reset=self.reset, tutorial=self.tutorial or None)
        return {'FINISHED'}


class WM_OT_tutorial_stop(bpy.types.Operator):
    """Leave tutorial mode (progress is kept in the file)"""
    bl_idname = "wm.sysml_tutorial_stop"
    bl_label = "Exit Tutorial"

    def execute(self, context):
        stop(context)
        return {'FINISHED'}


class WM_OT_tutorial_step(bpy.types.Operator):
    """Go to the next / previous tutorial step"""
    bl_idname = "wm.sysml_tutorial_step"
    bl_label = "Tutorial Step"
    bl_options = {'REGISTER', 'UNDO'}

    delta: bpy.props.IntProperty(default=1)

    def execute(self, context):
        set_step(context, current_step(context) + self.delta)
        return {'FINISHED'}


class WM_OT_tutorial_solve(bpy.types.Operator):
    """Perform the current step automatically, then verify it"""
    bl_idname = "wm.sysml_tutorial_solve"
    bl_label = "Do it for me"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        i = current_step(context)
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            steps_of(context)[i]["solve"](context)
        except Exception as exc:
            self.report({'ERROR'}, "could not perform step: %s" % exc)
            return {'CANCELLED'}
        context.view_layer.update()
        ok, _ = evaluate(context)
        self.report({'INFO'}, "Step %d done" % (i + 1) if ok else "Step performed, but the check did not pass yet")
        return {'FINISHED'}


class VIEW3D_PT_tutorial(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Tutorial"
    bl_label = "Tutorials"

    def draw(self, context):
        layout = self.layout
        if not is_active(context):
            layout.label(text="Guided, step-by-step tutorials:", icon='INFO')
            for ident, t in TUTORIALS.items():
                op = layout.operator(WM_OT_tutorial_start.bl_idname, icon='PLAY', text=t["label"])
                op.tutorial, op.reset = ident, True
            return
        steps = steps_of(context)
        i = current_step(context)
        step = steps[i]
        ok = _status["ok"] if _status["step"] == i else evaluate(context)[0]
        col = layout.column()
        col.label(text=TUTORIALS[tutorial_id(context)]["title"], icon='HELP')
        col.label(text="Step %d of %d" % (i + 1, len(steps)), icon='SEQUENCE')
        row = col.row()
        row.scale_y = 0.6
        for n in range(len(steps)):
            sub = row.row()
            sub.alert = n == i
            sub.label(text="", icon='CHECKBOX_HLT' if n < i or (n == i and ok) else 'CHECKBOX_DEHLT')
        box = layout.box()
        box.label(text=step["title"], icon='OUTLINER_OB_LIGHT' if ok else 'OUTLINER_OB_EMPTY')
        for line in step["lines"]:
            _wrapped(box, line, 44)
        box.label(text="Keys: " + step["keys"], icon='EVENT_K')
        status = layout.row()
        status.alert = not ok
        status.label(text="Done — go to the next step" if ok else "Not done yet", icon='CHECKMARK' if ok else 'TIME')
        row = layout.row(align=True)
        sub = row.row(align=True)
        sub.enabled = i > 0
        sub.operator(WM_OT_tutorial_step.bl_idname, text="Back", icon='TRIA_LEFT').delta = -1
        sub = row.row(align=True)
        sub.enabled = i < len(steps) - 1
        sub.operator(WM_OT_tutorial_step.bl_idname, text="Next" if ok else "Skip", icon='TRIA_RIGHT').delta = 1
        layout.operator(WM_OT_tutorial_solve.bl_idname, icon='AUTO')
        row = layout.row(align=True)
        op = row.operator(WM_OT_tutorial_start.bl_idname, text="Restart", icon='LOOP_BACK')
        op.reset, op.tutorial = True, ""
        row.operator(WM_OT_tutorial_stop.bl_idname, text="Exit", icon='X')


def _wrapped(layout, text, width):
    words, line = text.split(" "), ""
    for w in words:
        if len(line) + len(w) + 1 > width and line:
            layout.label(text=line)
            line = w
        else:
            line = (line + " " + w).strip()
    if line:
        layout.label(text=line)


def _menu_help(self, context):
    self.layout.separator()
    for ident, t in TUTORIALS.items():
        op = self.layout.operator(WM_OT_tutorial_start.bl_idname, icon='PLAY', text=t["title"])
        op.tutorial, op.reset = ident, False


classes = (WM_OT_tutorial_start, WM_OT_tutorial_stop, WM_OT_tutorial_step, WM_OT_tutorial_solve,
           VIEW3D_PT_tutorial)


def _hook_help_menu():
    """Add the Help ▸ Town Tutorial entry (idempotent; the topbar menus
    register after this module at startup, so this is retried by the watchdog)."""
    menu = getattr(bpy.types, "TOPBAR_MT_help", None)
    if menu is None:
        return False
    try:
        if any(getattr(f, "__name__", "") == "_menu_help" for f in menu._dyn_ui_initialize()):
            return True
        menu.append(_menu_help)
        return True
    except Exception:
        return False


def _watchdog():
    """Persistent timer: Blender resets app handlers (and non-persistent
    timers) when the startup / command-line file is read, after startup
    scripts registered. Keep the load handler and Help entry installed, and
    enter tutorial mode for a file that asks for it."""
    try:
        if _on_load not in bpy.app.handlers.load_post:
            bpy.app.handlers.load_post.append(_on_load)
        _hook_help_menu()
        if not bpy.app.background and is_active(bpy.context) and _draw_handle is None:
            start(bpy.context)
    except Exception:
        pass
    return 2.0


def register_hooks():
    """Called by bl_ui.register() after the classes are registered."""
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    _hook_help_menu()
    if not bpy.app.background and not bpy.app.timers.is_registered(_watchdog):
        bpy.app.timers.register(_watchdog, first_interval=1.0, persistent=True)


def unregister_hooks():
    if bpy.app.timers.is_registered(_watchdog):
        bpy.app.timers.unregister(_watchdog)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    menu = getattr(bpy.types, "TOPBAR_MT_help", None)
    if menu is not None:
        try:
            menu.remove(_menu_help)
        except Exception:
            pass


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    register_hooks()


def unregister():
    unregister_hooks()
    if _draw_handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_draw_handle, 'WINDOW')
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
