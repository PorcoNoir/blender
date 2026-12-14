# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Play a SysML world in Blender (`bl_ui.sysml_play`).

The fixture `sysml_scene/rover.world.json` is the world file sml-generator's
Model Atlas exports for the Rover template; `rover.scene.json` is its scene.
The test builds the scene, starts the Atlas program on the world and takes
the rover's moves: each state entered starts the clip its `PlayOn` names.

Skips where the Atlas program is unavailable: set SYSML_ATLAS to it, or put
it beside the Blender executable or on PATH.
"""

import os
import shutil
import sys
import tempfile
import unittest

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bl_sysml_scene as scene_test

from bl_ui import sysml_play, sysml_scene

HERE = os.path.dirname(os.path.abspath(__file__))
WORLD = os.path.join(HERE, "sysml_scene", "rover.world.json")
SCENE = scene_test.SCENE
ATLAS = sysml_play.find_atlas()
DRIVE = "RoverModel::Rover::drive::"


class NoProgramTest(unittest.TestCase):
    def test_a_missing_program_or_world_is_an_error_not_a_crash(self):
        with self.assertRaisesRegex(sysml_play.PlayError, "not found"):
            sysml_play.WorldClient("/nowhere/atlas", WORLD)
        if ATLAS:
            with self.assertRaisesRegex(sysml_play.PlayError, "no such file"):
                sysml_play.WorldClient(ATLAS, "/nowhere/world.json")
            # A file that is no world: the program says why and ends.
            with self.assertRaisesRegex(sysml_play.PlayError, "atlas-world"):
                sysml_play.start(scene_test.FIXTURE, ATLAS)
        self.assertIsNone(sysml_play.session())


@unittest.skipUnless(ATLAS, "the Atlas program is unavailable (set SYSML_ATLAS)")
class PlayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sysml_play_")
        scene_test.make_assets(os.path.join(cls.tmp, "assets"))
        shutil.copy(scene_test.FIXTURE, os.path.join(cls.tmp, "scene.json"))
        scene_test.reset()
        sysml_scene.build(sysml_scene.load(os.path.join(cls.tmp, "scene.json")))

    @classmethod
    def tearDownClass(cls):
        sysml_play.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.session = sysml_play.start(WORLD, ATLAS)
        self.rover = sysml_scene.scene_objects(SCENE)["sys"]
        self.rig = bpy.data.objects["sys.rig"]

    def tracks(self):
        return {t.name: not t.mute for t in self.rig.animation_data.nla_tracks}

    def test_the_world_finds_its_scene_and_starts_in_the_first_state(self):
        self.assertEqual(self.session.scene_id, SCENE)
        self.assertEqual(self.session.moves(), [("sys", "parkedToDriving", "driving")])
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "parked")
        # `parked` plays `idle`.
        self.assertEqual(self.tracks(), {"idle": True, "roll": False})
        self.assertEqual(self.session.progress["points"], 16)

    def test_a_move_changes_the_state_and_starts_its_clip(self):
        bpy.context.scene.frame_set(10)
        result = self.session.move("parkedToDriving", "sys")
        self.assertEqual(result["changes"][0]["entered"], [DRIVE + "driving"])
        self.assertEqual(result["played"], [("sys", "roll")])
        self.assertEqual(self.tracks(), {"idle": False, "roll": True})
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "driving")
        roll = next(t for t in self.rig.animation_data.nla_tracks if t.name == "roll")
        self.assertEqual(roll.strips[0].frame_start, 10)
        self.assertEqual(self.session.moves(), [("sys", "drivingToSampling", "sampling")])
        # `sampling` plays the arm's `reach`.
        result = self.session.move("drivingToSampling")
        self.assertEqual(result["played"], [("sys.arm", "reach")])

    def test_a_move_no_machine_takes_changes_nothing(self):
        result = self.session.move("samplingToParked")
        self.assertEqual(result["changes"], [])
        self.assertEqual(result["refused"], [{"path": "", "name": "samplingToParked"}])
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "parked")

    def test_all_the_moves_are_all_the_points_and_reset_starts_again(self):
        for name in ("parkedToDriving", "drivingToSampling", "samplingToParked"):
            self.session.move(name)
        self.assertEqual(self.session.progress["points"], 100)
        self.assertTrue(self.session.progress["complete"])
        self.session.reset()
        self.assertEqual(self.session.progress["points"], 16)
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "parked")

    def test_the_operators_play_the_world(self):
        sysml_play.stop()
        with self.assertRaises(RuntimeError):
            bpy.ops.scene.sysml_play_move(name="parkedToDriving")
        self.assertEqual(bpy.ops.scene.sysml_play_start(filepath=WORLD, atlas=ATLAS), {'FINISHED'})
        self.assertEqual(bpy.ops.scene.sysml_play_move(name="parkedToDriving", path="sys"), {'FINISHED'})
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "driving")
        self.assertEqual(bpy.ops.scene.sysml_play_move(name="fly"), {'CANCELLED'})
        self.assertEqual(bpy.ops.scene.sysml_play_reset(), {'FINISHED'})
        self.assertEqual(self.rover[sysml_play.STATE_KEY], "parked")
        self.assertEqual(bpy.ops.scene.sysml_play_stop(), {'FINISHED'})
        self.assertIsNone(sysml_play.session())

    def test_a_program_that_ends_is_an_error_and_the_session_is_over(self):
        self.session.client._process.kill()
        self.session.client._process.wait()
        with self.assertRaises(sysml_play.PlayError):
            self.session.move("parkedToDriving")
        self.assertIsNone(sysml_play.session())


if __name__ == "__main__":
    argv = [sys.argv[0]] + (sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else [])
    unittest.main(argv=argv)
