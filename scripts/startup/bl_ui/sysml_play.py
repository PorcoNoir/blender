# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-2.0-or-later

"""Play a SysML world in the viewport.

A world file (``world.json``, format ``atlas-world``) is what sml-generator's
Model Atlas writes with *Export World*: the part instances of a model and the
state machines of their definitions. The Atlas program steps it
(``atlas play world.json``, a JSON-RPC server on its stdin and stdout); this
module is the client. Blender holds no rule of the model: every move is asked
of the program, and what comes back is drawn.

* **Start** runs the program on a world file and pairs the world with a built
  scene (`bl_ui.sysml_scene`): the instances of the two have the same paths.
* The **SysML Play** panel (3D viewport sidebar, tab SysML) lists each
  instance that has a machine, its active states, and one button per move it
  can take now. A move is a transition of the model.
* A move runs one tick. For every state the tick enters, the clips a
  ``PlayOn`` ties to that state start on the instance that entered it
  (`sysml_scene.play`): two instances of one type are each in their own
  state. The object of the instance gets its active states as the
  ``sysml_state`` property.
* The points are the program's: the states entered and transitions taken.

The program is found from the operator's ``atlas`` path, the ``SYSML_ATLAS``
environment variable, beside the Blender executable, or on ``PATH``.
"""

import json
import os
import shutil
import subprocess

import bpy

STATE_KEY = "sysml_state"

try:
    from bl_ui import sysml_scene
except ImportError:
    sysml_scene = None


class PlayError(Exception):
    """The program is not there, is not a world server, or went away."""


def find_atlas(path=""):
    """The Atlas program: `path`, ``SYSML_ATLAS``, beside Blender, on ``PATH``."""
    names = ("atlas.exe", "atlas")
    candidates = [path, os.environ.get("SYSML_ATLAS", "")]
    program_dir = os.path.dirname(bpy.app.binary_path or "")
    candidates += [os.path.join(program_dir, n) for n in names]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return shutil.which("atlas")


class WorldClient:
    """One running `atlas play <world.json>`."""

    def __init__(self, atlas, world):
        if not atlas or not os.path.isfile(atlas):
            raise PlayError("the Atlas program is not found: set its path, or SYSML_ATLAS")
        if not os.path.isfile(world):
            raise PlayError(f"{world}: no such file")
        self.world = world
        self._id = 0
        try:
            self._process = subprocess.Popen(
                [atlas, "play", world], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise PlayError(f"{atlas}: {e}") from e

    def _fail(self, what):
        error = ""
        if self._process.poll() is not None:
            try:
                error = self._process.stderr.read().decode("utf-8", "replace").strip()
            except (OSError, ValueError):
                pass
        self.close()
        return PlayError(error or what)

    def ask(self, method, params=None):
        """A request and its result. Raises `PlayError` when there is none."""
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}).encode()
        try:
            self._process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self._process.stdin.flush()
            length = 0
            while True:
                line = self._process.stdout.readline()
                if not line:
                    raise self._fail("the Atlas program ended")
                line = line.strip()
                if not line:
                    break
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            answer = json.loads(self._process.stdout.read(length))
        except (OSError, ValueError) as e:
            raise self._fail(str(e)) from e
        if "error" in answer:
            raise PlayError(answer["error"].get("message", "an error without a message"))
        return answer.get("result")

    def state(self):
        return self.ask("world/state")

    def step(self, moves):
        return self.ask("world/step", {"moves": list(moves)})

    def reset(self):
        return self.ask("world/reset")

    def close(self):
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            try:
                body = json.dumps({"jsonrpc": "2.0", "method": "exit", "params": None}).encode()
                process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
                process.stdin.flush()
                process.wait(timeout=2)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                pipe.close()
            except OSError:
                pass

    @property
    def running(self):
        return self._process is not None and self._process.poll() is None


class Session:
    """A world that plays, and the built scene that shows it."""

    def __init__(self, client, scene_id=""):
        self.client = client
        self.scene_id = scene_id
        self.state = client.state()
        self.last = None
        if not self.scene_id:
            self.scene_id = self._find_scene()
        self._show(entered=self._active())

    def _find_scene(self):
        """The built scene that has an object for an instance of the world."""
        if sysml_scene is None:
            return ""
        paths = {i["path"] for i in self.state["instances"]}
        for collection in bpy.data.collections:
            scene_id = collection.get(sysml_scene.SCENE_KEY)
            if scene_id and paths & set(sysml_scene.scene_objects(scene_id)):
                return scene_id
        return ""

    def _active(self):
        return [(i["path"], state) for i in self.state["instances"] for m in i["machines"] for state in m["active"]]

    def _show(self, entered):
        """The clips of the states entered, (instance path, state) pairs,
        start on the instance that entered them; each object says its states."""
        played = []
        if sysml_scene is None or not self.scene_id:
            return played
        for path, state in entered:
            played += sysml_scene.play(self.scene_id, state, path)
        objects = sysml_scene.scene_objects(self.scene_id)
        for instance in self.state["instances"]:
            obj = objects.get(instance["path"])
            if obj is not None and instance["machines"]:
                obj[STATE_KEY] = ", ".join(
                    s.rsplit("::", 1)[-1] for m in instance["machines"] for s in m["active"])
        return played

    def moves(self):
        """(path, move name, target state name) for every move that can be taken now."""
        out = []
        for instance in self.state["instances"]:
            for machine in instance["machines"]:
                for move in machine["moves"]:
                    out.append((instance["path"], move["name"], move["to"].rsplit("::", 1)[-1]))
        return out

    def move(self, name, path=""):
        """One tick with one move. Returns the tick's result, with the clips it started as `played`."""
        result = self.client.step([{"path": path, "name": name}])
        self.state = self.client.state()
        entered = [(change.get("path", ""), state) for change in result["changes"] for state in change["entered"]]
        result["played"] = self._show(entered)
        self.last = result
        return result

    def reset(self):
        self.state = self.client.reset()
        self.last = None
        self._show(entered=self._active())

    @property
    def progress(self):
        return self.state["progress"]


# The one session of this Blender. A process handle cannot be a property.
_session = None


def session():
    """The session that runs, or None."""
    global _session
    if _session is not None and not _session.client.running:
        _session = None
    return _session


def start(world, atlas="", scene_id=""):
    """Start a session on the world file `world`. Returns it; raises `PlayError`."""
    stop()
    global _session
    _session = Session(WorldClient(find_atlas(atlas), world), scene_id)
    return _session


def stop():
    global _session
    if _session is not None:
        _session.client.close()
    _session = None


@bpy.app.handlers.persistent
def _on_load(_):
    # The objects of the session are of the file that is closing.
    stop()


if not any(getattr(h, "__name__", "") == "_on_load" and h.__module__ == __name__
           for h in bpy.app.handlers.load_pre):
    bpy.app.handlers.load_pre.append(_on_load)


def _redraw(context):
    for area in getattr(context.screen, "areas", []) or []:
        if area.type == 'VIEW_3D':
            area.tag_redraw()


class SCENE_OT_sysml_play_start(bpy.types.Operator):
    """Play a SysML world file (world.json): its parts take the moves of their state machines"""
    bl_idname = "scene.sysml_play_start"
    bl_label = "Play SysML World"
    bl_options = {'REGISTER'}

    filepath: bpy.props.StringProperty(subtype='FILE_PATH', options={'SKIP_SAVE'})
    filter_glob: bpy.props.StringProperty(default="*.json", options={'HIDDEN'})
    atlas: bpy.props.StringProperty(
        name="Atlas Program",
        description="The Atlas program of sml-generator; empty looks in SYSML_ATLAS, beside Blender and on PATH",
        subtype='FILE_PATH',
    )
    scene_id: bpy.props.StringProperty(
        name="Scene",
        description="The built scene that shows the world; empty takes the one with the same instances",
    )

    def invoke(self, context, _event):
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def execute(self, context):
        try:
            played = start(self.filepath, self.atlas, self.scene_id)
        except PlayError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        shown = f"shown by {played.scene_id}" if played.scene_id else "no built scene shows it"
        self.report({'INFO'}, f"SysML world: {len(played.state['instances'])} instances, {shown}")
        _redraw(context)
        return {'FINISHED'}


class SCENE_OT_sysml_play_move(bpy.types.Operator):
    """Take a move: a transition of a state machine of the model"""
    bl_idname = "scene.sysml_play_move"
    bl_label = "SysML Move"
    bl_options = {'REGISTER'}

    name: bpy.props.StringProperty(name="Move", description="The name of a transition or of its trigger")
    path: bpy.props.StringProperty(name="Instance", description="The instance that moves; empty is every instance")

    def execute(self, context):
        played = session()
        if played is None:
            self.report({'ERROR'}, "No SysML world plays: start one first")
            return {'CANCELLED'}
        try:
            result = played.move(self.name, self.path)
        except PlayError as e:
            stop()
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        _redraw(context)
        if not result["changes"]:
            self.report({'WARNING'}, f"{self.name}: no machine takes this move now")
            return {'CANCELLED'}
        for change in result["changes"]:
            names = lambda key: ", ".join(s.rsplit("::", 1)[-1] for s in change[key])
            self.report({'INFO'}, f"{change['path']}: {names('exited')} -> {names('entered')}")
        return {'FINISHED'}


class SCENE_OT_sysml_play_reset(bpy.types.Operator):
    """Start the SysML world again: every machine in its first state, no points"""
    bl_idname = "scene.sysml_play_reset"
    bl_label = "Reset SysML World"

    def execute(self, context):
        played = session()
        if played is None:
            return {'CANCELLED'}
        try:
            played.reset()
        except PlayError as e:
            stop()
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        _redraw(context)
        return {'FINISHED'}


class SCENE_OT_sysml_play_stop(bpy.types.Operator):
    """Stop the SysML world; the scene stays as it is"""
    bl_idname = "scene.sysml_play_stop"
    bl_label = "Stop SysML World"

    def execute(self, context):
        stop()
        _redraw(context)
        return {'FINISHED'}


class VIEW3D_PT_sysml_play(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "SysML"
    bl_label = "SysML Play"

    def draw(self, _context):
        layout = self.layout
        played = session()
        if played is None:
            layout.operator("scene.sysml_play_start", text="Play World…", icon='PLAY')
            return
        progress = played.progress
        layout.label(text=f"{progress['points']} points", icon='SOLO_ON' if progress["complete"] else 'SOLO_OFF')
        layout.label(text=f"{progress['states']} of {progress['allStates']} states, "
                          f"{progress['transitions']} of {progress['allTransitions']} transitions")
        for instance in played.state["instances"]:
            if not instance["machines"]:
                continue
            box = layout.box()
            box.label(text=instance["path"], icon='OBJECT_DATA')
            for machine in instance["machines"]:
                active = " ▸ ".join(s.rsplit("::", 1)[-1] for s in machine["active"])
                box.label(text=f"{machine['id'].rsplit('::', 1)[-1]}: {active}")
                for move in machine["moves"]:
                    target = move["to"].rsplit("::", 1)[-1]
                    op = box.operator("scene.sysml_play_move", text=f"{move['name']}  →  {target}")
                    op.name = move["name"]
                    op.path = instance["path"]
        row = layout.row(align=True)
        row.operator("scene.sysml_play_reset", text="Reset", icon='LOOP_BACK')
        row.operator("scene.sysml_play_stop", text="Stop", icon='SNAP_FACE')


classes = (
    SCENE_OT_sysml_play_start,
    SCENE_OT_sysml_play_move,
    SCENE_OT_sysml_play_reset,
    SCENE_OT_sysml_play_stop,
    VIEW3D_PT_sysml_play,
)
