# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""The Donut — guided walkthrough of the classic beginner donut series.

Follows the structure of Blender Guru's Blender 4.0 beginner donut tutorial
(14 parts: introduction, basic modelling, modelling the icing, sculpting,
shading, geometry nodes sprinkles ×2, rendering, layout, lighting,
compositing, animation, render output, finale) as 18 checkable steps on the
shared tutorial engine (`sysml_tutorial`): overlay, Tutorial tab, live
checks and *Do it for me*.

Real-world scale like the series: a 10 cm donut (torus major radius 5 cm,
minor 2.6 cm), metres as scene units. docs/tutorial/donut_tutorial.blend
opens straight into this tutorial.
"""

import math
import os

import bpy
from mathutils import Vector, noise

from bl_ui import sysml_tutorial as T

DONUT = "Donut"
ICING = "Icing"
SPRINKLES = "Sprinkles"
MAJOR, MINOR = 0.05, 0.026


def _mesh(name):
    o = bpy.data.objects.get(name)
    return o if o is not None and o.type == 'MESH' else None


def _donut():
    return _mesh(DONUT)


def _icing():
    return _mesh(ICING)


def _activate(o):
    for x in bpy.context.view_layer.objects:
        x.select_set(False)
    o.select_set(True)
    bpy.context.view_layer.objects.active = o


def _bmesh_edit(obj, fn):
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    fn(bm)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def _ring_stats(obj):
    """(mean major radius, per-vertex minor radii) in local space."""
    vs = [v.co for v in obj.data.vertices]
    if not vs:
        return 0.0, []
    R = sum(math.hypot(v.x, v.y) for v in vs) / len(vs)
    return R, [math.hypot(math.hypot(v.x, v.y) - R, v.z) for v in vs]


# --------------------------------------------------------------------------- #
# Checks                                                                        #
# --------------------------------------------------------------------------- #

def check_intro(context):
    # the series starts by deleting the default cube
    cube = bpy.data.objects.get("Cube")
    return cube is None or cube.type != 'MESH' or len(cube.data.vertices) != 8


def check_torus(context):
    d = _donut()
    if d is None or len(d.data.vertices) < 100:
        return False
    R, rs = _ring_stats(d)
    return 0.03 <= R <= 0.12 and rs and 0.01 <= sum(rs) / len(rs) <= 0.06


def check_saved(context):
    return bool(bpy.data.filepath) and bpy.data.is_saved


def check_subsurf(context):
    d = _donut()
    if d is None:
        return False
    has_mod = any(m.type == 'SUBSURF' for m in d.modifiers)
    smooth = d.data.polygons and all(p.use_smooth for p in list(d.data.polygons)[:20])
    return has_mod and bool(smooth)


def check_bumps(context):
    d = _donut()
    if d is None:
        return False
    R, rs = _ring_stats(d)
    if not rs:
        return False
    mean = sum(rs) / len(rs)
    var = sum((r - mean) ** 2 for r in rs) / len(rs)
    return math.sqrt(var) > 0.0004          # a perfect torus has zero spread


def check_icing(context):
    d, i = _donut(), _icing()
    if d is None or i is None or not i.data.polygons:
        return False
    ratio = len(i.data.polygons) / max(1, len(d.data.polygons))
    return 0.2 <= ratio <= 0.8


def check_solidify(context):
    i = _icing()
    return i is not None and any(m.type == 'SOLIDIFY' for m in i.modifiers)


def check_drips(context):
    i = _icing()
    if i is None:
        return False
    base_n = T._baseline(context, "drips_verts") or 0
    base_z = T._baseline(context, "drips_minz")
    n = len(i.data.vertices)
    minz = min((v.co.z for v in i.data.vertices), default=0.0)
    if base_z is None:
        return n > base_n and minz < -0.004
    return n > base_n and minz < base_z - 0.004


def _base_color(obj):
    for m in obj.data.materials:
        if m and m.use_nodes:
            b = m.node_tree.nodes.get("Principled BSDF")
            if b:
                return tuple(b.inputs["Base Color"].default_value)
    return None


def check_shading(context):
    d, i = _donut(), _icing()
    if d is None or i is None:
        return False
    cd, ci = _base_color(d), _base_color(i)
    return cd is not None and ci is not None and ci[0] > ci[1] + 0.15


def _gn_group(obj):
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group:
            return m.node_group
    return None


def _has_node(group, idname):
    return any(n.bl_idname == idname for n in group.nodes)


def check_sprinkles(context):
    i = _icing()
    g = _gn_group(i) if i else None
    return g is not None and _has_node(g, 'GeometryNodeDistributePointsOnFaces') and _has_node(g, 'GeometryNodeInstanceOnPoints')


def check_long_sprinkles(context):
    i = _icing()
    g = _gn_group(i) if i else None
    coll = bpy.data.collections.get(SPRINKLES)
    return (g is not None and _has_node(g, 'GeometryNodeCollectionInfo') and _has_node(g, 'FunctionNodeRandomValue')
            and coll is not None and len(coll.objects) >= 2)


def check_render_settings(context):
    sc = context.scene
    return sc.render.engine == 'CYCLES' and bool(sc.cycles.use_denoising)


def check_layout(context):
    sc = context.scene
    return _mesh("Plate") is not None and (_mesh("Table") is not None or _mesh("Backdrop") is not None) and sc.camera is not None


def check_lighting(context):
    lights = [o for o in context.scene.objects if o.type == 'LIGHT']
    return len(lights) >= 2


def _comp_tree(sc):
    """The scene's compositor tree: a node group (Blender 5.x) or scene.node_tree (4.x)."""
    tree = getattr(sc, "compositing_node_group", None)
    if tree is None and hasattr(sc, "node_tree"):
        tree = sc.node_tree
    return tree


def check_compositing(context):
    tree = _comp_tree(context.scene)
    return tree is not None and any(n.bl_idname == 'CompositorNodeGlare' for n in tree.nodes)


def check_animation(context):
    for name in (DONUT, "Camera", "Turntable"):
        o = bpy.data.objects.get(name)
        if o is not None and o.animation_data and o.animation_data.action:
            for fc in _fcurves(o.animation_data.action):
                if len(fc.keyframe_points) >= 2:
                    return True
    return False


def _fcurves(action):
    if hasattr(action, "fcurves") and action.fcurves:
        return action.fcurves
    out = []
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for cb in getattr(strip, "channelbags", []):
                out += list(cb.fcurves)
    return out


def check_output(context):
    r = context.scene.render
    return (r.image_settings.file_format in ('FFMPEG', 'PNG') and bool(r.filepath)
            and context.scene.frame_end > context.scene.frame_start)


def check_finale(context):
    img = bpy.data.images.get("Render Result")
    return (img is not None and img.has_data) or bool(context.scene.get("sysml_tutorial_rendered", False))


# --------------------------------------------------------------------------- #
# Solvers                                                                       #
# --------------------------------------------------------------------------- #

def solve_intro(context):
    cube = bpy.data.objects.get("Cube")
    if cube is not None and cube.type == 'MESH' and len(cube.data.vertices) == 8:
        bpy.data.objects.remove(cube, do_unlink=True)
    T.solve_navigate(context)


def solve_torus(context):
    d = _donut()
    if d is None:
        bpy.ops.mesh.primitive_torus_add(major_radius=MAJOR, minor_radius=MINOR,
                                         major_segments=28, minor_segments=12, location=(0, 0, 0))
        d = context.active_object
        d.name = DONUT
    _activate(d)


def solve_saved(context):
    path = bpy.data.filepath
    if not path or os.sep + "tutorial" + os.sep in path or not os.access(os.path.dirname(path), os.W_OK):
        # keep the shipped starter file pristine: save a copy next to the user's files
        path = os.path.join(os.path.expanduser("~"), "Documents", "donut.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)


def solve_subsurf(context):
    d = _donut() or (solve_torus(context) or _donut())
    if not any(m.type == 'SUBSURF' for m in d.modifiers):
        m = d.modifiers.new("Subdivision", 'SUBSURF')
        m.levels, m.render_levels = 2, 3
    for p in d.data.polygons:
        p.use_smooth = True
    d.data.update()


def solve_bumps(context):
    d = _donut() or (solve_torus(context) or _donut())

    def fn(bm):
        for v in bm.verts:
            n = noise.noise(v.co * 40.0)
            v.co += v.normal * (n * 0.0025)
    _bmesh_edit(d, fn)


def solve_icing(context):
    import bmesh
    d = _donut() or (solve_torus(context) or _donut())
    i = _icing()
    if i is not None:
        return
    bm = bmesh.new()
    bm.from_mesh(d.data)
    bm.faces.ensure_lookup_table()
    top = [f for f in bm.faces if f.calc_center_median().z > 0.0]
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f not in top], context='FACES')
    mesh = bpy.data.meshes.new(ICING)
    bm.to_mesh(mesh)
    bm.free()
    i = bpy.data.objects.new(ICING, mesh)
    context.scene.collection.objects.link(i)
    i.matrix_world = d.matrix_world.copy()
    for p in mesh.polygons:
        p.use_smooth = True
    _activate(i)


def _boundary_verts(bm):
    return [v for v in bm.verts if any(e.is_boundary for e in v.link_edges)]


def _slide_down(v, angle):
    """Rotate a vertex around its torus ring centre so it slides down the surface."""
    R = MAJOR
    rho = math.hypot(v.co.x, v.co.y)
    if rho < 1e-9:
        return
    ux, uy = v.co.x / rho, v.co.y / rho
    a = rho - R          # radial offset from ring centre
    b = v.co.z
    ca, sa = math.cos(angle), math.sin(angle)
    a2, b2 = a * ca - b * sa, a * sa + b * ca
    v.co.x, v.co.y, v.co.z = ux * (R + a2), uy * (R + a2), b2


def solve_solidify(context):
    i = _icing()
    if i is None:
        solve_icing(context)
        i = _icing()
    T._set_baseline(context, "drips_verts", len(i.data.vertices))

    def fn(bm):
        # snapping step of the series: pull the icing rim a little down the donut
        for v in _boundary_verts(bm):
            _slide_down(v, -0.35)
    _bmesh_edit(i, fn)
    if not any(m.type == 'SUBSURF' for m in i.modifiers):
        m = i.modifiers.new("Subdivision", 'SUBSURF')
        m.levels, m.render_levels = 2, 3
    if not any(m.type == 'SOLIDIFY' for m in i.modifiers):
        m = i.modifiers.new("Solidify", 'SOLIDIFY')
        m.thickness, m.offset = 0.0025, 1.0
        # like the series: Solidify before the Subdivision so the rim stays crisp
        with bpy.context.temp_override(object=i):
            bpy.ops.object.modifier_move_to_index(modifier=m.name, index=0)
    T._set_baseline(context, "drips_minz", min(v.co.z for v in i.data.vertices))


def solve_drips(context):
    import bmesh
    i = _icing()
    if i is None:
        solve_solidify(context)
        i = _icing()
    if T._baseline(context, "drips_verts") is None:
        T._set_baseline(context, "drips_verts", len(i.data.vertices))
        T._set_baseline(context, "drips_minz", min(v.co.z for v in i.data.vertices))

    def fn(bm):
        bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=1, use_grid_fill=True)
        bm.verts.ensure_lookup_table()
        rim = _boundary_verts(bm)
        rim.sort(key=lambda v: math.atan2(v.co.y, v.co.x))
        # every 7th rim vertex becomes a drip: slide further down and thicken
        for k, v in enumerate(rim):
            if k % 7 == 0:
                _slide_down(v, -0.9)
                for e in v.link_edges:
                    other = e.other_vert(v)
                    if other in rim:
                        _slide_down(other, -0.45)
        bmesh.ops.smooth_vert(bm, verts=[v for v in bm.verts if v not in rim], factor=0.3)
    _bmesh_edit(i, fn)


def _material(name, rgba, roughness=0.5, subsurface=0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    m.use_nodes = True
    m.diffuse_color = rgba
    b = m.node_tree.nodes.get("Principled BSDF")
    if b:
        b.inputs["Base Color"].default_value = rgba
        b.inputs["Roughness"].default_value = roughness
        for key in ("Subsurface Weight", "Subsurface"):
            if key in b.inputs:
                b.inputs[key].default_value = subsurface
                break
    return m


def solve_shading(context):
    d = _donut() or (solve_torus(context) or _donut())
    i = _icing() or (solve_icing(context) or _icing())
    d.data.materials.clear()
    d.data.materials.append(_material("Donut Base", (0.78, 0.55, 0.32, 1.0), 0.75, 0.05))
    i.data.materials.clear()
    i.data.materials.append(_material("Icing Pink", (0.85, 0.22, 0.48, 1.0), 0.28, 0.3))
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                area.spaces.active.shading.type = 'MATERIAL'


def _sprinkle_collection():
    coll = bpy.data.collections.get(SPRINKLES)
    if coll is None:
        coll = bpy.data.collections.new(SPRINKLES)
        bpy.context.scene.collection.children.link(coll)
    if len(coll.objects) >= 2:
        return coll
    colors = [("Sprinkle Yellow", (0.95, 0.80, 0.15, 1.0)), ("Sprinkle Blue", (0.20, 0.45, 0.95, 1.0)),
              ("Sprinkle White", (0.95, 0.95, 0.92, 1.0)), ("Sprinkle Green", (0.25, 0.75, 0.35, 1.0))]
    for k, (name, rgba) in enumerate(colors):
        if k < 3:
            bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=0.0005, depth=0.0035 if k != 1 else 0.006)
        else:
            bpy.ops.mesh.primitive_uv_sphere_add(segments=12, ring_count=8, radius=0.0008)
        o = bpy.context.active_object
        o.name = name
        o.data.materials.append(_material(name, rgba, 0.3))
        for p in o.data.polygons:
            p.use_smooth = True
        if k < 3:
            # lay the sprinkle flat by baking the rotation into the mesh: Collection
            # Info (Reset Children) ignores object transforms
            from mathutils import Matrix
            o.data.transform(Matrix.Rotation(math.radians(90), 4, 'X'))
            o.data.update()
        for c in o.users_collection:
            c.objects.unlink(o)
        coll.objects.link(o)
        o.location = (0.2 + 0.01 * k, 0.2, 0.0)
    # like the series: keep the sources out of the scene by excluding the
    # collection from the view layer (disabling the objects would also
    # remove them from evaluation and leave Collection Info empty)
    lc = bpy.context.view_layer.layer_collection.children.get(SPRINKLES)
    if lc is not None:
        lc.exclude = True
    return coll


def _sprinkle_group(long_sprinkles):
    """Geometry Nodes group scattering sprinkles over the icing."""
    name = "Sprinkles"
    g = bpy.data.node_groups.get(name)
    if g is None:
        g = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    else:
        g.nodes.clear()
        for item in list(g.interface.items_tree):
            g.interface.remove(item)
    g.is_modifier = True
    g.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    g.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    gin = g.nodes.new('NodeGroupInput'); gin.location = (-800, 0)
    gout = g.nodes.new('NodeGroupOutput'); gout.location = (600, 0)
    dist = g.nodes.new('GeometryNodeDistributePointsOnFaces'); dist.location = (-500, 0)
    dist.distribute_method = 'POISSON'
    dist.inputs["Distance Min"].default_value = 0.004
    dist.inputs["Density Max"].default_value = 30000.0
    dist.inputs["Seed"].default_value = 3
    inst = g.nodes.new('GeometryNodeInstanceOnPoints'); inst.location = (0, 0)
    join = g.nodes.new('GeometryNodeJoinGeometry'); join.location = (350, 0)
    g.links.new(gin.outputs["Geometry"], dist.inputs["Mesh"])
    g.links.new(dist.outputs["Points"], inst.inputs["Points"])
    # rotation: align to the surface normal, then a random spin
    rot_rand = g.nodes.new('FunctionNodeRandomValue'); rot_rand.location = (-250, -250)
    rot_rand.data_type = 'FLOAT_VECTOR'
    rot_rand.inputs["Min"].default_value = (0.0, 0.0, 0.0)
    rot_rand.inputs["Max"].default_value = (0.0, 0.0, 2 * math.pi)
    rotate = g.nodes.new('FunctionNodeRotateRotation') if hasattr(bpy.types, 'FunctionNodeRotateRotation') else None
    if rotate is not None:
        rotate.location = (-100, -150)
        rotate.rotation_space = 'LOCAL'
        g.links.new(dist.outputs["Rotation"], rotate.inputs[0])
        g.links.new(rot_rand.outputs["Value"], rotate.inputs[1])
        g.links.new(rotate.outputs[0], inst.inputs["Rotation"])
    else:
        g.links.new(dist.outputs["Rotation"], inst.inputs["Rotation"])
    if long_sprinkles:
        ci = g.nodes.new('GeometryNodeCollectionInfo'); ci.location = (-250, 250)
        ci.transform_space = 'ORIGINAL'
        ci.inputs["Collection"].default_value = _sprinkle_collection()
        ci.inputs["Separate Children"].default_value = True
        ci.inputs["Reset Children"].default_value = True
        g.links.new(ci.outputs["Instances"] if "Instances" in ci.outputs else ci.outputs[0], inst.inputs["Instance"])
        inst.inputs["Pick Instance"].default_value = True
        idx = g.nodes.new('FunctionNodeRandomValue'); idx.location = (-250, 80)
        idx.data_type = 'INT'
        idx.inputs["Min"].default_value = 0
        idx.inputs["Max"].default_value = 3
        idx.inputs["Seed"].default_value = 11
        g.links.new(idx.outputs["Value"], inst.inputs["Instance Index"])
        scl = g.nodes.new('FunctionNodeRandomValue'); scl.location = (-250, -450)
        scl.data_type = 'FLOAT'
        scl.inputs["Min"].default_value = 0.8
        scl.inputs["Max"].default_value = 1.25
        scl.inputs["Seed"].default_value = 5
        g.links.new(scl.outputs["Value"], inst.inputs["Scale"])
    else:
        cyl = g.nodes.new('GeometryNodeMeshCylinder'); cyl.location = (-250, 250)
        cyl.inputs["Vertices"].default_value = 8
        cyl.inputs["Radius"].default_value = 0.0005
        cyl.inputs["Depth"].default_value = 0.0035
        xf = g.nodes.new('GeometryNodeTransform'); xf.location = (-100, 250)
        xf.inputs["Rotation"].default_value = (math.radians(90), 0.0, 0.0)
        mat = g.nodes.new('GeometryNodeSetMaterial'); mat.location = (50, 250)
        mat.inputs["Material"].default_value = _material("Sprinkle Yellow", (0.95, 0.80, 0.15, 1.0), 0.3)
        g.links.new(cyl.outputs["Mesh"], xf.inputs["Geometry"])
        g.links.new(xf.outputs["Geometry"], mat.inputs["Geometry"])
        g.links.new(mat.outputs["Geometry"], inst.inputs["Instance"])
    g.links.new(gin.outputs["Geometry"], join.inputs["Geometry"])
    g.links.new(inst.outputs["Instances"], join.inputs["Geometry"])
    g.links.new(join.outputs["Geometry"], gout.inputs["Geometry"])
    return g


def _apply_sprinkles(long_sprinkles):
    i = _icing()
    g = _sprinkle_group(long_sprinkles)
    mod = next((m for m in i.modifiers if m.type == 'NODES'), None)
    if mod is None:
        mod = i.modifiers.new("Sprinkles", 'NODES')
    mod.node_group = g


def solve_sprinkles(context):
    if _icing() is None:
        solve_solidify(context)
    _apply_sprinkles(False)


def solve_long_sprinkles(context):
    if _icing() is None:
        solve_solidify(context)
    _sprinkle_collection()
    _apply_sprinkles(True)


def solve_render_settings(context):
    sc = context.scene
    sc.render.engine = 'CYCLES'
    sc.cycles.samples = 256
    sc.cycles.use_denoising = True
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
        for dv in prefs.devices:
            dv.use = True
    except Exception:
        pass
    sc.render.resolution_x, sc.render.resolution_y = 1280, 800


def solve_layout(context):
    sc = context.scene
    d = _donut() or (solve_torus(context) or _donut())
    if _mesh("Plate") is None:
        bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=0.11, depth=0.004, location=(0, 0, -MINOR - 0.002))
        p = context.active_object
        p.name = "Plate"
        for f in p.data.polygons:
            f.use_smooth = True
        p.data.materials.append(_material("Plate", (0.92, 0.92, 0.9, 1.0), 0.15))
        m = p.modifiers.new("Bevel", 'BEVEL'); m.width, m.segments = 0.002, 4
    if _mesh("Table") is None:
        bpy.ops.mesh.primitive_plane_add(size=1.2, location=(0, 0, -MINOR - 0.004))
        t = context.active_object
        t.name = "Table"
        t.data.materials.append(_material("Table Wood", (0.35, 0.22, 0.12, 1.0), 0.45))
    cam = sc.camera
    if cam is None:
        cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        sc.collection.objects.link(cam)
        sc.camera = cam
    if cam.location.length > 1.0:
        # the default camera is framed for a 2 m cube: bring it to the 10 cm donut
        cd = cam.data
        cd.lens = 85
        cd.dof.use_dof = True
        cd.dof.focus_object = d
        cd.dof.aperture_fstop = 5.6
        cam.location = (0.36, -0.44, 0.24)
        cam.rotation_euler = (Vector((0, 0, 0.0)) - cam.location).to_track_quat('-Z', 'Y').to_euler()
    if sc.world is None:
        sc.world = bpy.data.worlds.new("World")
        sc.world.use_nodes = True
    bg = sc.world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.05, 0.05, 0.06, 1.0)
        bg.inputs[1].default_value = 0.6


def solve_lighting(context):
    sc = context.scene
    default = bpy.data.objects.get("Light")
    if default is not None and default.type == 'LIGHT' and default.data.type == 'POINT' and default.location.length > 2.0:
        bpy.data.objects.remove(default, do_unlink=True)     # the startup point light, 7 m away
    if len([o for o in sc.objects if o.type == 'LIGHT']) >= 2:
        return
    for name, loc, energy, size, color in (("Key Light", (0.35, -0.35, 0.45), 12.0, 0.35, (1.0, 0.96, 0.9)),
                                           ("Fill Light", (-0.5, -0.3, 0.25), 4.0, 0.6, (0.9, 0.95, 1.0)),
                                           ("Rim Light", (-0.15, 0.5, 0.35), 8.0, 0.3, (1.0, 1.0, 1.0))):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.energy, ld.size, ld.color = energy, size, color
        o = bpy.data.objects.new(name, ld)
        sc.collection.objects.link(o)
        o.location = loc
        o.rotation_euler = (Vector((0, 0, 0)) - Vector(loc)).to_track_quat('-Z', 'Y').to_euler()


def _set_any(node, prop, socket, value):
    """Set a node option that is a property in 4.x and an input socket in 5.x."""
    try:
        if hasattr(node, prop):
            setattr(node, prop, value)
            return
    except Exception:
        pass
    try:
        if socket in node.inputs:
            node.inputs[socket].default_value = value
    except Exception:
        pass


def solve_compositing(context):
    sc = context.scene
    if hasattr(sc, "use_nodes"):
        sc.use_nodes = True
    nt = _comp_tree(sc)
    if nt is None and hasattr(sc, "compositing_node_group"):
        nt = bpy.data.node_groups.new("Compositing", 'CompositorNodeTree')
        sc.compositing_node_group = nt
    if nt is None:
        return
    if any(n.bl_idname == 'CompositorNodeGlare' for n in nt.nodes):
        return
    nt.nodes.clear()
    rl = nt.nodes.new('CompositorNodeRLayers'); rl.location = (-500, 0)
    glare = nt.nodes.new('CompositorNodeGlare'); glare.location = (-200, 0)
    _set_any(glare, "glare_type", "Type", 'FOG_GLOW')
    _set_any(glare, "threshold", "Threshold", 2.0)
    _set_any(glare, "mix", "Strength", 0.08)
    lens = nt.nodes.new('CompositorNodeLensdist'); lens.location = (100, 0)
    _set_any(lens, "use_projector", "Dispersion", 0.03)
    if hasattr(bpy.types, 'CompositorNodeComposite'):
        out = nt.nodes.new('CompositorNodeComposite')
        out_in = out.inputs["Image"]
    else:
        if not any(getattr(i, "in_out", "") == 'OUTPUT' for i in nt.interface.items_tree):
            nt.interface.new_socket("Image", in_out='OUTPUT', socket_type='NodeSocketColor')
        out = nt.nodes.new('NodeGroupOutput')
        out_in = out.inputs[0]
    out.location = (400, 0)
    nt.links.new(rl.outputs["Image"], glare.inputs["Image"])
    nt.links.new(glare.outputs["Image"], lens.inputs["Image"])
    nt.links.new(lens.outputs["Image"], out_in)


def solve_animation(context):
    sc = context.scene
    d = _donut() or (solve_torus(context) or _donut())
    sc.frame_start, sc.frame_end = 1, 120
    d.rotation_euler = (0, 0, 0)
    d.keyframe_insert("rotation_euler", frame=1)
    d.rotation_euler = (0, 0, math.radians(360))
    d.keyframe_insert("rotation_euler", frame=120)
    i = _icing()
    if i is not None and i.parent is None:
        i.parent = d
        i.matrix_parent_inverse = d.matrix_world.inverted()
    if d.animation_data and d.animation_data.action:
        for fc in _fcurves(d.animation_data.action):
            for kp in fc.keyframe_points:
                kp.interpolation = 'LINEAR'


def solve_output(context):
    r = context.scene.render
    try:
        r.image_settings.file_format = 'FFMPEG'
        r.ffmpeg.format = 'MPEG4'
        r.ffmpeg.codec = 'H264'
    except (TypeError, AttributeError):
        # build without FFmpeg: a PNG image sequence is the other option the series shows
        r.image_settings.file_format = 'PNG'
    r.filepath = "//render/donut_"
    r.fps = 24
    context.scene.frame_end = max(context.scene.frame_end, 120)


def solve_finale(context):
    sc = context.scene
    if sc.render.engine != 'CYCLES':
        solve_render_settings(context)
    sc.cycles.samples = min(sc.cycles.samples, 128)
    bpy.ops.render.render(write_still=False)
    sc["sysml_tutorial_rendered"] = True


STEPS = [
    {"title": "Part 1 · Welcome to Blender",
     "lines": ["The classic beginner project: a donut, made the way the famous series does it.",
               "Orbit: middle-mouse drag · Pan: Shift + middle-mouse · Zoom: wheel · Numpad views",
               "The default cube can go: click it, press X ▸ Delete. Press Next when ready."],
     "keys": "MMB · Shift+MMB · Wheel · X",
     "check": check_intro, "solve": solve_intro},
    {"title": "Part 1 · Add the torus",
     "lines": ["Shift+A ▸ Mesh ▸ Torus. Open the Adjust Last Operation panel (bottom left):",
               "Major Radius 0.05 m, Minor Radius 0.026 m, Major Segments 28, Minor Segments 12 — a real 10 cm donut.",
               "Rename it 'Donut' (F2). Tip: the panel disappears once you do anything else."],
     "keys": "Shift+A · F9 · F2",
     "check": check_torus, "solve": solve_torus},
    {"title": "Part 1 · Save your work",
     "lines": ["Ctrl+S saves the .blend. Blender remembers the last folder; save often (Ctrl+S again)."],
     "keys": "Ctrl+S",
     "check": check_saved, "solve": solve_saved},
    {"title": "Part 2 · Subdivision Surface & Shade Smooth",
     "lines": ["With the donut selected: Ctrl+2 adds a Subdivision Surface modifier (level 2).",
               "Right-click ▸ Shade Smooth removes the faceted look.",
               "Check the wrench tab: Viewport 2, Render 3 is a good pair."],
     "keys": "Ctrl+2 · RMB ▸ Shade Smooth",
     "check": check_subsurf, "solve": solve_subsurf},
    {"title": "Part 2 · Proportional editing",
     "lines": ["Tab into Edit Mode, press O for proportional editing, G to grab a vertex and scroll",
               "to change the falloff radius. Nudge a few vertices in and out so the donut isn't perfect.",
               "Alt+S shrinks/fattens along normals. Tab back out."],
     "keys": "Tab · O · G · Alt+S",
     "check": check_bumps, "solve": solve_bumps},
    {"title": "Part 3 · Model the icing",
     "lines": ["Edit Mode, face select (3). Select the top half of the donut (Alt+click an edge ring, then Ctrl+Numpad+ to grow).",
               "Shift+D duplicates, P ▸ Selection separates it into a new object. Rename it 'Icing'."],
     "keys": "Tab · 3 · Shift+D · P",
     "check": check_icing, "solve": solve_icing},
    {"title": "Part 3 · Solidify and snap the rim",
     "lines": ["Icing: Ctrl+1 for a Subdivision Surface, then Add Modifier ▸ Solidify (Thickness 2.5 mm, Offset 1).",
               "Edit Mode with Snapping (magnet) set to Face, pull the rim vertices a little down the donut",
               "so the icing hugs it. The check looks for the Solidify modifier."],
     "keys": "Ctrl+1 · Solidify · Snap",
     "check": check_solidify, "solve": solve_solidify},
    {"title": "Part 4 · Sculpt the drips",
     "lines": ["Ctrl+1 → apply the Subdivision (or add more geometry with Ctrl+R) so there's enough to sculpt.",
               "Sculpt Mode: Grab (G) pulls a few rim points down into drips, Inflate (I) fattens them,",
               "Smooth (Shift) softens. The check wants more vertices and drips reaching below the middle."],
     "keys": "Sculpt Mode · G · I · Shift",
     "check": check_drips, "solve": solve_drips},
    {"title": "Part 5 · Shading",
     "lines": ["Material tab ▸ New for the donut (a warm bread colour, roughness ~0.75).",
               "Icing: New material, Base Color pink, Roughness ~0.3, Subsurface Weight 0.3 for that waxy look.",
               "Z ▸ Material Preview to see it."],
     "keys": "Material tab · Z",
     "check": check_shading, "solve": solve_shading},
    {"title": "Part 6 · Sprinkles with Geometry Nodes",
     "lines": ["Icing ▸ Add Modifier ▸ Geometry Nodes ▸ New. In the Geometry Node editor:",
               "Distribute Points on Faces (Poisson, Distance Min 2.5 mm, Density Max high) → Instance on Points",
               "with a tiny cylinder as the instance; Join Geometry keeps the icing itself."],
     "keys": "Geometry Nodes editor",
     "check": check_sprinkles, "solve": solve_sprinkles},
    {"title": "Part 7 · Long sprinkles",
     "lines": ["Make a 'Sprinkles' collection with a few sprinkle shapes (cylinders, a sphere) and colours.",
               "Collection Info (Separate Children) → Instance on Points with Pick Instance,",
               "Random Value (Int) for the index, Random Value for rotation and scale."],
     "keys": "Collection Info · Pick Instance · Random Value",
     "check": check_long_sprinkles, "solve": solve_long_sprinkles},
    {"title": "Part 8 · Rendering",
     "lines": ["Render tab: Engine Cycles, Device GPU (Metal), Samples ~256, Denoise on.",
               "Rendered viewport shading (Z) previews it live; F12 renders a frame."],
     "keys": "Render tab · Z · F12",
     "check": check_render_settings, "solve": solve_render_settings},
    {"title": "Part 9 · Layout",
     "lines": ["Give the donut a scene: a Plate (cylinder, bevelled edge) and a Table (plane) under it,",
               "a Camera (Shift+A) with an 85 mm lens and depth of field focused on the donut,",
               "Ctrl+Numpad0 to look through it, N ▸ View ▸ Lock Camera to View to frame it."],
     "keys": "Shift+A · Ctrl+Numpad0 · Lock Camera to View",
     "check": check_layout, "solve": solve_layout},
    {"title": "Part 10 · Lighting",
     "lines": ["Three-point lighting with Area lights: a key (strong, warm), a fill (soft, cool)",
               "and a rim light behind. Size controls softness, Power the brightness.",
               "Dim the world background so the lights do the work."],
     "keys": "Shift+A ▸ Light ▸ Area",
     "check": check_lighting, "solve": solve_lighting},
    {"title": "Part 11 · Compositing",
     "lines": ["Compositing workspace ▸ Use Nodes. Render Layers → Glare (Fog Glow, small mix)",
               "→ Lens Distortion (a touch of Dispersion) → Composite. Subtle is the goal."],
     "keys": "Compositing ▸ Use Nodes",
     "check": check_compositing, "solve": solve_compositing},
    {"title": "Part 12 · Animation",
     "lines": ["Frame range 1–120. On frame 1 press I over Rotation with the donut selected (Z = 0°).",
               "Frame 120: Z = 360°, I again. Parent the icing to the donut (Ctrl+P) so it turns too.",
               "Graph Editor ▸ Interpolation Linear for a steady turntable."],
     "keys": "I · Ctrl+P · Timeline",
     "check": check_animation, "solve": solve_animation},
    {"title": "Part 13 · Render output",
     "lines": ["Output tab: file format FFmpeg Video, container MPEG-4, codec H.264, or a PNG sequence;",
               "set an output path and 24 fps. Ctrl+F12 renders the animation (this takes a while)."],
     "keys": "Output tab · Ctrl+F12",
     "check": check_output, "solve": solve_output},
    {"title": "Part 14 · Finale — render your donut",
     "lines": ["F12 renders the still through the compositor. Image ▸ Save As keeps it.",
               "That's the whole donut: modelling, sculpting, shading, geometry nodes, lighting, compositing, animation.",
               "Next: tweak the sprinkle density, the lights, or try the Town tutorial."],
     "keys": "F12",
     "check": check_finale, "solve": solve_finale},
]

T.register_tutorial("donut", "Donut Tutorial", "Make the classic donut",
                    "The beginner donut series: torus, icing, sculpted drips, shading, geometry-nodes sprinkles, "
                    "rendering, layout, lighting, compositing, animation.", STEPS)

classes = ()
