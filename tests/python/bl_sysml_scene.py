# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Build Blender objects from a SysML scene file (`bl_ui.sysml_scene`).

The fixture `sysml_scene/rover.scene.json` is the scene file sml-generator's
Model Atlas exports for the Rover template of sysml-library's scene.library
(its `path`s made relative). The template's assets are not in any repository,
so the test makes them: an OBJ wheel in millimetres with Y up, a GLB chassis,
an FBX rig with two takes and a GLB arm animation.

Needs no sml2c: the scene file is read as it is.
"""

import json
import math
import os
import shutil
import sys
import tempfile
import unittest

import bpy

try:
    from bl_ui import sysml_scene
except ImportError:
    # A Blender without the SysML modules built in (the `bpy` module of PyPI):
    # the module is read from the source tree.
    import importlib.util
    _path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "..", "scripts", "startup", "bl_ui", "sysml_scene.py")
    _spec = importlib.util.spec_from_file_location("sysml_scene", _path)
    sysml_scene = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sysml_scene)

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sysml_scene", "rover.scene.json")
# The first holder in file order: Rover.animation.sysml is before Rover.shape.sysml.
SCENE = "RoverAnimation::RoverCinematic"


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def box(name, size, location=(0.0, 0.0, 0.0)):
    import bmesh
    from mathutils import Matrix
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.transform(bm, verts=bm.verts, matrix=Matrix.Diagonal((*size, 1.0)))
    data = bpy.data.meshes.new(name)
    bm.to_mesh(data)
    bm.free()
    obj = bpy.data.objects.new(name, data)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    return obj


def key(obj, action_name, frames):
    """An action of `obj` that moves it along Z over `frames`."""
    obj.animation_data_create()
    action = bpy.data.actions.new(action_name)
    obj.animation_data.action = action
    for frame, z in frames:
        obj.location.z = z
        obj.keyframe_insert("location", index=2, frame=frame)
    return action


def make_assets(folder):
    """The four asset files the Rover template names."""
    os.makedirs(folder, exist_ok=True)

    # The wheel: its axle along X in metres, written in millimetres with Y up.
    reset()
    box("Wheel", (0.1, 0.3, 0.3))
    bpy.ops.wm.obj_export(filepath=os.path.join(folder, "wheel.obj"), global_scale=1000.0,
                          forward_axis='NEGATIVE_Z', up_axis='Y', export_materials=False)

    # The chassis, and an object the statement does not name.
    reset()
    chassis = box("Chassis", (0.8, 1.2, 0.3))
    # A part of the chassis: a child of the named object comes with it.
    box("Mast", (0.05, 0.05, 0.2), (0.0, 0.0, 0.25)).parent = chassis
    box("Antenna", (0.02, 0.02, 2.0), (0.0, 0.0, 1.0))
    bpy.ops.export_scene.gltf(filepath=os.path.join(folder, "rover.glb"), export_format='GLB')

    # The arm's take.
    reset()
    arm = box("ArmSource", (0.1, 0.1, 0.1))
    key(arm, "Reach", ((1, 0.0), (60, 1.0)))
    # A turn too: glTF keeps it as a quaternion.
    for frame, angle in ((1, 0.0), (60, math.radians(80.0))):
        arm.rotation_euler.x = angle
        arm.keyframe_insert("rotation_euler", index=0, frame=frame)
    bpy.ops.export_scene.gltf(filepath=os.path.join(folder, "arm_anim.glb"), export_format='GLB',
                              export_animation_mode='ACTIONS')

    # The rig and its two takes.
    reset()
    data = bpy.data.armatures.new("RoverArmature")
    rig = bpy.data.objects.new("RoverArmature", data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    chassis = data.edit_bones.new("chassis")
    chassis.head, chassis.tail = (0.0, 0.0, 0.0), (0.0, 0.0, 0.3)
    arm_base = data.edit_bones.new("arm_base")
    arm_base.head, arm_base.tail = (0.0, -0.3, 0.3), (0.0, -0.3, 0.6)
    arm_base.parent = chassis
    bpy.ops.object.mode_set(mode='POSE')
    rig.animation_data_create()
    for name, end in (("Idle", 24), ("Drive", 48)):
        action = bpy.data.actions.new(name)
        action.use_fake_user = True
        rig.animation_data.action = action
        bone = rig.pose.bones["chassis"]
        for frame, z in ((1, 0.0), (end, 0.1)):
            bone.location.z = z
            bone.keyframe_insert("location", index=2, frame=frame)
    bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.export_scene.fbx(filepath=os.path.join(folder, "rover_anim.fbx"), object_types={'ARMATURE'},
                             bake_anim=True, bake_anim_use_all_actions=True, bake_anim_use_nla_strips=False,
                             add_leaf_bones=False)


class SceneFileTest(unittest.TestCase):
    def test_a_file_that_is_no_scene_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            other = os.path.join(tmp, "other.json")
            with open(other, "w") as f:
                json.dump({"format": "something"}, f)
            with self.assertRaises(sysml_scene.SceneError):
                sysml_scene.load(other)
            with open(other, "w") as f:
                json.dump({"format": "atlas-scene", "version": 99}, f)
            with self.assertRaisesRegex(sysml_scene.SceneError, "version 99"):
                sysml_scene.load(other)
            with self.assertRaises(sysml_scene.SceneError):
                sysml_scene.load(os.path.join(tmp, "missing.json"))

    def test_the_fixture_is_a_scene_file(self):
        doc = sysml_scene.load(FIXTURE)
        self.assertEqual(doc["counts"], {"statements": 22, "definitions": 3, "scenes": 1, "instances": 6})


class WithoutAssetsTest(unittest.TestCase):
    """The asset files are not there: the build still makes the scene."""

    def setUp(self):
        reset()
        self.report = sysml_scene.build(sysml_scene.load(FIXTURE))
        self.objects = sysml_scene.scene_objects(SCENE)

    def test_every_instance_is_an_object_in_its_place(self):
        self.assertEqual(sorted(self.objects), [
            "sys", "sys.arm", "sys.frontLeft", "sys.frontRight", "sys.rearLeft", "sys.rearRight"])
        self.assertEqual(self.report.objects, 6)
        sys_obj = self.objects["sys"]
        # With its file, the rig's root bone carries the instance and the rig is at the top.
        top = sys_obj.parent
        self.assertTrue(top is None or (top.name == "sys.rig" and top.parent is None))
        wheel = self.objects["sys.frontLeft"]
        self.assertEqual(wheel.parent, sys_obj)
        for got, want in zip(wheel.location, (-0.4, -0.5, 0.15)):
            self.assertAlmostEqual(got, want, places=6)
        self.assertEqual(wheel[sysml_scene.ELEMENT_KEY], "RoverModel::Rover::frontLeft")
        self.assertEqual(wheel[sysml_scene.TYPE_KEY], "RoverModel::Wheel")
        # A mesh whose file is missing is an empty.
        self.assertIsNone(wheel.data)

    def test_a_primitive_has_its_sizes_and_its_rotation(self):
        arm = self.objects["sys.arm"]
        for got, want in zip(arm.dimensions, (0.1, 0.6, 0.1)):
            self.assertAlmostEqual(got, want, places=5)
        self.assertAlmostEqual(arm.rotation_euler.x, math.radians(30.0), places=6)
        for got, want in zip(arm.location, (0.0, -0.3, 0.45)):
            self.assertAlmostEqual(got, want, places=6)

    def test_the_missing_files_are_named_and_nothing_plays(self):
        text = "\n".join(self.report.warnings)
        for name in ("rover.glb", "wheel.obj", "rover_anim.fbx", "arm_anim.glb"):
            self.assertIn(name, text)
        self.assertEqual(self.report.clips, 0)
        self.assertEqual(sysml_scene.play(SCENE, "RoverModel::Rover::drive::driving"), [])

    def test_the_sequence_sets_the_frames_and_makes_a_camera_per_shot(self):
        scene = bpy.context.scene
        self.assertEqual((scene.render.fps, scene.frame_end - scene.frame_start), (24, 192))
        self.assertEqual(self.report.cameras, 2)
        markers = {m.name: m for m in scene.timeline_markers}
        self.assertEqual(sorted(markers), ["RoverCinematic.closeUp", "RoverCinematic.wide"])
        self.assertEqual(markers["RoverCinematic.wide"].frame, scene.frame_start)
        self.assertEqual(markers["RoverCinematic.closeUp"].frame, scene.frame_start + 120)
        wide, close = markers["RoverCinematic.wide"].camera, markers["RoverCinematic.closeUp"].camera
        self.assertEqual(scene.camera, wide)
        self.assertAlmostEqual(wide.data.lens, 35.0)
        self.assertAlmostEqual(close.data.lens, 85.0)
        for got, want in zip(wide.location, (6.0, -8.0, 3.0)):
            self.assertAlmostEqual(got, want, places=6)
        # The wide shot looks at the rover once; the close-up follows the arm.
        self.assertEqual(len(wide.constraints), 0)
        forward = wide.matrix_world.to_quaternion() @ __import__("mathutils").Vector((0.0, 0.0, -1.0))
        self.assertGreater(forward.dot(-wide.location.normalized()), 0.999)
        self.assertEqual([c.type for c in close.constraints], ['TRACK_TO'])
        self.assertEqual(close.constraints[0].target, self.objects["sys.arm"])

    def test_a_second_build_replaces_the_first(self):
        before = len(bpy.data.objects)
        sysml_scene.build(sysml_scene.load(FIXTURE))
        self.assertEqual(len(bpy.data.objects), before)
        self.assertEqual(len(bpy.context.scene.timeline_markers), 2)
        self.assertEqual(len([c for c in bpy.data.collections if c.get(sysml_scene.SCENE_KEY) == SCENE]), 1)
        self.assertEqual(sysml_scene.clear(SCENE), before)
        self.assertEqual(sysml_scene.scene_objects(SCENE), {})


class OperatorTest(unittest.TestCase):
    def test_the_operator_builds_the_scene_and_refuses_another_file(self):
        reset()
        if not hasattr(bpy.types, "IMPORT_SCENE_OT_sysml_scene"):
            # The module came from the source tree: its operator is not registered yet.
            bpy.utils.register_class(sysml_scene.IMPORT_SCENE_OT_sysml_scene)
        self.assertEqual(bpy.ops.import_scene.sysml_scene(filepath=FIXTURE), {'FINISHED'})
        self.assertEqual(len(sysml_scene.scene_objects(SCENE)), 6)
        with self.assertRaises(RuntimeError):
            bpy.ops.import_scene.sysml_scene(filepath=__file__)


class WithAssetsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sysml_scene_")
        make_assets(os.path.join(cls.tmp, "assets"))
        shutil.copy(FIXTURE, os.path.join(cls.tmp, "scene.json"))
        reset()
        cls.report = sysml_scene.build(sysml_scene.load(os.path.join(cls.tmp, "scene.json")))
        cls.objects = sysml_scene.scene_objects(SCENE)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_the_build_has_no_warning(self):
        self.assertEqual(self.report.warnings, [])
        self.assertEqual((self.report.objects, self.report.clips, self.report.cameras), (6, 3, 2))

    def test_a_mesh_is_in_metres_with_z_up_whatever_its_file_says(self):
        wheel = self.objects["sys.frontLeft"]
        for got, want in zip(wheel.dimensions, (0.1, 0.3, 0.3)):
            self.assertAlmostEqual(got, want, places=4)
        # The four wheels are one mesh.
        self.assertEqual(wheel.data, self.objects["sys.rearRight"].data)
        self.assertEqual(wheel.data.users, 4)

    def test_only_the_named_object_of_a_file_is_the_mesh(self):
        chassis = self.objects["sys"]
        # The mast is below `Chassis` in the file: it is part of the mesh. The antenna is not.
        for got, want in zip(chassis.dimensions, (0.8, 1.2, 0.5)):
            self.assertAlmostEqual(got, want, places=4)

    def test_an_appearance_is_the_material_of_the_object(self):
        material = self.objects["sys.frontLeft"].material_slots[0].material
        for got, want in zip(material.diffuse_color, (0.1, 0.1, 0.1, 1.0)):
            self.assertAlmostEqual(got, want, places=6)
        self.assertAlmostEqual(material.roughness, 0.9, places=6)
        self.assertEqual(material, self.objects["sys.rearLeft"].material_slots[0].material)

    def test_the_rig_is_under_its_instance_and_the_arm_is_on_its_bone(self):
        rigs = [o for o in bpy.data.objects if o.get(sysml_scene.ROLE_KEY) == "rig"]
        self.assertEqual([r.name for r in rigs], ["sys.rig"])
        self.assertEqual((rigs[0].type, rigs[0].parent), ('ARMATURE', None))
        sys_obj = self.objects["sys"]
        self.assertEqual((sys_obj.parent, sys_obj.parent_type, sys_obj.parent_bone), (rigs[0], 'BONE', "chassis"))
        # The take the file left on the armature does not play over the clips.
        self.assertIsNone(rigs[0].animation_data.action)
        arm = self.objects["sys.arm"]
        self.assertEqual((arm.parent, arm.parent_type, arm.parent_bone), (rigs[0], 'BONE', "arm_base"))
        bpy.context.view_layer.update()
        for got, want in zip(arm.matrix_world.translation, (0.0, -0.3, 0.45)):
            self.assertAlmostEqual(got, want, places=4)

    def test_clips_are_tracks_and_cues_switch_them_on(self):
        scene = bpy.context.scene
        rig = bpy.data.objects["sys.rig"]
        tracks = {t.name: t for t in rig.animation_data.nla_tracks}
        self.assertEqual(sorted(tracks), ["idle", "roll"])
        self.assertTrue(tracks["idle"].mute)
        # The cue `driveIn` plays `roll` from the start, as a cycle to the end.
        roll = tracks["roll"]
        self.assertFalse(roll.mute)
        self.assertEqual(roll.strips[0].frame_start, scene.frame_start)
        self.assertGreaterEqual(roll.strips[0].frame_end, scene.frame_end - 1)
        # The cue `takeSample` plays `reach` on the arm at 5 s: frames 1 to 48, then it holds.
        arm = self.objects["sys.arm"]
        reach = {t.name: t for t in arm.animation_data.nla_tracks}["reach"]
        strip = reach.strips[0]
        self.assertFalse(reach.mute)
        self.assertEqual(strip.frame_start, scene.frame_start + 120)
        self.assertEqual((strip.action_frame_start, strip.action_frame_end), (1.0, 48.0))
        self.assertEqual(strip.extrapolation, 'HOLD_FORWARD')
        self.assertAlmostEqual(strip.blend_in, 12.0)
        # The clip moves the arm from its placement, not from the origin.
        scene.frame_set(scene.frame_start)
        at_rest = arm.matrix_world.translation.copy()
        scene.frame_set(scene.frame_start + 120 + 47)
        moved = arm.matrix_world.translation.copy()
        scene.frame_set(scene.frame_start)
        for got, want in zip(at_rest, (0.0, -0.3, 0.45)):
            self.assertAlmostEqual(got, want, places=4)
        self.assertGreater((moved - at_rest).length, 0.5)
        # The take turns the arm: its curves are quaternions, and the object reads them.
        self.assertEqual(arm.rotation_mode, 'QUATERNION')
        scene.frame_set(scene.frame_start + 120 + 47)
        turned = arm.matrix_world.to_quaternion()
        scene.frame_set(scene.frame_start)
        self.assertGreater(turned.rotation_difference(arm.matrix_world.to_quaternion()).angle, math.radians(40.0))

    def test_the_rig_moves_the_instance_and_its_parts(self):
        # `roll` plays from the start: the root bone moves, and takes the chassis and a wheel with it.
        scene = bpy.context.scene
        chassis, wheel = self.objects["sys"], self.objects["sys.frontLeft"]
        scene.frame_set(scene.frame_start)
        rest = (chassis.matrix_world.translation.copy(), wheel.matrix_world.translation.copy())
        for got, want in zip(rest[1], (-0.4, -0.5, 0.15)):
            self.assertAlmostEqual(got, want, places=4)
        scene.frame_set(scene.frame_start + 30)
        moved = chassis.matrix_world.translation - rest[0]
        self.assertGreater(moved.length, 0.02)
        self.assertLess((wheel.matrix_world.translation - rest[1] - moved).length, 1e-4)
        scene.frame_set(scene.frame_start)

    def test_z_a_state_plays_its_clip(self):
        # Last: it changes which clips play.
        scene = bpy.context.scene
        scene.frame_set(30)
        self.assertEqual(sysml_scene.play(SCENE, "RoverModel::Rover::drive::parked"), [("sys", "idle")])
        rig = bpy.data.objects["sys.rig"]
        tracks = {t.name: t for t in rig.animation_data.nla_tracks}
        self.assertEqual((tracks["idle"].mute, tracks["roll"].mute), (False, True))
        self.assertEqual(tracks["idle"].strips[0].frame_start, 30)
        self.assertEqual(sysml_scene.play(SCENE, "RoverModel::Rover::drive::sampling"), [("sys.arm", "reach")])
        self.assertEqual(sysml_scene.play(SCENE, "RoverModel::Rover::drive::nowhere"), [])



def make_skinned(path):
    """A column skinned to two bones, with a shape key `Bulge`, and two takes
    that each move the bones and the shape key: `Bend` turns the upper bone,
    `Bulge` swells the column. glTF keeps a take as one action with a slot for
    the armature and one for the shape keys, as the cats of sysml-assets have."""
    import bmesh
    from mathutils import Matrix
    reset()
    data = bpy.data.armatures.new("ColumnArmature")
    rig = bpy.data.objects.new("ColumnArmature", data)
    bpy.context.scene.collection.objects.link(rig)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.object.mode_set(mode='EDIT')
    lower = data.edit_bones.new("lower")
    lower.head, lower.tail = (0.0, 0.0, 0.0), (0.0, 0.0, 0.5)
    upper = data.edit_bones.new("upper")
    upper.head, upper.tail = (0.0, 0.0, 0.5), (0.0, 0.0, 1.0)
    upper.parent = lower
    bpy.ops.object.mode_set(mode='OBJECT')
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.transform(bm, verts=bm.verts,
                        matrix=Matrix.Translation((0.0, 0.0, 0.5)) @ Matrix.Diagonal((0.2, 0.2, 1.0, 1.0)))
    bmesh.ops.subdivide_edges(bm, edges=[e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) > 0.5],
                              cuts=3)
    mesh = bpy.data.meshes.new("Column")
    bm.to_mesh(mesh)
    bm.free()
    column = bpy.data.objects.new("Column", mesh)
    bpy.context.scene.collection.objects.link(column)
    column.parent = rig
    for name in ("lower", "upper"):
        column.vertex_groups.new(name=name)
    for v in mesh.vertices:
        w = min(1.0, max(0.0, (v.co.z - 0.25) / 0.5))
        column.vertex_groups["lower"].add([v.index], 1.0 - w, 'REPLACE')
        column.vertex_groups["upper"].add([v.index], w, 'REPLACE')
    column.modifiers.new("Armature", 'ARMATURE').object = rig
    column.shape_key_add(name="Basis")
    bulge = column.shape_key_add(name="Bulge")
    for i, v in enumerate(mesh.vertices):
        bulge.data[i].co = (v.co.x * 2.0, v.co.y * 2.0, v.co.z)
    rig.animation_data_create()
    mesh.shape_keys.animation_data_create()
    for name, angle, value in (("Bend", 60.0, 0.0), ("Bulge", 0.0, 1.0)):
        action = bpy.data.actions.new(name)
        action.use_fake_user = True
        rig.animation_data.action = action
        mesh.shape_keys.animation_data.action = action
        pose = rig.pose.bones["upper"]
        pose.rotation_mode = 'XYZ'
        for frame, k in ((1, 0.0), (13, 1.0), (25, 0.0)):
            pose.rotation_euler.x = math.radians(angle) * k
            pose.keyframe_insert("rotation_euler", index=0, frame=frame)
            mesh.shape_keys.key_blocks["Bulge"].value = value * k
            mesh.shape_keys.key_blocks["Bulge"].keyframe_insert("value", frame=frame)
        for holder in (rig, mesh.shape_keys):
            track = holder.animation_data.nla_tracks.new()
            track.name = name
            track.strips.new(name, 1, action)
    rig.animation_data.action = None
    mesh.shape_keys.animation_data.action = None
    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', export_animation_mode='ACTIONS')


SKINNED_SCENE = "Demo::Yard"


def skinned_scene():
    """A scene file with two skinned columns `a` and `b` and the static mesh
    `c` of the same file in the place of `a`. A cue plays `bulge` on `b`."""
    glb = "assets/column.glb"
    mesh = {"statement": "columnMesh", "file": glb, "format": "glb", "object": "Column"}

    def column(path, x, turn, rigged=True):
        inst = {"path": path, "name": path, "type": "Demo::Column" if rigged else "Demo::Post",
                "placement": {"statement": path + "At", "x": x, "z": 0.25, "rotZ": turn},
                "mesh": mesh, "children": []}
        if rigged:
            inst["rig"] = {"statement": "columnRig", "file": glb, "format": "glb",
                           "armature": "ColumnArmature", "rootBone": "lower"}
            inst["clips"] = [{"statement": take.lower(), "file": glb, "format": "glb", "take": take,
                              "repeatMode": "cycle"} for take in ("Bend", "Bulge")]
        return inst

    return {
        "format": "atlas-scene", "version": 1, "notes": [],
        "definitions": [{"id": "Demo::Column", "name": "Column", "clips": [], "plays": [
            {"statement": "bendingPlaysBend", "on": "Demo::Column::s::bending", "clip": "bend"},
            {"statement": "bulgingPlaysBulge", "on": "Demo::Column::s::bulging", "clip": "bulge"}]}],
        "scenes": [{"id": SKINNED_SCENE, "name": "Yard",
                    "roots": [column("a", 1.0, 90.0), column("b", -1.0, 0.0), column("c", 1.0, 90.0, rigged=False)],
                    "sequences": [{"statement": "show", "fps": 24, "lengthSeconds": 4, "shots": [],
                                   "cues": [{"statement": "swell", "about": "b", "clip": "bulge"}]}]}],
    }


class SkinnedTest(unittest.TestCase):
    """A rig and a mesh of the same file: the instance is the skin of its armature."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sysml_skin_")
        os.makedirs(os.path.join(cls.tmp, "assets"))
        make_skinned(os.path.join(cls.tmp, "assets", "column.glb"))
        cls.scene_file = os.path.join(cls.tmp, "scene.json")
        with open(cls.scene_file, "w") as f:
            json.dump(skinned_scene(), f)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        reset()
        self.report = sysml_scene.build(sysml_scene.load(self.scene_file))
        self.objects = sysml_scene.scene_objects(SKINNED_SCENE)
        bpy.context.scene.frame_set(1)

    def evaluated(self, obj, world=True):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        matrix = evaluated.matrix_world.copy() if world else __import__("mathutils").Matrix.Identity(4)
        points = [matrix @ v.co for v in mesh.vertices]
        evaluated.to_mesh_clear()
        return points

    def bulge(self, obj):
        depsgraph = bpy.context.evaluated_depsgraph_get()
        return obj.data.shape_keys.evaluated_get(depsgraph).key_blocks["Bulge"].value

    def test_the_build_has_no_warning(self):
        self.assertEqual(self.report.warnings, [])
        self.assertEqual((self.report.objects, self.report.clips), (3, 4))

    def test_the_mesh_keeps_its_groups_and_shape_keys_and_its_armature_deforms_it(self):
        a, rig = self.objects["a"], bpy.data.objects["a.rig"]
        self.assertEqual(sorted(g.name for g in a.vertex_groups), ["lower", "upper"])
        self.assertEqual([k.name for k in a.data.shape_keys.key_blocks], ["Basis", "Bulge"])
        self.assertEqual([(m.type, m.object) for m in a.modifiers], [('ARMATURE', rig)])
        # The armature is under its skin, and the skin is on no bone: nothing moves it twice.
        self.assertEqual((rig.parent, a.parent, a.parent_type), (a, None, 'OBJECT'))
        # The static mesh of the same file has none of it.
        c = self.objects["c"]
        self.assertEqual((len(c.vertex_groups), c.data.shape_keys, len(c.modifiers)), (0, None, 0))

    def test_each_instance_has_its_own_skin(self):
        a, b = self.objects["a"], self.objects["b"]
        self.assertNotEqual(a.data, b.data)
        self.assertNotEqual(a.data.shape_keys, b.data.shape_keys)
        self.assertEqual([m.object.name for m in b.modifiers], ["b.rig"])

    def test_at_rest_the_skin_is_where_the_static_mesh_is(self):
        a, c = self.objects["a"], self.objects["c"]
        skin, static = self.evaluated(a), self.evaluated(c)
        self.assertEqual(len(skin), len(static))
        for axis in range(3):
            self.assertAlmostEqual(min(p[axis] for p in skin), min(p[axis] for p in static), places=4)
            self.assertAlmostEqual(max(p[axis] for p in skin), max(p[axis] for p in static), places=4)
        self.assertAlmostEqual(min(p.z for p in skin), 0.25, places=4)

    def test_a_cue_plays_the_bones_and_the_shape_keys(self):
        a, b = self.objects["a"], self.objects["b"]
        tracks = {t.name: t for t in b.data.shape_keys.animation_data.nla_tracks}
        self.assertEqual(sorted(tracks), ["bend", "bulge"])
        self.assertEqual((tracks["bend"].mute, tracks["bulge"].mute), (True, False))
        self.assertEqual(tracks["bulge"].strips[0].action_slot.target_id_type, 'KEY')
        bpy.context.scene.frame_set(13)
        self.assertAlmostEqual(self.bulge(b), 1.0, places=4)
        self.assertAlmostEqual(self.bulge(a), 0.0, places=4)

    def test_a_state_plays_on_the_bones_and_on_the_skin(self):
        a = self.objects["a"]
        rest = self.evaluated(a, world=False)
        self.assertEqual(sysml_scene.play(SKINNED_SCENE, "Demo::Column::s::bending"), [("a", "bend"), ("b", "bend")])
        bpy.context.scene.frame_set(13)
        bent = self.evaluated(a, world=False)
        # The upper bone turns 60 degrees: the top of the column swings out.
        self.assertGreater(max((p - q).length for p, q in zip(bent, rest)), 0.3)
        self.assertAlmostEqual(self.bulge(a), 0.0, places=4)
        bpy.context.scene.frame_set(1)
        self.assertEqual(sysml_scene.play(SKINNED_SCENE, "Demo::Column::s::bulging"), [("a", "bulge"), ("b", "bulge")])
        bpy.context.scene.frame_set(13)
        self.assertAlmostEqual(self.bulge(a), 1.0, places=4)
        swollen = self.evaluated(a, world=False)
        self.assertAlmostEqual(max(abs(p.x) for p in swollen), 0.2, places=3)

    def test_z_a_state_of_one_instance_plays_on_that_instance_only(self):
        a, b = self.objects["a"], self.objects["b"]
        rest = self.evaluated(a, world=False)
        bpy.context.scene.frame_set(1)
        self.assertEqual(sysml_scene.play(SKINNED_SCENE, "Demo::Column::s::bending"), [("a", "bend"), ("b", "bend")])
        # The two columns are of one type: each is in its own state.
        self.assertEqual(sysml_scene.play(SKINNED_SCENE, "Demo::Column::s::bulging", "b"), [("b", "bulge")])
        self.assertEqual(sysml_scene.play(SKINNED_SCENE, "Demo::Column::s::bulging", "nowhere"), [])
        bpy.context.scene.frame_set(13)
        self.assertAlmostEqual(self.bulge(b), 1.0, places=4)
        self.assertAlmostEqual(self.bulge(a), 0.0, places=4)
        bent = self.evaluated(a, world=False)
        self.assertGreater(max((p - q).length for p, q in zip(bent, rest)), 0.3)

if __name__ == "__main__":
    argv = [sys.argv[0]] + (sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    unittest.main(argv=argv)
