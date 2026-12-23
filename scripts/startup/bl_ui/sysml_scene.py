# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Build Blender objects from a SysML scene file (``scene.json``).

The scene file is what sml-generator's Model Atlas writes with *Export Scene*
(format ``atlas-scene``, version 1): the ``Shapes`` and ``Animations``
statements of sysml-library's ``scene.library`` about the parts of a model,
already resolved per instance. This module reads the file only — it runs no
compiler — so the 3D data stays out of the model and out of the node graph.

For every instance of a scene it makes one object:

* its geometry is the ``mesh`` file (OBJ, FBX, glTF/GLB, USD, STL, PLY, .blend),
  else the ``primitive``, else an empty;
* its transform is the ``placement`` (metres, degrees, XYZ Euler), relative to
  the instance above it, which is its parent;
* its material is the ``appearance``;
* a ``rig`` brings a copy of its armature for the object. When that armature
  deforms the ``mesh`` objects of the same file (a skinned character), the
  object is their skin: the mesh keeps its vertex groups and shape keys, the
  armature goes under the object with the mesh's axis and unit correction and
  in its rest pose, and an Armature modifier deforms the mesh with it. The
  object keeps its placement and is on no bone, so nothing moves it twice;
  each instance has its own mesh and shape keys, so that two play different
  clips. Otherwise the ``rootBone`` carries the object, or the armature goes
  under it. A ``bone`` parents the object to a bone of the nearest armature
  above it;
* each ``clip`` is an NLA track (muted until something plays it), playing the
  slot of the take the file used for the armature. On a skin, the take also
  gets a track of the same name on the shape keys, with the take's slot for
  them, switched on and off with the rig's. A clip of an instance with no rig
  moves the object itself, so its placement is kept in the parent inverse and
  the clip plays from there.

A ``sequence`` sets the frame range, makes a camera per shot (bound to a
timeline marker) and unmutes a strip per cue. The ``plays`` of the definitions
(state -> clip) are stored on the collection; `play` switches the clips of a
state on, for every instance that has the state or for the one at a path,
which is the hook a simulation drives.

Building again replaces the objects of the same scene: the file is the source
of truth. Nothing here raises for a missing asset — the object gets a stand-in
and the build's report names the file.
"""

import json
import math
import os

import bpy

FORMAT = "atlas-scene"
VERSION = 1

# Custom properties on the objects and the collection of a built scene.
SCENE_KEY = "sysml_scene"
PATH_KEY = "sysml_path"
ELEMENT_KEY = "sysml_element"
TYPE_KEY = "sysml_type"
PLAYS_KEY = "sysml_plays"
ROLE_KEY = "sysml_role"
# Where `load` keeps the folder of the scene file in the document.
BASE_KEY = "_base"

# The defaults of scene.library (Shapes.sysml, Animations.sysml): the scene
# file leaves out a field the statement does not set.
MESH_DEFAULTS = {"unitScale": 1.0, "upAxis": "zPlus", "forwardAxis": "yMinus"}
PRIMITIVE_DEFAULTS = {"sizeX": 1.0, "sizeY": 1.0, "sizeZ": 1.0, "radius": 0.5, "minorRadius": 0.1}
PLACEMENT_DEFAULTS = {"x": 0.0, "y": 0.0, "z": 0.0, "rotX": 0.0, "rotY": 0.0, "rotZ": 0.0, "size": 1.0}
APPEARANCE_DEFAULTS = {"red": 0.8, "green": 0.8, "blue": 0.8, "opacity": 1.0,
                       "metallic": 0.0, "roughness": 0.5, "shown": True}
CLIP_DEFAULTS = {"repeatMode": "once", "speed": 1.0}
SHOT_DEFAULTS = {"startSeconds": 0.0, "eyeX": 0.0, "eyeY": 0.0, "eyeZ": 0.0,
                 "focalLengthMm": 50.0, "follows": False}
CUE_DEFAULTS = {"startSeconds": 0.0, "speed": 1.0, "blendSeconds": 0.0}

_AXES = {"xPlus": 'X', "xMinus": '-X', "yPlus": 'Y', "yMinus": '-Y', "zPlus": 'Z', "zMinus": '-Z'}


class SceneError(Exception):
    """The file is not a scene file this module reads."""


class Report:
    """What a build made, and what it could not."""

    def __init__(self):
        self.objects = 0
        self.cameras = 0
        self.clips = 0
        self.warnings = []

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)

    def summary(self):
        text = f"{self.objects} objects, {self.clips} clips, {self.cameras} cameras"
        if self.warnings:
            text += f", {len(self.warnings)} warnings"
        return text


def load(path):
    """The scene document at `path`. Raises `SceneError` when it is not one."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise SceneError(f"{path}: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise SceneError(f"{path}: not an {FORMAT} file")
    if doc.get("version") != VERSION:
        raise SceneError(f"{path}: version {doc.get('version')}, this Blender reads version {VERSION}")
    # A relative path of a statement is from the folder of the scene file.
    doc[BASE_KEY] = os.path.dirname(os.path.abspath(path))
    return doc


def _get(statement, defaults, key):
    value = statement.get(key, defaults.get(key))
    return defaults.get(key) if value is None else value


# ---------------------------------------------------------------------------
# Assets: one import per file and build.


class _Assets:
    """The data-blocks each asset file brought, imported once per build."""

    def __init__(self, report, base=""):
        self.report = report
        self.base = base
        self.files = {}
        self.meshes = {}
        # The skinned meshes: each instance gets a copy of one of these.
        self.skins = {}

    def bring(self, statement):
        """Import the statement's file. Returns the new objects and actions,
        or None when the file is missing or its format is not read."""
        path = statement.get("path") or statement.get("file") or ""
        if path and not os.path.isabs(path):
            path = os.path.normpath(os.path.join(self.base, path))
        if path in self.files:
            return self.files[path]
        result = None
        if not os.path.isfile(path):
            self.report.warn(f"{statement.get('statement', '?')}: the file {path} is not there")
        else:
            result = self._import(path, statement.get("format") or os.path.splitext(path)[1].lstrip("."))
        self.files[path] = result
        return result

    def _import(self, path, fmt):
        before_objects = set(bpy.data.objects)
        before_actions = set(bpy.data.actions)
        fmt = str(fmt).lower()
        try:
            if fmt == "obj":
                # The axes are corrected here from the statement, not by the importer.
                bpy.ops.wm.obj_import(filepath=path, forward_axis='NEGATIVE_Y', up_axis='Z')
            elif fmt == "stl":
                bpy.ops.wm.stl_import(filepath=path, forward_axis='NEGATIVE_Y', up_axis='Z')
            elif fmt == "ply":
                bpy.ops.wm.ply_import(filepath=path, forward_axis='NEGATIVE_Y', up_axis='Z')
            elif fmt in {"gltf", "glb"}:
                try:
                    # A bone shape is a mesh of the importer, not of the file.
                    bpy.ops.import_scene.gltf(filepath=path, disable_bone_shape=True)
                except TypeError:
                    bpy.ops.import_scene.gltf(filepath=path)
            elif fmt == "fbx":
                # The built-in importer first; the add-on where a build has no io_fbx.
                if bpy.app.build_options.io_fbx:
                    bpy.ops.wm.fbx_import(filepath=path)
                else:
                    bpy.ops.import_scene.fbx(filepath=path)
            elif fmt in {"usd", "usda", "usdc", "usdz"}:
                bpy.ops.wm.usd_import(filepath=path)
            elif fmt == "abc":
                bpy.ops.wm.alembic_import(filepath=path)
            elif fmt == "bvh":
                bpy.ops.import_anim.bvh(filepath=path)
            elif fmt == "blend":
                with bpy.data.libraries.load(path, link=False) as (src, dst):
                    dst.objects = list(src.objects)
                    dst.actions = list(src.actions)
            else:
                self.report.warn(f"{path}: the format {fmt} is not read")
                return None
        except (RuntimeError, AttributeError, OSError) as e:
            self.report.warn(f"{path}: not imported: {e}")
            return None
        objects = [o for o in bpy.data.objects if o not in before_objects]
        # The imported objects are sources only: the build copies what it needs.
        for obj in objects:
            for collection in list(obj.users_collection):
                collection.objects.unlink(obj)
        return {
            "objects": objects,
            "actions": [a for a in bpy.data.actions if a not in before_actions],
        }

    @staticmethod
    def _key(statement):
        return (statement.get("path"), statement.get("object"),
                _get(statement, MESH_DEFAULTS, "unitScale"),
                _get(statement, MESH_DEFAULTS, "upAxis"),
                _get(statement, MESH_DEFAULTS, "forwardAxis"))

    def _sources(self, statement):
        """The mesh objects of the statement's file it names (all of them
        when it names none), or None when the file is not there."""
        brought = self.bring(statement)
        if brought is None:
            return None
        sources = [o for o in brought["objects"] if o.type == 'MESH']
        wanted = statement.get("object")
        if wanted:
            heads = [o for o in brought["objects"] if o.name == wanted or o.name.split(".")[0] == wanted]
            below = {c for o in heads for c in o.children_recursive}
            named = [o for o in sources if o in heads or o in below]
            if not named:
                self.report.warn(
                    f"{statement.get('statement', '?')}: {statement.get('file')} has no object {wanted}")
            sources = named
        elif not sources:
            self.report.warn(f"{statement.get('statement', '?')}: {statement.get('file')} has no mesh")
        return sources

    def mesh(self, statement):
        """The mesh data of a `Mesh` statement, in metres with Z up and -Y
        forward, or None. One data-block per file, object and correction."""
        key = self._key(statement)
        if key in self.meshes:
            return self.meshes[key]
        data = None
        sources = self._sources(statement)
        if sources:
            data = self._joined(sources)
            data.transform(_correction(statement))
            data.update()
        self.meshes[key] = data
        return data

    def skin(self, statement, armature):
        """A new mesh data-block of a `Mesh` statement whose objects the
        `armature` of the file deforms, with their vertex groups and shape
        keys, in the frame `mesh` gives; the slots of the file's actions that
        animate its shape keys (action name -> slot identifier); and the
        Armature modifier of the file, whose settings the skin takes.
        One data-block per call: each instance animates its own shape keys.
        None when no object of the statement is deformed by `armature`."""
        key = self._key(statement) + (armature.name,)
        if key not in self.skins:
            self.skins[key] = None
            sources = self._sources(statement) or []
            skinned = [o for o in sources if _deformed_by(o, armature)]
            if skinned:
                base = self._skinned(statement, sources)
                base.transform(_correction(statement), shape_keys=True)
                base.update()
                slots = {}
                for obj in sources:
                    shape_keys = obj.data.shape_keys
                    if shape_keys is not None and shape_keys.animation_data is not None:
                        slots = _used_slots(shape_keys.animation_data)
                        break
                if base.shape_keys is not None:
                    # The takes the file left on its shape keys play through the clips only.
                    base.shape_keys.animation_data_clear()
                modifier = next((m for o in skinned for m in o.modifiers
                                 if m.type == 'ARMATURE' and m.object == armature), None)
                self.skins[key] = (base, slots, modifier)
        if self.skins[key] is None:
            return None
        base, slots, modifier = self.skins[key]
        return base.copy(), slots, modifier

    def _skinned(self, statement, sources):
        """One mesh of the sources in the frame of their file, which keeps
        what deforms it: vertex groups (by name) and shape keys."""
        parts = []
        for obj in sources:
            part = obj.data.copy()
            part.transform(obj.matrix_world, shape_keys=True)
            if part.shape_keys is not None:
                part.shape_keys.animation_data_clear()
            parts.append(part)
        if len(parts) == 1:
            return parts[0]
        # Several objects: the join merges their vertex groups and shape keys by name.
        scene = bpy.context.scene
        objects = []
        for part in parts:
            obj = bpy.data.objects.new(part.name, part)
            scene.collection.objects.link(obj)
            objects.append(obj)
        try:
            with bpy.context.temp_override(active_object=objects[0], object=objects[0],
                                           selected_objects=objects, selected_editable_objects=objects):
                bpy.ops.object.join()
        except RuntimeError as e:
            self.report.warn(f"{statement.get('statement', '?')}: only {sources[0].name} of "
                             f"{statement.get('file')} is the skin, the others could not be joined: {e}")
        data = objects[0].data
        for obj in objects:
            try:
                bpy.data.objects.remove(obj)
            except ReferenceError:
                # Joined into the first: the join removed it.
                pass
        for part in parts[1:]:
            if part.users == 0:
                bpy.data.meshes.remove(part)
        return data

    @staticmethod
    def _joined(sources):
        """One mesh of the sources, each in the frame of its file."""
        import bmesh
        out = bmesh.new()
        materials = []
        for obj in sources:
            part = obj.data.copy()
            part.transform(obj.matrix_world)
            offset = len(materials)
            materials.extend(obj.data.materials)
            first = len(out.faces)
            out.from_mesh(part)
            out.faces.ensure_lookup_table()
            for face in out.faces[first:]:
                face.material_index += offset
            bpy.data.meshes.remove(part)
        data = bpy.data.meshes.new(sources[0].data.name)
        out.to_mesh(data)
        out.free()
        for material in materials:
            data.materials.append(material)
        return data

    def discard(self):
        """Remove the imported source objects the build did not keep."""
        for brought in self.files.values():
            for obj in (brought or {}).get("objects", []):
                try:
                    if not obj.users_collection:
                        bpy.data.objects.remove(obj)
                except ReferenceError:
                    pass
        for skin in self.skins.values():
            if skin is not None and skin[0].users == 0:
                bpy.data.meshes.remove(skin[0])


def _same_name(name, wanted):
    """`name` is `wanted`, or `wanted` with the number Blender adds to a name taken."""
    head, dot, tail = name.rpartition(".")
    return name == wanted or (bool(dot) and head == wanted and tail.isdigit())


def _deformed_by(obj, armature):
    """The mesh object `obj` of a file is skinned to `armature` of the same file."""
    if obj.parent == armature and obj.parent_type == 'ARMATURE':
        return True
    return any(m.type == 'ARMATURE' and m.object == armature for m in obj.modifiers)


def _used_slots(animation_data):
    """Action name -> identifier of the slot `animation_data` plays it with,
    from its action and its NLA strips: the slots a file's importer chose."""
    slots = {}
    for track in animation_data.nla_tracks:
        for strip in track.strips:
            if strip.action is not None and getattr(strip, "action_slot", None) is not None:
                slots.setdefault(strip.action.name, strip.action_slot.identifier)
    action = animation_data.action
    if action is not None and getattr(animation_data, "action_slot", None) is not None:
        slots.setdefault(action.name, animation_data.action_slot.identifier)
    return slots


def _slot(action, id_type, used):
    """The slot of `action` for an ID of `id_type` ('OBJECT', 'KEY'): the
    one the file used (`used`, from `_used_slots`), else the only one of the type."""
    slots = [s for s in getattr(action, "slots", []) if s.target_id_type == id_type]
    found = next((s for s in slots if s.identifier == used.get(action.name)), None)
    if found is None and len(slots) == 1:
        found = slots[0]
    return found


def _correction(statement):
    """The matrix from the file's axes and unit to metres, Z up, -Y forward."""
    from bpy_extras.io_utils import axis_conversion
    from mathutils import Matrix
    up = _AXES.get(_get(statement, MESH_DEFAULTS, "upAxis"), 'Z')
    forward = _AXES.get(_get(statement, MESH_DEFAULTS, "forwardAxis"), '-Y')
    try:
        axes = axis_conversion(from_forward=forward, from_up=up, to_forward='-Y', to_up='Z').to_4x4()
    except Exception:
        # The same axis for up and forward: the file's axes are left as they are.
        axes = Matrix.Identity(4)
    return Matrix.Scale(float(_get(statement, MESH_DEFAULTS, "unitScale")), 4) @ axes


# ---------------------------------------------------------------------------
# Geometry, transform, material.


def _primitive(statement, name):
    """Mesh data for a `Primitive` statement: sizes in metres, centred."""
    import bmesh
    from mathutils import Matrix
    get = lambda key: float(_get(statement, PRIMITIVE_DEFAULTS, key))
    kind = statement.get("kind", "box")
    bm = bmesh.new()
    if kind == "sphere":
        bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=get("radius"))
    elif kind == "cylinder":
        bmesh.ops.create_cone(bm, cap_ends=True, segments=32, radius1=get("radius"),
                              radius2=get("radius"), depth=get("sizeZ"))
    elif kind == "cone":
        bmesh.ops.create_cone(bm, cap_ends=True, segments=32, radius1=get("radius"),
                              radius2=0.0, depth=get("sizeZ"))
    elif kind == "torus":
        _torus(bm, get("radius"), get("minorRadius"))
    elif kind == "plane":
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5)
        bmesh.ops.transform(bm, verts=bm.verts, matrix=Matrix.Diagonal((get("sizeX"), get("sizeY"), 1.0, 1.0)))
    else:
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.transform(
            bm, verts=bm.verts, matrix=Matrix.Diagonal((get("sizeX"), get("sizeY"), get("sizeZ"), 1.0)))
    data = bpy.data.meshes.new(name)
    bm.to_mesh(data)
    bm.free()
    return data


def _torus(bm, major, minor, major_segments=32, minor_segments=12):
    rings = []
    for i in range(major_segments):
        a = 2.0 * math.pi * i / major_segments
        ring = []
        for j in range(minor_segments):
            b = 2.0 * math.pi * j / minor_segments
            r = major + minor * math.cos(b)
            ring.append(bm.verts.new((r * math.cos(a), r * math.sin(a), minor * math.sin(b))))
        rings.append(ring)
    for i in range(major_segments):
        for j in range(minor_segments):
            i2, j2 = (i + 1) % major_segments, (j + 1) % minor_segments
            bm.faces.new((rings[i][j], rings[i2][j], rings[i2][j2], rings[i][j2]))


def _place(obj, placement):
    """The transform of a `Placement`: metres and degrees, as scene.library says."""
    length = 1.0 / (bpy.context.scene.unit_settings.scale_length or 1.0)
    get = lambda key: float(_get(placement or {}, PLACEMENT_DEFAULTS, key))
    obj.location = (get("x") * length, get("y") * length, get("z") * length)
    obj.rotation_mode = 'XYZ'
    obj.rotation_euler = (math.radians(get("rotX")), math.radians(get("rotY")), math.radians(get("rotZ")))
    obj.scale = (get("size"),) * 3


def _material(appearance, materials):
    """The material of an `Appearance`: the named one when the file has it,
    else a Principled BSDF of the statement's values. One per statement."""
    name = appearance.get("material")
    if name and name in bpy.data.materials:
        return bpy.data.materials[name]
    get = lambda key: _get(appearance, APPEARANCE_DEFAULTS, key)
    key = (name, get("red"), get("green"), get("blue"), get("opacity"), get("metallic"), get("roughness"))
    if key in materials:
        return materials[key]
    material = bpy.data.materials.new(name or f"SysML {appearance.get('statement', 'appearance')}")
    color = (float(get("red")), float(get("green")), float(get("blue")), float(get("opacity")))
    material.diffuse_color = color
    material.metallic = float(get("metallic"))
    material.roughness = float(get("roughness"))
    material.use_nodes = True
    shader = next((n for n in material.node_tree.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    if shader is not None:
        shader.inputs["Base Color"].default_value = color
        shader.inputs["Metallic"].default_value = float(get("metallic"))
        shader.inputs["Roughness"].default_value = float(get("roughness"))
        shader.inputs["Alpha"].default_value = float(get("opacity"))
    materials[key] = material
    return material


# ---------------------------------------------------------------------------
# The build.


def scene_collection(scene_id):
    """The collection of the built scene `scene_id`, or None."""
    for collection in bpy.data.collections:
        if collection.get(SCENE_KEY) == scene_id:
            return collection
    return None


def scene_objects(scene_id):
    """Instance path -> object, for the built scene `scene_id`."""
    return {o[PATH_KEY]: o for o in bpy.data.objects
            if o.get(SCENE_KEY) == scene_id and o.get(ROLE_KEY) == "instance"}


def clear(scene_id):
    """Remove what a build of `scene_id` made. Returns the object count."""
    count = 0
    for obj in [o for o in bpy.data.objects if o.get(SCENE_KEY) == scene_id]:
        bpy.data.objects.remove(obj)
        count += 1
    collection = scene_collection(scene_id)
    if collection is not None:
        for marker in [m for m in bpy.context.scene.timeline_markers if m.name.startswith(_marker_prefix(scene_id))]:
            bpy.context.scene.timeline_markers.remove(marker)
        bpy.data.collections.remove(collection)
    return count


def _marker_prefix(scene_id):
    return scene_id.rsplit("::", 1)[-1] + "."


class _Build:
    def __init__(self, doc, scene, report):
        self.doc = doc
        self.scene = scene
        self.id = scene["id"]
        self.report = report
        self.assets = _Assets(report, doc.get(BASE_KEY, ""))
        self.materials = {}
        self.objects = {}
        self.armatures = {}
        self.animated = {}
        # Instance path -> world matrix, as the placements give it.
        self.worlds = {}
        # Instance path -> world matrix of its rig at rest.
        self.rig_worlds = {}
        # Instance path -> the slots the file used for its rig's takes (action name -> identifier).
        self.slots = {}
        # Instance path -> (shape keys of its skinned mesh, the slots the file used for them).
        self.shape_keys = {}
        self.collection = None

    def tag(self, obj, role, path=""):
        obj[SCENE_KEY] = self.id
        obj[ROLE_KEY] = role
        obj[PATH_KEY] = path
        self.collection.objects.link(obj)
        return obj

    def run(self):
        clear(self.id)
        self.collection = bpy.data.collections.new(f"SysML {self.scene.get('name') or self.id}")
        self.collection[SCENE_KEY] = self.id
        bpy.context.scene.collection.children.link(self.collection)
        for root in self.scene.get("roots", []):
            self.instance(root, None)
        self.collection[PLAYS_KEY] = json.dumps(self.plays())
        for sequence in self.scene.get("sequences", []):
            self.sequence(sequence)
        self.assets.discard()
        bpy.context.view_layer.update()

    def instance(self, inst, parent):
        path = inst["path"]
        data = None
        skin = None
        if inst.get("mesh") and inst.get("rig"):
            # The rig's armature deforms the mesh of the same file: the instance is skinned.
            source = self.rig_source(inst["rig"])
            if source is not None:
                skin = self.assets.skin(inst["mesh"], source)
            if skin is not None:
                data = skin[0]
        if inst.get("mesh") and skin is None:
            data = self.assets.mesh(inst["mesh"])
        if data is None and inst.get("primitive"):
            data = _primitive(inst["primitive"], inst["name"])
        obj = bpy.data.objects.new(path, data)
        if data is None:
            obj.empty_display_type = 'ARROWS' if not inst.get("mesh") else 'CUBE'
            obj.empty_display_size = 0.25
        self.tag(obj, "instance", path)
        obj[ELEMENT_KEY] = inst.get("element", "")
        obj[TYPE_KEY] = inst.get("type", "")
        _bind_node(obj, inst)
        obj.parent = parent
        _place(obj, inst.get("placement"))
        appearance = inst.get("appearance")
        if appearance:
            if data is not None:
                # An object-level slot: instances of one mesh may differ.
                if not data.materials:
                    data.materials.append(None)
                obj.material_slots[0].link = 'OBJECT'
                obj.material_slots[0].material = _material(appearance, self.materials)
            if not _get(appearance, APPEARANCE_DEFAULTS, "shown"):
                obj.hide_viewport = True
                obj.hide_render = True
        above = self.worlds[path.rpartition(".")[0]] if parent is not None else obj.matrix_basis.inverted() @ obj.matrix_basis
        self.worlds[path] = above @ obj.matrix_basis
        self.objects[path] = obj
        self.report.objects += 1
        if inst.get("rig"):
            self.rig(inst, obj, skin)
        if inst.get("bone"):
            self.bone(inst, obj)
        for clip in inst.get("clips", []):
            self.clip(path, clip)
        for child in inst.get("children", []):
            self.instance(child, obj)

    def rig_source(self, rig):
        """The armature a `Rig` statement names in its file, or None."""
        if not rig.get("file"):
            return None
        brought = self.assets.bring(rig)
        if brought is None:
            return None
        armatures = [o for o in brought["objects"] if o.type == 'ARMATURE']
        wanted = rig.get("armature")
        # A second file with an armature of the same name brings it with a number.
        source = next((o for o in armatures if not wanted or _same_name(o.name, wanted)), None)
        if source is None:
            self.report.warn(f"{rig.get('statement', '?')}: {rig.get('file')} has no armature {wanted or ''}".rstrip())
        return source

    def rig(self, inst, obj, skin=None):
        """The armature of the instance. With `skin` (from `_Assets.skin`)
        the object is its skin: the armature goes under the object, in the
        frame of the mesh, and deforms it through an Armature modifier."""
        rig = inst["rig"]
        source = self.rig_source(rig)
        if source is None:
            return
        armature = source.copy()
        armature.name = f"{inst['path']}.rig"
        # The take the file left active would play over every clip.
        if armature.animation_data is not None:
            armature.animation_data.action = None
        self.tag(armature, "rig", inst["path"])
        path = inst["path"]
        self.slots[path] = _used_slots(source.animation_data) if source.animation_data else {}
        root = rig.get("rootBone")
        if skin is not None:
            self.skinned(inst, obj, armature, source, skin)
        elif root and root in armature.data.bones and not inst.get("bone"):
            # The root bone carries the instance: its mesh and its parts move with the rig.
            from mathutils import Matrix
            rest = armature.matrix_basis.copy()
            armature.parent = obj.parent
            armature.matrix_basis = obj.matrix_basis @ rest
            self.rig_worlds[path] = self.worlds[path] @ rest
            bone = armature.data.bones[root]
            tail = self.rig_worlds[path] @ bone.matrix_local @ Matrix.Translation((0.0, bone.length, 0.0))
            obj.parent = armature
            obj.parent_type = 'BONE'
            obj.parent_bone = root
            obj.matrix_parent_inverse = tail.inverted() @ self.worlds[path]
            obj.matrix_basis = Matrix.Identity(4)
        else:
            if root and root not in armature.data.bones:
                self.report.warn(f"{rig.get('statement', '?')}: the rig has no bone {root}")
            armature.parent = obj
            self.rig_worlds[path] = self.worlds[path] @ armature.matrix_basis
        self.armatures[path] = armature

    def skinned(self, inst, obj, armature, source, skin):
        """Skin the object to its armature. The mesh is in the frame of the
        file corrected (`_correction`); the armature goes under the object
        with the same correction, so that the two stay as the file has them.
        The object keeps its placement and its parent: it is moved by the
        armature only through the modifier, never by a bone as well, and
        what moves the object takes its skeleton with it. A root bone that
        moves deforms the skin through its weights."""
        path = inst["path"]
        rest = source.matrix_world.copy()
        armature.parent = obj
        armature.matrix_parent_inverse.identity()
        armature.matrix_basis = _correction(inst["mesh"]) @ rest
        self.rig_worlds[path] = self.worlds[path] @ armature.matrix_basis
        # The pose the file was left in is not the rest of the instance.
        for bone in armature.pose.bones:
            bone.location = (0.0, 0.0, 0.0)
            bone.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
            bone.rotation_euler = (0.0, 0.0, 0.0)
            bone.rotation_axis_angle = (0.0, 0.0, 1.0, 0.0)
            bone.scale = (1.0, 1.0, 1.0)
        _data, key_slots, template = skin
        modifier = obj.modifiers.new("Armature", 'ARMATURE')
        modifier.object = armature
        if template is not None:
            for name in ("use_vertex_groups", "use_bone_envelopes", "use_deform_preserve_volume",
                         "use_multi_modifier"):
                setattr(modifier, name, getattr(template, name))
        shape_keys = obj.data.shape_keys
        if shape_keys is not None:
            self.shape_keys[path] = (shape_keys, key_slots)

    def armature_above(self, path):
        while path:
            if path in self.armatures:
                return self.armatures[path]
            path = path.rpartition(".")[0]
        return None

    def bone(self, inst, obj):
        name = inst["bone"].get("name", "")
        armature = self.armature_above(inst["path"].rpartition(".")[0])
        if armature is None:
            self.report.warn(f"{inst['path']}: the bone {name} has no rig above it")
        elif name not in armature.data.bones:
            self.report.warn(f"{inst['path']}: the rig {armature.name} has no bone {name}")
        else:
            from mathutils import Matrix
            # The matrices are worked out here: the new objects are not evaluated yet.
            bone = armature.data.bones[name]
            rig_world = self.rig_worlds[armature[PATH_KEY]]
            tail = rig_world @ bone.matrix_local @ Matrix.Translation((0.0, bone.length, 0.0))
            above = self.worlds[inst["path"].rpartition(".")[0]]
            obj.parent = armature
            obj.parent_type = 'BONE'
            obj.parent_bone = name
            # The placement stays what the statement says, now carried by the bone.
            obj.matrix_parent_inverse = tail.inverted() @ above

    def target(self, path):
        """What a clip of the instance `path` animates: its rig, else the object."""
        return self.armatures.get(path) or self.objects[path]

    def action(self, clip):
        """The action of a `Clip`: its `take` of its file, else the file's first."""
        take = clip.get("take")
        brought = self.assets.bring(clip) if clip.get("file") else None
        actions = (brought or {}).get("actions", [])
        if take:
            found = next((a for a in actions if _same_name(a.name, take) or a.name.split("|")[-1] == take), None)
            return found or bpy.data.actions.get(take)
        return actions[0] if actions else None

    def clip(self, path, clip):
        name = clip.get("statement", "clip")
        action = self.action(clip)
        if action is None:
            self.report.warn(f"{name}: no action {clip.get('take') or ''} for {path}".replace("  ", " "))
            return
        target = self.target(path)
        if target.animation_data is None:
            target.animation_data_create()
            if target == self.objects[path]:
                self.free_transform(path, target)
        if target.type != 'ARMATURE':
            self.rotation_mode(target, action)
        used = self.slots.get(path, {}) if target != self.objects[path] else {}
        tracks = [self.track(target.animation_data, name, action, clip, 'OBJECT', used)]
        if path in self.shape_keys:
            # The same take shapes the skin: a track of its shape keys, switched with the rig's.
            shape_keys, used = self.shape_keys[path]
            slot = _slot(action, 'KEY', used)
            if slot is not None:
                if shape_keys.animation_data is None:
                    shape_keys.animation_data_create()
                tracks.append(self.track(shape_keys.animation_data, name, action, clip, 'KEY', used, slot))
        self.animated.setdefault(path, {})[name] = (tracks, clip)
        self.report.clips += 1

    def track(self, animation_data, name, action, clip, id_type, used, slot=None):
        """A muted NLA track `name` of `animation_data` with one strip of the clip."""
        track = animation_data.nla_tracks.new()
        track.name = name
        first, last = action.frame_range
        start = float(clip.get("firstFrame", first))
        end = float(clip.get("lastFrame", last))
        strip = track.strips.new(name, int(bpy.context.scene.frame_start), action)
        if slot is None and getattr(strip, "action_slot", False) is None:
            # A take with a slot per animated data-block (glTF: the armature and each
            # mesh's shape keys) gets none of them by itself: the one the file used.
            slot = _slot(action, id_type, used)
        if slot is not None:
            strip.action_slot = slot
        strip.action_frame_start = start
        strip.action_frame_end = max(end, start + 1.0)
        self.shape(strip, clip, float(_get(clip, CLIP_DEFAULTS, "speed")))
        track.mute = True
        return track

    @staticmethod
    def rotation_mode(obj, action):
        """The object turns the way the take is keyed: a glTF take has
        quaternion curves, which an Euler object does not read."""
        paths = _curve_paths(action)
        if "rotation_quaternion" in paths and "rotation_euler" not in paths and obj.rotation_mode != 'QUATERNION':
            turn = obj.rotation_euler.to_quaternion()
            obj.rotation_mode = 'QUATERNION'
            obj.rotation_quaternion = turn

    def free_transform(self, path, obj):
        """A clip moves the object itself: the placement goes into the parent
        inverse, so that the clip plays from the placement and not over it."""
        from mathutils import Matrix
        if obj.parent is None:
            if obj.matrix_basis != Matrix.Identity(4):
                self.report.warn(f"{path}: a clip moves a root that has a placement; the clip wins")
            return
        obj.matrix_parent_inverse = obj.matrix_parent_inverse @ obj.matrix_basis
        obj.matrix_basis = Matrix.Identity(4)

    def shape(self, strip, clip, speed, span=None):
        """Speed and repeat of a strip; a cycle fills `span` frames when given."""
        mode = _get(clip, CLIP_DEFAULTS, "repeatMode")
        strip.scale = 1.0 / speed if speed > 0.0 else 1.0
        strip.extrapolation = 'HOLD_FORWARD' if mode == "hold" else 'NOTHING'
        length = (strip.action_frame_end - strip.action_frame_start) * strip.scale
        if mode in {"cycle", "pingPong"}:
            whole = span if span else float(bpy.context.scene.frame_end - bpy.context.scene.frame_start)
            strip.repeat = max(1.0, whole / max(length, 1.0))
        if mode == "pingPong":
            self.report.warn(f"{clip.get('statement', 'clip')}: pingPong plays as a cycle")

    def plays(self):
        """State id -> [(instance path, clip)], from the definitions' `plays`."""
        by_type = {}
        for definition in self.doc.get("definitions", []):
            for play in definition.get("plays", []):
                by_type.setdefault(definition["id"], []).append(play)
        out = {}
        for path, obj in self.objects.items():
            for play in by_type.get(obj.get(TYPE_KEY, ""), []):
                clip = play.get("clip", "")
                # The clip may be of a part below: the nearest instance that has it plays.
                owner = next((p for p in sorted(self.animated) if (p == path or p.startswith(path + "."))
                              and clip in self.animated[p]), None)
                if owner is None:
                    self.report.warn(f"{play.get('statement', '?')}: no clip {clip} at or below {path}")
                    continue
                out.setdefault(play["on"], []).append(
                    {"path": owner, "instance": path, "clip": clip, "phase": play.get("phase", "during"),
                     "blendSeconds": play.get("blendSeconds", 0.0)})
        return out

    def sequence(self, sequence):
        scene = bpy.context.scene
        name = sequence.get("statement", "sequence")
        if sequence.get("fps"):
            scene.render.fps = max(1, round(float(sequence["fps"])))
            scene.render.fps_base = 1.0
        fps = scene.render.fps / scene.render.fps_base
        start = scene.frame_start
        frame = lambda seconds: start + round(float(seconds) * fps)
        if sequence.get("lengthSeconds"):
            scene.frame_end = frame(sequence["lengthSeconds"])
        for shot in sequence.get("shots", []):
            self.shot(name, shot, frame)
        for cue in sequence.get("cues", []):
            self.cue(cue, frame, fps)

    def shot(self, sequence, shot, frame):
        from mathutils import Vector
        get = lambda key: _get(shot, SHOT_DEFAULTS, key)
        name = shot.get("statement", "shot")
        data = bpy.data.cameras.new(f"{sequence}.{name}")
        data.lens = float(get("focalLengthMm"))
        camera = bpy.data.objects.new(f"{sequence}.{name}", data)
        self.tag(camera, "camera", shot.get("about", ""))
        length = 1.0 / (bpy.context.scene.unit_settings.scale_length or 1.0)
        camera.location = Vector((float(get("eyeX")), float(get("eyeY")), float(get("eyeZ")))) * length
        look_at = shot.get("lookAt") or shot.get("about")
        target = self.objects.get(look_at)
        if target is None:
            self.report.warn(f"{name}: the shot looks at {look_at}, which is not an instance of the scene")
        elif get("follows"):
            track = camera.constraints.new('TRACK_TO')
            track.target = target
            track.track_axis = 'TRACK_NEGATIVE_Z'
            track.up_axis = 'UP_Y'
        else:
            bpy.context.view_layer.update()
            direction = target.matrix_world.translation - camera.location
            if direction.length > 1e-9:
                camera.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
        marker = bpy.context.scene.timeline_markers.new(
            _marker_prefix(self.id) + name, frame=frame(get("startSeconds")))
        marker.camera = camera
        if bpy.context.scene.camera is None or marker.frame <= bpy.context.scene.frame_start:
            bpy.context.scene.camera = camera
        self.report.cameras += 1

    def cue(self, cue, frame, fps):
        get = lambda key: _get(cue, CUE_DEFAULTS, key)
        path, clip_name = cue.get("about", ""), cue.get("clip", "")
        owner = next((p for p in sorted(self.animated) if (p == path or p.startswith(path + "."))
                      and clip_name in self.animated[p]), None)
        if owner is None:
            self.report.warn(f"{cue.get('statement', '?')}: no clip {clip_name} at or below {path}")
            return
        tracks, clip = self.animated[owner][clip_name]
        at = frame(get("startSeconds"))
        for track in tracks:
            strip = track.strips[0]
            strip.frame_start = at
            self.shape(strip, clip, float(_get(clip, CLIP_DEFAULTS, "speed")) * float(get("speed")),
                       span=float(bpy.context.scene.frame_end - at))
            strip.blend_in = float(get("blendSeconds")) * fps
            track.mute = False


def _curve_paths(action):
    """The data paths an action keys, in its layers or, in an old file, in itself."""
    paths = set()
    for layer in getattr(action, "layers", []):
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", []):
                paths.update(curve.data_path for curve in bag.fcurves)
    if not paths:
        paths.update(curve.data_path for curve in getattr(action, "fcurves", []))
    return paths


def _bind_node(obj, inst):
    """Bind the object to the SysML node of its usage, when a tree has one."""
    try:
        from bl_ui.sysml_binding import bind
    except ImportError:
        return
    for tree in bpy.data.node_groups:
        if tree.bl_idname != "SysMLNodeTree":
            continue
        for node in tree.nodes:
            if getattr(node, "element_name", None) == inst.get("name"):
                bind(node, obj)
                return


def build(doc, index=None):
    """Build scene `index` of the document (every scene when None). Returns a `Report`."""
    report = Report()
    scenes = doc.get("scenes", [])
    if not scenes:
        report.warn("the file has no scene: no part def holds a usage with a placement or a sequence")
    for i, scene in enumerate(scenes):
        if index is None or index == i:
            _Build(doc, scene, report).run()
    for note in doc.get("notes", []):
        report.warn(f"export: {note}")
    return report


def play(scene_id, state, path=""):
    """Switch on the clips that play on `state` (an element id, the `on` of a
    `PlayOn`) and switch off every other clip of the instances they are on.
    With `path`, only for the instance at that path: the instances of one
    type have the same states, and each is in its own. Returns the
    (path, clip) pairs switched on."""
    collection = scene_collection(scene_id)
    if collection is None:
        return []
    plays = json.loads(collection.get(PLAYS_KEY, "{}")).get(state, [])
    on = []
    targets = {}
    # Instance path -> the shape keys of its skin, which a clip of its rig shapes too.
    skins = {}
    for obj in bpy.data.objects:
        if obj.get(SCENE_KEY) != scene_id or obj.get(ROLE_KEY) not in {"instance", "rig"}:
            continue
        if obj.animation_data:
            # A rig stands for its instance.
            if obj.get(ROLE_KEY) == "rig" or obj[PATH_KEY] not in targets:
                targets[obj[PATH_KEY]] = obj
        shape_keys = obj.data.shape_keys if obj.type == 'MESH' else None
        if obj.get(ROLE_KEY) == "instance" and shape_keys is not None and shape_keys.animation_data:
            skins[obj[PATH_KEY]] = shape_keys
    for entry in plays:
        if path and entry.get("instance", entry["path"]) != path:
            continue
        target = targets.get(entry["path"])
        if target is None:
            continue
        holders = [target] + ([skins[entry["path"]]] if entry["path"] in skins else [])
        started = False
        for holder in holders:
            for track in holder.animation_data.nla_tracks:
                track.mute = track.name != entry["clip"]
                if not track.mute:
                    # The clip starts now.
                    strip = track.strips[0]
                    length = strip.frame_end - strip.frame_start
                    strip.frame_end = bpy.context.scene.frame_current + length
                    strip.frame_start = bpy.context.scene.frame_current
                    # The dependency graph wires only the tracks that are on, and switching
                    # one does not rebuild it: setting the strip's slot again does.
                    if getattr(strip, "action_slot", None) is not None:
                        strip.action_slot = strip.action_slot
                    if holder == target:
                        started = True
        if started:
            on.append((entry["path"], entry["clip"]))
    return on


class IMPORT_SCENE_OT_sysml_scene(bpy.types.Operator):
    """Build objects, cameras and animation from a SysML scene file (scene.json)"""
    bl_idname = "import_scene.sysml_scene"
    bl_label = "Import SysML Scene"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    filter_glob: bpy.props.StringProperty(default="*.json", options={'HIDDEN'})
    scene_index: bpy.props.IntProperty(
        name="Scene",
        description="The scene of the file to build; -1 builds every scene",
        default=-1, min=-1,
    )

    def invoke(self, context, _event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, _context):
        try:
            doc = load(self.filepath)
        except SceneError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        report = build(doc, None if self.scene_index < 0 else self.scene_index)
        for warning in report.warnings:
            self.report({'WARNING'}, warning)
        self.report({'INFO'}, f"SysML scene: {report.summary()}")
        return {'FINISHED'}


classes = (
    IMPORT_SCENE_OT_sysml_scene,
)
